"""Strictly sandboxed System & App Management MCP module."""

from __future__ import annotations

import ctypes
import json
import os
import platform
import re
import subprocess
from pathlib import Path
from typing import Any

import psutil
from mcp.server import MCPServer
from mcp.types import ToolAnnotations

from nekopilot.modules.base import guarded_tool
from nekopilot.runtime import RESTART_EXIT_CODE, RuntimeState, is_process_elevated
from nekopilot.security.audit import redact_secrets_in_text
from nekopilot.security.path_guard import SandboxViolationError

_NEKOPILOT_PYTHON_LAUNCHER_NAMES = frozenset(
    {"python.exe", "pythonw.exe", "py.exe", "python", "python3", "uv.exe", "uv"}
)


def _proc_name_lower(proc: Any) -> str:
    try:
        return str(proc.name() or "").strip().lower()
    except Exception:
        return ""


def _collect_protected_nekopilot_pids() -> set[int]:
    """Collect PIDs belonging to NekoPilot's own runtime tree (engine, venv wrapper, NekoPilot.exe, WebView2/tunnel).

    Explicitly excludes children spawned under the current Python engine PID so user apps launched via
    sys_launch_app remain closable.
    """
    self_pid = os.getpid()
    protected: set[int] = {self_pid}
    try:
        cur = psutil.Process(self_pid)
    except Exception:
        return protected

    desktop_host: Any | None = None
    seen_ancestors: set[int] = {self_pid}
    node = cur
    for _ in range(6):
        try:
            parent = node.parent()
        except Exception:
            break
        if parent is None:
            break
        ppid = int(getattr(parent, "pid", 0) or 0)
        if ppid <= 4 or ppid in seen_ancestors:
            break
        seen_ancestors.add(ppid)
        pname = _proc_name_lower(parent)
        if pname.startswith("nekopilot"):
            protected.add(ppid)
            desktop_host = parent
            break
        if pname in _NEKOPILOT_PYTHON_LAUNCHER_NAMES:
            protected.add(ppid)
            node = parent
            continue
        break

    if desktop_host is not None:
        # Protect desktop companion children (WebView2, managed tunnel, venv wrapper), skipping engine self_pid subtree
        queue: list[Any] = []
        try:
            queue.extend(desktop_host.children(recursive=False))
        except Exception:
            queue = []
        visited: set[int] = {int(desktop_host.pid), self_pid}
        while queue:
            child = queue.pop(0)
            cpid = int(getattr(child, "pid", 0) or 0)
            if cpid <= 4 or cpid in visited:
                continue
            visited.add(cpid)
            protected.add(cpid)
            try:
                queue.extend(child.children(recursive=False))
            except Exception:
                continue

    return protected

_SENSITIVE_CLI_FLAGS = frozenset(
    {
        "-p",
        "--password",
        "--passwd",
        "--pwd",
        "--token",
        "--access-token",
        "--refresh-token",
        "--secret",
        "--client-secret",
        "--api-key",
        "--apikey",
        "--auth",
        "--authorization",
        "--passcode",
        "--key",
    }
)
_SENSITIVE_KEY_WORDS = (
    "token",
    "password",
    "passwd",
    "secret",
    "apikey",
    "api_key",
    "passcode",
    "authorization",
    "credential",
)


def _sanitize_cmdline(cmdline: list[str]) -> list[str]:
    """Mask sensitive CLI flags, inline KEY=VALUE secrets, and known token prefixes in process cmdline."""
    sanitized: list[str] = []
    redact_next = False
    for raw_arg in cmdline:
        arg = str(raw_arg)
        if redact_next:
            sanitized.append("***REDACTED***")
            redact_next = False
            continue
        low = arg.lower()
        if low in _SENSITIVE_CLI_FLAGS:
            sanitized.append(arg)
            redact_next = True
            continue
        if "=" in arg:
            k, _ = arg.split("=", 1)
            if any(w in k.lower() for w in _SENSITIVE_KEY_WORDS):
                sanitized.append(f"{k}=***REDACTED***")
                continue
        sanitized.append(redact_secrets_in_text(arg))
    return sanitized


