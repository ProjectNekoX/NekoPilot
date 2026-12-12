"""Tests for streaming command echo, formatted transcript, and confirming /live viewer is removed."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from local_pc_mcp.config import (
    AppConfig,
    AuthConfig,
    FilesystemModuleConfig,
    ModulesConfig,
    OAuthConfig,
    ServerConfig,
    TerminalModuleConfig,
)
from local_pc_mcp.runtime import RuntimeState
from local_pc_mcp.security.cmd_guard import CmdGuard
from local_pc_mcp.security.path_guard import PathGuard
from local_pc_mcp.server import build_data_plane_app, build_mcp_server


@pytest.mark.asyncio
async def test_streaming_command_echo_and_no_live_route(tmp_path: Path) -> None:
    ws = tmp_path / "sandbox"
    ws.mkdir()
    cfg = AppConfig(
        server=ServerConfig(
            host="127.0.0.1",
            port=18965,
            admin_port=18966,
            turbo_mode=True,
            allowed_hosts=["127.0.0.1:18965", "localhost:18965"],
            audit_log_path=str(tmp_path / "audit.jsonl"),
            cache_dir=str(tmp_path / ".cache"),
        ),
        auth=AuthConfig(
            oauth=OAuthConfig(
                enabled=True,
                approval_passcode="778899",
                store_path=str(tmp_path / "oauth_store.json"),
            )
        ),
        modules=ModulesConfig(
            filesystem=FilesystemModuleConfig(enabled=True, allowed_roots={"workspace": str(ws)}),
            terminal=TerminalModuleConfig(enabled=True),
        ),
        base_dir=tmp_path,
    )
    runtime = RuntimeState(cfg)
    mcp = build_mcp_server(runtime)
    data_app = build_data_plane_app(mcp, runtime)

    streamed_chunks: list[tuple[str, str]] = []
    guard = CmdGuard(cfg, PathGuard(cfg), runtime)
    res = guard.execute_turbo_shell(
        "echo MCP_ECHO_OK",
        shell_type="cmd",
        cwd=str(ws),
        on_chunk=lambda s, t: streamed_chunks.append((s, t)),
    )
    assert res.exit_code == 0
    assert res.executed_command == "echo MCP_ECHO_OK"
    assert "MCP_ECHO_OK" in res.format_transcript()
    assert any("MCP_ECHO_OK" in txt for _, txt in streamed_chunks)

    # Confirm /live is no longer exposed as a public endpoint
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=data_app),
        base_url="http://127.0.0.1:18965",
    ) as client:
        r_live = await client.get("/live")
        assert r_live.status_code == 401
