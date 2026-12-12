"""Tests verifying Turbo Mode unrestricted capabilities and Panic Lockdown enforcement."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from local_pc_mcp.config import (
    AppConfig,
    FilesystemModuleConfig,
    GuiModuleConfig,
    ModulesConfig,
    ServerConfig,
    SystemModuleConfig,
    TerminalModuleConfig,
)
from local_pc_mcp.runtime import RuntimeState
from local_pc_mcp.security.cmd_guard import CmdGuard
from local_pc_mcp.security.gui_guard import GuiGuard
from local_pc_mcp.security.path_guard import PathGuard, SandboxViolationError
from local_pc_mcp.server import build_mcp_server


def _make_turbo_config(tmp_path: Path, turbo: bool) -> AppConfig:
    ws = tmp_path / "sandbox"
    ws.mkdir(exist_ok=True)
    return AppConfig(
        server=ServerConfig(
            turbo_mode=turbo,
            audit_log_path=str(tmp_path / "audit.jsonl"),
        ),
        modules=ModulesConfig(
            filesystem=FilesystemModuleConfig(enabled=True, allowed_roots={"workspace": str(ws)}),
            terminal=TerminalModuleConfig(enabled=True),
            gui=GuiModuleConfig(enabled=True, allow_clipboard=False),
            system=SystemModuleConfig(enabled=True),
        ),
        base_dir=tmp_path,
    )


@pytest.mark.asyncio
async def test_turbo_tool_registration_and_capabilities(tmp_path: Path) -> None:
    strict_cfg = _make_turbo_config(tmp_path, turbo=False)
    strict_mcp = build_mcp_server(RuntimeState(strict_cfg))
    strict_tools = {t.name for t in await strict_mcp.list_tools()}
    assert "term_run_shell" not in strict_tools
    assert "gui_clipboard" not in strict_tools

    turbo_cfg = _make_turbo_config(tmp_path, turbo=True)
    turbo_mcp = build_mcp_server(RuntimeState(turbo_cfg))
    turbo_tools = {t.name for t in await turbo_mcp.list_tools()}
    assert "term_run_shell" in turbo_tools
    assert "gui_clipboard" in turbo_tools

    caps_res = await turbo_mcp.read_resource("sandbox://capabilities")
    raw = caps_res[0].content if isinstance(caps_res, list) else str(caps_res)
    parsed = json.loads(raw)
    assert parsed["sandbox_mode"] == "turbo"
    assert parsed["turbo_mode"] is True


def test_turbo_allows_outside_paths_and_gui_wildcards(tmp_path: Path) -> None:
    outside = tmp_path / "outside_folder"
    outside.mkdir()
    outside_file = outside / ".env"
    outside_file.write_text("KEY=VALUE", encoding="utf-8")

    turbo_cfg = _make_turbo_config(tmp_path, turbo=True)
    pg = PathGuard(turbo_cfg)
    alias, resolved = pg.resolve_and_validate(str(outside_file))
    assert alias == "__turbo__"
    assert resolved == outside_file.resolve()

    gg = GuiGuard(turbo_cfg)
    assert gg.matches_window_rule("any_app.exe", "Anything") is True
    assert gg.validate_hotkey(["win", "r"]) == ["win", "r"]


def test_turbo_shell_executes_and_respects_panic(tmp_path: Path) -> None:
    turbo_cfg = _make_turbo_config(tmp_path, turbo=True)
    runtime = RuntimeState(turbo_cfg)
    cmd_guard = CmdGuard(turbo_cfg, PathGuard(turbo_cfg), runtime)

    res = cmd_guard.execute_turbo_shell(
        "echo TURBO_OK",
        shell_type="cmd",
        cwd=str(tmp_path),
        timeout_sec=10,
    )
    assert res.exit_code == 0
    assert "TURBO_OK" in res.stdout

    # Even in Turbo Mode, Panic Lockdown MUST still immediately block execution
    runtime.trigger_panic("emergency stop")
    with pytest.raises(SandboxViolationError) as exc:
        cmd_guard.execute_turbo_shell("echo NOPE", shell_type="cmd", cwd=str(tmp_path))
    assert exc.value.code == "SERVER_LOCKED"