def _discover_start_apps(timeout_sec: float = 8.0) -> list[dict[str, str]]:
    """Discover installed Windows Start / UWP / Store apps via Get-StartApps."""
    if os.name != "nt":
        return []
    cmd = [
        "powershell",
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress",
    ]
    from nekopilot.security.auth import scrub_internal_secrets_env

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    res = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=max(2.0, float(timeout_sec)),
        env=scrub_internal_secrets_env(),
        creationflags=creationflags,
    )
    if res.returncode != 0 or not (res.stdout or "").strip():
        return []
    try:
        parsed = json.loads(res.stdout)
    except Exception:
        return []
    if isinstance(parsed, dict):
        parsed = [parsed]
    if not isinstance(parsed, list):
        return []
    out: list[dict[str, str]] = []
    for row in parsed:
        if not isinstance(row, dict):
            continue
        name = str(row.get("Name") or "").strip()
        app_id = str(row.get("AppID") or "").strip()
        if app_id:
            out.append({"name": name, "app_id": app_id})
    return out


def _resolve_uwp_launch_target(spec: str) -> dict[str, str] | None:
    """Resolve 'uwp:<query>', 'store:<query>', 'shell:AppsFolder\\<AUMID>', or direct AUMID specs."""
    cleaned = (spec or "").strip()
    if not cleaned:
        return None
    low = cleaned.lower()

    if low.startswith("shell:appsfolder\\"):
        aumid = cleaned[len("shell:AppsFolder\\") :].strip()
        if not aumid:
            raise ValueError("shell:AppsFolder target must include an AppID / AUMID.")
        return {
            "shell_target": f"shell:AppsFolder\\{aumid}",
            "app_id": aumid,
            "app_name": aumid,
            "method": "uwp_apps_folder",
        }

    # Direct AUMID format like 'OpenAI.Codex_2p2nqsd0c76g0!App' (no slashes, has '!' and '_')
    if "!" in cleaned and "\\" not in cleaned and "/" not in cleaned and ":" not in cleaned:
        return {
            "shell_target": f"shell:AppsFolder\\{cleaned}",
            "app_id": cleaned,
            "app_name": cleaned,
            "method": "uwp_apps_folder",
        }

    query = ""
    if low.startswith("uwp:"):
        query = cleaned[4:].strip()
    elif low.startswith("store:"):
        query = cleaned[6:].strip()
    else:
        return None

    if not query:
        raise ValueError("Specify an app name or AppID after 'uwp:' / 'store:' (e.g. 'uwp:Codex').")
    if os.name != "nt":
        raise NotImplementedError("UWP / Windows Store app launch is only supported on Windows.")

    apps = _discover_start_apps()
    q_low = query.lower()
    exact_matches = [
        a
        for a in apps
        if a["name"].lower() == q_low or a["app_id"].lower() == q_low
    ]
    chosen = exact_matches[0] if exact_matches else None
    if chosen is None:
        sub_matches = [
            a
            for a in apps
            if q_low in a["name"].lower() or q_low in a["app_id"].lower()
        ]
        if sub_matches:
            # Prefer StartApps name match over raw AppID substring, then shortest name
            sub_matches.sort(
                key=lambda a: (
                    0 if q_low in a["name"].lower() else 1,
                    len(a["name"] or a["app_id"]),
                )
            )
            chosen = sub_matches[0]

    if chosen is None:
        raise FileNotFoundError(
            f"No installed Windows Start/UWP app matched '{query}'."
        )
    return {
        "shell_target": f"shell:AppsFolder\\{chosen['app_id']}",
        "app_id": chosen["app_id"],
        "app_name": chosen["name"] or chosen["app_id"],
        "method": "uwp_apps_folder",
    }


