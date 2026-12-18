"""Self-contained OAuth 2.1 Authorization Server (PKCE S256 + RFC 8414/9728/7591) for MCP clients."""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import os
import secrets
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlparse

from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from starlette.routing import Route

from nekopilot.config import AppConfig
from nekopilot.security.auth import TokenPrincipal
from nekopilot.security.device_trust import (
    DEVICE_PROOF_COOKIE_NAME,
    DeviceTrustManager,
    extract_client_ip,
    extract_device_proof_from_headers,
    extract_machine_id_from_headers,
    normalize_machine_id,
    resolve_oauth_device_identity,
)

ALL_MODULES = ("filesystem", "terminal", "gui", "system", "browser")


def _is_safe_redirect_uri(uri: str) -> bool:
    """Allow only https:// URIs or loopback http:// (127.0.0.1 / localhost / ::1); block javascript:/data:/http://remote."""
    cleaned = (uri or "").strip()
    if not cleaned or any(ch in cleaned for ch in ("\r", "\n", "\x00")):
        return False
    try:
        parsed = urlparse(cleaned)
    except Exception:
        return False
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        return False
    if scheme == "https":
        return True
    if scheme == "http" and host in ("127.0.0.1", "localhost", "::1"):
        return True
    return False


@dataclass
class OAuthClient:
    client_id: str
    client_name: str
    redirect_uris: list[str]
    client_secret: str = ""
    token_endpoint_auth_method: str = "none"
    created_at: float = field(default_factory=time.time)
    is_static: bool = False


@dataclass
class OAuthAuthCode:
    code: str
    client_id: str
    redirect_uri: str
    code_challenge: str
    code_challenge_method: str
    allowed_modules: list[str]
    expires_at: float
    device_key: str = ""
    used: bool = False


@dataclass
class OAuthTokenRecord:
    token_id: str
    access_token: str
    refresh_token: str
    client_id: str
    client_name: str
    allowed_modules: list[str]
    issued_at: float
    expires_at: float
    refresh_expires_at: float
    device_key: str = ""
    revoked: bool = False


