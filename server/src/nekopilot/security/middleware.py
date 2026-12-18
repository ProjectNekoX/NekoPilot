"""ASGI Security Middleware for MCP Data Plane: Host check, CORS+PNA, Lockdown, Bearer + OAuth 2.1 Auth, Rate Limit."""

from __future__ import annotations

import logging
import re
import threading
import time
from collections import deque
from typing import Any

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from nekopilot.runtime import RuntimeState
from nekopilot.security.auth import (
    TokenPrincipal,
    reset_current_principal,
    set_current_principal,
    verify_bearer_token,
)
from nekopilot.security.device_trust import (
    DEVICE_PROOF_COOKIE_NAME,
    extract_client_ip,
    extract_device_proof_from_headers,
    extract_machine_id_from_headers,
    resolve_bearer_device_identity,
)

logger = logging.getLogger("nekopilot.http")

_OAUTH_PUBLIC_PREFIXES = (
    "/.well-known/oauth-protected-resource",
    "/.well-known/oauth-authorization-server",
    "/.well-known/openid-configuration",
    "/mcp/.well-known/oauth-authorization-server",
    "/mcp/.well-known/openid-configuration",
    "/oauth/register",
    "/oauth/authorize",
    "/oauth/pending",
    "/oauth/token",
    "/oauth/revoke",
    "/oauth/assets",
)


_SAFE_HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?(?::\d{1,5})?$")


def _extract_observed_external_url(headers: dict[str, str], host: str) -> tuple[str, str, str]:
    """Return (base_url, host_only, source) for non-loopback external requests, or ('', '', '')."""
    xf_host = headers.get("x-forwarded-host", "").split(",")[0].strip().lower()
    xo_host = headers.get("x-original-host", "").split(",")[0].strip().lower()
    if xf_host:
        cand, source = xf_host, "forwarded_header"
    elif xo_host:
        cand, source = xo_host, "forwarded_header"
    else:
        cand, source = host.strip().lower(), "host_header"

    if not cand or not _SAFE_HOST_RE.match(cand):
        return "", "", ""
    host_only = cand.split(":", 1)[0]
    if host_only in ("127.0.0.1", "localhost", "::1", "0.0.0.0"):
        return "", "", ""

    xf_proto = (
        headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
        or headers.get("x-forwarded-scheme", "").split(",")[0].strip().lower()
    )
    scheme = xf_proto if xf_proto in ("http", "https") else "https"
    return f"{scheme}://{cand}", host_only, source


def _host_matches(host: str, host_without_port: str, allowed_hosts: set[str]) -> bool:
    if not host:
        return True
    if host in allowed_hosts or host_without_port in allowed_hosts:
        return True
    for pat in allowed_hosts:
        if pat.startswith("*.") and host_without_port.endswith(pat[1:]):
            return True
    return False


class SlidingWindowRateLimiter:
    def __init__(self, max_per_minute: int) -> None:
        self.max_per_minute = max(1, max_per_minute)
        self._buckets: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        cutoff = now - 60.0
        with self._lock:
            q = self._buckets.setdefault(key, deque())
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= self.max_per_minute:
                return False
            q.append(now)
            return True


_SSE_SESSION_ID_RE = re.compile(rb"session_id=([A-Za-z0-9_-]{8,128})")


