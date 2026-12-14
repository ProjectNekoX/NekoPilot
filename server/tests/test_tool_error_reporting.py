"""Tests verifying that MCP tool failures surface structured, sanitized ToolError messages
to the AI model (is_error=True) instead of opaque UnexpectedToolError crashes."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from mcp.types import CallToolRequestParams

from local_pc_mcp.config import (
    AppConfig,
    FilesystemModuleConfig,
    ModulesConfig,
    ServerConfig,
    TerminalModuleConfig,
)
from local_pc_mcp.modules.terminal import _format_result_payload
from local_pc_mcp.runtime import RuntimeState
from local_pc_mcp.security.cmd_guard import CommandResult
from local_pc_mcp.server import build_mcp_server


def _make_server(tmp_path: Path, *, turbo: bool = False):
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    cfg = AppConfig(
        server=ServerConfig(
            turbo_mode=turbo,
            audit_log_path=str(tmp_path / "audit.jsonl"),
            cache_dir=str(tmp_path / ".cache"),
        ),
        modules=ModulesConfig(
            filesystem=FilesystemModuleConfig(
                enabled=True,
                allowed_roots={"workspace": str(ws)},
            ),
            terminal=TerminalModuleConfig(enabled=True),
        ),
        base_dir=tmp_path,
    )
    runtime = RuntimeState(cfg)
    mcp = build_mcp_server(runtime)
    return runtime, mcp, ws


@pytest.mark.asyncio
async def test_mcp_handle_call_tool_surfaces_detailed_errors_to_model(tmp_path: Path) -> None:
    runtime, mcp, ws = _make_server(tmp_path, turbo=False)
    sample = ws / "demo.txt"
    sample.write_text("alpha\nbeta\nalpha\n", encoding="utf-8")

    # 1. Sandbox violation -> ToolError (NOT UnexpectedToolError), is_error=True with code + hint
    res_sandbox = await mcp._handle_call_tool(
        None,  # type: ignore[arg-type]
        CallToolRequestParams(name="fs_read_file", arguments={"path": r"C:\Windows\System32\drivers\etc\hosts"}),
    )
    assert res_sandbox.is_error is True
    err_text = res_sandbox.content[0].text
    assert "[PATH_OUTSIDE_SANDBOX]" in err_text
    assert "sandbox://capabilities" in err_text

    # 2. Missing file -> FILE_NOT_FOUND + path + hint
    res_missing = await mcp._handle_call_tool(
        None,  # type: ignore[arg-type]
        CallToolRequestParams(name="fs_read_file", arguments={"path": "workspace/does_not_exist.txt"}),
    )
    assert res_missing.is_error is True
    missing_text = res_missing.content[0].text
    assert "[FILE_NOT_FOUND]" in missing_text
    assert "does_not_exist.txt" in missing_text
    assert "fs_list_dir" in missing_text

    # 3. fs_edit_file old_text not found -> TEXT_NOT_FOUND + hint
    res_edit_miss = await mcp._handle_call_tool(
        None,  # type: ignore[arg-type]
        CallToolRequestParams(
            name="fs_edit_file",
            arguments={"path": "workspace/demo.txt", "old_text": "missing_snippet", "new_text": "x"},
        ),
    )
    assert res_edit_miss.is_error is True
    assert "[TEXT_NOT_FOUND]" in res_edit_miss.content[0].text

    # 4. fs_edit_file multiple matches -> AMBIGUOUS_MATCH + hint
    res_edit_ambig = await mcp._handle_call_tool(
        None,  # type: ignore[arg-type]
        CallToolRequestParams(
            name="fs_edit_file",
            arguments={"path": "workspace/demo.txt", "old_text": "alpha", "new_text": "gamma"},
        ),
    )
    assert res_edit_ambig.is_error is True
    assert "[AMBIGUOUS_MATCH]" in res_edit_ambig.content[0].text
    assert "replace_all=true" in res_edit_ambig.content[0].text

    # 5. Secret redaction in error text (never leak Bearer/API tokens back in error messages)
    res_secret = await mcp._handle_call_tool(
        None,  # type: ignore[arg-type]
        CallToolRequestParams(
            name="fs_read_file",
            arguments={"path": "workspace/lpcmcp_SuperSecretToken123456.txt"},
        ),
    )
    assert res_secret.is_error is True
    secret_text = res_secret.content[0].text
    assert "lpcmcp_SuperSecretToken123456" not in secret_text
    assert "***REDACTED***" in secret_text

    # 6. Verify direct call_tool raises ToolError (never UnexpectedToolError) for known failures
    with pytest.raises(ToolError) as exc_info:
        await mcp.call_tool("fs_read_file", {"path": "workspace/nonexistent.txt"})
    assert not isinstance(exc_info.value, UnexpectedToolError)
    assert "[FILE_NOT_FOUND]" in str(exc_info.value)

    # 7. Audit log records semantic status codes instead of generic 'ERROR'
    recent = runtime.audit.recent(limit=10)
    statuses = {ev["status"] for ev in recent}
    assert "PATH_OUTSIDE_SANDBOX" in statuses
    assert "FILE_NOT_FOUND" in statuses
    assert "TEXT_NOT_FOUND" in statuses
    assert "AMBIGUOUS_MATCH" in statuses


def test_terminal_result_payload_includes_ok_and_redacted_error_summary() -> None:
    ok_res = CommandResult(
        command_id="echo_ok",
        trace_id="t1",
        executed_command="echo hi",
        cwd=".",
        shell="powershell",
        exit_code=0,
        stdout="hi\n",
        stderr="",
        truncated=False,
        timed_out=False,
        duration_ms=12.0,
    )
    ok_payload = _format_result_payload(ok_res)
    assert ok_payload["ok"] is True
    assert "error" not in ok_payload

    fail_res = CommandResult(
        command_id="git_fail",
        trace_id="t2",
        executed_command="git status",
        cwd=".",
        shell="powershell",
        exit_code=128,
        stdout="",
        stderr="fatal: auth failed for token=lpcmcp_SecretLeak9999999\n",
        truncated=False,
        timed_out=False,
        duration_ms=25.0,
    )
    fail_payload = _format_result_payload(fail_res)
    assert fail_payload["ok"] is False
    assert "exit" in fail_payload["error"].lower()
    assert "128" in fail_payload["error"]
    assert "lpcmcp_SecretLeak9999999" not in fail_payload["error"]
    assert "***REDACTED***" in fail_payload["error"]

    timeout_res = CommandResult(
        command_id="slow_cmd",
        trace_id="t3",
        executed_command="sleep 999",
        cwd=".",
        shell="powershell",
        exit_code=-1,
        stdout="",
        stderr="",
        truncated=False,
        timed_out=True,
        duration_ms=5000.0,
    )
    timeout_payload = _format_result_payload(timeout_res)
    assert timeout_payload["ok"] is False
    assert "timed out" in timeout_payload["error"].lower()