class OAuthManager:
    """Thread-safe OAuth 2.1 store and protocol handler with local JSON persistence."""

    def __init__(self, config: AppConfig) -> None:
        self._config = config
        self._cfg = config.auth.oauth
        self._store_path: Path = config.resolved_oauth_store_path()
        self._lock = threading.RLock()

        self._clients: dict[str, OAuthClient] = {}
        self._codes: dict[str, OAuthAuthCode] = {}
        self._tokens_by_access: dict[str, OAuthTokenRecord] = {}
        self._tokens_by_refresh: dict[str, OAuthTokenRecord] = {}
        self._tokens_by_id: dict[str, OAuthTokenRecord] = {}

        # Ephemeral fallback passcode if user hasn't configured one yet
        self._effective_passcode = (
            self._cfg.resolve_approval_passcode()
            or f"{secrets.randbelow(900000) + 100000}"
        )
        self._passcode_rotated_at: float = time.time()
        self._prev_passcode: str = ""
        self._prev_passcode_expires_at: float = 0.0
        self._passcode_failed_attempts: int = 0
        self._passcode_lockout_until: float = 0.0

        self._load_store()
        self._register_static_client()

    @property
    def enabled(self) -> bool:
        return self._cfg.enabled

    def _generate_new_passcode_locked(self) -> str:
        for _ in range(8):
            candidate = f"{secrets.randbelow(900000) + 100000}"
            if candidate != self._effective_passcode:
                return candidate
        return f"{secrets.randbelow(900000) + 100000}"

    def _maybe_auto_rotate_locked(self, now: float) -> None:
        interval = int(self._cfg.passcode_refresh_interval_sec)
        if interval <= 0:
            return
        elapsed = now - self._passcode_rotated_at
        if elapsed < interval:
            return
        grace = int(self._cfg.passcode_grace_sec)
        grace_deadline = self._passcode_rotated_at + interval + grace
        if grace > 0 and now < grace_deadline:
            self._prev_passcode = self._effective_passcode
            self._prev_passcode_expires_at = grace_deadline
        else:
            self._prev_passcode = ""
            self._prev_passcode_expires_at = 0.0
        self._effective_passcode = self._generate_new_passcode_locked()
        self._passcode_rotated_at = now

    def rotate_passcode(self, *, keep_grace: bool = False) -> str:
        """Immediately rotate the 6-digit approval passcode (hot-rotation, no restart needed)."""
        with self._lock:
            now = time.time()
            grace = int(self._cfg.passcode_grace_sec)
            if keep_grace and grace > 0:
                self._prev_passcode = self._effective_passcode
                self._prev_passcode_expires_at = now + grace
            else:
                self._prev_passcode = ""
                self._prev_passcode_expires_at = 0.0
            self._effective_passcode = self._generate_new_passcode_locked()
            self._passcode_rotated_at = now
            self._passcode_failed_attempts = 0
            return self._effective_passcode

    @property
    def approval_passcode(self) -> str:
        with self._lock:
            self._maybe_auto_rotate_locked(time.time())
            return self._effective_passcode

    def _register_static_client(self) -> None:
        cid = self._cfg.static_client_id.strip()
        if not cid:
            return
        resolved_secret = self._cfg.resolve_static_client_secret()
        with self._lock:
            existing = self._clients.get(cid)
            if existing is None or existing.is_static:
                self._clients[cid] = OAuthClient(
                    client_id=cid,
                    client_name="Preconfigured OAuth Client",
                    redirect_uris=list(self._cfg.static_redirect_uris),
                    client_secret=resolved_secret,
                    token_endpoint_auth_method=(
                        "client_secret_post" if resolved_secret else "none"
                    ),
                    is_static=True,
                )

    def _load_store(self) -> None:
        if not self._store_path.exists():
            return
        try:
            data = json.loads(self._store_path.read_text(encoding="utf-8"))
            for item in data.get("clients", []):
                c = OAuthClient(**item)
                self._clients[c.client_id] = c
            now = time.time()
            for item in data.get("tokens", []):
                rec = OAuthTokenRecord(**item)
                if rec.revoked or rec.refresh_expires_at < now:
                    continue
                self._tokens_by_id[rec.token_id] = rec
                self._tokens_by_access[rec.access_token] = rec
                if rec.refresh_token:
                    self._tokens_by_refresh[rec.refresh_token] = rec
        except Exception:
            pass

    def _persist_store(self) -> None:
        try:
            self._store_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "clients": [asdict(c) for c in self._clients.values() if not c.is_static],
                "tokens": [
                    asdict(t)
                    for t in self._tokens_by_id.values()
                    if not t.revoked and t.refresh_expires_at > time.time()
                ],
            }
            data = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            tmp_path = self._store_path.with_suffix(self._store_path.suffix + ".tmp")
            tmp_path.write_bytes(data)
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
            os.replace(tmp_path, self._store_path)
            try:
                os.chmod(self._store_path, 0o600)
            except OSError:
                pass
        except Exception:
            pass

    def diagnose_access_token(
        self, presented: str, device_trust: DeviceTrustManager | None = None
    ) -> tuple[TokenPrincipal | None, str]:
        """Verify an OAuth access token in constant time and return (principal, diagnostic_reason)."""
        if not self.enabled:
            return None, "oauth_disabled"
        if not presented:
            return None, "missing_token"
        now = time.time()
        with self._lock:
            matched: OAuthTokenRecord | None = None
            for tok_str, rec in self._tokens_by_access.items():
                if hmac.compare_digest(presented, tok_str):
                    matched = rec
                    break
            if matched is None:
                # Check if it was revoked (removed from _tokens_by_access but kept in _tokens_by_id)
                for rec in self._tokens_by_id.values():
                    if hmac.compare_digest(presented, rec.access_token):
                        if rec.revoked:
                            return None, "token_revoked"
                        if rec.expires_at <= now:
                            return None, "token_expired"
                        break
                return None, "unknown_token"
            if matched.revoked:
                return None, "token_revoked"
            if matched.expires_at <= now:
                return None, "token_expired"
            if (
                device_trust is not None
                and device_trust.enabled
                and matched.device_key
                and not device_trust.is_trusted(matched.device_key)
            ):
                return None, "device_untrusted"
            return (
                TokenPrincipal(
                    token_id=f"oauth:{matched.client_name}",
                    allowed_modules=frozenset(matched.allowed_modules),
                ),
                "ok",
            )

    def verify_access_token(
        self, presented: str, device_trust: DeviceTrustManager | None = None
    ) -> TokenPrincipal | None:
        """Verify an OAuth access token in constant time and check device trust."""
        principal, _ = self.diagnose_access_token(presented, device_trust=device_trust)
        return principal

    def verify_passcode_detailed(
        self, presented: str, *, consume: bool = False
    ) -> tuple[bool, str]:
        """Verify approval passcode (with auto-refresh, grace window, burn-after-use, and brute-force lockout)."""
        p = presented.strip()
        now = time.time()
        with self._lock:
            self._maybe_auto_rotate_locked(now)
            if now < self._passcode_lockout_until:
                remain = max(1, int(self._passcode_lockout_until - now + 0.99))
                return False, f"locked:{remain}"
            if not p:
                return False, "empty"

            if hmac.compare_digest(p, self._effective_passcode):
                self._passcode_failed_attempts = 0
                if consume and int(self._cfg.passcode_refresh_interval_sec) > 0:
                    self.rotate_passcode(keep_grace=False)
                return True, "ok"

            if (
                self._prev_passcode
                and now <= self._prev_passcode_expires_at
                and hmac.compare_digest(p, self._prev_passcode)
            ):
                self._passcode_failed_attempts = 0
                if consume:
                    self._prev_passcode = ""
                    self._prev_passcode_expires_at = 0.0
                return True, "ok_grace"

            for entry in self._config.auth.tokens:
                secret = entry.resolve_secret()
                if secret and hmac.compare_digest(p, secret):
                    self._passcode_failed_attempts = 0
                    return True, f"ok_token:{entry.id}"

            self._passcode_failed_attempts += 1
            max_fails = max(1, int(self._cfg.passcode_max_failures))
            if self._passcode_failed_attempts >= max_fails:
                self._passcode_failed_attempts = 0
                self.rotate_passcode(keep_grace=False)
                lock_sec = max(0, int(self._cfg.passcode_lockout_sec))
                if lock_sec > 0:
                    self._passcode_lockout_until = now + lock_sec
                    return False, f"locked:{lock_sec}"
            return False, "invalid"

    def verify_passcode(self, presented: str, *, consume: bool = False) -> bool:
        """Accept either the OAuth approval passcode OR any valid primary static Bearer token."""
        ok, _ = self.verify_passcode_detailed(presented, consume=consume)
        return ok

    def allowed_modules_for_passcode_reason(self, code_reason: str) -> set[str] | None:
        """Return module scope cap when a scoped static Bearer token was used as OAuth approval passcode."""
        if not code_reason.startswith("ok_token:"):
            return None
        tok_id = code_reason.split(":", 1)[1]
        for entry in self._config.auth.tokens:
            if entry.id == tok_id:
                return set(entry.allowed_modules or ())
        return set()

    def register_dynamic_client(self, body: dict[str, Any]) -> OAuthClient:
        redirect_uris = body.get("redirect_uris")
        if not isinstance(redirect_uris, list) or not redirect_uris:
            raise ValueError("redirect_uris must be a non-empty list of URLs.")
        clean_uris = [str(u).strip() for u in redirect_uris if str(u).strip()]
        if not clean_uris:
            raise ValueError("redirect_uris cannot be empty.")
        for uri in clean_uris:
            if not _is_safe_redirect_uri(uri):
                raise ValueError(f"Unsupported or unsafe redirect_uri scheme/host: {uri}")

        client_name = str(body.get("client_name") or "Web MCP Agent").strip()[:80]
        auth_method = str(body.get("token_endpoint_auth_method") or "none").strip()
        if auth_method not in ("none", "client_secret_post", "client_secret_basic"):
            auth_method = "none"

        client_id = f"neko_cli_{secrets.token_urlsafe(12)}"
        client_secret = ""
        if auth_method != "none":
            client_secret = f"neko_csec_{secrets.token_urlsafe(24)}"

        client = OAuthClient(
            client_id=client_id,
            client_name=client_name,
            redirect_uris=clean_uris,
            client_secret=client_secret,
            token_endpoint_auth_method=auth_method,
            is_static=False,
        )
        with self._lock:
            self._clients[client_id] = client
            self._persist_store()
        return client

    def get_client(self, client_id: str) -> OAuthClient | None:
        with self._lock:
            return self._clients.get(client_id)

    def create_auth_code(
        self,
        *,
        client_id: str,
        redirect_uri: str,
        code_challenge: str,
        code_challenge_method: str,
        allowed_modules: list[str],
        device_key: str = "",
    ) -> OAuthAuthCode:
        code = f"nekocode_{secrets.token_urlsafe(24)}"
        record = OAuthAuthCode(
            code=code,
            client_id=client_id,
            redirect_uri=redirect_uri,
            code_challenge=code_challenge,
            code_challenge_method=code_challenge_method,
            allowed_modules=allowed_modules,
            expires_at=time.time() + 120.0,
            device_key=device_key,
        )
        with self._lock:
            self._codes[code] = record
        return record

    def exchange_auth_code(
        self,
        *,
        code: str,
        client_id: str,
        redirect_uri: str,
        code_verifier: str,
        client_secret: str = "",
    ) -> OAuthTokenRecord:
        with self._lock:
            rec = self._codes.get(code)
            if rec is None or rec.used or rec.expires_at <= time.time():
                raise ValueError("invalid_grant: authorization code is invalid or expired.")
            if rec.client_id != client_id:
                raise ValueError("invalid_grant: client_id mismatch.")
            if rec.redirect_uri != redirect_uri:
                raise ValueError("invalid_grant: redirect_uri mismatch.")

            client = self._clients.get(client_id)
            if client is None:
                raise ValueError("invalid_client: unknown client_id.")
            if client.client_secret and not hmac.compare_digest(client_secret, client.client_secret):
                raise ValueError("invalid_client: invalid client_secret.")

            # Verify PKCE S256 (mandatory in OAuth 2.1 for public / dynamically registered clients)
            require_pkce = (not client.is_static) or client.token_endpoint_auth_method == "none"
            if require_pkce and not rec.code_challenge:
                raise ValueError("invalid_grant: PKCE code_challenge is required for OAuth 2.1 clients.")
            if rec.code_challenge:
                if not code_verifier:
                    raise ValueError("invalid_grant: missing PKCE code_verifier.")
                if rec.code_challenge_method.upper() != "S256":
                    raise ValueError("invalid_grant: only S256 PKCE is supported.")
                digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
                computed = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
                if not hmac.compare_digest(computed, rec.code_challenge):
                    raise ValueError("invalid_grant: PKCE code_verifier verification failed.")

            rec.used = True
            return self._issue_token_locked(client, rec.allowed_modules, device_key=rec.device_key)

    def exchange_refresh_token(
        self,
        *,
        refresh_token: str,
        client_id: str,
        client_secret: str = "",
        device_trust: DeviceTrustManager | None = None,
    ) -> OAuthTokenRecord:
        with self._lock:
            old = self._tokens_by_refresh.get(refresh_token)
            if old is None or old.revoked or old.refresh_expires_at <= time.time():
                raise ValueError("invalid_grant: refresh token is invalid or expired.")
            if client_id and old.client_id != client_id:
                raise ValueError("invalid_grant: client_id mismatch.")
            if (
                device_trust is not None
                and device_trust.enabled
                and old.device_key
                and not device_trust.is_trusted(old.device_key)
            ):
                raise ValueError("invalid_grant: device is no longer in the trusted devices list.")
            client = self._clients.get(old.client_id)
            if client is None:
                raise ValueError("invalid_client: client no longer registered.")
            if client.client_secret and not hmac.compare_digest(client_secret, client.client_secret):
                raise ValueError("invalid_client: invalid client_secret.")

            # Rotate old token
            old.revoked = True
            self._tokens_by_access.pop(old.access_token, None)
            self._tokens_by_refresh.pop(old.refresh_token, None)
            return self._issue_token_locked(client, old.allowed_modules, device_key=old.device_key)

    def exchange_client_credentials(
        self,
        *,
        client_id: str,
        client_secret: str,
        requested_scope: str = "",
        device_trust: DeviceTrustManager | None = None,
    ) -> OAuthTokenRecord:
        with self._lock:
            client = self._clients.get(client_id)
            if client is None or not client.client_secret:
                raise ValueError("invalid_client: client credentials not enabled for this client.")
            if not client.is_static:
                raise ValueError(
                    "unauthorized_client: client_credentials is forbidden for dynamically registered clients."
                )
            if device_trust is not None and device_trust.enabled:
                raise ValueError(
                    "unauthorized_client: client_credentials cannot bypass Device Trust 2FA; use authorization_code flow."
                )
            if not hmac.compare_digest(client_secret, client.client_secret):
                raise ValueError("invalid_client: invalid client_secret.")

            enabled_mods = self._config.modules.enabled_module_names()
            if requested_scope.strip():
                req_parts = set(requested_scope.split())
                granted = [m for m in enabled_mods if m in req_parts]
                if not granted:
                    granted = list(enabled_mods)
            else:
                granted = list(enabled_mods)
            return self._issue_token_locked(client, granted)

    def _issue_token_locked(
        self, client: OAuthClient, allowed_modules: list[str], device_key: str = ""
    ) -> OAuthTokenRecord:
        now = time.time()
        rec = OAuthTokenRecord(
            token_id=f"tok_{secrets.token_hex(6)}",
            access_token=f"nekooauth_{secrets.token_urlsafe(32)}",
            refresh_token=f"nekoref_{secrets.token_urlsafe(32)}",
            client_id=client.client_id,
            client_name=client.client_name,
            allowed_modules=list(allowed_modules),
            issued_at=now,
            expires_at=now + self._cfg.access_token_ttl_sec,
            refresh_expires_at=now + self._cfg.refresh_token_ttl_sec,
            device_key=device_key,
        )
        self._tokens_by_id[rec.token_id] = rec
        self._tokens_by_access[rec.access_token] = rec
        self._tokens_by_refresh[rec.refresh_token] = rec
        self._persist_store()
        return rec

    def revoke_by_token_string(self, raw_token: str) -> bool:
        with self._lock:
            rec = self._tokens_by_access.get(raw_token) or self._tokens_by_refresh.get(raw_token)
            if rec is None:
                return False
            rec.revoked = True
            self._tokens_by_access.pop(rec.access_token, None)
            self._tokens_by_refresh.pop(rec.refresh_token, None)
            self._persist_store()
            return True

    def revoke_by_id(self, token_id: str) -> bool:
        with self._lock:
            rec = self._tokens_by_id.get(token_id)
            if rec is None:
                return False
            rec.revoked = True
            self._tokens_by_access.pop(rec.access_token, None)
            self._tokens_by_refresh.pop(rec.refresh_token, None)
            self._persist_store()
            return True

    def revoke_by_device_key(self, device_key: str) -> int:
        if not device_key:
            return 0
        count = 0
        with self._lock:
            for rec in self._tokens_by_id.values():
                if not rec.revoked and rec.device_key == device_key:
                    rec.revoked = True
                    self._tokens_by_access.pop(rec.access_token, None)
                    self._tokens_by_refresh.pop(rec.refresh_token, None)
                    count += 1
            if count:
                self._persist_store()
        return count

    def snapshot_admin_state(
        self, device_trust: DeviceTrustManager | None = None
    ) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            self._maybe_auto_rotate_locked(now)
            interval = int(self._cfg.passcode_refresh_interval_sec)
            expires_in = (
                max(0, int(round(self._passcode_rotated_at + interval - now)))
                if interval > 0
                else 0
            )
            lockout_remain = (
                max(0, int(self._passcode_lockout_until - now + 0.99))
                if now < self._passcode_lockout_until
                else 0
            )
            sessions = []
            for rec in self._tokens_by_id.values():
                if rec.revoked or rec.refresh_expires_at <= now:
                    continue
                dev = (
                    device_trust.get_device(rec.device_key)
                    if device_trust is not None and rec.device_key
                    else None
                )
                dev_id = dev.machine_id if dev is not None else ""
                dev_alias = dev.alias if dev is not None else ""
                dev_label = (
                    (dev.alias or dev.user_agent or dev.label)
                    if dev is not None
                    else ""
                )
                sessions.append(
                    {
                        "token_id": rec.token_id,
                        "client_id": rec.client_id,
                        "client_name": rec.client_name,
                        "allowed_modules": rec.allowed_modules,
                        "issued_at": rec.issued_at,
                        "expires_at": rec.expires_at,
                        "active": rec.expires_at > now,
                        "device_key": rec.device_key,
                        "device_id": dev_id,
                        "device_label": dev_label,
                        "device_alias": dev_alias,
                        "device_remote_ip": dev.remote_ip if dev is not None else "",
                    }
                )
            return {
                "enabled": self.enabled,
                "allow_dynamic_registration": self._cfg.allow_dynamic_registration,
                "approval_passcode": self._effective_passcode,
                "passcode_refresh_interval_sec": interval,
                "passcode_expires_in_sec": expires_in,
                "passcode_lockout_remaining_sec": lockout_remain,
                "static_client_id": self._cfg.static_client_id,
                "has_static_secret": bool(self._cfg.resolve_static_client_secret()),
                "registered_client_count": len(self._clients),
                "sessions": sessions,
            }


def get_public_base_url(request: Request, config: AppConfig | None = None) -> str:
    """Determine external scheme + host accurately for localhost, built-in tunnels, and cpolar/ngrok."""
    if config is not None and config.server.public_base_url.strip():
        return config.server.public_base_url.strip().rstrip("/")

    from nekopilot.security.device_trust import _is_trusted_proxy_peer

    peer_host = request.client.host if request.client else ""
    trust_forwarded = _is_trusted_proxy_peer(peer_host)

    forwarded_host = (
        request.headers.get("x-forwarded-host", "").split(",")[0].strip()
        or request.headers.get("x-original-host", "").split(",")[0].strip()
    ) if trust_forwarded else ""
    host = (
        forwarded_host
        or request.headers.get("host", "").strip()
        or request.url.netloc
    )
    host_only = host.split(":", 1)[0].lower()
    xf_proto = (
        request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
        or request.headers.get("x-forwarded-scheme", "").split(",")[0].strip().lower()
    ) if trust_forwarded else ""
    if xf_proto in ("http", "https"):
        scheme = xf_proto
    elif host_only not in ("127.0.0.1", "localhost", "::1"):
        # External tunnel domains (cpolar, trycloudflare, ngrok, custom domains) are accessed via HTTPS
        scheme = "https"
    else:
        scheme = request.url.scheme
    return f"{scheme}://{host}"