class McpSecurityMiddleware:
    """Defense-in-depth ASGI middleware protecting the MCP Data Plane (8765)."""

    def __init__(self, app: ASGIApp, runtime: RuntimeState) -> None:
        self.app = app
        self.runtime = runtime
        self.limiter = SlidingWindowRateLimiter(runtime.config.server.rate_limit_per_minute)
        self._sse_lock = threading.Lock()
        self._sse_session_owners: dict[str, str] = {}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = _decode_headers(scope.get("headers", []))
        method = scope.get("method", "GET").upper()
        path = scope.get("path", "")
        origin = headers.get("origin")
        host = headers.get("host", "").lower().strip()
        is_oauth_public = self.runtime.oauth.enabled and any(
            path == p or path.startswith(p + "/") for p in _OAUTH_PUBLIC_PREFIXES
        )
        is_self_authed = is_oauth_public

        # 1. Host header anti-DNS-rebinding check (supports exact & *.domain wildcards)
        allowed_hosts = self.runtime.effective_allowed_hosts()
        host_without_port = host.split(":", 1)[0] if ":" in host else host
        if not _host_matches(host, host_without_port, allowed_hosts):
            resp = JSONResponse(
                {"error": "FORBIDDEN_HOST", "detail": "Host header is not in allowed_hosts."},
                status_code=403,
            )
            await resp(scope, receive, send)
            return

        # Passively remember external public base URL & requester IP (attributed to caller after auth)
        obs_url, obs_host, obs_source = _extract_observed_external_url(headers, host)
        obs_peer = scope.get("client")
        obs_peer_host = str(obs_peer[0]) if obs_peer else ""
        obs_ip = extract_client_ip(headers, obs_peer_host)
        obs_recorded = False

        def _record_obs(caller_id: str, authenticated: bool) -> None:
            nonlocal obs_recorded
            if obs_url and not obs_recorded:
                obs_recorded = True
                self.runtime.record_observed_public_url(
                    obs_url,
                    host=obs_host,
                    source=obs_source,
                    client_ip=obs_ip,
                    client_id=caller_id,
                    authenticated=authenticated,
                )

        # 2. CORS + Private Network Access (PNA) preflight validation
        cors_headers = self._build_cors_headers(origin, headers, allow_oauth_origin=is_self_authed)
        # Allow same-origin POSTs on /oauth/authorize (consent form submit)
        same_origin_post = (
            is_self_authed
            and origin
            and host
            and (origin.endswith("://" + host) or origin.endswith("://" + host_without_port))
        )
        if origin and not cors_headers and not same_origin_post:
            resp = JSONResponse(
                {"error": "CORS_ORIGIN_DENIED", "detail": "Origin is not in cors_allowed_origins."},
                status_code=403,
            )
            await resp(scope, receive, send)
            return

        if method == "OPTIONS":
            resp = JSONResponse({}, status_code=204, headers=cors_headers)
            await resp(scope, receive, send)
            return

        # 3. Panic Lockdown check (blocks both MCP and OAuth endpoints)
        if self.runtime.is_locked_down:
            self.runtime.record_decision(False)
            self.runtime.audit.record_sync(
                client_id="blocked",
                module="security",
                tool="http_gate",
                args={"path": path},
                decision="DENY",
                status="LOCKED",
                duration_ms=0.0,
                message="Request blocked because server is in Panic Lockdown.",
            )
            resp = JSONResponse(
                {
                    "error": "SERVER_LOCKED",
                    "detail": "NekoPilot is currently locked down by the user.",
                },
                status_code=503,
                headers=cors_headers,
            )
            await resp(scope, receive, send)
            return

        # Helper to inject CORS headers (and optional sliding device-proof renewal) and capture HTTP status code
        req_started = time.perf_counter()
        response_status = {"code": 0}
        extra_response_headers: list[tuple[bytes, bytes]] = []

        async def send_with_cors(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                response_status["code"] = int(message.get("status", 0))
                if cors_headers or extra_response_headers:
                    raw_headers = list(message.get("headers", []))
                    existing_names = {k.lower() for k, _ in raw_headers}
                    for k, v in cors_headers.items():
                        kb = k.lower().encode("latin-1")
                        if kb not in existing_names:
                            raw_headers.append((kb, v.encode("latin-1")))
                    for kb, vb in extra_response_headers:
                        raw_headers.append((kb, vb))
                    message["headers"] = raw_headers
            await send(message)

        # 4. OAuth 2.1 public endpoints (including /oauth/pending status polling)
        if is_self_authed:
            _record_obs("oauth-web", True)
            public_bucket = f"public:{obs_ip or 'unknown'}:{path}"
            if not path.startswith("/oauth/pending/") and not self.limiter.allow(public_bucket):
                logger.warning("%s %s -> 429 RATE_LIMITED (public)", method, path)
                resp = JSONResponse(
                    {"error": "RATE_LIMITED", "detail": "Rate limit exceeded."},
                    status_code=429,
                    headers=cors_headers,
                )
                await resp(scope, receive, send)
                return
            await self.app(scope, receive, send_with_cors)
            if not path.startswith("/oauth/pending/"):
                elapsed_ms = (time.perf_counter() - req_started) * 1000.0
                logger.info("%s %s -> %d (oauth-public, %.1fms)", method, path, response_status["code"], elapsed_ms)
            return

        # 5. Bearer Token OR OAuth 2.1 Access Token authentication (+ Device Trust 2FA)
        auth_header = headers.get("authorization")
        auth_reason = "ok"
        static_principal = verify_bearer_token(auth_header, self.runtime.config.auth)
        if static_principal is not None:
            if self.runtime.device_trust.enabled:
                peer = scope.get("client")
                peer_host = str(peer[0]) if peer else ""
                remote_ip = extract_client_ip(headers, peer_host)
                ua = headers.get("user-agent", "")
                presented_mid = extract_machine_id_from_headers(headers)
                presented_proof = extract_device_proof_from_headers(headers)
                device_key, machine_id, machine_id_source = resolve_bearer_device_identity(
                    token_id=static_principal.token_id,
                    remote_ip=remote_ip,
                    user_agent=ua,
                    machine_id=presented_mid,
                )
                (
                    device_key,
                    machine_id,
                    machine_id_source,
                    is_trusted_device,
                    spoof_blocked,
                ) = self.runtime.device_trust.authenticate_incoming_device(
                    device_key=device_key,
                    machine_id=machine_id,
                    machine_id_source=machine_id_source,
                    presented_proof=presented_proof,
                    remote_ip=remote_ip,
                    user_agent=ua,
                )
                if not is_trusted_device:
                    _record_obs("anonymous", False)
                    pending, _ = self.runtime.device_trust.create_or_get_pending(
                        device_key=device_key,
                        auth_type="bearer",
                        client_name=static_principal.token_id,
                        remote_ip=remote_ip,
                        user_agent=ua,
                        machine_id=machine_id,
                        machine_id_source=machine_id_source,
                        requested_modules=sorted(static_principal.allowed_modules),
                    )
                    pending_proof = self.runtime.device_trust.issue_proof_for_pending(pending.approval_id)
                    self.runtime.record_decision(False)
                    audit_status = "DEVICE_PROOF_INVALID" if spoof_blocked else "DEVICE_PENDING_APPROVAL"
                    audit_msg = (
                        f"Blocked unverified Bearer device claim '{machine_id}' from {remote_ip} (missing/invalid X-Device-Proof); routed to isolated local 2FA approval."
                        if spoof_blocked
                        else f"New Bearer device '{pending.label}' ({machine_id}) blocked pending local desktop 2FA approval."
                    )
                    self.runtime.audit.record_sync(
                        client_id=static_principal.token_id,
                        module="security",
                        tool="device_trust",
                        args={
                            "approval_id": pending.approval_id,
                            "device_key": device_key,
                            "machine_id": machine_id,
                            "remote_ip": remote_ip,
                            "path": path,
                            "spoof_blocked": spoof_blocked,
                        },
                        decision="DENY",
                        status=audit_status,
                        duration_ms=0.0,
                        message=audit_msg,
                    )
                    resp_headers = dict(cors_headers)
                    if pending_proof:
                        resp_headers["X-Device-Proof"] = pending_proof
                    resp = JSONResponse(
                        {
                            "error": "DEVICE_PENDING_APPROVAL",
                            "approval_id": pending.approval_id,
                            "device_key": device_key,
                            "machine_id": machine_id,
                            "device_proof": pending_proof,
                            "proof_required": spoof_blocked,
                            "detail": (
                                "A valid server-signed X-Device-Proof header/cookie is required for this device ID. "
                                "Approve this new request in the local NekoPilot desktop client and send the returned device_proof."
                                if spoof_blocked
                                else (
                                    "New device detected. Please approve this device in the local "
                                    "NekoPilot desktop client, then retry with X-Device-Proof."
                                )
                            ),
                        },
                        status_code=403,
                        headers=resp_headers,
                    )
                    if pending_proof:
                        is_https = (
                            str(scope.get("scheme", "")).lower() == "https"
                            or headers.get("x-forwarded-proto", "").split(",")[0].strip().lower() == "https"
                        )
                        resp.set_cookie(
                            key=DEVICE_PROOF_COOKIE_NAME,
                            value=pending_proof,
                            max_age=self.runtime.device_trust.device_proof_ttl_sec,
                            path="/",
                            samesite="lax",
                            secure=is_https,
                            httponly=True,
                        )
                    await resp(scope, receive, send)
                    return
                self.runtime.device_trust.touch_trusted(
                    device_key,
                    remote_ip=remote_ip,
                    client_name=static_principal.token_id,
                )
                if presented_proof and self.runtime.device_trust.should_refresh_proof(presented_proof):
                    renewed = self.runtime.device_trust.issue_proof_for_trusted(device_key)
                    if renewed:
                        is_https = (
                            str(scope.get("scheme", "")).lower() == "https"
                            or headers.get("x-forwarded-proto", "").split(",")[0].strip().lower() == "https"
                        )
                        ttl = self.runtime.device_trust.device_proof_ttl_sec
                        cookie_parts = [
                            f"{DEVICE_PROOF_COOKIE_NAME}={renewed}",
                            f"Max-Age={ttl}",
                            "Path=/",
                            "HttpOnly",
                            "SameSite=Lax",
                        ]
                        if is_https:
                            cookie_parts.append("Secure")
                        extra_response_headers.append((b"x-device-proof", renewed.encode("latin-1")))
                        extra_response_headers.append(
                            (b"set-cookie", "; ".join(cookie_parts).encode("latin-1"))
                        )
            principal: TokenPrincipal | None = static_principal
        else:
            principal, auth_reason = self._authenticate_oauth_with_reason(auth_header)

        if principal is None:
            _record_obs("anonymous", False)
            has_auth = bool(auth_header and auth_header.strip())
            auth_scheme = (
                auth_header.strip().split(" ", 1)[0].lower()[:24] if has_auth and auth_header else ""
            )
            has_session_id = bool(headers.get("mcp-session-id", "").strip())
            ua_short = headers.get("user-agent", "").strip()[:80]
            self.runtime.record_decision(False)
            self.runtime.audit.record_sync(
                client_id="anonymous",
                module="security",
                tool="auth",
                args={
                    "path": path,
                    "method": method,
                    "has_auth_header": has_auth,
                    "auth_scheme": auth_scheme,
                    "auth_reason": auth_reason,
                    "has_mcp_session_id": has_session_id,
                    "user_agent": ua_short,
                },
                decision="DENY",
                status="UNAUTHORIZED",
                duration_ms=0.0,
                message=f"Unauthorized ({auth_reason}): missing or invalid Bearer/OAuth token.",
            )
            logger.warning(
                "%s %s -> 401 UNAUTHORIZED (reason=%s, has_auth=%s, has_session=%s)",
                method,
                path,
                auth_reason,
                has_auth,
                has_session_id,
            )
            www_auth = self._build_www_authenticate(scope, headers)
            resp = JSONResponse(
                {
                    "error": "UNAUTHORIZED",
                    "reason": auth_reason,
                    "detail": "Invalid or missing Bearer/OAuth token.",
                },
                status_code=401,
                headers={**cors_headers, "WWW-Authenticate": www_auth},
            )
            await resp(scope, receive, send)
            return

        # 6. Per-token sliding window rate limit
        _record_obs(principal.token_id, True)
        if not self.limiter.allow(principal.token_id):
            self.runtime.record_decision(False)
            logger.warning("%s %s -> 429 RATE_LIMITED (client=%s)", method, path, principal.token_id)
            resp = JSONResponse(
                {"error": "RATE_LIMITED", "detail": "Rate limit exceeded."},
                status_code=429,
                headers=cors_headers,
            )
            await resp(scope, receive, send)
            return

        # 6b. Legacy SSE cross-token session binding (S6): bind each /sse session_id to its originating token_id
        if method == "POST" and path.rstrip("/") == "/messages":
            from urllib.parse import parse_qs as _parse_qs

            qs_raw = (scope.get("query_string") or b"").decode("latin-1", errors="ignore")
            sid_vals = _parse_qs(qs_raw).get("session_id") or []
            req_sid = sid_vals[0].strip() if sid_vals else ""
            if req_sid:
                with self._sse_lock:
                    owner_token_id = self._sse_session_owners.get(req_sid)
                if owner_token_id is not None and owner_token_id != principal.token_id:
                    self.runtime.record_decision(False)
                    logger.warning(
                        "POST %s -> 403 SSE_SESSION_OWNER_MISMATCH (caller=%s, owner=%s)",
                        path,
                        principal.token_id,
                        owner_token_id,
                    )
                    resp = JSONResponse(
                        {
                            "error": "SSE_SESSION_OWNER_MISMATCH",
                            "detail": "Legacy SSE session belongs to a different authenticated token.",
                        },
                        status_code=403,
                        headers=cors_headers,
                    )
                    await resp(scope, receive, send)
                    return

        bound_sse_sid: list[str] = []
        is_sse_open = method == "GET" and path.rstrip("/") == "/sse"

        async def send_wrapped(message: dict[str, Any]) -> None:
            if is_sse_open and not bound_sse_sid and message.get("type") == "http.response.body":
                body_chunk = message.get("body") or b""
                if isinstance(body_chunk, (bytes, bytearray)) and b"session_id=" in body_chunk:
                    m_sid = _SSE_SESSION_ID_RE.search(body_chunk)
                    if m_sid:
                        sid_str = m_sid.group(1).decode("ascii", errors="ignore")
                        if sid_str:
                            bound_sse_sid.append(sid_str)
                            with self._sse_lock:
                                if len(self._sse_session_owners) >= 512:
                                    oldest = next(iter(self._sse_session_owners))
                                    self._sse_session_owners.pop(oldest, None)
                                self._sse_session_owners[sid_str] = principal.token_id
            await send_with_cors(message)

        ctx_token = set_current_principal(principal)
        self.runtime.inc_active_requests()
        try:
            await self.app(scope, receive, send_wrapped)
        finally:
            if bound_sse_sid:
                with self._sse_lock:
                    for sid_str in bound_sse_sid:
                        self._sse_session_owners.pop(sid_str, None)
            self.runtime.dec_active_requests()
            reset_current_principal(ctx_token)
            elapsed_ms = (time.perf_counter() - req_started) * 1000.0
            code = response_status["code"]
            if code >= 500:
                logger.error("%s %s -> %d (client=%s, %.1fms)", method, path, code, principal.token_id, elapsed_ms)
            elif code >= 400:
                logger.warning("%s %s -> %d (client=%s, %.1fms)", method, path, code, principal.token_id, elapsed_ms)
            else:
                logger.info("%s %s -> %d (client=%s, %.1fms)", method, path, code, principal.token_id, elapsed_ms)

    def _authenticate_oauth_with_reason(
        self, auth_header: str | None
    ) -> tuple[TokenPrincipal | None, str]:
        if not auth_header or not auth_header.strip():
            return None, "missing_auth_header"
        parts = auth_header.strip().split(" ", 1)
        if len(parts) != 2 or parts[0].lower() != "bearer":
            return None, "invalid_auth_scheme"
        token_val = parts[1].strip()
        if not token_val:
            return None, "empty_bearer_token"
        return self.runtime.oauth.diagnose_access_token(
            token_val,
            device_trust=self.runtime.device_trust,
        )

    def _authenticate_oauth(self, auth_header: str | None) -> TokenPrincipal | None:
        principal, _ = self._authenticate_oauth_with_reason(auth_header)
        return principal

    def _build_www_authenticate(self, scope: Scope, headers: dict[str, str]) -> str:
        if not self.runtime.oauth.enabled:
            return "Bearer"
        configured_public = self.runtime.config.server.public_base_url.strip().rstrip("/")
        if configured_public:
            metadata_url = f"{configured_public}/.well-known/oauth-protected-resource"
            return f'Bearer resource_metadata="{metadata_url}"'
        host = (
            headers.get("x-forwarded-host", "").split(",")[0].strip()
            or headers.get("x-original-host", "").split(",")[0].strip()
            or headers.get("host", "").strip()
            or f"{self.runtime.config.server.host}:{self.runtime.config.server.port}"
        )
        host_only = host.split(":", 1)[0].lower()
        xf_proto = (
            headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
            or headers.get("x-forwarded-scheme", "").split(",")[0].strip().lower()
        )
        if xf_proto in ("http", "https"):
            scheme = xf_proto
        elif host_only not in ("127.0.0.1", "localhost", "::1"):
            scheme = "https"
        else:
            scheme = str(scope.get("scheme", "http"))
        metadata_url = f"{scheme}://{host}/.well-known/oauth-protected-resource"
        return f'Bearer resource_metadata="{metadata_url}"'

    def _build_cors_headers(
        self,
        origin: str | None,
        req_headers: dict[str, str],
        *,
        allow_oauth_origin: bool = False,
    ) -> dict[str, str]:
        if not origin:
            return {}
        allowed = self.runtime.config.server.cors_allowed_origins
        if origin not in allowed and not allow_oauth_origin:
            return {}
        out = {
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
            "Access-Control-Allow-Headers": "Authorization, Content-Type, Mcp-Session-Id, Accept, X-Device-Id, X-Device-Proof",
            "Access-Control-Expose-Headers": "Mcp-Session-Id, WWW-Authenticate, X-Device-Proof",
            "Vary": "Origin",
        }
        if req_headers.get("access-control-request-private-network", "").lower() == "true":
            out["Access-Control-Allow-Private-Network"] = "true"
        return out


def _decode_headers(raw_headers: list[tuple[bytes, bytes]]) -> dict[str, str]:
    decoded: dict[str, str] = {}
    for k, v in raw_headers:
        decoded[k.decode("latin-1").lower()] = v.decode("latin-1")
    return decoded
