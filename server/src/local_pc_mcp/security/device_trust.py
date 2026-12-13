"""Device Trust & Local Desktop 2FA Approval Manager for NekoPilot (Device-ID Based)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import secrets
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from local_pc_mcp.config import AppConfig

_SAFE_DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{5,63}$")
_LEGACY_MCH_RE = re.compile(r"^MCH-([0-9A-Fa-f]{4})-([0-9A-Fa-f]{4})-([0-9A-Fa-f]{4})$")
_DEV_HEX_RE = re.compile(r"^dev_([0-9A-Fa-f]{8,24})$")


def extract_client_ip(headers: dict[str, str], peer_host: str = "") -> str:
    """Extract real remote IP behind Cloudflare / cpolar / reverse proxy headers."""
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
        self._trusted: dict[str, TrustedDevice] = {}
        self._pending_by_id: dict[str, PendingApproval] = {}
        self._pending_by_device: dict[str, str] = {}
        self._subscribers: set[
            tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]
        ] = set()
        self._sub_lock = threading.Lock()
        self._load_store()

    @property
    def enabled(self) -> bool:
        return self._cfg.enabled

    def _load_store(self) -> None:
        if not self._store_path.exists():
            return
        try:
            raw = json.loads(self._store_path.read_text(encoding="utf-8"))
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
                self._trusted[dev.device_key] = dev
            if migrated:
                self._persist_store()
        except Exception:
            pass

    def _persist_store(self) -> None:
        try:
            self._store_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "trusted_devices": [asdict(d) for d in self._trusted.values()],
            }
            self._store_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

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
            trusted = [asdict(d) for d in self._trusted.values()]
            trusted.sort(key=lambda x: x.get("last_seen_at", 0), reverse=True)
            return {
                "enabled": self.enabled,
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
