"""Security tests for CmdGuard: allowlist, metacharacters, denied flags, env scrubbing, timeout."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from local_pc_mcp.config import (
    AppConfig,
    CommandRuleConfig,
    FilesystemModuleConfig,
    ModulesConfig,
    ServerConfig,
    TerminalModuleConfig,
)
from local_pc_mcp.runtime import RuntimeState
from local_pc_mcp.security.cmd_guard import CmdGuard
from local_pc_mcp.security.path_guard import PathGuard, SandboxViolationError


def _make_cmd_guard(tmp_path: Path) -> tuple[CmdGuard, RuntimeState, Path]:
    ws = tmp_path / "sandbox"
    ws.mkdir()
    cfg = AppConfig(
        server=ServerConfig(audit_log_path=str(tmp_path / "audit.jsonl")),
        modules=ModulesConfig(
            filesystem=FilesystemModuleConfig(
                enabled=True,
                allowed_roots={"workspace": str(ws)},
            ),
            terminal=TerminalModuleConfig(
                enabled=True,
                default_timeout_sec=5,
                max_output_bytes=2048,
                allowed_env_vars=["PATH", "SYSTEMROOT", "TEMP", "TMP"],
                commands={
                    "py_version": CommandRuleConfig(
                        executable=sys.executable,
                        description="Check Python version",
                        allowed_subcommands=["--version"],
                        denied_flags=["-c", "-m"],
                        max_timeout_sec=5,
                    ),
                    "py_script": CommandRuleConfig(
                        executable=sys.executable,
                        description="Run a workspace script file",
                        allowed_subcommands=[],
                        denied_flags=["-c"],
                        max_timeout_sec=2,
                    ),
                },
            ),
        ),
    )
    runtime = RuntimeState(cfg)
    pg = PathGuard(cfg)
    return CmdGuard(cfg, pg, runtime), runtime, ws


def test_allowed_command_executes(tmp_path: Path) -> None:
    guard, _, _ = _make_cmd_guard(tmp_path)
    res = guard.execute("py_version", args=["--version"], cwd="workspace")
    assert res.exit_code == 0
    assert "Python" in (res.stdout + res.stderr)
    assert not res.timed_out


def test_blocks_unlisted_command_and_subcommand(tmp_path: Path) -> None:
    guard, _, _ = _make_cmd_guard(tmp_path)
    with pytest.raises(SandboxViolationError) as exc1:
        guard.execute("powershell", args=["-Command", "whoami"], cwd="workspace")
    assert exc1.value.code == "COMMAND_NOT_ALLOWED"

    with pytest.raises(SandboxViolationError) as exc2:
        guard.execute("py_version", args=["-c", "print(1)"], cwd="workspace")
    assert exc2.value.code == "SUBCOMMAND_NOT_ALLOWED"


def test_blocks_shell_metacharacters_and_denied_flags(tmp_path: Path) -> None:
    guard, _, _ = _make_cmd_guard(tmp_path)

    with pytest.raises(SandboxViolationError) as exc_flag:
        guard.execute("py_script", args=["-c", "print(1)"], cwd="workspace")
    assert exc_flag.value.code == "FLAG_BLOCKED"

    with pytest.raises(SandboxViolationError) as exc_meta:
        guard.execute("py_script", args=["script.py && whoami"], cwd="workspace")
    assert exc_meta.value.code == "SHELL_METACHAR_BLOCKED"

    with pytest.raises(SandboxViolationError) as exc_trav:
        guard.execute("py_script", args=["../evil.py"], cwd="workspace")
    assert exc_trav.value.code == "TRAVERSAL_ARG_BLOCKED"


def test_scrubs_sensitive_env_vars(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SUPER_SECRET_API_KEY", "sk-do-not-leak")
    guard, _, _ = _make_cmd_guard(tmp_path)
    env = guard.build_scrubbed_env()
    assert "SUPER_SECRET_API_KEY" not in env


def test_timeout_kills_process_and_marks_timed_out(tmp_path: Path) -> None:
    guard, _, ws = _make_cmd_guard(tmp_path)
    sleeper = ws / "sleep_forever.py"
    sleeper.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")

    res = guard.execute("py_script", args=[str(sleeper)], cwd="workspace", timeout_sec=1)
    assert res.timed_out is True


def test_panic_lockdown_blocks_execution(tmp_path: Path) -> None:
    guard, runtime, _ = _make_cmd_guard(tmp_path)
    runtime.trigger_panic("test panic")
    with pytest.raises(SandboxViolationError) as exc:
        guard.execute("py_version", args=["--version"], cwd="workspace")
    assert exc.value.code == "SERVER_LOCKED"
