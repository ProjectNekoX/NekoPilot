"""Strictly sandboxed & Turbo-capable Terminal Command MCP module with live Web echo."""

from __future__ import annotations

import asyncio
from typing import Any, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.types import ToolAnnotations

from local_pc_mcp.modules.base import guarded_tool
from local_pc_mcp.runtime import RuntimeState
from local_pc_mcp.security.audit import redact_secrets_in_text
from local_pc_mcp.security.cmd_guard import CmdGuard, CommandResult
from local_pc_mcp.security.path_guard import PathGuard


def _build_command_error_summary(result: CommandResult) -> str:
    if result.timed_out:
        return f"Command timed out after {result.duration_ms:.0f}ms (exit_code={result.exit_code})."
    if result.exit_code == 0:
        return ""
    snippet = ""
    for stream_text in (result.stderr, result.stdout):
        for raw_line in (stream_text or "").splitlines():
            cleaned = raw_line.strip()
            if cleaned:
                snippet = redact_secrets_in_text(cleaned)[:240]
                break
        if snippet:
            break
    if snippet:
        return f"Command exited with code {result.exit_code}: {snippet}"
    return f"Command exited with code {result.exit_code}."


def _format_result_payload(result: CommandResult) -> dict[str, Any]:
    ok = (not result.timed_out) and result.exit_code == 0
    payload: dict[str, Any] = {
        "ok": ok,
        "command_id": result.command_id,
        "trace_id": result.trace_id,
        "executed_command": result.executed_command,
        "cwd": result.cwd,
        "shell": result.shell,
        "exit_code": result.exit_code,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "truncated": result.truncated,
        "timed_out": result.timed_out,
        "duration_ms": result.duration_ms,
        "transcript": result.format_transcript(),
    }
    if not ok:
        payload["error"] = _build_command_error_summary(result)
    return payload


async def _emit_progress(ctx: Context, line_no: int, message: str) -> None:
    """Emit streaming terminal output via standard MCP progress notifications (avoids deprecated ctx.info SEP-2577)."""
    try:
        meta = getattr(ctx.request_context, "meta", None)
        if getattr(meta, "progressToken", None) is not None:
            await ctx.report_progress(progress=float(line_no), message=message)
    except Exception:
        pass


def _make_mcp_stream_callback(
    loop: asyncio.AbstractEventLoop, ctx: Context | None
):
    if ctx is None:
        return None
    emitted = {"lines": 0}

    def _on_chunk(stream: str, text: str) -> None:
        if emitted["lines"] >= 80:
            return
        cleaned = text.rstrip("\r\n")
        if not cleaned:
            return
        emitted["lines"] += 1
        line_no = emitted["lines"]
        prefix = "[stderr] " if stream == "stderr" else ""
        try:
            asyncio.run_coroutine_threadsafe(
                _emit_progress(ctx, line_no, f"{prefix}{cleaned[:300]}"),
                loop,
            )
        except Exception:
            pass

    return _on_chunk


def register_terminal_module(mcp: MCPServer, runtime: RuntimeState) -> None:
    cfg = runtime.config.modules.terminal
    if not cfg.enabled:
        return

    turbo = runtime.config.server.turbo_mode
    path_guard = PathGuard(runtime.config)
    cmd_guard = CmdGuard(runtime.config, path_guard, runtime)
    disabled = set(cfg.disabled_tools)

    if "term_list_rules" not in disabled:

        @mcp.tool(
            name="term_list_rules",
            description="List all allowlisted terminal command templates, permitted subcommands, and timeout limits.",
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "terminal", "term_list_rules")
        def term_list_rules() -> dict[str, Any]:
            rules = cmd_guard.list_rules()
            return {"count": len(rules), "rules": rules}

    if "term_exec" not in disabled:

        @mcp.tool(
            name="term_exec",
            description=(
                "Execute an allowlisted command by command_id with shell=False inside a sandbox working directory. "
                "Streams real-time output and returns full executed_command, stdout, stderr, and formatted transcript. "
                "Note: runs in an ephemeral Windows Job Object; any spawned child processes exit when the command finishes "
                "(use sys_launch_app for persistent desktop/background apps)."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "terminal", "term_exec")
        async def term_exec(
            command_id: str,
            args: list[str] | None = None,
            cwd: str = "workspace",
            timeout_sec: int | None = None,
            ctx: Context | None = None,
        ) -> dict[str, Any]:
            loop = asyncio.get_running_loop()
            cb = _make_mcp_stream_callback(loop, ctx)
            result = await asyncio.to_thread(
                cmd_guard.execute,
                command_id=command_id,
                args=args or [],
                cwd=cwd,
                timeout_sec=timeout_sec,
                on_chunk=cb,
            )
            return _format_result_payload(result)

    if turbo and "term_run_shell" not in disabled:

        @mcp.tool(
            name="term_run_shell",
            description=(
                "[TURBO MODE] Execute an arbitrary PowerShell or CMD command anywhere on the local PC. "
                "Streams live output to MCP clients and returns executed_command, transcript, stdout, and stderr. "
                "CRITICAL: runs inside an ephemeral Windows Job Object — ALL child processes spawned by this shell "
                "(including Start-Process, cmd /c start, background servers, or GUI apps) are terminated as soon as "
                "the command exits or times out; ALWAYS use sys_launch_app to launch persistent apps."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True
            ),
        )
        @guarded_tool(runtime, "terminal", "term_run_shell")
        async def term_run_shell(
            command: str,
            shell: Literal["powershell", "cmd"] = "powershell",
            cwd: str = "",
            timeout_sec: int = 60,
            ctx: Context | None = None,
        ) -> dict[str, Any]:
            loop = asyncio.get_running_loop()
            cb = _make_mcp_stream_callback(loop, ctx)
            result = await asyncio.to_thread(
                cmd_guard.execute_turbo_shell,
                command=command,
                shell_type=shell,
                cwd=cwd,
                timeout_sec=timeout_sec,
                on_chunk=cb,
            )
            return _format_result_payload(result)