def register_system_module(mcp: MCPServer, runtime: RuntimeState) -> None:
    cfg = runtime.config.modules.system
    if not cfg.enabled:
        return

    turbo = runtime.config.server.turbo_mode
    disabled = set(cfg.disabled_tools)

    def _enabled(name: str) -> bool:
        return name not in disabled

    if _enabled("sys_get_capabilities"):

        @mcp.tool(
            name="sys_get_capabilities",
            description=(
                "Inspect active NekoPilot capabilities, sandbox/Turbo mode, workspace aliases, server local date, "
                "and critical operational rules (creating a YYYY-MM-DD subfolder in workspace before creating files, "
                "ephemeral shell Job Object lifecycle vs. sys_launch_app for persistent apps, Web host vision/OCR "
                "fallbacks, and background GUI control). Recommended to call first in Web MCP hosts."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "system", "sys_get_capabilities")
        def sys_get_capabilities() -> dict[str, Any]:
            from nekopilot.server import build_capabilities_payload

            return build_capabilities_payload(runtime)

    if _enabled("sys_get_status"):

        @mcp.tool(
            name="sys_get_status",
            description="Get sanitized local system telemetry (CPU, memory, OS version, workspace disk free space).",
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "system", "sys_get_status")
        def sys_get_status() -> dict[str, Any]:
            vm = psutil.virtual_memory()
            disks: dict[str, dict[str, Any]] = {}
            if runtime.config.modules.filesystem.enabled:
                for alias, root in runtime.config.resolved_allowed_roots().items():
                    try:
                        usage = psutil.disk_usage(str(root))
                        disks[alias] = {
                            "total_gb": round(usage.total / (1024**3), 2),
                            "free_gb": round(usage.free / (1024**3), 2),
                            "percent_used": usage.percent,
                        }
                    except OSError:
                        continue

            return {
                "os": platform.system(),
                "os_release": platform.release(),
                "cpu_percent": psutil.cpu_percent(interval=0.1),
                "cpu_count": psutil.cpu_count(logical=True),
                "memory_total_gb": round(vm.total / (1024**3), 2),
                "memory_available_gb": round(vm.available / (1024**3), 2),
                "memory_percent": vm.percent,
                "workspace_disks": disks,
                "managed_process_count": len(runtime.list_managed_pids()),
                "is_admin": is_process_elevated(),
            }

    if _enabled("sys_list_processes"):

        @mcp.tool(
            name="sys_list_processes",
            description="List running processes (sanitized: command-line arguments are omitted by default).",
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "system", "sys_list_processes")
        def sys_list_processes(
            name_filter: str = "",
            only_managed: bool = False,
            max_results: int = 80,
        ) -> dict[str, Any]:
            managed_pids = runtime.list_managed_pids()
            filt = name_filter.strip().lower()
            limit = max(1, min(max_results, 200))
            items: list[dict[str, Any]] = []

            attrs = ["pid", "name", "status", "memory_info"]
            # Never auto-expose raw process command lines even in Turbo mode; require explicit opt-in and sanitize
            show_cmdline = cfg.expose_process_cmdline
            if show_cmdline:
                attrs.append("cmdline")

            for proc in psutil.process_iter(attrs=attrs):
                if len(items) >= limit:
                    break
                info = proc.info
                pid = int(info["pid"])
                if only_managed and pid not in managed_pids:
                    continue
                name = str(info.get("name") or "")
                if filt and filt not in name.lower():
                    continue
                mem_info = info.get("memory_info")
                mem_mb = round(mem_info.rss / (1024 * 1024), 1) if mem_info else 0.0
                entry: dict[str, Any] = {
                    "pid": pid,
                    "name": name,
                    "status": info.get("status", ""),
                    "memory_mb": mem_mb,
                    "managed_by_mcp": pid in managed_pids,
                }
                if show_cmdline:
                    entry["cmdline"] = _sanitize_cmdline(info.get("cmdline") or [])
                items.append(entry)

            return {"count": len(items), "processes": items}

    if _enabled("sys_launch_app"):

        @mcp.tool(
            name="sys_launch_app",
            description=(
                "Launch a persistent desktop application (detached from temporary shell Job Objects so it stays running) "
                "by configured alias (or executable path, .lnk shortcut, URI protocol like 'ms-settings:', or Windows "
                "Store/UWP app via 'uwp:<name>' / 'store:<name>' / 'shell:AppsFolder\\<AUMID>' in Turbo Mode) "
                "and track its PID. Always use this instead of term_exec/term_run_shell when launching GUI apps or "
                "long-lived background apps. Set wait_window_sec (e.g. 2.0) to detect the newly opened visible window_id "
                "and real PID (useful for Windows Store/launcher apps like Win11 Notepad, Codex, or Steam). "
                "Set elevate=true on Windows (requires modules.system.allow_elevated_launch or per-app allow_elevate) "
                "to launch admin-required apps: launches silently without a UAC prompt if NekoPilot is already running as admin, "
                "otherwise triggers a local UAC confirmation prompt."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "system", "sys_launch_app")
        def sys_launch_app(
            app_alias: str,
            args: list[str] | None = None,
            elevate: bool = False,
            wait_window_sec: float = 0.0,
        ) -> dict[str, Any]:
            import time as _time

            clean_args: list[str] = []
            app_rule = cfg.allowed_apps.get(app_alias)
            uwp_target: dict[str, str] | None = None
            if app_rule is not None:
                raw_exec = str(app_rule.executable).strip()
                uwp_target = _resolve_uwp_launch_target(raw_exec)
                if uwp_target is None:
                    exe_str = str(Path(raw_exec))
                    if not Path(exe_str).exists():
                        raise FileNotFoundError(f"Configured executable for '{app_alias}' was not found.")
                else:
                    exe_str = uwp_target["shell_target"]
                if args:
                    if not app_rule.allow_args and not turbo:
                        raise SandboxViolationError(
                            "APP_ARGS_FORBIDDEN",
                            f"Arguments are disabled for app alias '{app_alias}'.",
                        )
                    for a in args:
                        if "\x00" in a or "\n" in a or "\r" in a:
                            raise SandboxViolationError("INVALID_ARG", "Control chars forbidden in app args.")
                        clean_args.append(a)
            elif turbo:
                exe_str = app_alias.strip()
                if not exe_str:
                    raise ValueError("app_alias must be non-empty.")
                uwp_target = _resolve_uwp_launch_target(exe_str)
                if uwp_target is not None:
                    exe_str = uwp_target["shell_target"]
                clean_args = [str(a) for a in (args or [])]
            else:
                raise SandboxViolationError(
                    "APP_NOT_ALLOWED",
                    f"Application alias '{app_alias}' is not in system.allowed_apps.",
                )

            wait_sec = max(0.0, min(float(wait_window_sec or 0.0), 10.0))
            before_hwnds: set[int] = set()
            if wait_sec > 0.0 and os.name == "nt":
                try:
                    from nekopilot.security.gui_guard import GuiGuard

                    before_hwnds = {w.hwnd for w in GuiGuard(runtime.config).discover_all_windows()}
                except Exception:
                    before_hwnds = set()

            def _attach_new_window(payload: dict[str, Any]) -> dict[str, Any]:
                if wait_sec <= 0.0 or os.name != "nt":
                    return payload
                try:
                    from nekopilot.security.gui_guard import GuiGuard

                    gg = GuiGuard(runtime.config)
                    deadline = _time.monotonic() + wait_sec
                    while _time.monotonic() < deadline:
                        _time.sleep(0.25)
                        for w in gg.discover_all_windows():
                            if w.hwnd not in before_hwnds:
                                payload["window"] = w.to_dict()
                                return payload
                except Exception:
                    pass
                return payload

            is_shell_target = (
                turbo
                and os.name == "nt"
                and uwp_target is None
                and (
                    exe_str.lower().endswith(".lnk")
                    or bool(re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]{1,20}:(?!\\|/)", exe_str))
                )
            )

            from nekopilot.security.auth import scrub_internal_secrets_env

            popen_kwargs: dict[str, Any] = {
                "shell": False,
                "close_fds": True,
                "env": scrub_internal_secrets_env(runtime.config.auth),
            }
            if os.name == "nt":
                popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

            if uwp_target is not None:
                if os.name != "nt":
                    raise NotImplementedError("UWP / Windows Store app launch is only supported on Windows.")
                proc = subprocess.Popen(["explorer.exe", uwp_target["shell_target"]], **popen_kwargs)
                return _attach_new_window(
                    {
                        "app_alias": app_alias,
                        "pid": proc.pid,
                        "launched": True,
                        "launch_method": uwp_target["method"],
                        "resolved_app_name": uwp_target["app_name"],
                        "resolved_app_id": uwp_target["app_id"],
                        "shell_target": uwp_target["shell_target"],
                    }
                )

            if elevate:
                allow_elev = bool(cfg.allow_elevated_launch) or bool(
                    app_rule is not None and app_rule.allow_elevate
                )
                if not allow_elev:
                    raise SandboxViolationError(
                        "ELEVATION_NOT_ALLOWED",
                        "Elevated app launch is disabled. Enable modules.system.allow_elevated_launch "
                        "(or per-app allow_elevate) in Sandbox Config.",
                    )
                if os.name != "nt":
                    raise NotImplementedError("UAC elevation (elevate=True) is only supported on Windows.")
                if is_process_elevated() and not is_shell_target:
                    proc = subprocess.Popen([exe_str, *clean_args], **popen_kwargs)
                    mp = runtime.track_managed_process(proc.pid, app_alias, exe_str)
                    return _attach_new_window(
                        {
                            "app_alias": app_alias,
                            "pid": mp.pid,
                            "launched": True,
                            "elevated": True,
                            "uac_prompted": False,
                        }
                    )
                params = subprocess.list2cmdline(clean_args) if clean_args else None
                shell_exec = ctypes.windll.shell32.ShellExecuteW
                if hasattr(shell_exec, "argtypes"):
                    shell_exec.argtypes = [
                        ctypes.c_void_p,
                        ctypes.c_wchar_p,
                        ctypes.c_wchar_p,
                        ctypes.c_wchar_p,
                        ctypes.c_wchar_p,
                        ctypes.c_int,
                    ]
                    shell_exec.restype = ctypes.c_void_p
                rc = int(shell_exec(None, "runas", exe_str, params, None, 1) or 0)
                if rc <= 32:
                    raise PermissionError(
                        f"UAC elevation failed or was cancelled on the local desktop (ShellExecuteW code={rc})."
                    )
                return _attach_new_window(
                    {
                        "app_alias": app_alias,
                        "pid": 0,
                        "launched": True,
                        "elevated": True,
                        "uac_prompted": not is_process_elevated(),
                        "note": (
                            "Triggered local Windows UAC 'runas' prompt. Note: elevated windows cannot "
                            "receive GUI input from a non-admin NekoPilot engine due to Windows UIPI. "
                            "Enable Administrator Mode in NekoPilot Settings for silent elevated launches."
                        )
                        if not is_process_elevated()
                        else "Launched via ShellExecuteW in Administrator Mode.",
                    }
                )

            if is_shell_target:
                params = subprocess.list2cmdline(clean_args) if clean_args else None
                shell_exec = ctypes.windll.shell32.ShellExecuteW
                if hasattr(shell_exec, "argtypes"):
                    shell_exec.argtypes = [
                        ctypes.c_void_p,
                        ctypes.c_wchar_p,
                        ctypes.c_wchar_p,
                        ctypes.c_wchar_p,
                        ctypes.c_wchar_p,
                        ctypes.c_int,
                    ]
                    shell_exec.restype = ctypes.c_void_p
                rc = int(shell_exec(None, "open", exe_str, params, None, 1) or 0)
                if rc <= 32:
                    raise OSError(f"Failed to open shell target '{exe_str}' (ShellExecuteW code={rc}).")
                return _attach_new_window(
                    {
                        "app_alias": app_alias,
                        "pid": 0,
                        "launched": True,
                        "launch_method": "shell_execute",
                    }
                )

            try:
                proc = subprocess.Popen([exe_str, *clean_args], **popen_kwargs)
            except OSError as exc:
                if getattr(exc, "winerror", None) == 740:
                    raise PermissionError(
                        f"'{exe_str}' requires administrator elevation (WinError 740). "
                        "Enable modules.system.allow_elevated_launch and retry sys_launch_app with elevate=True, "
                        "or run NekoPilot in Administrator Mode for silent elevation."
                    ) from exc
                raise

            mp = runtime.track_managed_process(proc.pid, app_alias, exe_str)
            return _attach_new_window(
                {
                    "app_alias": app_alias,
                    "pid": mp.pid,
                    "launched": True,
                }
            )

    if _enabled("sys_close_app"):

        @mcp.tool(
            name="sys_close_app",
            description="Gracefully close a process launched by this MCP server or matching an allowlisted app executable.",
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "system", "sys_close_app")
        def sys_close_app(pid: int, force_after_sec: int = 5) -> dict[str, Any]:
            protected_pids = _collect_protected_nekopilot_pids()
            if pid <= 4 or pid in protected_pids:
                raise SandboxViolationError(
                    "SYSTEM_PROCESS_PROTECTED",
                    f"Refusing to close system or protected NekoPilot process (pid={pid}).",
                )

            managed = runtime.get_managed_process(pid)
            allowed_exe_paths = {
                str(Path(rule.executable).resolve(strict=False)).lower()
                for rule in cfg.allowed_apps.values()
            }

            try:
                proc = psutil.Process(pid)
            except psutil.NoSuchProcess:
                return {"pid": pid, "closed": True, "already_exited": True}

            if managed is None and not turbo:
                try:
                    proc_exe = str(Path(proc.exe()).resolve(strict=False)).lower()
                except Exception:
                    proc_exe = ""
                if proc_exe not in allowed_exe_paths:
                    raise SandboxViolationError(
                        "PROCESS_NOT_OWNED_OR_ALLOWED",
                        f"PID {pid} was not launched by NekoPilot and is not in system.allowed_apps.",
                    )

            proc.terminate()
            timeout = max(1, min(force_after_sec, 15))
            try:
                proc.wait(timeout=timeout)
                return {"pid": pid, "closed": True, "forced": False}
            except psutil.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
                return {"pid": pid, "closed": True, "forced": True}

    if _enabled("sys_restart_engine"):

        @mcp.tool(
            name="sys_restart_engine",
            description=(
                "Gracefully restart the NekoPilot Python MCP engine (opt-in only; requires modules.system.allow_engine_restart=true). "
                "Returns confirmation immediately, then exits cleanly after ~350ms so the Desktop Supervisor automatically relaunches the engine."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "system", "sys_restart_engine")
        def sys_restart_engine(reason: str = "") -> dict[str, Any]:
            if not cfg.allow_engine_restart:
                raise SandboxViolationError(
                    "RESTART_NOT_ALLOWED",
                    "Remote engine restart is disabled. Enable modules.system.allow_engine_restart in Sandbox Config.",
                )
            res = runtime.request_engine_restart(reason=reason or "Requested via MCP sys_restart_engine")
            return {
                **res,
                "delay_ms": 350,
                "exit_code": RESTART_EXIT_CODE,
                "note": "Engine will exit cleanly in ~350ms and be automatically relaunched by NekoPilot Desktop Supervisor.",
            }
