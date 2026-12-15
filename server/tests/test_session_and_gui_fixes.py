"""Regression tests for stateless Streamable HTTP, 401 auth diagnostics, occluded window capture, and GUI OCR."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image as PILImage

from nekopilot.config import (
    AppConfig,
    AuthConfig,
    DeviceTrustConfig,
    GuiModuleConfig,
    ModulesConfig,
    OAuthConfig,
    ServerConfig,
    TokenEntry,
)
from nekopilot.modules import gui as gui_mod
from nekopilot.modules import gui_capture as gui_cap_mod
from nekopilot.runtime import RuntimeState
from nekopilot.security.gui_guard import WindowInfo
from nekopilot.server import (
    _StatelessSessionLogFilter,
    build_data_plane_app,
    build_mcp_server,
    configure_server_logging,
)

TEST_HOST = "127.0.0.1"
TEST_PORT = 18865
TEST_BASE = f"http://{TEST_HOST}:{TEST_PORT}"


def _build_app(tmp_path: Path) -> tuple[RuntimeState, Any, Any, str]:
    token_secret = "nekomcp_stateless_test_token_12345"
    cfg = AppConfig(
        server=ServerConfig(
            host=TEST_HOST,
            port=TEST_PORT,
            admin_port=18866,
            turbo_mode=True,
            allowed_hosts=[f"{TEST_HOST}:{TEST_PORT}", f"localhost:{TEST_PORT}"],
            audit_log_path=str(tmp_path / "audit.jsonl"),
            cache_dir=str(tmp_path / ".cache"),
        ),
        auth=AuthConfig(
            tokens=[
                TokenEntry(
                    id="test-agent",
                    token=token_secret,
                    allowed_modules=["filesystem", "terminal", "gui", "system"],
                )
            ],
            oauth=OAuthConfig(
                enabled=True,
                approval_passcode="123456",
                store_path=str(tmp_path / "oauth_store.json"),
            ),
            device_trust=DeviceTrustConfig(enabled=False),
        ),
        modules=ModulesConfig(
            gui=GuiModuleConfig(enabled=True, allow_fullscreen_capture=True),
        ),
        base_dir=tmp_path,
    )
    runtime = RuntimeState(cfg)
    mcp = build_mcp_server(runtime)
    data_app = build_data_plane_app(mcp, runtime)
    return runtime, mcp, data_app, token_secret


@pytest.mark.asyncio
async def test_streamable_http_is_stateless(tmp_path: Path) -> None:
    _, mcp, data_app, token_secret = _build_app(tmp_path)
    headers = {
        "Authorization": f"Bearer {token_secret}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }

    async with mcp.session_manager.run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=data_app),
            base_url=TEST_BASE,
        ) as client:
            r_init = await client.post(
                "/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-11-25",
                        "capabilities": {},
                        "clientInfo": {"name": "pytest", "version": "1.0"},
                    },
                },
            )
            assert r_init.status_code == 200
            assert "mcp-session-id" not in {k.lower() for k in r_init.headers.keys()}

            r_list = await client.post(
                "/mcp",
                headers=headers,
                json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            )
            assert r_list.status_code == 200
            body = r_list.json()
            names = {t["name"] for t in body["result"]["tools"]}
            assert "gui_screenshot" in names
            assert "gui_ocr_window" in names


@pytest.mark.asyncio
async def test_401_audit_records_sanitized_auth_reason(tmp_path: Path) -> None:
    runtime, _, data_app, _ = _build_app(tmp_path)

    client_rec = runtime.oauth.register_dynamic_client(
        {"client_name": "DiagClient", "redirect_uris": ["https://example.com/cb"]}
    )
    tok = runtime.oauth._issue_token_locked(client_rec, ["gui"])
    tok.expires_at = time.time() - 10.0

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=data_app),
        base_url=TEST_BASE,
    ) as client:
        r_missing = await client.post("/mcp", headers={"User-Agent": "TestProbe/1.0"}, json={})
        assert r_missing.status_code == 401
        assert r_missing.json()["reason"] == "missing_auth_header"

        r_expired = await client.post(
            "/mcp",
            headers={
                "Authorization": f"Bearer {tok.access_token}",
                "Mcp-Session-Id": "stale-session-123",
                "User-Agent": "TestProbe/1.0",
            },
            json={},
        )
        assert r_expired.status_code == 401
        assert r_expired.json()["reason"] == "token_expired"

        r_unknown = await client.post(
            "/mcp",
            headers={"Authorization": "Bearer nekooauth_nonexistent_value"},
            json={},
        )
        assert r_unknown.status_code == 401
        assert r_unknown.json()["reason"] == "unknown_token"

    auth_events = [e for e in runtime.audit.recent(limit=20) if e["tool"] == "auth"]
    reasons = [e["args"]["auth_reason"] for e in auth_events]
    assert "missing_auth_header" in reasons
    assert "token_expired" in reasons
    assert "unknown_token" in reasons
    expired_ev = next(e for e in auth_events if e["args"]["auth_reason"] == "token_expired")
    assert expired_ev["args"]["has_auth_header"] is True
    assert expired_ev["args"]["has_mcp_session_id"] is True
    assert expired_ev["args"]["auth_scheme"] == "bearer"


def test_occluded_window_prefers_print_window_and_ocr_meta(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, _, _, _ = _build_app(tmp_path)
    win = WindowInfo(
        hwnd=99999,
        title="Mock Game",
        process_name="game.exe",
        pid=1234,
        left=0,
        top=0,
        width=640,
        height=360,
    )
    non_black = PILImage.new("RGB", (640, 360), color=(40, 80, 120))

    monkeypatch.setattr(gui_cap_mod, "_is_window_foreground", lambda hwnd: False)
    monkeypatch.setattr(gui_cap_mod, "_capture_via_print_window", lambda hwnd, w, h: non_black)
    monkeypatch.setattr(
        gui_cap_mod,
        "_run_winrt_ocr",
        lambda path, scale_x=1.0, scale_y=1.0, language="": {
            "ok": True,
            "language": "zh-Hans-CN",
            "line_count": 1,
            "lines": [
                {
                    "text": "开始游戏",
                    "rel_x": 320,
                    "rel_y": 180,
                    "x": 280,
                    "y": 165,
                    "w": 80,
                    "h": 30,
                }
            ],
            "full_text": "开始游戏",
        },
    )

    res = gui_mod._capture_window_image(
        runtime, win, fmt="jpeg", quality=75, max_width=640, include_ocr=True
    )
    assert len(res) == 2
    meta = json.loads(res[1].text)
    assert meta["is_foreground"] is False
    assert meta["capture_method"] == "print_window"
    assert meta["ocr"]["ok"] is True
    assert meta["ocr"]["lines"][0]["text"] == "开始游戏"


def test_logging_filters_stateless_teardown_and_splits_streams(
    capsys: pytest.CaptureFixture[str],
) -> None:
    import logging

    flt = _StatelessSessionLogFilter()
    rec_none = logging.LogRecord("mcp.server.streamable_http", logging.INFO, "", 0, "Terminating session: None", (), None)
    rec_real = logging.LogRecord("mcp.server.streamable_http", logging.INFO, "", 0, "Terminating session: sess_123", (), None)
    rec_warn = logging.LogRecord("mcp.server.streamable_http", logging.WARNING, "", 0, "Terminating session: None", (), None)
    assert flt.filter(rec_none) is False
    assert flt.filter(rec_real) is True
    assert flt.filter(rec_warn) is True

    root = logging.getLogger()
    orig_handlers = list(root.handlers)
    try:
        configure_server_logging(split_streams=True)
        logging.getLogger("mcp.server.streamable_http").info("Terminating session: None")
        logging.getLogger("uvicorn.error").info("Application startup complete.")
        logging.getLogger("uvicorn.error").error("Address already in use")
        logging.getLogger("nekopilot.http").info("POST /mcp -> 200 (client=test, 5.0ms)")
        logging.getLogger("nekopilot.http").warning("POST /mcp -> 401 UNAUTHORIZED")

        captured = capsys.readouterr()
        assert "Terminating session: None" not in captured.out
        assert "Terminating session: None" not in captured.err
        assert "Application startup complete." not in captured.out
        assert "[ERROR] uvicorn: Address already in use" in captured.err
        assert "uvicorn.error" not in captured.err
        assert "POST /mcp -> 200" in captured.out
        assert "POST /mcp -> 200" not in captured.err
        assert "POST /mcp -> 401" in captured.err
        assert "POST /mcp -> 401" not in captured.out
    finally:
        for h in list(root.handlers):
            root.removeHandler(h)
        for h in orig_handlers:
            root.addHandler(h)
