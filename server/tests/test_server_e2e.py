"""End-to-end tests for MCP Data Plane security middleware, dynamic tools, and Admin API."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from local_pc_mcp.admin_api import create_admin_app
from local_pc_mcp.config import (
    AppConfig,
    AuthConfig,
    FilesystemModuleConfig,
    GuiModuleConfig,
    ModulesConfig,
    ServerConfig,
    SystemModuleConfig,
    TerminalModuleConfig,
    TokenEntry,
)
from local_pc_mcp.runtime import RuntimeState
from local_pc_mcp.server import build_data_plane_app, build_mcp_server


def _build_test_stack(tmp_path: Path):
    ws = tmp_path / "sandbox"
    ws.mkdir()
    token_secret = "lpcmcp_test_secret_token_12345"
    readonly_token = "lpcmcp_fs_only_token_67890"

    cfg = AppConfig(
        server=ServerConfig(
            host="127.0.0.1",
            port=18765,
            admin_port=18766,
            allowed_hosts=["127.0.0.1:18765", "localhost:18765"],
            cors_allowed_origins=["https://agent.example.com"],
            audit_log_path=str(tmp_path / "audit.jsonl"),
        ),
        auth=AuthConfig(
            tokens=[
                TokenEntry(
                    id="full-agent",
                    token=token_secret,
                    allowed_modules=["filesystem", "system"],
                ),
                TokenEntry(
                    id="sys-only-agent",
                    token=readonly_token,
                    allowed_modules=["system"],
                ),
            ]
        ),
        modules=ModulesConfig(
            filesystem=FilesystemModuleConfig(
                enabled=True,
                allowed_roots={"workspace": str(ws)},
                soft_delete=True,
            ),
            terminal=TerminalModuleConfig(enabled=False),
            gui=GuiModuleConfig(enabled=False),
            system=SystemModuleConfig(enabled=True),
        ),
        base_dir=tmp_path,
    )
    runtime = RuntimeState(cfg)
    mcp = build_mcp_server(runtime)
    data_app = build_data_plane_app(mcp, runtime)
    admin_app = create_admin_app(runtime)
    return runtime, mcp, data_app, admin_app, ws, token_secret, readonly_token


@pytest.mark.asyncio
async def test_dynamic_module_registration(tmp_path: Path) -> None:
    _, mcp, _, _, _, _, _ = _build_test_stack(tmp_path)
    tools = await mcp.list_tools()
    tool_names = {t.name for t in tools}
    assert "fs_read_file" in tool_names
    assert "fs_write_file" in tool_names
    assert "sys_get_status" in tool_names
    # Disabled modules must not register any tools
    assert "term_exec" not in tool_names
    assert "gui_screenshot" not in tool_names


@pytest.mark.asyncio
async def test_security_middleware_host_cors_pna_auth_and_panic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOCAL_PC_MCP_ADMIN_SECRET", "super-admin-secret")
    runtime, _, data_app, admin_app, _, token_secret, _ = _build_test_stack(tmp_path)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=data_app),
        base_url="http://127.0.0.1:18765",
    ) as client:
        # 1. DNS rebinding host rejection
        r_host = await client.post(
            "/mcp",
            headers={"Host": "evil.attacker.com", "Authorization": f"Bearer {token_secret}"},
            json={},
        )
        assert r_host.status_code == 403

        # 2. Disallowed CORS origin rejected
        r_bad_origin = await client.options(
            "/mcp",
            headers={"Origin": "https://evil.site"},
        )
        assert r_bad_origin.status_code == 403

        # 3. Allowed CORS + Private Network Access (PNA) preflight succeeds
        r_pna = await client.options(
            "/mcp",
            headers={
                "Origin": "https://agent.example.com",
                "Access-Control-Request-Private-Network": "true",
            },
        )
        assert r_pna.status_code == 204
        assert r_pna.headers.get("access-control-allow-origin") == "https://agent.example.com"
        assert r_pna.headers.get("access-control-allow-private-network") == "true"

        # 4. Missing or wrong Bearer token rejected with 401
        r_noauth = await client.post("/mcp", json={})
        assert r_noauth.status_code == 401

        # 5. Panic lockdown via Admin API blocks MCP plane with 503
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=admin_app),
            base_url="http://127.0.0.1:18766",
        ) as admin_client:
            # Admin without secret rejected
            assert (await admin_client.get("/admin/health")).status_code == 401
            # Admin with proxy forwarding header rejected
            assert (
                await admin_client.get(
                    "/admin/health",
                    headers={
                        "X-Admin-Secret": "super-admin-secret",
                        "X-Forwarded-For": "1.2.3.4",
                    },
                )
            ).status_code == 403

            r_panic = await admin_client.post(
                "/admin/panic",
                headers={"X-Admin-Secret": "super-admin-secret"},
                json={"reason": "unit test panic"},
            )
            assert r_panic.status_code == 200
            assert runtime.is_locked_down is True

            r_blocked = await client.post(
                "/mcp",
                headers={"Authorization": f"Bearer {token_secret}"},
                json={},
            )
            assert r_blocked.status_code == 503
            assert r_blocked.json()["error"] == "SERVER_LOCKED"

            # Resume from panic
            r_resume = await admin_client.post(
                "/admin/resume",
                headers={"X-Admin-Secret": "super-admin-secret"},
            )
            assert r_resume.status_code == 200
            assert runtime.is_locked_down is False


@pytest.mark.asyncio
async def test_mcp_filesystem_tools_and_soft_delete(tmp_path: Path) -> None:
    runtime, mcp, _, _, ws, _, _ = _build_test_stack(tmp_path)

    # Write a file inside workspace
    await mcp.call_tool(
        "fs_write_file",
        {"path": "workspace/notes.txt", "content": "line1\nline2\n", "overwrite": True},
    )
    assert (ws / "notes.txt").read_text(encoding="utf-8") == "line1\nline2\n"

    # Read it back
    res = await mcp.call_tool("fs_read_file", {"path": "workspace/notes.txt"})
    payload_text = str(res)
    assert "line1" in payload_text

    # Soft delete moves into .mcp_trash
    await mcp.call_tool("fs_delete_file", {"path": "workspace/notes.txt"})
    assert not (ws / "notes.txt").exists()
    trash_files = list((ws / ".mcp_trash").glob("*_notes.txt"))
    assert len(trash_files) == 1

    # Verify audit log captured ALLOW decisions
    events = runtime.audit.recent(limit=20)
    tools_logged = [e["tool"] for e in events]
    assert "fs_write_file" in tools_logged
    assert "fs_delete_file" in tools_logged
    assert all(e["decision"] == "ALLOW" for e in events if e["tool"].startswith("fs_"))

    # Verify capabilities resource returns JSON with server_time and usage_guidelines
    res_caps = await mcp.read_resource("sandbox://capabilities")
    raw_str = res_caps[0].content if isinstance(res_caps, list) else str(res_caps)
    parsed = json.loads(raw_str)
    assert parsed["sandbox_mode"] == "strict"
    assert "filesystem" in parsed["enabled_modules"]
    assert parsed["server_time"]["suggested_workspace_dir"].startswith("workspace/")
    assert any(g["id"] == "workspace_daily_subdir" for g in parsed["usage_guidelines"])

    # Verify sys_get_capabilities tool and nekopilot_usage_guide prompt work identically
    tool_caps_res = await mcp.call_tool("sys_get_capabilities", {})
    tool_caps = json.loads(tool_caps_res.content[0].text)
    assert tool_caps["sandbox_mode"] == parsed["sandbox_mode"]
    assert tool_caps["enabled_modules"] == parsed["enabled_modules"]

    prompts = await mcp.list_prompts()
    assert any(p.name == "nekopilot_usage_guide" for p in prompts)
    guide_prompt = await mcp.get_prompt("nekopilot_usage_guide")
    prompt_text = "\n".join(str(m.content) for m in guide_prompt.messages)
    assert "sys_launch_app" in prompt_text
    assert parsed["server_time"]["suggested_workspace_dir"] in prompt_text