def _extract_client_auth(request: Request, form_data: dict[str, str]) -> tuple[str, str]:
    """Support both client_secret_basic (Authorization: Basic) and client_secret_post."""
    client_id = form_data.get("client_id", "").strip()
    client_secret = form_data.get("client_secret", "").strip()
    auth_hdr = request.headers.get("authorization", "")
    if auth_hdr.lower().startswith("basic "):
        try:
            decoded = base64.b64decode(auth_hdr[6:].strip()).decode("utf-8")
            if ":" in decoded:
                b_id, b_sec = decoded.split(":", 1)
                client_id = client_id or b_id
                client_secret = client_secret or b_sec
        except Exception:
            pass
    return client_id, client_secret


def build_oauth_routes(
    oauth: OAuthManager,
    config: AppConfig,
    audit: Any = None,
    device_trust: DeviceTrustManager | None = None,
) -> list[Route]:
    """Build RFC 9728, RFC 8414, RFC 7591, OIDC discovery, and OAuth 2.1 endpoints."""

    async def protected_resource_metadata(request: Request) -> JSONResponse:
        base = get_public_base_url(request, config)
        enabled_scopes = ["mcp:tools", *config.modules.enabled_module_names()]
        return JSONResponse(
            {
                "resource": f"{base}/mcp",
                "authorization_servers": [base],
                "bearer_methods_supported": ["header"],
                "scopes_supported": enabled_scopes,
                "resource_name": "NekoPilot Local PC Control MCP Server",
            }
        )

    async def auth_server_metadata(request: Request) -> JSONResponse:
        base = get_public_base_url(request, config)
        enabled_scopes = ["mcp:tools", *config.modules.enabled_module_names()]
        return JSONResponse(
            {
                "issuer": base,
                "authorization_endpoint": f"{base}/oauth/authorize",
                "token_endpoint": f"{base}/oauth/token",
                "registration_endpoint": f"{base}/oauth/register",
                "revocation_endpoint": f"{base}/oauth/revoke",
                "response_types_supported": ["code"],
                "response_modes_supported": ["query"],
                "grant_types_supported": [
                    "authorization_code",
                    "refresh_token",
                    "client_credentials",
                ],
                "token_endpoint_auth_methods_supported": [
                    "none",
                    "client_secret_post",
                    "client_secret_basic",
                ],
                "code_challenge_methods_supported": ["S256"],
                "scopes_supported": enabled_scopes,
            }
        )

    async def register_client(request: Request) -> JSONResponse:
        if not oauth.enabled or not config.auth.oauth.allow_dynamic_registration:
            return JSONResponse(
                {"error": "registration_not_supported"},
                status_code=403,
            )
        try:
            body = await request.json()
            client = oauth.register_dynamic_client(body if isinstance(body, dict) else {})
        except Exception as exc:
            if audit is not None:
                audit.record_sync(
                    client_id="oauth-dcr",
                    module="security",
                    tool="oauth_register",
                    args={},
                    decision="DENY",
                    status="BAD_REQUEST",
                    duration_ms=0.0,
                    message=str(exc),
                )
            return JSONResponse(
                {"error": "invalid_client_metadata", "error_description": str(exc)},
                status_code=400,
            )

        if audit is not None:
            audit.record_sync(
                client_id=f"oauth:{client.client_name}",
                module="security",
                tool="oauth_register",
                args={"client_id": client.client_id, "redirect_uris": client.redirect_uris},
                decision="ALLOW",
                status="REGISTERED",
                duration_ms=0.0,
                message=f"Dynamically registered OAuth client '{client.client_name}'.",
            )

        resp: dict[str, Any] = {
            "client_id": client.client_id,
            "client_name": client.client_name,
            "redirect_uris": client.redirect_uris,
            "token_endpoint_auth_method": client.token_endpoint_auth_method,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "client_id_issued_at": int(client.created_at),
        }
        if client.client_secret:
            resp["client_secret"] = client.client_secret
            resp["client_secret_expires_at"] = 0
        return JSONResponse(resp, status_code=201)

    async def authorize_get(request: Request) -> HTMLResponse:
        if not oauth.enabled:
            return HTMLResponse("<h1>OAuth is disabled</h1>", status_code=403)

        params = request.query_params
        client_id = params.get("client_id", "").strip()
        redirect_uri = params.get("redirect_uri", "").strip()
        response_type = params.get("response_type", "").strip()
        state = params.get("state", "").strip()
        scope = params.get("scope", "").strip()
        code_challenge = params.get("code_challenge", "").strip()
        code_challenge_method = params.get("code_challenge_method", "S256").strip()

        if response_type != "code":
            return HTMLResponse("<h1>Unsupported response_type (expected code)</h1>", status_code=400)

        client = oauth.get_client(client_id)
        if client is None:
            return HTMLResponse("<h1>Unknown OAuth client_id</h1>", status_code=400)

        if client.redirect_uris and redirect_uri not in client.redirect_uris:
            return HTMLResponse("<h1>redirect_uri does not match registered client</h1>", status_code=400)
        if not redirect_uri or not _is_safe_redirect_uri(redirect_uri):
            return HTMLResponse("<h1>Missing or unsafe redirect_uri</h1>", status_code=400)
        if ((not client.is_static) or client.token_endpoint_auth_method == "none") and (
            not code_challenge or code_challenge_method.upper() != "S256"
        ):
            return HTMLResponse("<h1>PKCE S256 code_challenge is required (OAuth 2.1)</h1>", status_code=400)

        enabled_mods = config.modules.enabled_module_names()
        cookie_mid = normalize_machine_id(request.cookies.get("nekopilot_machine_id", ""))
        return HTMLResponse(
            _render_consent_html(
                client_name=client.client_name,
                client_id=client_id,
                redirect_uri=redirect_uri,
                state=state,
                scope=scope,
                code_challenge=code_challenge,
                code_challenge_method=code_challenge_method,
                enabled_modules=enabled_mods,
                turbo_mode=config.server.turbo_mode,
                error_msg="",
                machine_id=cookie_mid,
            )
        )

    async def authorize_post(request: Request):
        if not oauth.enabled:
            return HTMLResponse("<h1>OAuth is disabled</h1>", status_code=403)

        form = await request.form()
        action = str(form.get("action") or "approve")
        client_id = str(form.get("client_id") or "").strip()
        redirect_uri = str(form.get("redirect_uri") or "").strip()
        state = str(form.get("state") or "").strip()
        scope = str(form.get("scope") or "").strip()
        code_challenge = str(form.get("code_challenge") or "").strip()
        code_challenge_method = str(form.get("code_challenge_method") or "S256").strip()
        passcode = str(form.get("passcode") or "").strip()
        form_mid = normalize_machine_id(str(form.get("machine_id") or ""))
        cookie_mid = normalize_machine_id(request.cookies.get("nekopilot_machine_id", ""))
        req_headers = {k.lower(): v for k, v in request.headers.items()}
        header_mid = extract_machine_id_from_headers(req_headers)
        presented_mid = form_mid or cookie_mid or header_mid

        client = oauth.get_client(client_id)
        if (
            client is None
            or not redirect_uri
            or not _is_safe_redirect_uri(redirect_uri)
            or (client.redirect_uris and redirect_uri not in client.redirect_uris)
        ):
            return HTMLResponse("<h1>Invalid OAuth client or redirect_uri</h1>", status_code=400)

        if action == "deny":
            # Prevent unauthenticated open redirect when static client has no registered redirect_uris
            if not client.redirect_uris:
                from urllib.parse import urlparse as _deny_urlparse

                deny_host = (_deny_urlparse(redirect_uri).hostname or "").strip().lower()
                if deny_host not in ("127.0.0.1", "localhost", "::1"):
                    return HTMLResponse(
                        "<h1>Authorization Denied</h1><p>You declined this authorization request.</p>",
                        status_code=200,
                    )
            q = {"error": "access_denied", "error_description": "User denied authorization"}
            if state:
                q["state"] = state
            sep = "&" if "?" in redirect_uri else "?"
            return RedirectResponse(f"{redirect_uri}{sep}{urlencode(q)}", status_code=302)

        if ((not client.is_static) or client.token_endpoint_auth_method == "none") and (
            not code_challenge or code_challenge_method.upper() != "S256"
        ):
            return HTMLResponse("<h1>PKCE S256 code_challenge is required (OAuth 2.1)</h1>", status_code=400)

        enabled_mods = config.modules.enabled_module_names()
        ok_code, code_reason = oauth.verify_passcode_detailed(passcode, consume=True)
        if not ok_code:
            lockout_sec = 0
            if code_reason.startswith("locked:"):
                remain_raw = code_reason.split(":", 1)[1]
                try:
                    lockout_sec = max(1, int(remain_raw))
                except ValueError:
                    lockout_sec = 30
                err_text = (
                    f"确认码输错过多，已刷新并临时锁定 {lockout_sec}s，请稍后查看桌面端最新确认码重试"
                )
            else:
                err_text = "确认码不正确或已过期，请在 NekoPilot 桌面端核对最新 6 位确认码"
            return HTMLResponse(
                _render_consent_html(
                    client_name=client.client_name,
                    client_id=client_id,
                    redirect_uri=redirect_uri,
                    state=state,
                    scope=scope,
                    code_challenge=code_challenge,
                    code_challenge_method=code_challenge_method,
                    enabled_modules=enabled_mods,
                    turbo_mode=config.server.turbo_mode,
                    error_msg=err_text,
                    lockout_sec=lockout_sec,
                    machine_id=presented_mid,
                ),
                status_code=429 if code_reason.startswith("locked:") else 403,
            )

        token_mod_cap = oauth.allowed_modules_for_passcode_reason(code_reason)
        effective_mods = (
            [m for m in enabled_mods if m in token_mod_cap]
            if token_mod_cap is not None
            else list(enabled_mods)
        )
        if token_mod_cap is not None and not effective_mods:
            return HTMLResponse(
                "<h1>Scoped token has no permitted modules for OAuth consent</h1>",
                status_code=403,
            )
        selected = [str(m) for m in form.getlist("modules") if str(m) in effective_mods]
        if not selected:
            selected = list(effective_mods)

        peer_host = request.client.host if request.client else ""
        remote_ip = extract_client_ip(req_headers, peer_host)
        user_agent = request.headers.get("user-agent", "")
        presented_proof = (
            request.cookies.get(DEVICE_PROOF_COOKIE_NAME, "").strip()
            or extract_device_proof_from_headers(req_headers)
        )
        device_key, machine_id, machine_id_source = resolve_oauth_device_identity(
            client_name=client.client_name,
            redirect_uri=redirect_uri,
            user_agent=user_agent,
            machine_id=presented_mid,
        )
        is_trusted_device = True
        spoof_blocked = False
        if device_trust is not None and device_trust.enabled:
            (
                device_key,
                machine_id,
                machine_id_source,
                is_trusted_device,
                spoof_blocked,
            ) = device_trust.authenticate_incoming_device(
                device_key=device_key,
                machine_id=machine_id,
                machine_id_source=machine_id_source,
                presented_proof=presented_proof,
                remote_ip=remote_ip,
                user_agent=user_agent,
            )

        is_https = (
            request.url.scheme.lower() == "https"
            or req_headers.get("x-forwarded-proto", "").split(",")[0].strip().lower() == "https"
        )

        def _attach_device_cookies(resp: Any, *, proof_token: str = "") -> Any:
            if machine_id and machine_id_source in ("device_id", "machine_code", "signed_proof"):
                resp.set_cookie(
                    key="nekopilot_machine_id",
                    value=machine_id,
                    max_age=31536000,
                    path="/oauth",
                    samesite="lax",
                    secure=is_https,
                    httponly=False,
                )
            if proof_token:
                proof_ttl = (
                    device_trust.device_proof_ttl_sec if device_trust is not None else 2_592_000
                )
                resp.set_cookie(
                    key=DEVICE_PROOF_COOKIE_NAME,
                    value=proof_token,
                    max_age=proof_ttl,
                    path="/",
                    samesite="lax",
                    secure=is_https,
                    httponly=True,
                )
            return resp

        if device_trust is not None and device_trust.enabled and not is_trusted_device:
            pending, _ = device_trust.create_or_get_pending(
                device_key=device_key,
                auth_type="oauth",
                client_name=client.client_name,
                remote_ip=remote_ip,
                user_agent=user_agent,
                redirect_uri=redirect_uri,
                machine_id=machine_id,
                machine_id_source=machine_id_source,
                requested_modules=selected,
                oauth_payload={
                    "client_id": client_id,
                    "redirect_uri": redirect_uri,
                    "state": state,
                    "code_challenge": code_challenge,
                    "code_challenge_method": code_challenge_method,
                    "allowed_modules": selected,
                    "device_key": device_key,
                },
            )
            pending_proof = device_trust.issue_proof_for_pending(pending.approval_id)
            if audit is not None:
                audit_status = "DEVICE_PROOF_INVALID" if spoof_blocked else "DEVICE_PENDING_APPROVAL"
                audit_msg = (
                    f"Blocked unverified OAuth device claim '{machine_id}' from {remote_ip} (missing/invalid device proof); routed to isolated local 2FA approval."
                    if spoof_blocked
                    else f"New OAuth device '{pending.label}' ({machine_id}) passed web consent; awaiting local desktop 2FA confirmation."
                )
                audit.record_sync(
                    client_id=f"oauth:{client.client_name}",
                    module="security",
                    tool="device_trust",
                    args={
                        "approval_id": pending.approval_id,
                        "device_key": device_key,
                        "machine_id": machine_id,
                        "remote_ip": remote_ip,
                        "spoof_blocked": spoof_blocked,
                    },
                    decision="DENY",
                    status=audit_status,
                    duration_ms=0.0,
                    message=audit_msg,
                )
            return _attach_device_cookies(
                HTMLResponse(
                    _render_pending_approval_html(
                        approval_id=pending.approval_id,
                        client_name=client.client_name,
                        device_label=pending.label,
                        machine_id=machine_id,
                        remote_ip=remote_ip,
                        expires_in=max(1, int(pending.expires_at - time.time())),
                        turbo_mode=config.server.turbo_mode,
                    ),
                    status_code=200,
                    headers={"Cache-Control": "no-store"},
                ),
                proof_token=pending_proof,
            )

        trusted_proof = ""
        if device_trust is not None and device_trust.enabled:
            from urllib.parse import urlparse as _urlparse

            device_trust.touch_trusted(
                device_key,
                remote_ip=remote_ip,
                client_name=client.client_name,
                redirect_host=_urlparse(redirect_uri).netloc.lower(),
            )
            trusted_proof = device_trust.issue_proof_for_trusted(device_key)

        auth_code = oauth.create_auth_code(
            client_id=client_id,
            redirect_uri=redirect_uri,
            code_challenge=code_challenge,
            code_challenge_method=code_challenge_method,
            allowed_modules=selected,
            device_key=device_key,
        )
        q = {"code": auth_code.code}
        if state:
            q["state"] = state
        sep = "&" if "?" in redirect_uri else "?"
        return _attach_device_cookies(
            RedirectResponse(f"{redirect_uri}{sep}{urlencode(q)}", status_code=302),
            proof_token=trusted_proof,
        )

    async def pending_approval_status(request: Request) -> JSONResponse:
        approval_id = str(request.path_params.get("approval_id", "")).strip()
        if device_trust is None or not approval_id:
            return JSONResponse({"status": "not_found"}, status_code=404)
        pending = device_trust.get_pending(approval_id)
        if pending is None:
            return JSONResponse({"status": "not_found"}, status_code=404)
        req_headers = {k.lower(): v for k, v in request.headers.items()}
        presented_proof = (
            request.cookies.get(DEVICE_PROOF_COOKIE_NAME, "").strip()
            or extract_device_proof_from_headers(req_headers)
        )
        if not device_trust.verify_pending_status_proof(approval_id, presented_proof):
            return JSONResponse(
                {"status": "forbidden", "detail": "Missing or invalid device proof for pending approval."},
                status_code=403,
                headers={"Cache-Control": "no-store"},
            )
        resp = JSONResponse(
            {
                "status": pending.status,
                "redirect_url": pending.redirect_url if pending.status in ("approved", "denied") else "",
                "expires_in": max(0, int(pending.expires_at - time.time())),
            },
            headers={"Cache-Control": "no-store"},
        )
        if pending.status == "approved":
            proof_token = device_trust.issue_proof_for_trusted(pending.device_key)
            if proof_token:
                is_https = (
                    request.url.scheme.lower() == "https"
                    or request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower() == "https"
                )
                resp.set_cookie(
                    key=DEVICE_PROOF_COOKIE_NAME,
                    value=proof_token,
                    max_age=device_trust.device_proof_ttl_sec,
                    path="/",
                    samesite="lax",
                    secure=is_https,
                    httponly=True,
                )
        return resp

    async def token_endpoint(request: Request) -> JSONResponse:
        if not oauth.enabled:
            return JSONResponse({"error": "unauthorized_client"}, status_code=403)

        ctype = request.headers.get("content-type", "").lower()
        data: dict[str, str] = {}
        if "application/json" in ctype:
            raw = await request.json()
            if isinstance(raw, dict):
                data = {str(k): str(v) for k, v in raw.items() if v is not None}
        else:
            form = await request.form()
            data = {str(k): str(v) for k, v in form.items()}

        grant_type = data.get("grant_type", "").strip()
        client_id, client_secret = _extract_client_auth(request, data)

        try:
            if grant_type == "authorization_code":
                rec = oauth.exchange_auth_code(
                    code=data.get("code", "").strip(),
                    client_id=client_id,
                    redirect_uri=data.get("redirect_uri", "").strip(),
                    code_verifier=data.get("code_verifier", "").strip(),
                    client_secret=client_secret,
                )
            elif grant_type == "refresh_token":
                rec = oauth.exchange_refresh_token(
                    refresh_token=data.get("refresh_token", "").strip(),
                    client_id=client_id,
                    client_secret=client_secret,
                    device_trust=device_trust,
                )
            elif grant_type == "client_credentials":
                rec = oauth.exchange_client_credentials(
                    client_id=client_id,
                    client_secret=client_secret,
                    requested_scope=data.get("scope", ""),
                    device_trust=device_trust,
                )
            else:
                return JSONResponse(
                    {"error": "unsupported_grant_type"},
                    status_code=400,
                )
        except ValueError as exc:
            msg = str(exc)
            err_code = msg.split(":", 1)[0] if ":" in msg else "invalid_grant"
            return JSONResponse(
                {"error": err_code, "error_description": msg},
                status_code=400,
            )

        return JSONResponse(
            {
                "access_token": rec.access_token,
                "token_type": "Bearer",
                "expires_in": max(1, int(rec.expires_at - time.time())),
                "refresh_token": rec.refresh_token,
                "scope": " ".join(["mcp:tools", *rec.allowed_modules]),
            },
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        )

    async def revoke_endpoint(request: Request) -> JSONResponse:
        form = await request.form()
        tok = str(form.get("token") or "").strip()
        if tok:
            oauth.revoke_by_token_string(tok)
        return JSONResponse({"revoked": True})

    _ALLOWED_ASSETS = {
        "mark.png": "image/png",
        "anime-bg-sky.webp": "image/webp",
        "anime-bg-sky-dark.webp": "image/webp",
        "anime-sidebar-art.webp": "image/webp",
        "anime-sidebar-art-dark.webp": "image/webp",
    }

    def _find_asset_dir() -> Path | None:
        candidates = [
            config.base_dir / "desktop" / "frontend" / "public",
            config.base_dir / "desktop" / "frontend" / "dist",
            Path(__file__).resolve().parents[4] / "desktop" / "frontend" / "public",
        ]
        for c in candidates:
            if (c / "mark.png").exists():
                return c
        return None

    async def serve_oauth_asset(request: Request):
        fname = str(request.path_params.get("filename", "")).strip()
        media_type = _ALLOWED_ASSETS.get(fname)
        if media_type is None:
            return JSONResponse({"error": "NOT_FOUND"}, status_code=404)
        asset_dir = _find_asset_dir()
        if asset_dir is None or not (asset_dir / fname).is_file():
            return JSONResponse({"error": "ASSET_MISSING"}, status_code=404)
        return FileResponse(
            asset_dir / fname,
            media_type=media_type,
            headers={"Cache-Control": "public, max-age=86400"},
        )

    return [
        Route("/.well-known/oauth-protected-resource", protected_resource_metadata, methods=["GET"]),
        Route(
            "/.well-known/oauth-protected-resource/mcp",
            protected_resource_metadata,
            methods=["GET"],
        ),
        Route(
            "/.well-known/oauth-protected-resource/sse",
            protected_resource_metadata,
            methods=["GET"],
        ),
        Route("/.well-known/oauth-authorization-server", auth_server_metadata, methods=["GET"]),
        Route("/.well-known/oauth-authorization-server/mcp", auth_server_metadata, methods=["GET"]),
        Route("/.well-known/oauth-authorization-server/sse", auth_server_metadata, methods=["GET"]),
        Route("/mcp/.well-known/oauth-authorization-server", auth_server_metadata, methods=["GET"]),
        Route("/.well-known/openid-configuration", auth_server_metadata, methods=["GET"]),
        Route("/.well-known/openid-configuration/mcp", auth_server_metadata, methods=["GET"]),
        Route("/mcp/.well-known/openid-configuration", auth_server_metadata, methods=["GET"]),
        Route("/oauth/assets/{filename:str}", serve_oauth_asset, methods=["GET"]),
        Route("/oauth/pending/{approval_id:str}/status", pending_approval_status, methods=["GET"]),
        Route("/oauth/register", register_client, methods=["POST"]),
        Route("/oauth/authorize", authorize_get, methods=["GET"]),
        Route("/oauth/authorize", authorize_post, methods=["POST"]),
        Route("/oauth/token", token_endpoint, methods=["POST"]),
        Route("/oauth/revoke", revoke_endpoint, methods=["POST"]),
    ]


