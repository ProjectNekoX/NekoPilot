"""Shared runtime state between MCP Data Plane and Local Admin Control Plane."""

from __future__ import annotations

import asyncio
import ctypes
import ipaddress
import logging
import os
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import psutil

from nekopilot.config import AppConfig
from nekopilot.security.audit import AuditLogger
from nekopilot.security.automation import AutomationExecutionGuard
from nekopilot.security.change_tracker import ChangeTracker
from nekopilot.security.device_trust import DeviceTrustManager
from nekopilot.security.oauth import OAuthManager

logger = logging.getLogger("nekopilot.runtime")

# Dedicated exit code recognized by Desktop Supervisor to seamlessly relaunch the engine
RESTART_EXIT_CODE = 75

_LOCAL_IPS_CACHE_LOCK = threading.Lock()
_LOCAL_IPS_CACHE: tuple[float, set[str]] = (0.0, set())


def _get_local_interface_ips() -> set[str]:
    """Return normalized IP addresses currently assigned to this host's network interfaces (cached 30s)."""
    global _LOCAL_IPS_CACHE
    now = time.monotonic()
    with _LOCAL_IPS_CACHE_LOCK:
        ts, cached = _LOCAL_IPS_CACHE
        if cached and (now - ts) < 30.0:
            return cached
    ips: set[str] = {"127.0.0.1", "::1"}
    try:
        for addrs in psutil.net_if_addrs().values():
            for addr in addrs:
                raw = str(getattr(addr, "address", "") or "").strip()
                if not raw:
                    continue
                # Strip IPv6 zone index (e.g. fe80::1%12)
                raw = raw.split("%", 1)[0]
                try:
                    ips.add(str(ipaddress.ip_address(raw)))
                except ValueError:
                    continue
    except Exception:
        pass
    with _LOCAL_IPS_CACHE_LOCK:
        _LOCAL_IPS_CACHE = (now, ips)
    return ips


def classify_local_ip(ip_str: str) -> tuple[bool, str]:
    """Classify whether an IP belongs to this local machine.

    Returns (is_local, local_kind) where local_kind is 'loopback' | 'local_interface' | ''.
    """
    cleaned = (ip_str or "").strip().split("%", 1)[0]
    if not cleaned:
        return False, ""
    if cleaned.lower() == "localhost":
        return True, "loopback"
    try:
        ip_obj = ipaddress.ip_address(cleaned)
    except ValueError:
        return False, ""
    if getattr(ip_obj, "ipv4_mapped", None) is not None:
        ip_obj = ip_obj.ipv4_mapped  # type: ignore[assignment]
    if ip_obj.is_loopback:
        return True, "loopback"
    if str(ip_obj) in _get_local_interface_ips():
        return True, "local_interface"
    return False, ""


def classify_ip_subnet(ip_str: str) -> str:
    """Group an IP address into a compact /24 (IPv4) or /48 (IPv6) subnet label."""
    cleaned = (ip_str or "").strip().split("%", 1)[0]
    if not cleaned:
        return ""
    try:
        ip_obj = ipaddress.ip_address(cleaned)
    except ValueError:
        return cleaned
    if getattr(ip_obj, "ipv4_mapped", None) is not None:
        ip_obj = ip_obj.ipv4_mapped  # type: ignore[assignment]
    if ip_obj.is_loopback:
        return str(ip_obj)
    if ip_obj.version == 4:
        parts = str(ip_obj).split(".")
        return f"{parts[0]}.{parts[1]}.{parts[2]}.*"
    net = ipaddress.ip_network(f"{ip_obj}/48", strict=False)
    return str(net)


def _format_caller_label(client_id: str) -> str:
    cid = (client_id or "").strip()
    if not cid or cid == "anonymous":
        return "未认证"
    if cid == "oauth-web":
        return "OAuth 授权页"
    if cid.startswith("oauth:"):
        return cid[6:] or "OAuth"
    return cid


def is_process_elevated() -> bool:
    """Return True if the current process holds administrator/root privileges."""
    if os.name == "nt":
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False
    geteuid = getattr(os, "geteuid", None)
    return bool(geteuid is not None and geteuid() == 0)


