"""Direct unit tests for System module (status, process list redaction, launch & close guards)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

from local_pc_mcp.config import (
    AppAliasConfig,
    AppConfig,
    FilesystemModuleConfig,
    ModulesConfig,
    ServerConfig,
    SystemModuleConfig,
)
from local_pc_mcp.modules import system as sys_mod
from local_pc_mcp.runtime import RuntimeState
from local_pc_mcp.server import build_mcp_server


def _make_system_server(
    tmp_path: Path,
    *,
    turbo: bool = False,
    expose_cmdline: bool = False,
    allow_elevated_launch: bool = False,
    allow_engine_restart: bool = False,
    allowed_apps: dict[str, AppAliasConfig] | None = None,
):
    ws = tmp_path / "sandbox"
    ws.mkdir(exist_ok=True)
    cfg = AppConfig(
        server=ServerConfig(
            turbo_mode=turbo,
            audit_log_path=str(tmp_path / "audit.jsonl"),
            cache_dir=str(tmp_path / ".cache"),
        ),
        modules=ModulesConfig(
            filesystem=FilesystemModuleConfig(enabled=True, allowed_roots={"workspace": str(ws)}),
            system=SystemModuleConfig(
                enabled=True,
                expose_process_cmdline=expose_cmdline,
                allow_elevated_launch=allow_elevated_launch,
                allow_engine_restart=allow_engine_restart,
                allowed_apps=allowed_apps or {},
            ),
        ),
        base_dir=tmp_path,
    )
    runtime = RuntimeState(cfg)
    mcp = build_mcp_server(runtime)
    return runtime, mcp


@pytest.mark.asyncio
async def test_sys_get_capabilities_exposes_guidelines_and_dated_workspace(tmp_path: Path) -> None:
    _, mcp = _make_system_server(tmp_path)
    res = await mcp.call_tool("sys_get_capabilities", {})
    data = json.loads(res.content[0].text)
    assert data["sandbox_mode"] == "strict"
    assert data["turbo_mode"] is False
    assert "system" in data["enabled_modules"]

    st = data["server_time"]
    assert len(st["local_date"]) == 10 and st["local_date"].count("-") == 2
    assert st["suggested_workspace_dir"] == f"workspace/{st['local_date']}"

    guidelines = {g["id"]: g["rule"] for g in data["usage_guidelines"]}
    assert "workspace_daily_subdir" in guidelines
    assert "ephemeral_shell_lifecycle" in guidelines
    assert "sys_launch_app" in guidelines["ephemeral_shell_lifecycle"]
    assert "gui_and_vision_host_compat" in guidelines
    assert "safe_file_editing_and_deletion" in guidelines
    assert "security_and_transparency" in guidelines


@pytest.mark.asyncio
async def test_sys_get_status_returns_sanitized_telemetry(tmp_path: Path) -> None:
    _, mcp = _make_system_server(tmp_path)
    res = await mcp.call_tool("sys_get_status", {})
    data = json.loads(res.content[0].text)
    assert data["os"]
    assert data["cpu_count"] >= 1
    assert data["memory_total_gb"] > 0
    assert "workspace" in data["workspace_disks"]
    assert data["managed_process_count"] == 0
    assert isinstance(data["is_admin"], bool)


@pytest.mark.asyncio
async def test_sys_list_processes_omits_cmdline_in_turbo_and_redacts_when_opted_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_procs = [
        SimpleNamespace(
            info={
                "pid": 1001,
                "name": "worker.exe",
                "status": "running",
                "memory_info": SimpleNamespace(rss=50 * 1024 * 1024),
                "cmdline": [
                    "worker.exe",
                    "--token",
                    "super_secret_tok_12345",
                    "--api-key=sk-1234567890abcdef1234567890",
                    "PASSWORD=my_db_pass",
                    "--host",
                    "127.0.0.1",
                ],
            }
        ),
        SimpleNamespace(
            info={
                "pid": 2002,
                "name": "other.exe",
                "status": "sleeping",
                "memory_info": SimpleNamespace(rss=10 * 1024 * 1024),
                "cmdline": ["other.exe", "--mode", "safe"],
            }
        ),
    ]
    monkeypatch.setattr(sys_mod.psutil, "process_iter", lambda attrs=None: iter(fake_procs))

    # Even in Turbo mode, expose_process_cmdline=False must NOT leak cmdline
    fake_ctime = 1700000000.0

    class _FakeAliveProc:
        def __init__(self, pid: int):
            if pid not in (1001, 2002):
                raise psutil.NoSuchProcess(pid)
            self.pid = pid

        def create_time(self) -> float:
            return fake_ctime

    monkeypatch.setattr(psutil, "Process", _FakeAliveProc)
    rt_turbo, mcp_turbo = _make_system_server(tmp_path, turbo=True, expose_cmdline=False)
    rt_turbo.track_managed_process(1001, "worker", "C:/worker.exe")
    res_turbo = await mcp_turbo.call_tool("sys_list_processes", {"only_managed": True})
    data_turbo = json.loads(res_turbo.content[0].text)
    assert data_turbo["count"] == 1
    assert data_turbo["processes"][0]["pid"] == 1001
    assert "cmdline" not in data_turbo["processes"][0]

    # When explicitly opted in, cmdline is present but sensitive values are redacted
    _, mcp_optin = _make_system_server(tmp_path, turbo=False, expose_cmdline=True)
    res_optin = await mcp_optin.call_tool("sys_list_processes", {"name_filter": "worker"})
    data_optin = json.loads(res_optin.content[0].text)
    assert data_optin["count"] == 1
    cmdline = data_optin["processes"][0]["cmdline"]
    joined = " ".join(cmdline)
    assert "super_secret_tok_12345" not in joined
    assert "sk-1234567890abcdef1234567890" not in joined
    assert "my_db_pass" not in joined
    assert "***REDACTED***" in joined
    assert "--host" in cmdline and "127.0.0.1" in cmdline


@pytest.mark.asyncio
async def test_sys_launch_and_close_app_guards_and_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dummy_exe = tmp_path / "demo_app.exe"
    dummy_exe.write_bytes(b"MZ")

    runtime, mcp = _make_system_server(
        tmp_path,
        turbo=False,
        allowed_apps={
            "demo_no_args": AppAliasConfig(executable=str(dummy_exe), allow_args=False),
            "demo_args": AppAliasConfig(executable=str(dummy_exe), allow_args=True),
        },
    )

    # 1. Unlisted app blocked
    with pytest.raises(Exception) as exc_denied:
        await mcp.call_tool("sys_launch_app", {"app_alias": "calc"})
    assert "APP_NOT_ALLOWED" in str(exc_denied.value.__cause__)

    # 2. Args blocked when allow_args=False
    with pytest.raises(Exception) as exc_noargs:
        await mcp.call_tool("sys_launch_app", {"app_alias": "demo_no_args", "args": ["--flag"]})
    assert "APP_ARGS_FORBIDDEN" in str(exc_noargs.value.__cause__)

    # 3. Control chars in args blocked
    with pytest.raises(Exception) as exc_ctrl:
        await mcp.call_tool("sys_launch_app", {"app_alias": "demo_args", "args": ["bad\narg"]})
    assert "INVALID_ARG" in str(exc_ctrl.value.__cause__)

    # 4. Successful launch tracks PID
    launched_cmds: list[list[str]] = []
    events: list[str] = []
    managed_ctime = 1700000123.0

    class _FakeProcDispatch:
        def __init__(self, pid: int):
            self.pid = pid
            self._wait_calls = 0

        def create_time(self) -> float:
            return managed_ctime

        def exe(self) -> str:
            return str(tmp_path / "unrelated.exe")

        def terminate(self) -> None:
            events.append("terminate")

        def wait(self, timeout: int = 5) -> int:
            self._wait_calls += 1
            if self._wait_calls == 1:
                raise psutil.TimeoutExpired(seconds=timeout, pid=self.pid)
            events.append("wait_after_kill")
            return 0

        def kill(self) -> None:
            events.append("kill")

    monkeypatch.setattr(psutil, "Process", _FakeProcDispatch)

    def _fake_popen(cmd: list[str], shell: bool = False, **kwargs):
        assert shell is False
        launched_cmds.append(cmd)
        return SimpleNamespace(pid=43210)

    monkeypatch.setattr(sys_mod.subprocess, "Popen", _fake_popen)
    res_ok = await mcp.call_tool(
        "sys_launch_app", {"app_alias": "demo_args", "args": ["--hello"]}
    )
    launch_data = json.loads(res_ok.content[0].text)
    assert launch_data == {"app_alias": "demo_args", "pid": 43210, "launched": True}
    assert runtime.get_managed_process(43210) is not None
    assert launched_cmds == [[str(dummy_exe), "--hello"]]

    # 4b. WinError 740 surfaces clear UAC hint; elevate=True requires allow_elevated_launch
    def _fake_popen_740(cmd: list[str], **kwargs):
        err = OSError("elevation required")
        err.winerror = 740  # type: ignore[attr-defined]
        raise err

    monkeypatch.setattr(sys_mod.subprocess, "Popen", _fake_popen_740)
    with pytest.raises(Exception) as exc_740:
        await mcp.call_tool("sys_launch_app", {"app_alias": "demo_args"})
    assert "WinError 740" in str(exc_740.value.__cause__)
    assert "elevate=True" in str(exc_740.value.__cause__)

    # Blocked when allow_elevated_launch=False and per-app allow_elevate=False
    with pytest.raises(Exception) as exc_elev_denied:
        await mcp.call_tool("sys_launch_app", {"app_alias": "demo_args", "elevate": True})
    assert "ELEVATION_NOT_ALLOWED" in str(exc_elev_denied.value.__cause__)

    # Allowed when allow_elevated_launch=True
    rt_elev, mcp_elev = _make_system_server(
        tmp_path,
        turbo=False,
        allow_elevated_launch=True,
        allowed_apps={
            "demo_args": AppAliasConfig(executable=str(dummy_exe), allow_args=True),
        },
    )
    if os.name == "nt":
        # Non-admin engine falls back to ShellExecuteW("runas")
        monkeypatch.setattr(sys_mod, "is_process_elevated", lambda: False)
        uac_calls: list[tuple] = []
        fake_shell32 = SimpleNamespace(
            ShellExecuteW=lambda hwnd, verb, exe, params, wd, show: (
                uac_calls.append((verb, exe, params)) or 42
            )
        )
        monkeypatch.setattr(sys_mod.ctypes, "windll", SimpleNamespace(shell32=fake_shell32))
        res_uac = await mcp_elev.call_tool(
            "sys_launch_app",
            {"app_alias": "demo_args", "args": ["--admin"], "elevate": True},
        )
        uac_data = json.loads(res_uac.content[0].text)
        assert uac_data["elevated"] is True
        assert uac_data["uac_prompted"] is True
        assert uac_calls == [("runas", str(dummy_exe), "--admin")]

        # Already-admin engine launches silently via Popen without UAC prompt and tracks real PID
        monkeypatch.setattr(sys_mod, "is_process_elevated", lambda: True)
        silent_cmds: list[list[str]] = []

        def _fake_popen_admin(cmd: list[str], shell: bool = False, **kwargs):
            assert shell is False
            silent_cmds.append(cmd)
            return SimpleNamespace(pid=54321)

        monkeypatch.setattr(sys_mod.subprocess, "Popen", _fake_popen_admin)
        res_silent = await mcp_elev.call_tool(
            "sys_launch_app",
            {"app_alias": "demo_args", "args": ["--silent-admin"], "elevate": True},
        )
        silent_data = json.loads(res_silent.content[0].text)
        assert silent_data == {
            "app_alias": "demo_args",
            "pid": 54321,
            "launched": True,
            "elevated": True,
            "uac_prompted": False,
        }
        assert rt_elev.get_managed_process(54321) is not None
        assert silent_cmds == [[str(dummy_exe), "--silent-admin"]]

        # Per-app allow_elevate=True also works when global allow_elevated_launch=False
        _, mcp_per_app = _make_system_server(
            tmp_path,
            turbo=False,
            allow_elevated_launch=False,
            allowed_apps={
                "admin_only_app": AppAliasConfig(
                    executable=str(dummy_exe), allow_args=False, allow_elevate=True
                ),
            },
        )
        res_per_app = await mcp_per_app.call_tool(
            "sys_launch_app", {"app_alias": "admin_only_app", "elevate": True}
        )
        per_app_data = json.loads(res_per_app.content[0].text)
        assert per_app_data["elevated"] is True
        assert per_app_data["uac_prompted"] is False
        assert per_app_data["pid"] == 54321

    # 5. Closing system PID or self PID blocked
    with pytest.raises(Exception) as exc_sys:
        await mcp.call_tool("sys_close_app", {"pid": 4})
    assert "SYSTEM_PROCESS_PROTECTED" in str(exc_sys.value.__cause__)

    with pytest.raises(Exception) as exc_self:
        await mcp.call_tool("sys_close_app", {"pid": os.getpid()})
    assert "SYSTEM_PROCESS_PROTECTED" in str(exc_self.value.__cause__)

    # 6. Closing an unmanaged, non-allowlisted process is blocked
    with pytest.raises(Exception) as exc_unowned:
        await mcp.call_tool("sys_close_app", {"pid": 55555})
    assert "PROCESS_NOT_OWNED_OR_ALLOWED" in str(exc_unowned.value.__cause__)

    # 7. Closing a managed process: graceful terminate then forced kill fallback
    res_close = await mcp.call_tool("sys_close_app", {"pid": 43210, "force_after_sec": 1})
    close_data = json.loads(res_close.content[0].text)
    assert close_data == {"pid": 43210, "closed": True, "forced": True}
    assert events == ["terminate", "kill", "wait_after_kill"]


@pytest.mark.asyncio
async def test_sys_close_app_protects_nekopilot_process_tree_even_in_turbo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    self_pid = os.getpid()
    venv_pid = 9001
    desktop_pid = 9000
    webview_pid = 9002
    webview_renderer_pid = 9003
    user_app_pid = 9100
    terminated: list[int] = []

    class _TreeProc:
        def __init__(self, pid: int):
            self.pid = pid

        def name(self) -> str:
            return {
                self_pid: "python.exe",
                venv_pid: "python.exe",
                desktop_pid: "NekoPilot.exe",
                webview_pid: "msedgewebview2.exe",
                webview_renderer_pid: "msedgewebview2.exe",
                user_app_pid: "notepad.exe",
            }.get(self.pid, "other.exe")

        def parent(self):
            pmap = {
                self_pid: venv_pid,
                venv_pid: desktop_pid,
                desktop_pid: 5344,
                webview_pid: desktop_pid,
                webview_renderer_pid: webview_pid,
                user_app_pid: self_pid,
            }
            ppid = pmap.get(self.pid)
            return _TreeProc(ppid) if ppid else None

        def children(self, recursive: bool = False):
            cmap = {
                desktop_pid: [venv_pid, webview_pid],
                venv_pid: [self_pid],
                webview_pid: [webview_renderer_pid],
                self_pid: [user_app_pid],
            }
            return [_TreeProc(c) for c in cmap.get(self.pid, [])]

        def create_time(self) -> float:
            return 1700000000.0

        def terminate(self) -> None:
            terminated.append(self.pid)

        def wait(self, timeout: int = 5) -> int:
            return 0

    monkeypatch.setattr(psutil, "Process", _TreeProc)
    monkeypatch.setattr(sys_mod.psutil, "Process", _TreeProc)

    _, mcp_turbo = _make_system_server(tmp_path, turbo=True)

    # All NekoPilot runtime tree processes (engine, venv wrapper, NekoPilot.exe, WebView2 children) are protected
    for protected_pid in (self_pid, venv_pid, desktop_pid, webview_pid, webview_renderer_pid):
        with pytest.raises(Exception) as exc:
            await mcp_turbo.call_tool("sys_close_app", {"pid": protected_pid})
        assert "SYSTEM_PROCESS_PROTECTED" in str(exc.value.__cause__)

    # User apps spawned under the engine PID are NOT blocked and can still be closed
    res_user = await mcp_turbo.call_tool("sys_close_app", {"pid": user_app_pid})
    data_user = json.loads(res_user.content[0].text)
    assert data_user == {"pid": user_app_pid, "closed": True, "forced": False}
    assert terminated == [user_app_pid]


@pytest.mark.asyncio
async def test_sys_restart_engine_opt_in_guard_and_callback(tmp_path: Path) -> None:
    # Default allow_engine_restart=False must block remote restart
    rt_off, mcp_off = _make_system_server(tmp_path, turbo=True, allow_engine_restart=False)
    with pytest.raises(Exception) as exc_denied:
        await mcp_off.call_tool("sys_restart_engine", {"reason": "reload"})
    assert "RESTART_NOT_ALLOWED" in str(exc_denied.value.__cause__)
    assert rt_off.restart_requested is False

    # Opt-in allow_engine_restart=True triggers callback and sets restart_requested
    rt_on, mcp_on = _make_system_server(tmp_path, turbo=False, allow_engine_restart=True)
    triggered: list[bool] = []
    rt_on.set_restart_callback(lambda: triggered.append(True))

    res = await mcp_on.call_tool("sys_restart_engine", {"reason": "apply backend patch"})
    data = json.loads(res.content[0].text)
    assert data["restarting"] is True
    assert data["already_scheduled"] is False
    assert data["exit_code"] == 75
    assert rt_on.restart_requested is True
    assert triggered == [True]

    # Calling again while restart is already scheduled is idempotent and does not double-fire callback
    res2 = await mcp_on.call_tool("sys_restart_engine", {})
    data2 = json.loads(res2.content[0].text)
    assert data2["already_scheduled"] is True
    assert triggered == [True]


@pytest.mark.asyncio
async def test_sys_launch_app_turbo_exe_and_uri_targets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dummy_exe = tmp_path / "turbo_demo.exe"
    dummy_exe.write_bytes(b"MZ")

    _, mcp_turbo = _make_system_server(tmp_path, turbo=True)

    launched: list[list[str]] = []

    class _FakePopen:
        def __init__(self, cmd: list[str], **_kwargs):
            launched.append(cmd)
            self.pid = 43210

    monkeypatch.setattr(sys_mod.subprocess, "Popen", _FakePopen)
    monkeypatch.setattr(
        psutil,
        "Process",
        lambda pid: SimpleNamespace(pid=pid, create_time=lambda: 1700000999.0),
    )

    # Regular executable path in Turbo mode should NOT be treated as shell URI
    res_exe = await mcp_turbo.call_tool("sys_launch_app", {"app_alias": str(dummy_exe)})
    data_exe = json.loads(res_exe.content[0].text)
    assert data_exe["launched"] is True
    assert data_exe["pid"] == 43210
    assert launched == [[str(dummy_exe)]]

    # URI target in Turbo mode should dispatch via ShellExecuteW on Windows
    if os.name == "nt":
        shell_calls: list[tuple] = []
        fake_shell32 = SimpleNamespace(
            ShellExecuteW=lambda hwnd, verb, file, params, directory, show: (
                shell_calls.append((verb, file, params)) or 42
            )
        )
        monkeypatch.setattr(sys_mod.ctypes, "windll", SimpleNamespace(shell32=fake_shell32))
        res_uri = await mcp_turbo.call_tool("sys_launch_app", {"app_alias": "ms-settings:display"})
        data_uri = json.loads(res_uri.content[0].text)
        assert data_uri["launched"] is True
        assert data_uri["launch_method"] == "shell_execute"
        assert shell_calls == [("open", "ms-settings:display", None)]