def _render_consent_html(
    *,
    client_name: str,
    client_id: str,
    redirect_uri: str,
    state: str,
    scope: str,
    code_challenge: str,
    code_challenge_method: str,
    enabled_modules: list[str],
    turbo_mode: bool = False,
    error_msg: str = "",
    lockout_sec: int = 0,
    machine_id: str = "",
) -> str:
    esc = html.escape
    mod_meta = {
        "filesystem": (
            "文件系统",
            "全盘路径自由读写" if turbo_mode else "工作区沙箱读写与检索",
            '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 20h16a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.93a2 2 0 0 1-1.66-.9l-.82-1.2A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13c0 1.1.9 2 2 2Z"/></svg>',
        ),
        "terminal": (
            "终端命令",
            "自由 PowerShell / CMD 执行" if turbo_mode else "结构化白名单命令执行",
            '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg>',
        ),
        "gui": (
            "桌面 GUI",
            "全桌面窗口与全屏截屏操控" if turbo_mode else "白名单窗口截屏与键鼠",
            '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect width="20" height="14" x="2" y="3" rx="2"/><line x1="8" y1="21" x2="16" y2="21"/><line x1="12" y1="17" x2="12" y2="21"/></svg>',
        ),
        "system": (
            "系统与应用",
            "任意应用启停与完整进程信息" if turbo_mode else "白名单应用与系统状态",
            '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect width="16" height="16" x="4" y="4" rx="2"/><rect width="6" height="6" x="9" y="9" rx="1"/><path d="M15 2v2M15 20v2M2 15h2M2 9h2M20 15h2M20 9h2M9 2v2M9 20v2"/></svg>',
        ),
        "browser": (
            "浏览器操控",
            "托管 Edge/Chrome 与任意网页自动化" if turbo_mode else "域名受控的网页语义自动化",
            '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M12 2a14.5 14.5 0 0 0 0 20 14.5 14.5 0 0 0 0-20"/><path d="M2 12h20"/></svg>',
        ),
    }

    fallback_icon = (
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
        'stroke-linecap="round" stroke-linejoin="round">'
        '<rect width="18" height="18" x="3" y="3" rx="4"/><circle cx="12" cy="12" r="3"/></svg>'
    )
    checks_html = "".join(
        f'''<label class="mod-tile">
          <input type="checkbox" name="modules" value="{esc(m)}" checked>
          <div class="mod-card">
            <span class="mod-icon">{mod_meta.get(m, (m, m, fallback_icon))[2]}</span>
            <div class="mod-text">
              <div class="mod-name">{esc(mod_meta.get(m, (m, m, fallback_icon))[0])}</div>
              <div class="mod-desc">{esc(mod_meta.get(m, (m, m, fallback_icon))[1])}</div>
            </div>
            <span class="mod-check" aria-hidden="true">✓</span>
          </div>
        </label>'''
        for m in enabled_modules
    )

    svg_shield_warn = (
        '<svg class="inline-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>'
        '<line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>'
    )
    svg_err_circle = (
        '<svg class="inline-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        '<circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="12"/>'
        '<line x1="12" y1="16" x2="12.01" y2="16"/></svg>'
    )
    svg_lock_clock = (
        '<svg class="inline-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        '<rect width="14" height="10" x="3" y="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 9.58-2"/>'
        '<circle cx="17.5" cy="17.5" r="4.5"/><path d="M17.5 15.5v2l1.2 1.2"/></svg>'
    )
    svg_eye_open = (
        '<svg class="eye-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        '<path d="M2.062 12.348a1 1 0 0 1 0-.696 10.75 10.75 0 0 1 19.876 0 1 1 0 0 1 0 .696 10.75 10.75 0 0 1-19.876 0"/>'
        '<circle cx="12" cy="12" r="3"/></svg>'
    )

    mode_badge = (
        '<span class="mode-pill turbo">⚡ TURBO 完全权限模式</span>'
        if turbo_mode
        else '<span class="mode-pill strict">● STRICT 严格沙箱</span>'
    )
    turbo_banner = (
        f'<div class="turbo-warn"><span class="warn-ico">{svg_shield_warn}</span>'
        '<span>当前本机处于 <b>Turbo 无限制模式</b>，授权后该智能体可执行任意命令与全盘访问，请确认完全信任此来源。</span></div>'
        if turbo_mode
        else ""
    )

    toast_html = ""
    if error_msg:
        if lockout_sec > 0:
            toast_body = (
                '确认码输错过多，已刷新并临时锁定 '
                f'<span class="lockout-badge"><span id="lockoutCountdown">{lockout_sec}</span>s</span>'
                '，请稍后查看桌面端最新确认码重试'
            )
            toast_icon = svg_lock_clock
            progress_html = '<div class="toast-progress"><div class="toast-progress-bar" id="lockoutBar"></div></div>'
        else:
            toast_body = esc(error_msg)
            toast_icon = svg_err_circle
            progress_html = ""

        toast_html = f'''<div class="toast-wrap" id="toastWrap">
  <div class="toast-banner{' is-locked' if lockout_sec > 0 else ''}" id="errorToast" role="alert" data-lockout-sec="{int(lockout_sec)}">
    <span class="toast-ico" id="toastIcon">{toast_icon}</span>
    <span class="toast-msg" id="toastMsg">{toast_body}</span>
    <button type="button" class="toast-close" id="toastClose" aria-label="关闭通知" title="关闭">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
    </button>
    {progress_html}
  </div>
</div>'''

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" href="/oauth/assets/mark.png">
<title>NekoPilot · OAuth 2.1 授权确认</title>
<style>
  :root {{
    color-scheme: light;
    --bg: #fdf5f8;
    --surface: rgba(255, 255, 255, 0.88);
    --surface-strong: rgba(255, 255, 255, 0.96);
    --soft: rgba(255, 241, 246, 0.84);
    --aside-bg: linear-gradient(180deg, rgba(255, 248, 251, 0.94) 0%, rgba(252, 236, 243, 0.88) 100%);
    --ink: #361c2a;
    --muted: #846072;
    --line: rgba(226, 88, 141, 0.16);
    --line-strong: rgba(226, 88, 141, 0.42);
    --accent: #e2588d;
    --accent2: #f48fb1;
    --accent-soft: rgba(226, 88, 141, 0.12);
    --good: #0ea57a;
    --good-soft: rgba(14, 165, 122, 0.14);
    --warn: #d97706;
    --warn-soft: rgba(217, 119, 6, 0.14);
    --bad: #dc3545;
    --bad-soft: rgba(220, 53, 69, 0.13);
    --shadow-lg: 0 24px 60px rgba(176, 62, 110, 0.18);
    --bg-img: url("/oauth/assets/anime-bg-sky.webp");
    --side-img: url("/oauth/assets/anime-sidebar-art.webp");
  }}
  :root[data-theme="dark"] {{
    color-scheme: dark;
    --bg: #171022;
    --surface: rgba(34, 23, 50, 0.86);
    --surface-strong: rgba(42, 29, 61, 0.96);
    --soft: rgba(52, 36, 74, 0.78);
    --aside-bg: linear-gradient(180deg, rgba(28, 18, 44, 0.94) 0%, rgba(20, 12, 34, 0.92) 100%);
    --ink: #fdf2f7;
    --muted: #bfa3b8;
    --line: rgba(244, 143, 177, 0.22);
    --line-strong: rgba(244, 143, 177, 0.48);
    --accent: #f48fb1;
    --accent2: #c084fc;
    --accent-soft: rgba(244, 143, 177, 0.18);
    --good: #34d399;
    --good-soft: rgba(52, 211, 153, 0.16);
    --warn: #fbbf24;
    --warn-soft: rgba(251, 191, 36, 0.16);
    --bad: #fb7185;
    --bad-soft: rgba(251, 113, 133, 0.16);
    --shadow-lg: 0 28px 68px rgba(10, 4, 18, 0.62);
    --bg-img: url("/oauth/assets/anime-bg-sky-dark.webp");
    --side-img: url("/oauth/assets/anime-sidebar-art-dark.webp");
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    min-height: 100vh;
    display: grid;
    place-items: center;
    padding: 24px 16px;
    font-family: "HarmonyOS Sans SC","PingFang SC","Microsoft YaHei UI","Segoe UI",system-ui,sans-serif;
    color: var(--ink);
    background-color: var(--bg);
    position: relative;
    overflow-x: hidden;
  }}
  body::before {{
    content: "";
    position: fixed;
    inset: 0;
    z-index: 0;
    background-image:
      linear-gradient(180deg, rgba(243, 241, 252, 0.24) 0%, rgba(243, 241, 252, 0.72) 60%, var(--bg) 100%),
      var(--bg-img);
    background-size: cover;
    background-position: center;
    pointer-events: none;
  }}
  :root[data-theme="dark"] body::before {{
    background-image:
      linear-gradient(180deg, rgba(16, 14, 36, 0.36) 0%, rgba(16, 14, 36, 0.78) 65%, var(--bg) 100%),
      var(--bg-img);
  }}
  .theme-btn {{
    position: fixed;
    top: 18px;
    right: 18px;
    z-index: 30;
    height: 36px;
    padding: 0 13px;
    border-radius: 999px;
    border: 1px solid var(--line);
    background: var(--surface);
    color: var(--ink);
    font-size: 12px;
    font-weight: 700;
    cursor: pointer;
    backdrop-filter: blur(16px);
    box-shadow: 0 6px 18px rgba(176, 62, 110, 0.14);
    display: inline-flex;
    align-items: center;
    gap: 6px;
    transition: border-color 0.15s ease, transform 0.14s ease, background-color 0.15s ease;
  }}
  .theme-btn:hover {{ border-color: var(--line-strong); }}
  .theme-btn:active {{ transform: translateY(1px); }}
  .theme-ico {{
    width: 15px;
    height: 15px;
    flex-shrink: 0;
    display: block;
    color: var(--accent);
  }}
  .shell {{
    position: relative;
    z-index: 10;
    width: min(760px, 100%);
    display: grid;
    grid-template-columns: 248px minmax(0, 1fr);
    border-radius: 26px;
    overflow: hidden;
    background: var(--surface);
    border: 1px solid var(--line-strong);
    backdrop-filter: blur(22px) saturate(150%);
    box-shadow: var(--shadow-lg), inset 0 1px rgba(255, 255, 255, 0.65);
  }}
  /* Left NekoPilot Mascot Showcase */
  .aside {{
    position: relative;
    display: flex;
    flex-direction: column;
    padding: 22px 18px 18px;
    background: var(--aside-bg);
    border-right: 1px solid var(--line);
    overflow: hidden;
  }}
  .aside::after {{
    content: "";
    position: absolute;
    left: 0;
    right: 0;
    bottom: 0;
    height: 315px;
    background-image: var(--side-img);
    background-size: cover;
    background-position: center top;
    pointer-events: none;
    z-index: 0;
    -webkit-mask-image: linear-gradient(180deg, transparent 0%, rgba(0,0,0,0.6) 16%, #000 34%, #000 100%);
    mask-image: linear-gradient(180deg, transparent 0%, rgba(0,0,0,0.6) 16%, #000 34%, #000 100%);
  }}
  .aside-top {{ position: relative; z-index: 2; display: flex; flex-direction: column; gap: 12px; }}
  .brand {{ display: flex; align-items: center; gap: 10px; }}
  .brand img {{
    width: 42px;
    height: 42px;
    border-radius: 13px;
    box-shadow: 0 6px 16px rgba(109, 92, 231, 0.28);
    object-fit: cover;
  }}
  .brand b {{ display: block; font-size: 17px; font-weight: 800; line-height: 1.15; }}
  .brand small {{
    display: block;
    font-size: 10px;
    font-weight: 700;
    letter-spacing: 0.14em;
    color: var(--accent);
  }}
  .mode-pill {{
    display: inline-flex;
    align-items: center;
    gap: 6px;
    align-self: flex-start;
    padding: 4px 10px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 700;
  }}
  .mode-pill.strict {{
    background: var(--good-soft);
    color: var(--good);
    border: 1px solid rgba(14, 165, 122, 0.34);
  }}
  .mode-pill.turbo {{
    background: var(--warn-soft);
    color: var(--warn);
    border: 1px solid rgba(217, 119, 6, 0.42);
  }}
  .trust-list {{
    list-style: none;
    margin: 4px 0 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: 6px;
    font-size: 11.5px;
    color: var(--muted);
  }}
  .trust-list li {{ display: flex; align-items: center; gap: 6px; }}
  .trust-list li::before {{
    content: "✦";
    color: var(--accent2);
    font-size: 10px;
  }}

  /* Right Consent Form */
  .main {{ padding: 22px 26px; display: flex; flex-direction: column; gap: 12px; }}
  .eyebrow {{
    display: inline-flex;
    align-items: center;
    gap: 6px;
    align-self: flex-start;
    padding: 3px 10px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 700;
    background: var(--accent-soft);
    color: var(--accent);
  }}
  h1 {{ margin: 4px 0 4px; font-size: 21px; font-weight: 800; letter-spacing: -0.01em; }}
  .lead {{ margin: 0; font-size: 12.5px; color: var(--muted); line-height: 1.5; }}

  .client-card {{
    padding: 11px 13px;
    border-radius: 14px;
    background: var(--soft);
    border: 1px solid var(--line);
    display: flex;
    flex-direction: column;
    gap: 6px;
    font-size: 12px;
  }}
  .client-row {{ display: flex; align-items: baseline; gap: 8px; }}
  .client-k {{ color: var(--muted); font-size: 11px; font-weight: 600; flex-shrink: 0; width: 56px; }}
  .client-name {{
    font-weight: 800;
    font-size: 13px;
    color: var(--ink);
  }}
  .client-uri {{
    font-family: "JetBrains Mono", Consolas, monospace;
    font-size: 11px;
    color: var(--accent);
    word-break: break-all;
  }}

  .turbo-warn {{
    display: flex;
    align-items: flex-start;
    gap: 8px;
    padding: 9px 12px;
    border-radius: 12px;
    background: var(--warn-soft);
    border: 1px solid rgba(217, 119, 6, 0.36);
    color: var(--warn);
    font-size: 11.5px;
    line-height: 1.5;
  }}
  .warn-ico {{
    width: 18px;
    height: 18px;
    flex-shrink: 0;
    margin-top: 1px;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    color: var(--warn);
  }}
  .inline-ico {{ width: 16px; height: 16px; display: block; }}

  /* Top-Center Floating Notification Toast */
  @keyframes toast-drop-in {{
    from {{ opacity: 0; transform: translate(-50%, -14px) scale(0.97); }}
    to {{ opacity: 1; transform: translate(-50%, 0) scale(1); }}
  }}
  @keyframes toast-fade-out {{
    from {{ opacity: 1; transform: translate(-50%, 0) scale(1); }}
    to {{ opacity: 0; transform: translate(-50%, -10px) scale(0.98); }}
  }}
  .toast-wrap {{
    position: fixed;
    top: 18px;
    left: 50%;
    transform: translateX(-50%);
    z-index: 60;
    width: max-content;
    max-width: calc(100vw - 32px);
    pointer-events: none;
    animation: toast-drop-in 0.24s cubic-bezier(0.22, 1, 0.36, 1) forwards;
  }}
  .toast-wrap.is-hiding {{
    animation: toast-fade-out 0.2s ease forwards;
  }}
  .toast-banner {{
    position: relative;
    overflow: hidden;
    pointer-events: auto;
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 9px 14px;
    border-radius: 14px;
    background: rgba(255, 246, 248, 0.94);
    border: 1px solid rgba(220, 53, 69, 0.42);
    color: var(--bad);
    font-size: 12.5px;
    font-weight: 600;
    line-height: 1.4;
    backdrop-filter: blur(20px) saturate(160%);
    box-shadow: 0 14px 36px rgba(190, 24, 66, 0.22), inset 0 1px rgba(255, 255, 255, 0.78);
    transition: background-color 0.25s ease, border-color 0.25s ease, color 0.25s ease, box-shadow 0.25s ease;
  }}
  :root[data-theme="dark"] .toast-banner {{
    background: rgba(54, 22, 42, 0.94);
    border-color: rgba(251, 113, 133, 0.5);
    color: #fecdd3;
    box-shadow: 0 16px 40px rgba(8, 2, 16, 0.62), inset 0 1px rgba(255, 206, 224, 0.14);
  }}
  .toast-banner.is-ok {{
    background: rgba(238, 253, 247, 0.95);
    border-color: rgba(14, 165, 122, 0.44);
    color: var(--good);
    box-shadow: 0 14px 36px rgba(14, 165, 122, 0.2), inset 0 1px rgba(255, 255, 255, 0.8);
  }}
  :root[data-theme="dark"] .toast-banner.is-ok {{
    background: rgba(18, 48, 42, 0.94);
    border-color: rgba(52, 211, 153, 0.48);
    color: #a7f3d0;
  }}
  .toast-ico {{
    width: 28px;
    height: 28px;
    border-radius: 9px;
    flex-shrink: 0;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    background: var(--bad-soft);
    color: var(--bad);
  }}
  .toast-banner.is-ok .toast-ico {{
    background: var(--good-soft);
    color: var(--good);
  }}
  .toast-msg {{ flex: 0 1 auto; min-width: 0; white-space: nowrap; }}
  .lockout-badge {{
    display: inline-flex;
    align-items: center;
    padding: 0 7px;
    margin: 0 2px;
    border-radius: 999px;
    background: var(--bad-soft);
    border: 1px solid rgba(251, 113, 133, 0.42);
    font-family: "JetBrains Mono", Consolas, monospace;
    font-weight: 800;
    font-variant-numeric: tabular-nums;
  }}
  .toast-close {{
    width: 24px;
    height: 24px;
    border: 0;
    border-radius: 7px;
    background: transparent;
    color: currentColor;
    opacity: 0.68;
    cursor: pointer;
    flex-shrink: 0;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    transition: opacity 0.14s ease, background-color 0.14s ease;
  }}
  .toast-close:hover {{ opacity: 1; background: rgba(128, 128, 128, 0.14); }}
  .toast-close svg {{ width: 14px; height: 14px; }}
  .toast-progress {{
    position: absolute;
    left: 0;
    right: 0;
    bottom: 0;
    height: 3px;
    background: rgba(251, 113, 133, 0.18);
  }}
  .toast-progress-bar {{
    height: 100%;
    width: 100%;
    background: linear-gradient(90deg, var(--bad), var(--accent));
    transition: width 0.25s linear;
  }}
  .toast-banner.is-ok .toast-progress {{ display: none; }}

  .sec-label {{
    font-size: 11.5px;
    font-weight: 700;
    color: var(--muted);
    margin-bottom: 6px;
    display: flex;
    justify-content: space-between;
  }}
  .mods-grid {{
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 8px;
  }}
  .mod-tile {{ position: relative; cursor: pointer; display: block; }}
  .mod-tile:last-child:nth-child(odd) {{ grid-column: 1 / -1; }}
  .mod-tile input {{ position: absolute; opacity: 0; pointer-events: none; }}
  .mod-card {{
    height: 100%;
    padding: 10px 11px;
    border-radius: 13px;
    border: 1.5px solid var(--line);
    background: var(--surface-strong);
    display: flex;
    align-items: center;
    gap: 10px;
    transition: border-color 0.16s ease, box-shadow 0.16s ease, transform 0.14s ease, opacity 0.16s ease;
    opacity: 0.62;
  }}
  .mod-tile:hover .mod-card {{
    border-color: var(--line-strong);
    transform: translateY(-1px);
  }}
  .mod-tile input:checked + .mod-card {{
    opacity: 1;
    border-color: var(--accent);
    box-shadow: 0 5px 14px rgba(109, 92, 231, 0.13);
  }}
  .mod-icon {{
    width: 30px;
    height: 30px;
    border-radius: 9px;
    flex-shrink: 0;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    background: var(--accent-soft);
    color: var(--accent);
  }}
  .mod-icon svg {{ width: 16px; height: 16px; display: block; }}
  .mod-text {{ flex: 1; min-width: 0; }}
  .mod-check {{
    width: 18px;
    height: 18px;
    border-radius: 50%;
    flex-shrink: 0;
    border: 1.5px solid var(--line-strong);
    display: inline-flex;
    align-items: center;
    justify-content: center;
    font-size: 11px;
    font-weight: 800;
    color: transparent;
    transition: all 0.15s ease;
  }}
  .mod-tile input:checked + .mod-card .mod-check {{
    border-color: transparent;
    background: linear-gradient(135deg, var(--accent), var(--accent2));
    color: #fff;
  }}
  .mod-name {{ font-size: 12.5px; font-weight: 800; line-height: 1.25; }}
  .mod-desc {{ font-size: 10.8px; color: var(--muted); margin-top: 2px; line-height: 1.32; }}

  .pass-wrap {{ position: relative; }}
  .pass-input {{
    width: 100%;
    height: 40px;
    padding: 0 42px 0 13px;
    border-radius: 12px;
    border: 1.5px solid var(--line);
    background: var(--surface-strong);
    color: var(--ink);
    font-size: 13.5px;
    font-family: "JetBrains Mono", Consolas, monospace;
    letter-spacing: 0.06em;
    outline: none;
    transition: border-color 0.15s ease, box-shadow 0.15s ease;
  }}
  .pass-input:focus {{
    border-color: var(--accent);
    box-shadow: 0 0 0 3px var(--accent-soft);
  }}
  .pass-input::-ms-reveal,
  .pass-input::-ms-clear {{
    display: none;
  }}
  .eye-btn {{
    position: absolute;
    right: 8px;
    top: 50%;
    transform: translateY(-50%);
    width: 28px;
    height: 28px;
    border: 0;
    border-radius: 8px;
    background: transparent;
    color: var(--muted);
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    transition: background-color 0.14s ease, color 0.14s ease;
  }}
  .eye-btn:hover {{ background: var(--accent-soft); color: var(--ink); }}
  .eye-svg {{ width: 16px; height: 16px; display: block; }}

  .actions {{ display: flex; gap: 10px; margin-top: 2px; }}
  .btn {{
    flex: 1;
    height: 40px;
    border-radius: 13px;
    font-weight: 700;
    font-size: 13px;
    cursor: pointer;
    border: 1px solid var(--line);
    background: var(--surface-strong);
    color: var(--ink);
    transition: transform 0.14s ease, filter 0.15s ease, border-color 0.15s ease, opacity 0.15s ease;
  }}
  .btn:hover:not(:disabled) {{ border-color: var(--line-strong); }}
  .btn:active:not(:disabled) {{ transform: translateY(1px); }}
  .btn:disabled {{ opacity: 0.56; cursor: not-allowed; }}
  .btn.primary {{
    flex: 1.45;
    border: 0;
    color: #fff;
    background: linear-gradient(135deg, var(--accent), var(--accent2));
    box-shadow: 0 8px 20px rgba(226, 88, 141, 0.3);
  }}
  .btn.primary:hover:not(:disabled) {{ filter: brightness(1.06); }}

  @media (max-width: 720px) {{
    .shell {{ grid-template-columns: 1fr; }}
    .aside {{ display: none; }}
    .mods-grid {{ grid-template-columns: 1fr; }}
    .toast-wrap {{ width: calc(100vw - 24px); }}
    .toast-msg {{ white-space: normal; flex: 1; }}
  }}
</style>
</head>
<body>
  {toast_html}
  <button type="button" class="theme-btn" id="themeToggle" aria-label="切换主题">
    <svg class="theme-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/></svg>
    <span>暮玫星夜</span>
  </button>

  <form class="shell" method="post" action="/oauth/authorize">
    <aside class="aside">
      <div class="aside-top">
        <div class="brand">
          <img src="/oauth/assets/mark.png" alt="NekoPilot">
          <div>
            <b>NekoPilot</b>
            <small>MCP CONTROL</small>
          </div>
        </div>
        {mode_badge}
        <ul class="trust-list">
          <li>OAuth 2.1 · PKCE S256 校验</li>
          <li>新设备需经本机桌面端二次确认</li>
          <li>仅开放你勾选的模块权限</li>
          <li>桌面端随时一键撤销或急停</li>
        </ul>
      </div>
    </aside>

    <main class="main">
      <div>
        <span class="eyebrow">OAuth 2.1 本地连接授权</span>
        <h1>允许 Web 智能体连接本机？</h1>
        <p class="lead">请确认下方外部应用身份，并按需勾选允许它调用的本地操控模块。</p>
      </div>

      <div class="client-card">
        <div class="client-row">
          <span class="client-k">请求应用</span>
          <span class="client-name">{esc(client_name)}</span>
        </div>
        <div class="client-row">
          <span class="client-k">回调地址</span>
          <span class="client-uri">{esc(redirect_uri)}</span>
        </div>
        <div class="client-row">
          <span class="client-k">设备 ID</span>
          <span class="client-uri" id="machineCodeText">{esc(machine_id or "生成中…")}</span>
        </div>
      </div>

      {turbo_banner}

      <div>
        <div class="sec-label">
          <span>授权模块范围（点击卡片勾选）</span>
          <span>{len(enabled_modules)} 项可用</span>
        </div>
        <div class="mods-grid">{checks_html}</div>
      </div>

      <div>
        <label class="sec-label" for="passcode">
          <span>本地授权确认码</span>
          <span>见 NekoPilot 桌面端总览页</span>
        </label>
        <div class="pass-wrap">
          <input class="pass-input" id="passcode" name="passcode" type="password" autocomplete="one-time-code" placeholder="输入 6 位确认码 或 主 Bearer Token" required autofocus>
          <button type="button" class="eye-btn" id="eyeBtn" aria-label="显示或隐藏确认码" title="显示或隐藏">{svg_eye_open}</button>
        </div>
      </div>

      <input type="hidden" name="client_id" value="{esc(client_id)}">
      <input type="hidden" name="redirect_uri" value="{esc(redirect_uri)}">
      <input type="hidden" name="state" value="{esc(state)}">
      <input type="hidden" name="scope" value="{esc(scope)}">
      <input type="hidden" name="code_challenge" value="{esc(code_challenge)}">
      <input type="hidden" name="code_challenge_method" value="{esc(code_challenge_method)}">
      <input type="hidden" id="machineIdInput" name="machine_id" value="{esc(machine_id)}">

      <div class="actions">
        <button class="btn" id="denyBtn" type="submit" name="action" value="deny" formnovalidate>拒绝</button>
        <button class="btn primary" id="approveBtn" type="submit" name="action" value="approve">确认并授权连接</button>
      </div>
    </main>
  </form>

<script>
  const root = document.documentElement;
  const themeBtn = document.getElementById('themeToggle');
  const SUN_SVG = '<svg class="theme-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2"/><path d="M12 20v2"/><path d="m4.93 4.93 1.41 1.41"/><path d="m17.66 17.66 1.41 1.41"/><path d="M2 12h2"/><path d="M20 12h2"/><path d="m6.34 17.66-1.41 1.41"/><path d="m19.07 4.93-1.41 1.41"/></svg>';
  const MOON_SVG = '<svg class="theme-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/></svg>';
  function applyTheme(t) {{
    root.setAttribute('data-theme', t);
    localStorage.setItem('nekopilot_oauth_theme', t);
    themeBtn.innerHTML = t === 'dark'
      ? SUN_SVG + '<span>浅色樱花</span>'
      : MOON_SVG + '<span>暮玫星夜</span>';
  }}
  const saved = localStorage.getItem('nekopilot_oauth_theme') ||
    (window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
  applyTheme(saved);
  themeBtn.onclick = () => applyTheme(root.getAttribute('data-theme') === 'dark' ? 'light' : 'dark');

  const passInput = document.getElementById('passcode');
  const eyeBtn = document.getElementById('eyeBtn');
  const approveSubmitBtn = document.getElementById('approveBtn');
  if (passInput && approveSubmitBtn) {{
    passInput.addEventListener('keydown', (e) => {{
      if (e.key === 'Enter') {{
        e.preventDefault();
        if (!approveSubmitBtn.disabled) {{
          approveSubmitBtn.click();
        }}
      }}
    }});
  }}
  const EYE_OPEN_SVG = '<svg class="eye-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2.062 12.348a1 1 0 0 1 0-.696 10.75 10.75 0 0 1 19.876 0 1 1 0 0 1 0 .696 10.75 10.75 0 0 1-19.876 0"/><circle cx="12" cy="12" r="3"/></svg>';
  const EYE_OFF_SVG = '<svg class="eye-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M10.733 5.076a10.744 10.744 0 0 1 11.205 6.575 1 1 0 0 1 0 .696 10.747 10.747 0 0 1-1.444 2.49"/><path d="M14.084 14.158a3 3 0 0 1-4.242-4.242"/><path d="M17.479 17.499a10.75 10.75 0 0 1-15.417-5.151 1 1 0 0 1 0-.696 10.75 10.75 0 0 1 4.446-5.143"/><path d="m2 2 20 20"/></svg>';
  eyeBtn.onclick = () => {{
    const nextText = passInput.type === 'password';
    passInput.type = nextText ? 'text' : 'password';
    eyeBtn.innerHTML = nextText ? EYE_OFF_SVG : EYE_OPEN_SVG;
  }};

  // Top-center floating notification toast & live lockout countdown
  (function initToast() {{
    const wrap = document.getElementById('toastWrap');
    const toast = document.getElementById('errorToast');
    if (!wrap || !toast) return;

    const closeBtn = document.getElementById('toastClose');
    const dismissToast = () => {{
      if (wrap.classList.contains('is-hiding')) return;
      wrap.classList.add('is-hiding');
      setTimeout(() => wrap.remove(), 220);
    }};
    if (closeBtn) closeBtn.onclick = dismissToast;

    const totalSec = Number(toast.getAttribute('data-lockout-sec') || '0');
    if (totalSec > 0) {{
      const cdEl = document.getElementById('lockoutCountdown');
      const barEl = document.getElementById('lockoutBar');
      const iconEl = document.getElementById('toastIcon');
      const msgEl = document.getElementById('toastMsg');
      const approveBtn = document.getElementById('approveBtn');
      const origApproveText = approveBtn ? approveBtn.textContent : '确认并授权连接';
      const totalMs = totalSec * 1000;
      const endAt = Date.now() + totalMs;

      const CHECK_OK_SVG = '<svg class="inline-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><path d="m9 12 2 2 4-4"/></svg>';

      const updateTick = () => {{
        const remainMs = Math.max(0, endAt - Date.now());
        const remainSec = Math.ceil(remainMs / 1000);
        if (cdEl) cdEl.textContent = String(remainSec);
        if (barEl) barEl.style.width = ((remainMs / totalMs) * 100).toFixed(2) + '%';
        if (approveBtn) {{
          if (remainSec > 0) {{
            approveBtn.disabled = true;
            approveBtn.textContent = '临时锁定中 (' + remainSec + 's)';
          }} else {{
            approveBtn.disabled = false;
            approveBtn.textContent = origApproveText;
          }}
        }}
        if (remainMs <= 0) {{
          clearInterval(timer);
          toast.classList.remove('is-locked');
          toast.classList.add('is-ok');
          if (iconEl) iconEl.innerHTML = CHECK_OK_SVG;
          if (msgEl) msgEl.textContent = '临时锁定已解除，请查看桌面端最新 6 位确认码重新授权';
          setTimeout(dismissToast, 5000);
        }}
      }};

      updateTick();
      const timer = setInterval(updateTick, 200);
    }} else {{
      setTimeout(dismissToast, 6500);
    }}
  }})();

  // Persistent per-device ID (dev_<12hex>, synced across localStorage + cookie; migrates legacy MCH-XXXX-XXXX-XXXX)
  (async function ensureMachineCode() {{
    const inputEl = document.getElementById('machineIdInput');
    const textEl = document.getElementById('machineCodeText');
    const storageKey = 'nekopilot_machine_id';
    const normalizeId = (val) => {{
      const s = (val || '').trim();
      const m = /^MCH-([0-9a-fA-F]{{4}})-([0-9a-fA-F]{{4}})-([0-9a-fA-F]{{4}})$/.exec(s);
      if (m) return 'dev_' + (m[1] + m[2] + m[3]).toLowerCase();
      if (/^dev_[0-9a-fA-F]{{8,24}}$/.test(s)) return s.toLowerCase();
      return s;
    }};
    let mid = normalizeId((inputEl && inputEl.value) || localStorage.getItem(storageKey) || '');
    if (!mid) {{
      let gpu = '';
      try {{
        const c = document.createElement('canvas');
        const gl = c.getContext('webgl') || c.getContext('experimental-webgl');
        if (gl) {{
          const dbg = gl.getExtension('WEBGL_debug_renderer_info');
          if (dbg) gpu = String(gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) || '');
        }}
      }} catch (e) {{}}
      const tz = Intl.DateTimeFormat().resolvedOptions().timeZone || '';
      const raw = [
        navigator.platform || '',
        navigator.hardwareConcurrency || '',
        navigator.deviceMemory || '',
        screen.width + 'x' + screen.height + 'x' + (screen.colorDepth || ''),
        tz,
        gpu
      ].join('|');
      let hex = '';
      try {{
        if (window.crypto && crypto.subtle) {{
          const buf = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(raw));
          hex = Array.from(new Uint8Array(buf)).map(b => b.toString(16).padStart(2, '0')).join('').slice(0, 12).toLowerCase();
        }}
      }} catch (e) {{}}
      if (!hex) {{
        let h = 2166136261;
        for (let i = 0; i < raw.length; i++) {{
          h ^= raw.charCodeAt(i);
          h = Math.imul(h, 16777619);
        }}
        hex = ((h >>> 0).toString(16).padStart(8, '0') + (Date.now() & 0xffff).toString(16).padStart(4, '0')).toLowerCase();
      }}
      mid = 'dev_' + hex.slice(0, 12);
    }}
    try {{ localStorage.setItem(storageKey, mid); }} catch (e) {{}}
    if (inputEl) inputEl.value = mid;
    if (textEl) textEl.textContent = mid;
  }})();
</script>
</body>
</html>"""


def _render_pending_approval_html(
    *,
    approval_id: str,
    client_name: str,
    device_label: str,
    remote_ip: str,
    expires_in: int,
    turbo_mode: bool = False,
    machine_id: str = "",
) -> str:
    esc = html.escape
    mode_badge = (
        '<span class="mode-pill turbo">⚡ TURBO 完全权限模式</span>'
        if turbo_mode
        else '<span class="mode-pill strict">● STRICT 严格沙箱</span>'
    )
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" href="/oauth/assets/mark.png">
<title>NekoPilot · 等待本机二次确认</title>
<style>
  :root {{
    color-scheme: light;
    --bg: #fdf5f8;
    --surface: rgba(255, 255, 255, 0.88);
    --soft: rgba(255, 241, 246, 0.85);
    --ink: #361c2a;
    --muted: #846072;
    --line: rgba(226, 88, 141, 0.18);
    --line-strong: rgba(226, 88, 141, 0.44);
    --accent: #e2588d;
    --accent2: #f48fb1;
    --accent-soft: rgba(226, 88, 141, 0.12);
    --good: #0ea57a;
    --good-soft: rgba(14, 165, 122, 0.14);
    --warn: #d97706;
    --warn-soft: rgba(217, 119, 6, 0.14);
    --bad: #dc3545;
    --bad-soft: rgba(220, 53, 69, 0.14);
    --shadow-lg: 0 24px 60px rgba(176, 62, 110, 0.18);
    --bg-img: url("/oauth/assets/anime-bg-sky.webp");
  }}
  :root[data-theme="dark"] {{
    color-scheme: dark;
    --bg: #171022;
    --surface: rgba(34, 23, 50, 0.88);
    --soft: rgba(52, 36, 74, 0.8);
    --ink: #fdf2f7;
    --muted: #bfa3b8;
    --line: rgba(244, 143, 177, 0.22);
    --line-strong: rgba(244, 143, 177, 0.48);
    --accent: #f48fb1;
    --accent2: #c084fc;
    --accent-soft: rgba(244, 143, 177, 0.18);
    --good: #34d399;
    --good-soft: rgba(52, 211, 153, 0.16);
    --warn: #fbbf24;
    --warn-soft: rgba(251, 191, 36, 0.16);
    --bad: #fb7185;
    --bad-soft: rgba(251, 113, 133, 0.16);
    --shadow-lg: 0 28px 68px rgba(10, 4, 18, 0.62);
    --bg-img: url("/oauth/assets/anime-bg-sky-dark.webp");
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    min-height: 100vh;
    display: grid;
    place-items: center;
    padding: 24px 16px;
    font-family: "HarmonyOS Sans SC","PingFang SC","Microsoft YaHei UI","Segoe UI",system-ui,sans-serif;
    color: var(--ink);
    background-color: var(--bg);
    position: relative;
  }}
  body::before {{
    content: "";
    position: fixed;
    inset: 0;
    z-index: 0;
    background-image:
      linear-gradient(180deg, rgba(243, 241, 252, 0.26) 0%, rgba(243, 241, 252, 0.74) 60%, var(--bg) 100%),
      var(--bg-img);
    background-size: cover;
    background-position: center;
    pointer-events: none;
  }}
  :root[data-theme="dark"] body::before {{
    background-image:
      linear-gradient(180deg, rgba(16, 14, 36, 0.36) 0%, rgba(16, 14, 36, 0.8) 65%, var(--bg) 100%),
      var(--bg-img);
  }}
  .card {{
    position: relative;
    z-index: 10;
    width: min(490px, 100%);
    padding: 28px 28px 26px;
    border-radius: 26px;
    background: var(--surface);
    border: 1px solid var(--line-strong);
    backdrop-filter: blur(22px) saturate(150%);
    box-shadow: var(--shadow-lg), inset 0 1px rgba(255, 255, 255, 0.55);
    display: flex;
    flex-direction: column;
    gap: 16px;
  }}
  .top-row {{ display: flex; align-items: center; justify-content: space-between; gap: 12px; }}
  .brand {{ display: flex; align-items: center; gap: 10px; }}
  .brand img {{ width: 38px; height: 38px; border-radius: 12px; object-fit: cover; box-shadow: 0 6px 14px rgba(109, 92, 231, 0.26); }}
  .brand b {{ display: block; font-size: 16px; font-weight: 800; line-height: 1.15; }}
  .brand small {{ display: block; font-size: 10px; font-weight: 700; letter-spacing: 0.14em; color: var(--accent); }}
  .mode-pill {{ padding: 4px 10px; border-radius: 999px; font-size: 11px; font-weight: 700; }}
  .mode-pill.strict {{ background: var(--good-soft); color: var(--good); border: 1px solid rgba(14, 165, 122, 0.34); }}
  .mode-pill.turbo {{ background: var(--warn-soft); color: var(--warn); border: 1px solid rgba(217, 119, 6, 0.42); }}
  .pulse-box {{
    display: flex;
    align-items: center;
    gap: 14px;
    padding: 16px;
    border-radius: 18px;
    background: var(--accent-soft);
    border: 1px solid var(--line-strong);
  }}
  .spinner {{
    width: 34px;
    height: 34px;
    flex-shrink: 0;
    border-radius: 50%;
    border: 3px solid rgba(109, 92, 231, 0.24);
    border-top-color: var(--accent);
    border-right-color: var(--accent2);
    animation: spin 0.9s linear infinite;
  }}
  @keyframes spin {{ to {{ transform: rotate(360deg); }} }}
  .status-title {{ margin: 0; font-size: 18px; font-weight: 800; }}
  .status-desc {{ margin: 4px 0 0; font-size: 12.5px; color: var(--muted); line-height: 1.5; }}
  .meta {{
    padding: 13px 15px;
    border-radius: 15px;
    background: var(--soft);
    border: 1px solid var(--line);
    display: flex;
    flex-direction: column;
    gap: 7px;
    font-size: 12.5px;
  }}
  .meta-row {{ display: flex; justify-content: space-between; gap: 12px; }}
  .meta-k {{ color: var(--muted); font-weight: 600; flex-shrink: 0; }}
  .meta-v {{ font-weight: 700; text-align: right; word-break: break-all; }}
  .mono {{ font-family: "JetBrains Mono", Consolas, monospace; color: var(--accent); }}
  .footer-bar {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-size: 12px;
    color: var(--muted);
  }}
  .countdown {{
    padding: 3px 10px;
    border-radius: 999px;
    background: var(--soft);
    border: 1px solid var(--line);
    font-family: "JetBrains Mono", Consolas, monospace;
    font-weight: 700;
    color: var(--accent);
  }}
  .state-ok .pulse-box {{ background: var(--good-soft); border-color: var(--good); }}
  .state-bad .pulse-box {{ background: var(--bad-soft); border-color: var(--bad); }}
  .state-warn .pulse-box {{ background: var(--warn-soft); border-color: var(--warn); }}
</style>
</head>
<body>
  <div class="card" id="card">
    <div class="top-row">
      <div class="brand">
        <img src="/oauth/assets/mark.png" alt="NekoPilot">
        <div>
          <b>NekoPilot</b>
          <small>DEVICE TRUST 2FA</small>
        </div>
      </div>
      {mode_badge}
    </div>

    <div class="pulse-box">
      <div class="spinner" id="spinner"></div>
      <div>
        <h1 class="status-title" id="statusTitle">等待本机客户端二次确认</h1>
        <p class="status-desc" id="statusDesc">网页授权已验证通过。检测到这是首次连接的新设备，请在电脑端 <b>NekoPilot 桌面窗口</b> 中点击「允许并加入信任设备名单」。</p>
      </div>
    </div>

    <div class="meta">
      <div class="meta-row"><span class="meta-k">请求应用</span><span class="meta-v">{esc(client_name)}</span></div>
      <div class="meta-row"><span class="meta-k">设备 ID</span><span class="meta-v mono">{esc(machine_id or "-")}</span></div>
      <div class="meta-row"><span class="meta-k">设备环境</span><span class="meta-v">{esc(device_label)}</span></div>
      <div class="meta-row"><span class="meta-k">来源 IP</span><span class="meta-v mono">{esc(remote_ip)}</span></div>
      <div class="meta-row"><span class="meta-k">确认单号</span><span class="meta-v mono">{esc(approval_id)}</span></div>
    </div>

    <div class="footer-bar">
      <span id="footHint">确认通过后本页将自动跳转，后续无需再次确认</span>
      <span class="countdown" id="countdown">{expires_in}s</span>
    </div>
  </div>

<script>
  const saved = localStorage.getItem('nekopilot_oauth_theme') ||
    (window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
  document.documentElement.setAttribute('data-theme', saved);

  const approvalId = {json.dumps(approval_id)};
  const card = document.getElementById('card');
  const spinner = document.getElementById('spinner');
  const titleEl = document.getElementById('statusTitle');
  const descEl = document.getElementById('statusDesc');
  const countEl = document.getElementById('countdown');
  const footEl = document.getElementById('footHint');

  let remaining = {int(expires_in)};
  let finished = false;

  const timer = setInterval(() => {{
    if (finished) return;
    remaining = Math.max(0, remaining - 1);
    countEl.textContent = remaining + 's';
  }}, 1000);

  async function poll() {{
    if (finished) return;
    try {{
      const res = await fetch('/oauth/pending/' + encodeURIComponent(approvalId) + '/status', {{
        cache: 'no-store'
      }});
      if (!res.ok) {{
        finished = true;
        clearInterval(timer);
        card.className = 'card state-warn';
        spinner.style.display = 'none';
        titleEl.textContent = '确认请求已失效';
        descEl.textContent = '未找到该待确认单据或已超时，请返回 Web 智能体重新发起连接。';
        countEl.textContent = '已失效';
        return;
      }}
      const data = await res.json();
      if (typeof data.expires_in === 'number') {{
        remaining = data.expires_in;
        countEl.textContent = remaining + 's';
      }}
      if (data.status === 'approved') {{
        finished = true;
        clearInterval(timer);
        card.className = 'card state-ok';
        spinner.style.display = 'none';
        titleEl.textContent = '本机已确认，已加入信任设备名单';
        descEl.textContent = '正在自动跳转回 Web 智能体完成接入，之后该设备再次连接将直接放行。';
        footEl.textContent = '跳转中…';
        countEl.textContent = '已信任';
        if (data.redirect_url) {{
          setTimeout(() => {{ window.location.href = data.redirect_url; }}, 350);
        }}
        return;
      }}
      if (data.status === 'denied') {{
        finished = true;
        clearInterval(timer);
        card.className = 'card state-bad';
        spinner.style.display = 'none';
        titleEl.textContent = '本机桌面端已拒绝连接';
        descEl.textContent = '你的电脑端 NekoPilot 拒绝了此次新设备接入请求。';
        footEl.textContent = '连接已拦截';
        countEl.textContent = '已拒绝';
        if (data.redirect_url) {{
          setTimeout(() => {{ window.location.href = data.redirect_url; }}, 1500);
        }}
        return;
      }}
      if (data.status === 'expired') {{
        finished = true;
        clearInterval(timer);
        card.className = 'card state-warn';
        spinner.style.display = 'none';
        titleEl.textContent = '等待本机确认超时';
        descEl.textContent = '未在规定时间内于电脑端点击确认，请重新发起授权。';
        footEl.textContent = '已超时';
        countEl.textContent = '0s';
        return;
      }}
    }} catch (e) {{
      // Transient network hiccup; keep polling
    }}
    setTimeout(poll, 1500);
  }}
  setTimeout(poll, 900);
</script>
</body>
</html>"""