@dataclass
class ManagedProcess:
    pid: int
    create_time: float
    app_alias: str
    executable: str
    launched_at: float = field(default_factory=time.time)


class RuntimeState:
    """Holds live server state, lockdown flag, active subprocesses, and stats."""

    def __init__(self, config: AppConfig, config_path: Path | None = None) -> None:
        self.config = config
        self.config_path = config_path
        self.cache_dir = config.resolved_cache_dir()
        self.tmp_dir = self.cache_dir / "tmp"
        self.tmp_dir.mkdir(parents=True, exist_ok=True)
        # Keep Python runtime & library temp/cache files under project root .cache instead of C:
        os.environ["TEMP"] = str(self.tmp_dir)
        os.environ["TMP"] = str(self.tmp_dir)
        os.environ["XDG_CACHE_HOME"] = str(self.cache_dir)
        tempfile.tempdir = str(self.tmp_dir)
        self.audit = AuditLogger(config.resolved_audit_log_path())
        self.changes = ChangeTracker(self.cache_dir / "snapshots", self.cache_dir)
        self.oauth = OAuthManager(config)
        self.device_trust = DeviceTrustManager(config)
        self.started_at = time.time()

        self._lock = threading.RLock()
        self._locked_down = False
        self._lockdown_reason: str = ""
        self._lockdown_at: float | None = None

        self._active_requests = 0
        self._total_allowed = 0
        self._total_denied = 0
        self._in_flight_tools: dict[str, dict[str, Any]] = {}

        # Active terminal subprocesses & Job Objects for instant panic termination
        self._active_subprocesses: set[subprocess.Popen[Any]] = set()
        self._active_job_handles: set[Any] = set()

        # Processes explicitly launched via sys_launch_app (PID -> ManagedProcess)
        self._managed_processes: dict[int, ManagedProcess] = {}

        # Optional dynamic host additions (e.g. cloudflare quick tunnel hostname)
        self._dynamic_allowed_hosts: set[str] = set()

        # Passively observed external public base URLs from incoming requests (url -> metadata)
        self._observed_public_urls: dict[str, dict[str, Any]] = {}

        # Controlled graceful engine restart & shutdown broadcast state
        self._restart_requested = False
        self._restart_reason: str = ""
        self._on_restart_request: Callable[[], None] | None = None
        self._shutting_down = False
        self._shutdown_waiters: set[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = set()

        # Async semaphore rebuilt when config reloads
        self.concurrency_semaphore = asyncio.Semaphore(config.server.max_concurrency)

        # M0 automation safety facade: task cancellation, held input state tracking, and exclusive desktop input lock
        self.automation = AutomationExecutionGuard(is_locked_fn=lambda: self.is_locked_down)

        # M2 deterministic workflow task manager, GUI Agent 1.0, & Game Automation 1.0 runtimes (lazy)
        self._task_manager: Any = None
        self._agent_runtime: Any = None
        self._game_runtime: Any = None
        self._game_addons: Any = None

        from nekopilot.modules.game.addons import sync_addon_flags_from_config
        from nekopilot.security.auth import register_active_auth_config

        register_active_auth_config(config.auth)
        sync_addon_flags_from_config(config)

    @property
    def task_manager(self) -> Any:
        with self._lock:
            if self._task_manager is None:
                from nekopilot.modules.agent.task_manager import TaskManager

                self._task_manager = TaskManager(self)
            return self._task_manager

    @property
    def agent_runtime(self) -> Any:
        with self._lock:
            if self._agent_runtime is None:
                from nekopilot.modules.agent.runtime import AgentRuntime

                self._agent_runtime = AgentRuntime(self)
            return self._agent_runtime

    @property
    def game_runtime(self) -> Any:
        with self._lock:
            if self._game_runtime is None:
                from nekopilot.modules.game.runtime import GameRuntime

                self._game_runtime = GameRuntime(self)
            return self._game_runtime

    @property
    def game_addons(self) -> Any:
        with self._lock:
            if self._game_addons is None:
                from nekopilot.modules.game.addons import GameAddonManager

                self._game_addons = GameAddonManager(self)
            return self._game_addons

    @property
    def is_locked_down(self) -> bool:
        with self._lock:
            return self._locked_down

    @property
    def restart_requested(self) -> bool:
        with self._lock:
            return self._restart_requested

    @property
    def is_shutting_down(self) -> bool:
        with self._lock:
            return self._shutting_down

    @property
    def active_requests(self) -> int:
        with self._lock:
            return self._active_requests

    def register_shutdown_event(self) -> asyncio.Event:
        """Create an asyncio.Event that fires as soon as engine shutdown/restart begins."""
        loop = asyncio.get_running_loop()
        ev = asyncio.Event()
        with self._lock:
            if self._shutting_down:
                ev.set()
            else:
                self._shutdown_waiters.add((loop, ev))
        return ev

    def unregister_shutdown_event(self, ev: asyncio.Event) -> None:
        with self._lock:
            self._shutdown_waiters = {
                pair for pair in self._shutdown_waiters if pair[1] is not ev
            }

    def notify_shutting_down(self) -> None:
        """Signal all long-lived streaming connections (e.g. Admin SSE) to close cleanly."""
        with self._lock:
            self._shutting_down = True
            waiters = list(self._shutdown_waiters)
        for loop, ev in waiters:
            try:
                if not loop.is_closed():
                    loop.call_soon_threadsafe(ev.set)
            except Exception:
                pass

    def set_restart_callback(self, callback: Callable[[], None] | None) -> None:
        with self._lock:
            self._on_restart_request = callback

    def request_engine_restart(self, reason: str = "") -> dict[str, Any]:
        with self._lock:
            already = self._restart_requested
            self._restart_requested = True
            self._restart_reason = reason.strip()
            cb = self._on_restart_request
        if not already and cb is not None:
            try:
                cb()
            except Exception as exc:
                logger.warning("Failed to trigger engine restart callback: %s", exc)
        return {
            "restarting": True,
            "already_scheduled": already,
            "exit_code": RESTART_EXIT_CODE,
            "reason": reason.strip(),
        }

    def trigger_panic(self, reason: str = "Triggered by user panic switch") -> dict[str, Any]:
        """Engage lockdown immediately and kill all active terminal processes."""
        killed_pids: list[int] = []
        with self._lock:
            self._locked_down = True
            self._lockdown_reason = reason
            self._lockdown_at = time.time()
            procs = list(self._active_subprocesses)
            jobs = list(self._active_job_handles)

        # Immediately cancel all active automation tasks and release any tracked held keys/mouse buttons
        auto_summary = self.automation.on_panic(reason)

        # Hide visual screen aura & terminate Windows Job Objects
        try:
            from nekopilot.modules.gui_indicator import hide_gui_control_indicator

            hide_gui_control_indicator()
        except Exception:
            pass
        if os.name == "nt":
            try:
                import win32job  # type: ignore

                for hjob in jobs:
                    try:
                        win32job.TerminateJobObject(hjob, 1)
                    except Exception:
                        pass
            except ImportError:
                pass

        # Terminate any tracked Popen instances and their child process trees (fallback when Job Object was unavailable)
        for proc in procs:
            try:
                if proc.poll() is None:
                    try:
                        parent = psutil.Process(proc.pid)
                        for child in reversed(parent.children(recursive=True)):
                            try:
                                child.kill()
                            except Exception:
                                pass
                    except Exception:
                        pass
                    proc.kill()
                    killed_pids.append(proc.pid)
            except Exception:
                pass

        self.audit.record_sync(
            client_id="admin",
            module="security",
            tool="panic_lockdown",
            args={"reason": reason},
            decision="DENY",
            status="LOCKED",
            duration_ms=0.0,
            message=(
                f"Panic lockdown engaged. Killed {len(killed_pids)} active subprocess(es), "
                f"cancelled {len(auto_summary['cancelled_tasks'])} automation task(s), "
                f"released {len(auto_summary['released_keys'])} key(s) & "
                f"{len(auto_summary['released_mouse_buttons'])} mouse button(s)."
            ),
        )
        return {
            "locked_down": True,
            "reason": reason,
            "killed_pids": killed_pids,
            "cancelled_tasks": auto_summary["cancelled_tasks"],
            "released_keys": auto_summary["released_keys"],
            "released_mouse_buttons": auto_summary["released_mouse_buttons"],
        }

    def resume_from_panic(self) -> dict[str, Any]:
        with self._lock:
            self._locked_down = False
            self._lockdown_reason = ""
            self._lockdown_at = None

        self.audit.record_sync(
            client_id="admin",
            module="security",
            tool="panic_resume",
            args={},
            decision="ALLOW",
            status="RESUMED",
            duration_ms=0.0,
            message="Server resumed from panic lockdown.",
        )
        return {"locked_down": False}

    def register_subprocess(
        self, proc: subprocess.Popen[Any], job_handle: Any = None
    ) -> None:
        with self._lock:
            self._active_subprocesses.add(proc)
            if job_handle is not None:
                self._active_job_handles.add(job_handle)

    def unregister_subprocess(
        self, proc: subprocess.Popen[Any], job_handle: Any = None
    ) -> None:
        with self._lock:
            self._active_subprocesses.discard(proc)
            if job_handle is not None:
                self._active_job_handles.discard(job_handle)

    def track_managed_process(self, pid: int, app_alias: str, executable: str) -> ManagedProcess:
        create_time = time.time()
        try:
            create_time = psutil.Process(pid).create_time()
        except Exception:
            pass
        mp = ManagedProcess(
            pid=pid,
            create_time=create_time,
            app_alias=app_alias,
            executable=executable,
        )
        with self._lock:
            self._managed_processes[pid] = mp
        return mp

    def get_managed_process(self, pid: int) -> ManagedProcess | None:
        with self._lock:
            mp = self._managed_processes.get(pid)
        if mp is None:
            return None
        try:
            proc = psutil.Process(pid)
            if abs(proc.create_time() - mp.create_time) > 2.0:
                # PID was recycled by the OS — no longer ours!
                with self._lock:
                    self._managed_processes.pop(pid, None)
                return None
            return mp
        except psutil.NoSuchProcess:
            with self._lock:
                self._managed_processes.pop(pid, None)
            return None
        except psutil.AccessDenied:
            # Elevated process still exists; cannot inspect create_time from non-admin engine
            return mp

    def list_managed_pids(self) -> set[int]:
        with self._lock:
            pids = list(self._managed_processes.keys())
        alive: set[int] = set()
        for pid in pids:
            if self.get_managed_process(pid) is not None:
                alive.add(pid)
        return alive

    def add_dynamic_host(self, host: str) -> None:
        cleaned = host.strip().lower()
        if cleaned:
            with self._lock:
                self._dynamic_allowed_hosts.add(cleaned)

    def record_observed_public_url(
        self,
        base_url: str,
        *,
        host: str = "",
        source: str = "request_header",
        client_ip: str = "",
        client_id: str = "",
        authenticated: bool = False,
    ) -> None:
        cleaned = base_url.strip().rstrip("/")
        if not cleaned or not (cleaned.startswith("https://") or cleaned.startswith("http://")):
            return
        host_clean = host.strip().lower()
        if not host_clean or host_clean in ("127.0.0.1", "localhost", "::1"):
            return
        ip_clean = client_ip.strip()
        if ip_clean.lower() in ("", "unknown"):
            ip_clean = ""
        ip_is_local, ip_local_kind = classify_local_ip(ip_clean) if ip_clean else (False, "")
        subnet = classify_ip_subnet(ip_clean) if ip_clean else ""
        caller_key = (client_id or "").strip() or "anonymous"
        caller_label = _format_caller_label(caller_key)
        is_unauth = (not authenticated) and caller_key == "anonymous"
        now = time.time()

        with self._lock:
            existing = self._observed_public_urls.get(cleaned)
            if existing is None:
                existing = {
                    "url": cleaned,
                    "host": host_clean,
                    "source": source,
                    "first_seen_at": now,
                    "last_seen_at": now,
                    "hits": 0,
                    "last_client_ip": "",
                    "last_client_ip_is_local": False,
                    "last_client_ip_local_kind": "",
                    "_ip_map": {},
                    "_client_map": {},
                }
                self._observed_public_urls[cleaned] = existing
                if len(self._observed_public_urls) > 16:
                    oldest_key = min(
                        self._observed_public_urls,
                        key=lambda k: float(self._observed_public_urls[k].get("last_seen_at", 0.0)),
                    )
                    self._observed_public_urls.pop(oldest_key, None)

            existing["last_seen_at"] = now
            existing["hits"] = int(existing.get("hits", 0)) + 1
            if source == "host_header":
                existing["source"] = source

            ip_map: dict[str, dict[str, Any]] = existing.setdefault("_ip_map", {})
            if ip_clean:
                existing["last_client_ip"] = ip_clean
                existing["last_client_ip_is_local"] = ip_is_local
                existing["last_client_ip_local_kind"] = ip_local_kind
                rec = ip_map.get(ip_clean)
                if rec is None:
                    rec = {
                        "ip": ip_clean,
                        "is_local": ip_is_local,
                        "local_kind": ip_local_kind,
                        "subnet": subnet,
                        "hits": 0,
                        "last_seen_at": now,
                        "clients": [],
                        "authenticated": False,
                    }
                    ip_map[ip_clean] = rec
                rec["hits"] = int(rec.get("hits", 0)) + 1
                rec["last_seen_at"] = now
                rec["_seq"] = existing["hits"]
                if authenticated:
                    rec["authenticated"] = True
                if caller_label not in rec["clients"]:
                    rec["clients"].append(caller_label)
                if len(ip_map) > 40:
                    oldest_ip = min(
                        ip_map,
                        key=lambda k: float(ip_map[k].get("last_seen_at", 0.0)),
                    )
                    ip_map.pop(oldest_ip, None)

            client_map: dict[str, dict[str, Any]] = existing.setdefault("_client_map", {})
            c_rec = client_map.get(caller_key)
            if c_rec is None:
                c_rec = {
                    "client_id": caller_key,
                    "label": caller_label,
                    "hits": 0,
                    "ips": set(),
                    "last_seen_at": now,
                    "authenticated": not is_unauth,
                    "has_local_ip": False,
                }
                client_map[caller_key] = c_rec
            c_rec["hits"] = int(c_rec.get("hits", 0)) + 1
            c_rec["last_seen_at"] = now
            if not is_unauth:
                c_rec["authenticated"] = True
            if ip_clean:
                c_rec["ips"].add(ip_clean)
                if ip_is_local:
                    c_rec["has_local_ip"] = True

    def list_observed_public_urls(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        with self._lock:
            for v in self._observed_public_urls.values():
                ip_map: dict[str, dict[str, Any]] = v.get("_ip_map") or {}
                ip_records_raw = sorted(
                    ip_map.values(),
                    key=lambda r: (float(r.get("last_seen_at", 0.0)), int(r.get("_seq", 0))),
                    reverse=True,
                )
                ip_records = [
                    {
                        "ip": r["ip"],
                        "is_local": bool(r["is_local"]),
                        "local_kind": str(r.get("local_kind") or ""),
                        "subnet": str(r.get("subnet") or ""),
                        "hits": int(r.get("hits", 1)),
                        "last_seen_at": float(r.get("last_seen_at", 0.0)),
                        "clients": list(r.get("clients") or []),
                        "authenticated": bool(r.get("authenticated", False)),
                    }
                    for r in ip_records_raw
                ]
                client_map: dict[str, dict[str, Any]] = v.get("_client_map") or {}
                client_summaries = sorted(
                    (
                        {
                            "client_id": c["client_id"],
                            "label": c["label"],
                            "hits": int(c.get("hits", 0)),
                            "unique_ips": len(c.get("ips") or ()),
                            "last_seen_at": float(c.get("last_seen_at", 0.0)),
                            "authenticated": bool(c.get("authenticated", False)),
                            "has_local_ip": bool(c.get("has_local_ip", False)),
                        }
                        for c in client_map.values()
                    ),
                    key=lambda x: (not x["authenticated"], -x["hits"], -x["last_seen_at"]),
                )
                unauth_hits = sum(
                    int(c["hits"]) for c in client_summaries if not c["authenticated"]
                )
                out.append(
                    {
                        "url": v["url"],
                        "host": v["host"],
                        "source": v["source"],
                        "first_seen_at": v["first_seen_at"],
                        "last_seen_at": v["last_seen_at"],
                        "hits": int(v["hits"]),
                        "last_client_ip": v.get("last_client_ip", ""),
                        "last_client_ip_is_local": bool(v.get("last_client_ip_is_local", False)),
                        "last_client_ip_local_kind": v.get("last_client_ip_local_kind", ""),
                        "recent_ips": [r["ip"] for r in ip_records[:10]],
                        "ip_records": ip_records,
                        "client_summaries": client_summaries,
                        "has_local_ip": any(r["is_local"] for r in ip_records),
                        "unauthenticated_hits": unauth_hits,
                    }
                )
        out.sort(key=lambda x: float(x.get("last_seen_at", 0.0)), reverse=True)
        return out

    def effective_allowed_hosts(self) -> set[str]:
        hosts = self.config.effective_allowed_hosts()
        with self._lock:
            hosts.update(self._dynamic_allowed_hosts)
        return hosts

    def inc_active_requests(self) -> None:
        with self._lock:
            self._active_requests += 1

    def dec_active_requests(self) -> None:
        with self._lock:
            self._active_requests = max(0, self._active_requests - 1)

    def record_decision(self, allowed: bool) -> None:
        with self._lock:
            if allowed:
                self._total_allowed += 1
            else:
                self._total_denied += 1

    def begin_tool_call(
        self,
        call_id: str,
        *,
        module: str,
        tool: str,
        client_id: str,
    ) -> None:
        with self._lock:
            self._in_flight_tools[call_id] = {
                "call_id": call_id,
                "module": module,
                "tool": tool,
                "client_id": client_id,
                "started_at": time.time(),
                "started_mono": time.monotonic(),
            }

    def end_tool_call(self, call_id: str) -> None:
        with self._lock:
            self._in_flight_tools.pop(call_id, None)

    def list_active_tool_calls(self) -> list[dict[str, Any]]:
        now_mono = time.monotonic()
        with self._lock:
            return [
                {
                    "call_id": row["call_id"],
                    "module": row["module"],
                    "tool": row["tool"],
                    "client_id": row["client_id"],
                    "started_at": row["started_at"],
                    "elapsed_ms": round((now_mono - float(row["started_mono"])) * 1000.0, 1),
                }
                for row in self._in_flight_tools.values()
            ]

    def snapshot_health(self) -> dict[str, Any]:
        with self._lock:
            return {
                "status": "locked" if self._locked_down else "running",
                "locked_down": self._locked_down,
                "lockdown_reason": self._lockdown_reason,
                "lockdown_at": self._lockdown_at,
                "uptime_sec": round(time.time() - self.started_at, 1),
                "host": self.config.server.host,
                "port": self.config.server.port,
                "admin_port": self.config.server.admin_port,
                "active_requests": self._active_requests,
                "active_tool_calls": self.list_active_tool_calls(),
                "total_allowed": self._total_allowed,
                "total_denied": self._total_denied,
                "enabled_modules": self.config.modules.enabled_module_names(),
                "managed_process_count": len(self.list_managed_pids()),
                "oauth_enabled": self.oauth.enabled,
                "turbo_mode": self.config.server.turbo_mode,
                "is_admin": is_process_elevated(),
                "config_path": str(self.config_path) if self.config_path else "",
                "observed_public_urls": self.list_observed_public_urls(),
                "automation": self.automation.snapshot(),
            }
