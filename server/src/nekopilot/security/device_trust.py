"""Device Trust & Local Desktop 2FA Approval Manager for NekoPilot (Device-ID Based)."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from nekopilot.config import AppConfig

_SAFE_DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{5,63}$")
_LEGACY_MCH_RE = re.compile(r"^MCH-([0-9A-Fa-f]{4})-([0-9A-Fa-f]{4})-([0-9A-Fa-f]{4})$")
_DEV_HEX_RE = re.compile(r"^dev_([0-9A-Fa-f]{8,24})$")
_DEVICE_PROOF_V2_RE = re.compile(
    r"^v2\.([A-Za-z0-9_:-]{6,64})\.([A-Za-z0-9._:-]{6,64})\.(\d{9,12})\.([0-9a-fA-F]{64})$"
)

DEVICE_PROOF_COOKIE_NAME = "nekopilot_device_proof"
DEVICE_PROOF_HEADER_NAME = "x-device-proof"
ENV_DEVICE_SIGNING_KEY = "NEKOPILOT_DEVICE_SIGNING_KEY"


def _is_trusted_proxy_peer(peer_host: str) -> bool:
    """Return True only if the direct TCP peer is a local loopback reverse-proxy (cpolar/cloudflared/frpc/nginx)."""
    cleaned = (peer_host or "").strip().split("%", 1)[0].lower()
    if not cleaned:
        return False
    if cleaned in ("localhost", "testclient"):
        return True
    try:
        ip_obj = ipaddress.ip_address(cleaned)
        if getattr(ip_obj, "ipv4_mapped", None) is not None:
            ip_obj = ip_obj.ipv4_mapped  # type: ignore[assignment]
        return bool(ip_obj.is_loopback)
    except ValueError:
        return False


def extract_client_ip(headers: dict[str, str], peer_host: str = "") -> str:
    """Extract real remote IP behind Cloudflare / cpolar / reverse proxy headers (only from trusted local/private peers)."""
    if _is_trusted_proxy_peer(peer_host):
        for h in ("cf-connecting-ip", "x-real-ip", "x-forwarded-for"):
            val = headers.get(h, "").strip()
            if val:
                return val.split(",")[0].strip()
    return peer_host or "unknown"


def summarize_user_agent(ua: str) -> str:
    """Produce a compact, stable browser/platform label from User-Agent."""
    low = ua.lower()
    browser = "Unknown Client"
    if "edg/" in low:
        browser = "Edge"
    elif "chrome/" in low and "safari/" in low:
        browser = "Chrome"
    elif "firefox/" in low:
        browser = "Firefox"
    elif "safari/" in low and "chrome/" not in low:
        browser = "Safari"
    elif "python" in low or "httpx" in low:
        browser = "Python Client"
    elif "curl" in low:
        browser = "curl"
    elif "node" in low or "undici" in low:
        browser = "Node Client"
    elif ua.strip():
        browser = ua.strip()[:36]

    os_name = ""
    if "windows" in low:
        os_name = "Windows"
    elif "mac os" in low or "macintosh" in low:
        os_name = "macOS"
    elif "android" in low:
        os_name = "Android"
    elif "iphone" in low or "ipad" in low:
        os_name = "iOS"
    elif "linux" in low:
        os_name = "Linux"

    return f"{browser} ({os_name})" if os_name else browser


def normalize_machine_id(raw: str | None) -> str:
    """Validate and normalize a presented device ID into canonical `dev_<12hex>` style when applicable.

    Backward-compatibly maps legacy `MCH-XXXX-XXXX-XXXX` codes to `dev_xxxxxxxxxxxx`.
    """
    if not raw:
        return ""
    cleaned = str(raw).strip()
    if not _SAFE_DEVICE_ID_RE.match(cleaned):
        return ""
    m_legacy = _LEGACY_MCH_RE.match(cleaned)
    if m_legacy:
        return f"dev_{(m_legacy.group(1) + m_legacy.group(2) + m_legacy.group(3)).lower()}"
    m_dev = _DEV_HEX_RE.match(cleaned)
    if m_dev:
        return f"dev_{m_dev.group(1).lower()}"
    return cleaned


def format_machine_code_from_seed(seed: str) -> str:
    """Deterministically format a readable 12-hex device ID matching `tok_xxxxxxxxxxxx`: `dev_xxxxxxxxxxxx`."""
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12].lower()
    return f"dev_{digest}"


def extract_machine_id_from_headers(headers: dict[str, str]) -> str:
    """Read an explicit device ID from X-Device-Id / X-Machine-Id / X-Client-Machine-Id headers."""
    for h in ("x-device-id", "x-machine-id", "x-client-machine-id"):
        cand = normalize_machine_id(headers.get(h, ""))
        if cand:
            return cand
    return ""


def extract_cookie_value(cookie_header: str, name: str) -> str:
    """Extract a single named cookie value from an HTTP Cookie header."""
    if not cookie_header or not name:
        return ""
    for part in cookie_header.split(";"):
        piece = part.strip()
        if not piece or "=" not in piece:
            continue
        k, v = piece.split("=", 1)
        if k.strip() == name:
            return v.strip().strip('"')
    return ""


def extract_device_proof_from_headers(headers: dict[str, str]) -> str:
    """Read a server-signed device proof from X-Device-Proof header or nekopilot_device_proof cookie."""
    hdr = str(headers.get(DEVICE_PROOF_HEADER_NAME, "") or "").strip()
    if hdr:
        return hdr
    cookie_hdr = str(headers.get("cookie", "") or "")
    return extract_cookie_value(cookie_hdr, DEVICE_PROOF_COOKIE_NAME)


def compute_unverified_claim_key(claimed_key: str, remote_ip: str, user_agent: str) -> str:
    """Isolate an unverified device_id claim so it can never impersonate a trusted device."""
    ua_short = summarize_user_agent(user_agent).lower()
    seed = f"unverified|{claimed_key}|{remote_ip.strip().lower()}|{ua_short}"
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]
    return f"dev_unv_{digest}"


def compute_machine_device_key(machine_id: str) -> str:
    """Compute the canonical Device Trust key derived strictly from the normalized device ID."""
    norm = normalize_machine_id(machine_id)
    if not norm:
        raise ValueError("machine_id must be a valid non-empty device identifier")
    digest = hashlib.sha256(f"machine|{norm.lower()}".encode("utf-8")).hexdigest()[:16]
    return f"dev_mch_{digest}"


def resolve_oauth_device_identity(
    *,
    client_name: str,
    redirect_uri: str,
    user_agent: str,
    machine_id: str = "",
) -> tuple[str, str, str]:
    """Resolve (device_key, device_id, source) for OAuth device trust.

    When a browser/client provides a persistent device ID (via cookie, localStorage fingerprint,
    or X-Device-Id/X-Machine-Id header), recognition is bound strictly to that device ID so all apps
    (Google, ChatGPT, etc.) on the same device share a single trusted entry even across IP changes.
    """
    norm = normalize_machine_id(machine_id)
    if norm:
        return compute_machine_device_key(norm), norm, "device_id"

    ua_short = summarize_user_agent(user_agent)
    host = urlparse(redirect_uri).netloc.lower()
    fallback_seed = f"oauth-fallback|{ua_short.lower()}|{host}|{client_name.strip().lower()}"
    derived_code = format_machine_code_from_seed(fallback_seed)
    return compute_machine_device_key(derived_code), derived_code, "derived_ua"


def resolve_bearer_device_identity(
    *,
    token_id: str,
    remote_ip: str,
    user_agent: str,
    machine_id: str = "",
) -> tuple[str, str, str]:
    """Resolve (device_key, device_id, source) for Bearer Token device trust."""
    norm = normalize_machine_id(machine_id)
    if norm:
        return compute_machine_device_key(norm), norm, "device_id"

    ua_short = summarize_user_agent(user_agent)
    fallback_seed = f"bearer-fallback|{token_id.strip().lower()}|{remote_ip.strip().lower()}|{ua_short.lower()}"
    derived_code = format_machine_code_from_seed(fallback_seed)
    return compute_machine_device_key(derived_code), derived_code, "derived_ip_ua"


def compute_oauth_device_key(
    client_name: str, redirect_uri: str, user_agent: str, machine_id: str = ""
) -> str:
    key, _, _ = resolve_oauth_device_identity(
        client_name=client_name,
        redirect_uri=redirect_uri,
        user_agent=user_agent,
        machine_id=machine_id,
    )
    return key


def compute_bearer_device_key(
    token_id: str, remote_ip: str, user_agent: str, machine_id: str = ""
) -> str:
    key, _, _ = resolve_bearer_device_identity(
        token_id=token_id,
        remote_ip=remote_ip,
        user_agent=user_agent,
        machine_id=machine_id,
    )
    return key


@dataclass
class TrustedDevice:
    device_key: str
    label: str
    auth_type: str  # "oauth" | "bearer"
    client_name: str
    remote_ip: str
    user_agent: str
    redirect_host: str = ""
    machine_id: str = ""  # Canonical device ID e.g. dev_d12440880370
    machine_id_source: str = ""  # "device_id" | "derived_ua" | "derived_ip_ua" | "legacy"
    alias: str = ""  # Optional user-defined nickname (e.g. "主力机-Edge")
    clients: list[str] = field(default_factory=list)
    approved_at: float = field(default_factory=time.time)
    last_seen_at: float = field(default_factory=time.time)
    credential_nonce: str = ""  # Per-device secret nonce for HMAC device proof (never exposed in admin API)
    proof_issued: bool = False  # True when device has been issued a cryptographic device proof

    def to_admin_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d.pop("credential_nonce", None)
        return d


@dataclass
class PendingApproval:
    approval_id: str
    device_key: str
    label: str
    auth_type: str  # "oauth" | "bearer"
    client_name: str
    remote_ip: str
    user_agent: str
    redirect_uri: str = ""
    machine_id: str = ""
    machine_id_source: str = ""
    requested_modules: list[str] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    expires_at: float = 0.0
    status: str = "pending"  # "pending" | "approved" | "denied" | "expired"
    # OAuth completion payload (never exposed to public status except redirect_url after approval)
    oauth_payload: dict[str, Any] = field(default_factory=dict)
    redirect_url: str = ""
    credential_nonce: str = field(default_factory=lambda: secrets.token_hex(16))

    def to_admin_dict(self) -> dict[str, Any]:
        return {
            "approval_id": self.approval_id,
            "device_key": self.device_key,
            "label": self.label,
            "auth_type": self.auth_type,
            "client_name": self.client_name,
            "remote_ip": self.remote_ip,
            "user_agent": self.user_agent,
            "redirect_uri": self.redirect_uri,
            "machine_id": self.machine_id,
            "machine_id_source": self.machine_id_source,
            "requested_modules": list(self.requested_modules),
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "status": self.status,
        }


class DeviceTrustManager:
    """Manages trusted devices (keyed by device ID) and pending local 2FA approval requests."""

    def __init__(self, config: AppConfig) -> None:
        self._cfg = config.auth.device_trust
        self._store_path: Path = config.resolved_device_trust_store_path()
        self._lock = threading.RLock()
        self._signing_key: str = os.environ.get(ENV_DEVICE_SIGNING_KEY, "").strip()
        self._trusted: dict[str, TrustedDevice] = {}
        self._pending_by_id: dict[str, PendingApproval] = {}
        self._pending_by_device: dict[str, str] = {}
        self._subscribers: set[
            tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]
        ] = set()
        self._sub_lock = threading.Lock()
        self._load_store()
        if not self._signing_key:
            self._signing_key = secrets.token_hex(32)
            self._persist_store()

    @property
    def enabled(self) -> bool:
        return self._cfg.enabled

    @property
    def require_device_signature(self) -> bool:
        return bool(getattr(self._cfg, "require_device_signature", True))

    @property
    def device_proof_ttl_sec(self) -> int:
        return max(300, int(getattr(self._cfg, "device_proof_ttl_sec", 2_592_000)))

    def _load_store(self) -> None:
        if not self._store_path.exists():
            return
        try:
            raw = json.loads(self._store_path.read_text(encoding="utf-8"))
            if not self._signing_key:
                stored_key = str(raw.get("device_signing_key", "") or "").strip()
                if len(stored_key) >= 32:
                    self._signing_key = stored_key
            valid_fields = set(TrustedDevice.__dataclass_fields__.keys())
            migrated = False
            for item in raw.get("trusted_devices", []):
                if not isinstance(item, dict):
                    continue
                filtered = {k: v for k, v in item.items() if k in valid_fields}
                dev = TrustedDevice(**filtered)
                if not dev.machine_id:
                    dev.machine_id = format_machine_code_from_seed(f"legacy|{dev.device_key}")
                    if not dev.machine_id_source:
                        dev.machine_id_source = "legacy"
                    migrated = True
                else:
                    norm_mid = normalize_machine_id(dev.machine_id)
                    if norm_mid and norm_mid != dev.machine_id:
                        dev.machine_id = norm_mid
                        migrated = True
                if dev.machine_id_source == "machine_code":
                    dev.machine_id_source = "device_id"
                    migrated = True
                if not dev.clients and dev.client_name:
                    dev.clients = [dev.client_name]
                if not dev.credential_nonce:
                    dev.credential_nonce = secrets.token_hex(16)
                    migrated = True
                self._trusted[dev.device_key] = dev
            if migrated:
                self._persist_store()
        except Exception:
            pass

    def _persist_store(self) -> None:
        try:
            self._store_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "device_signing_key": self._signing_key,
                "trusted_devices": [asdict(d) for d in self._trusted.values()],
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

    def _compute_proof_mac(self, device_key: str, machine_id: str, exp_unix: int, nonce: str) -> str:
        msg = f"v2|{device_key}|{machine_id.lower()}|{exp_unix}|{nonce}".encode("utf-8")
        return hmac.new(self._signing_key.encode("utf-8"), msg, hashlib.sha256).hexdigest()

    def _format_proof(
        self,
        device_key: str,
        machine_id: str,
        nonce: str,
        *,
        ttl_sec: int | None = None,
    ) -> str:
        if not device_key or not machine_id or not nonce or not self._signing_key:
            return ""
        ttl = self.device_proof_ttl_sec if ttl_sec is None else max(60, int(ttl_sec))
        exp_unix = int(time.time()) + ttl
        mac = self._compute_proof_mac(device_key, machine_id, exp_unix, nonce)
        return f"v2.{device_key}.{machine_id}.{exp_unix}.{mac}"

    @staticmethod
    def _parse_proof_v2(proof: str) -> tuple[str, str, int, str] | None:
        raw = str(proof or "").strip()
        if not raw:
            return None
        m = _DEVICE_PROOF_V2_RE.match(raw)
        if not m:
            return None
        try:
            exp_unix = int(m.group(3))
        except ValueError:
            return None
        return m.group(1), m.group(2), exp_unix, m.group(4).lower()

    def should_refresh_proof(self, proof: str) -> bool:
        """Return True if a valid v2 signed device credential has passed half its TTL (sliding renewal)."""
        parsed = self._parse_proof_v2(proof)
        if parsed is None:
            return True
        _, _, exp_unix, _ = parsed
        remaining = exp_unix - time.time()
        return remaining < (self.device_proof_ttl_sec * 0.5)

    def issue_proof_for_pending(self, approval_id: str) -> str:
        """Issue a time-bounded signed device credential bound to a pending approval."""
        with self._lock:
            req = self._pending_by_id.get(approval_id)
            if req is None:
                return ""
            if not req.credential_nonce:
                req.credential_nonce = secrets.token_hex(16)
            return self._format_proof(req.device_key, req.machine_id, req.credential_nonce)

    def verify_pending_status_proof(self, approval_id: str, proof: str) -> bool:
        """Verify that a caller polling /oauth/pending/{approval_id}/status owns the initiating device proof."""
        if not approval_id or not proof:
            return False
        parsed = self._parse_proof_v2(proof)
        if parsed is None:
            return False
        dk, mid, exp_unix, presented_mac = parsed
        if exp_unix <= time.time():
            return False
        with self._lock:
            self._prune_expired_locked()
            req = self._pending_by_id.get(approval_id)
            if req is None or not req.credential_nonce:
                return False
            if req.device_key != dk or req.machine_id.lower() != mid.lower():
                return False
            expected_mac = self._compute_proof_mac(
                req.device_key, req.machine_id, exp_unix, req.credential_nonce
            )
            return hmac.compare_digest(expected_mac, presented_mac)

    def issue_proof_for_trusted(self, device_key: str, *, ttl_sec: int | None = None) -> str:
        """Issue (or slide-renew) a time-bounded HMAC-SHA256 signed device credential."""
        with self._lock:
            dev = self._trusted.get(device_key)
            if dev is None:
                return ""
            changed = False
            if not dev.credential_nonce:
                dev.credential_nonce = secrets.token_hex(16)
                changed = True
            if not dev.proof_issued:
                dev.proof_issued = True
                changed = True
            if changed:
                self._persist_store()
            return self._format_proof(
                dev.device_key,
                dev.machine_id,
                dev.credential_nonce,
                ttl_sec=ttl_sec,
            )

    def verify_device_proof(self, proof: str) -> TrustedDevice | None:
        """Verify a time-bounded server-signed device credential (MAC + expiry + trusted store)."""
        parsed = self._parse_proof_v2(proof)
        if parsed is None:
            return None
        dk, mid, exp_unix, presented_mac = parsed
        now = time.time()
        if exp_unix <= now:
            return None
        with self._lock:
            dev = self._trusted.get(dk)
            if dev is None or not dev.credential_nonce:
                return None
            if dev.machine_id.lower() != mid.lower():
                return None
            expected_mac = self._compute_proof_mac(
                dev.device_key, dev.machine_id, exp_unix, dev.credential_nonce
            )
            if not hmac.compare_digest(expected_mac, presented_mac):
                return None
            dev.last_seen_at = now
            return dev

    def _match_pending_proof_locked(self, proof: str) -> PendingApproval | None:
        parsed = self._parse_proof_v2(proof)
        if parsed is None:
            return None
        dk, mid, exp_unix, presented_mac = parsed
        if exp_unix <= time.time():
            return None
        self._prune_expired_locked()
        apr_id = self._pending_by_device.get(dk)
        if not apr_id:
            return None
        req = self._pending_by_id.get(apr_id)
        if req is None or req.status != "pending" or not req.credential_nonce:
            return None
        if req.machine_id.lower() != mid.lower():
            return None
        expected_mac = self._compute_proof_mac(
            req.device_key, req.machine_id, exp_unix, req.credential_nonce
        )
        if not hmac.compare_digest(expected_mac, presented_mac):
            return None
        return req

    def authenticate_incoming_device(
        self,
        *,
        device_key: str,
        machine_id: str,
        machine_id_source: str,
        presented_proof: str = "",
        remote_ip: str = "",
        user_agent: str = "",
    ) -> tuple[str, str, str, bool, bool]:
        """Verify incoming device identity with cryptographic proof enforcement.

        Returns `(effective_device_key, effective_machine_id, effective_source, is_trusted, spoof_blocked)`.
        - If a valid server-signed `presented_proof` is supplied, the device is trusted immediately
          regardless of IP changes or headers.
        - If `presented_proof` matches an active pending approval, it maps cleanly back to that
          pending device so retries before approval deduplicate cleanly.
        - If a client claims an existing trusted device's plain ID (or OAuth UA identity) without
          a valid signed proof while `require_device_signature` is enabled and the trusted device
          already holds an issued proof, impersonation is blocked and routed to an isolated
          unverified device_key requiring fresh local 2FA approval.
        """
        if not self.enabled:
            return device_key, machine_id, machine_id_source, True, False

        cleaned_proof = str(presented_proof or "").strip()
        if cleaned_proof:
            verified_dev = self.verify_device_proof(cleaned_proof)
            if verified_dev is not None:
                return (
                    verified_dev.device_key,
                    verified_dev.machine_id,
                    "signed_proof",
                    True,
                    False,
                )
            with self._lock:
                pending_req = self._match_pending_proof_locked(cleaned_proof)
                if pending_req is not None:
                    return (
                        pending_req.device_key,
                        pending_req.machine_id,
                        pending_req.machine_id_source,
                        False,
                        False,
                    )

        candidate_key = self.resolve_trusted_key(device_key, machine_id)
        with self._lock:
            dev = self._trusted.get(candidate_key)
            if dev is None:
                # If a bogus proof was supplied for an unknown device, isolate it as unverified
                if cleaned_proof:
                    iso_key = compute_unverified_claim_key(candidate_key, remote_ip, user_agent)
                    return iso_key, machine_id, "unverified_claim", False, True
                return candidate_key, machine_id, machine_id_source, False, False

            # Candidate matches an existing trusted device, but no valid cryptographic proof was verified.
            must_verify_proof = self.require_device_signature and (
                bool(cleaned_proof)
                or (
                    dev.proof_issued
                    and bool(dev.credential_nonce)
                    and machine_id_source in ("device_id", "machine_code", "derived_ua", "derived_ip_ua")
                )
            )
            if must_verify_proof:
                iso_key = compute_unverified_claim_key(candidate_key, remote_ip, user_agent)
                return iso_key, machine_id, "unverified_claim", False, True

            dev.last_seen_at = time.time()
            return dev.device_key, dev.machine_id, machine_id_source, True, False

    def _prune_expired_locked(self) -> None:
        now = time.time()
        for req in list(self._pending_by_id.values()):
            if req.status == "pending" and req.expires_at <= now:
                req.status = "expired"
                if self._pending_by_device.get(req.device_key) == req.approval_id:
                    self._pending_by_device.pop(req.device_key, None)
            elif req.status != "pending" and (now - req.created_at) > 900:
                self._pending_by_id.pop(req.approval_id, None)

    def resolve_trusted_key(self, device_key: str, machine_id: str = "") -> str:
        """Resolve an incoming (device_key, machine_id) to an existing stored trusted device_key if matched.

        Ensures seamless migration when legacy `MCH-XXXX-XXXX-XXXX` records are normalized to `dev_xxxxxxxxxxxx`
        without invalidating previously approved devices or existing OAuth tokens.
        """
        norm_mid = normalize_machine_id(machine_id)
        with self._lock:
            if device_key and device_key in self._trusted:
                return device_key
            if norm_mid:
                for k, dev in self._trusted.items():
                    if dev.machine_id and dev.machine_id.lower() == norm_mid.lower():
                        return k
        return device_key

    def get_device(self, device_key: str) -> TrustedDevice | None:
        if not device_key:
            return None
        with self._lock:
            return self._trusted.get(device_key)

    def is_trusted(self, device_key: str) -> bool:
        if not self.enabled:
            return True
        if not device_key:
            return False
        with self._lock:
            dev = self._trusted.get(device_key)
            if dev is None:
                return False
            dev.last_seen_at = time.time()
            return True

    def touch_trusted(
        self,
        device_key: str,
        *,
        remote_ip: str = "",
        client_name: str = "",
        redirect_host: str = "",
    ) -> None:
        """Update last_seen_at, latest IP, and associated client list for an already-trusted device."""
        if not device_key:
            return
        changed = False
        with self._lock:
            dev = self._trusted.get(device_key)
            if dev is None:
                return
            dev.last_seen_at = time.time()
            ip_clean = remote_ip.strip()
            if ip_clean and ip_clean.lower() != "unknown" and dev.remote_ip != ip_clean:
                dev.remote_ip = ip_clean
                changed = True
            cname = client_name.strip()
            if cname and cname not in dev.clients:
                dev.clients.append(cname)
                changed = True
            rhost = redirect_host.strip().lower()
            if rhost and not dev.redirect_host:
                dev.redirect_host = rhost
                changed = True
            if changed:
                self._persist_store()

    def rename_trusted_device(self, device_key: str, alias: str) -> TrustedDevice | None:
        """Set or clear a user-defined display nickname for a trusted device."""
        cleaned = re.sub(r"[\r\n\t]+", " ", str(alias or "")).strip()[:48]
        with self._lock:
            dev = self._trusted.get(device_key)
            if dev is None:
                return None
            dev.alias = cleaned
            self._persist_store()
        self._broadcast({"action": "renamed_trusted", "device_key": device_key, "alias": cleaned})
        return dev

    def create_or_get_pending(
        self,
        *,
        device_key: str,
        auth_type: str,
        client_name: str,
        remote_ip: str,
        user_agent: str,
        redirect_uri: str = "",
        machine_id: str = "",
        machine_id_source: str = "",
        requested_modules: list[str] | None = None,
        oauth_payload: dict[str, Any] | None = None,
    ) -> tuple[PendingApproval, bool]:
        """Create a pending local approval (or reuse an existing live pending bearer request).

        Returns (PendingApproval, created_new).
        """
        now = time.time()
        ua_short = summarize_user_agent(user_agent)
        norm_mid = normalize_machine_id(machine_id) or format_machine_code_from_seed(
            f"pending|{device_key}"
        )
        label = f"{ua_short} · {client_name}" if auth_type == "oauth" else f"{client_name} · {ua_short}"

        with self._lock:
            self._prune_expired_locked()
            # For Bearer requests, deduplicate active pending prompts for the same device
            if auth_type == "bearer":
                existing_id = self._pending_by_device.get(device_key)
                if existing_id and existing_id in self._pending_by_id:
                    existing = self._pending_by_id[existing_id]
                    if existing.status == "pending" and existing.expires_at > now:
                        return existing, False

            approval_id = f"apr_{secrets.token_urlsafe(12)}"
            req = PendingApproval(
                approval_id=approval_id,
                device_key=device_key,
                label=label,
                auth_type=auth_type,
                client_name=client_name,
                remote_ip=remote_ip,
                user_agent=ua_short,
                redirect_uri=redirect_uri,
                machine_id=norm_mid,
                machine_id_source=machine_id_source or "device_id",
                requested_modules=list(requested_modules or []),
                created_at=now,
                expires_at=now + self._cfg.approval_timeout_sec,
                status="pending",
                oauth_payload=dict(oauth_payload or {}),
            )
            self._pending_by_id[approval_id] = req
            self._pending_by_device[device_key] = approval_id

        self._broadcast({"action": "new_pending", "approval": req.to_admin_dict()})
        return req, True

    def get_pending(self, approval_id: str) -> PendingApproval | None:
        with self._lock:
            self._prune_expired_locked()
            return self._pending_by_id.get(approval_id)

    def approve_pending(
        self,
        approval_id: str,
        *,
        oauth_code_builder: Any = None,
    ) -> PendingApproval | None:
        with self._lock:
            self._prune_expired_locked()
            req = self._pending_by_id.get(approval_id)
            if req is None or req.status != "pending":
                return None

            req.status = "approved"
            self._pending_by_device.pop(req.device_key, None)

            redirect_host = urlparse(req.redirect_uri).netloc.lower() if req.redirect_uri else ""
            existing = self._trusted.get(req.device_key)
            clients = list(existing.clients) if existing else []
            if req.client_name and req.client_name not in clients:
                clients.append(req.client_name)

            dev = TrustedDevice(
                device_key=req.device_key,
                label=req.user_agent or req.label,
                auth_type=req.auth_type,
                client_name=req.client_name,
                remote_ip=req.remote_ip,
                user_agent=req.user_agent,
                redirect_host=redirect_host,
                machine_id=req.machine_id,
                machine_id_source=req.machine_id_source,
                alias=existing.alias if existing else "",
                clients=clients,
                approved_at=existing.approved_at if existing else time.time(),
                last_seen_at=time.time(),
                credential_nonce=req.credential_nonce or secrets.token_hex(16),
                proof_issued=True,
            )
            self._trusted[dev.device_key] = dev
            self._persist_store()

            if req.auth_type == "oauth" and oauth_code_builder is not None and req.oauth_payload:
                req.redirect_url = oauth_code_builder(req)

        self._broadcast({"action": "resolved", "approval": req.to_admin_dict()})
        return req

    def deny_pending(self, approval_id: str, *, deny_url_builder: Any = None) -> PendingApproval | None:
        with self._lock:
            self._prune_expired_locked()
            req = self._pending_by_id.get(approval_id)
            if req is None or req.status != "pending":
                return None
            req.status = "denied"
            self._pending_by_device.pop(req.device_key, None)
            if req.auth_type == "oauth" and deny_url_builder is not None:
                req.redirect_url = deny_url_builder(req)

        self._broadcast({"action": "resolved", "approval": req.to_admin_dict()})
        return req

    def remove_trusted_device(self, device_key: str) -> bool:
        with self._lock:
            removed = self._trusted.pop(device_key, None) is not None
            if removed:
                self._persist_store()
        if removed:
            self._broadcast({"action": "removed_trusted", "device_key": device_key})
        return removed

    def snapshot_admin_state(self) -> dict[str, Any]:
        with self._lock:
            self._prune_expired_locked()
            pending = [
                r.to_admin_dict()
                for r in self._pending_by_id.values()
                if r.status == "pending"
            ]
            trusted = [d.to_admin_dict() for d in self._trusted.values()]
            trusted.sort(key=lambda x: x.get("last_seen_at", 0), reverse=True)
            return {
                "enabled": self.enabled,
                "require_device_signature": self.require_device_signature,
                "approval_timeout_sec": self._cfg.approval_timeout_sec,
                "pending": pending,
                "trusted": trusted,
            }

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        loop = asyncio.get_running_loop()
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
        with self._sub_lock:
            self._subscribers.add((loop, q))
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        with self._sub_lock:
            to_drop = [s for s in self._subscribers if s[1] is q]
            for s in to_drop:
                self._subscribers.discard(s)

    def _broadcast(self, event: dict[str, Any]) -> None:
        with self._sub_lock:
            subs = list(self._subscribers)
        for loop, q in subs:
            if loop.is_closed():
                continue
            try:
                loop.call_soon_threadsafe(_safe_put, q, event)
            except Exception:
                pass


def _safe_put(q: asyncio.Queue[Any], item: Any) -> None:
    if q.full():
        try:
            q.get_nowait()
        except asyncio.QueueEmpty:
            pass
    try:
        q.put_nowait(item)
    except asyncio.QueueFull:
        pass
