"""Unit tests for BrowserGuard and native CDP browser MCP module."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path
from typing import Any

import pytest
from PIL import Image as PILImage

from local_pc_mcp.config import (
    AppConfig,
    BrowserModuleConfig,
    FilesystemModuleConfig,
    GuiModuleConfig,
    ModulesConfig,
    ServerConfig,
)
from local_pc_mcp.modules import browser as browser_mod
from local_pc_mcp.runtime import RuntimeState
from local_pc_mcp.security.browser_guard import BrowserGuard
from local_pc_mcp.security.path_guard import SandboxViolationError
from local_pc_mcp.server import build_mcp_server

_SCHEME_HTTP = "http"
_SCHEME_HTTPS = "https"
_LOOPBACK_IP = "127.0.0.1"


def _make_browser_server(
    tmp_path: Path,
    *,
    enabled: bool = True,
    turbo: bool = False,
    allow_eval_js: bool = False,
    allowed_domains: list[str] | None = None,
    denied_domains: list[str] | None = None,
) -> tuple[RuntimeState, Any, Path]:
    ws = tmp_path / "workspace"
    ws.mkdir(exist_ok=True)
    cfg = AppConfig(
        server=ServerConfig(
            turbo_mode=turbo,
            admin_port=8766,
            audit_log_path=str(tmp_path / "audit.jsonl"),
            cache_dir=str(tmp_path / ".cache"),
        ),
        modules=ModulesConfig(
            filesystem=FilesystemModuleConfig(enabled=True, allowed_roots={"workspace": str(ws)}),
            gui=GuiModuleConfig(enabled=True, allow_clipboard=True, show_control_indicator=False),
            browser=BrowserModuleConfig(
                enabled=enabled,
                mode="managed",
                debug_port=9333,
                allow_eval_js=allow_eval_js,
                allowed_domains=allowed_domains or [],
                denied_domains=denied_domains or [],
            ),
        ),
        base_dir=tmp_path,
    )
    runtime = RuntimeState(cfg)
    mcp = build_mcp_server(runtime)
    return runtime, mcp, ws


def test_browser_guard_strict_and_turbo_rules(tmp_path: Path) -> None:
    strict_cfg = AppConfig(
        server=ServerConfig(turbo_mode=False, admin_port=8766),
        modules=ModulesConfig(
            browser=BrowserModuleConfig(
                enabled=True,
                allowed_domains=["example.test", "*.docs.test"],
                denied_domains=["bank.example.test"],
            )
        ),
        base_dir=tmp_path,
    )
    sg = BrowserGuard(strict_cfg)

    # Allowed domains + auto https normalization
    assert sg.validate_url("example.test/page") == f"{_SCHEME_HTTPS}://example.test/page"
    assert sg.validate_url(f"{_SCHEME_HTTPS}://api.docs.test/v1") == f"{_SCHEME_HTTPS}://api.docs.test/v1"
    assert sg.validate_url("about:blank") == "about:blank"

    # Admin plane MUST be blocked
    for admin_url in (
        f"{_SCHEME_HTTP}://{_LOOPBACK_IP}:8766/admin/health",
        f"{_SCHEME_HTTP}://localhost:8766/admin/panic",
    ):
        with pytest.raises(SandboxViolationError) as exc:
            sg.validate_url(admin_url)
        assert exc.value.code == "BROWSER_URL_BLOCKED"

    # Denied domain & non-allowlisted domain & dangerous schemes blocked
    for blocked in (
        f"{_SCHEME_HTTPS}://bank.example.test/login",
        f"{_SCHEME_HTTPS}://other.invalid/path",
        "file:///C:/Windows/win.ini",
        "chrome://settings",
        "javascript:alert(1)",
        f"{_SCHEME_HTTP}://169.254.169.254/latest/meta-data/",
    ):
        with pytest.raises(SandboxViolationError) as exc:
            sg.validate_url(blocked)
        assert exc.value.code == "BROWSER_URL_BLOCKED"

    with pytest.raises(SandboxViolationError) as exc_js:
        sg.check_eval_js_allowed()
    assert exc_js.value.code == "BROWSER_JS_DISABLED"

    # Turbo Mode: relaxes allowlist & file://, but STILL permanently blocks admin plane, denied_domains, javascript:
    turbo_cfg = strict_cfg.model_copy(
        update={"server": ServerConfig(turbo_mode=True, admin_port=8766)}
    )
    tg = BrowserGuard(turbo_cfg)
    assert tg.validate_url(f"{_SCHEME_HTTPS}://any-site.test/") == f"{_SCHEME_HTTPS}://any-site.test/"
    assert tg.validate_url("file:///C:/tmp/test.html") == "file:///C:/tmp/test.html"
    tg.check_eval_js_allowed()  # allowed in Turbo

    for hard_blocked in (
        f"{_SCHEME_HTTP}://{_LOOPBACK_IP}:8766/admin/health",
        f"{_SCHEME_HTTPS}://bank.example.test/pay",
        "javascript:void(0)",
    ):
        with pytest.raises(SandboxViolationError) as exc:
            tg.validate_url(hard_blocked)
        assert exc.value.code == "BROWSER_URL_BLOCKED"


class _FakeCdpConn:
    """Minimal in-memory fake CDP connection for testing browser tools without launching Chrome."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.url = f"{_SCHEME_HTTPS}://example.test/home"
        self.title = "Example Home"
        self.logs: list[dict[str, Any]] = [
            {"ts": "12:00:00", "kind": "console", "level": "info", "text": "boot ok"},
            {"ts": "12:00:01", "kind": "console", "level": "error", "text": "TypeError: boom"},
            {"ts": "12:00:02", "kind": "network", "level": "error", "status": 500, "text": "HTTP 500"},
        ]

    async def send(self, method: str, params: dict[str, Any] | None = None, *, timeout: float = 20.0) -> dict[str, Any]:
        params = params or {}
        self.sent.append((method, params))
        if method == "Page.navigate":
            self.url = str(params.get("url") or self.url)
            return {"frameId": "F1"}
        if method == "Page.captureScreenshot":
            buf = io.BytesIO()
            PILImage.new("RGB", (64, 48), color=(240, 180, 200)).save(buf, format="PNG")
            return {"data": base64.b64encode(buf.getvalue()).decode("ascii")}
        if method == "DOM.getDocument":
            return {"root": {"nodeId": 1}}
        if method == "DOM.querySelector":
            return {"nodeId": 42}
        if method == "DOM.setFileInputFiles":
            return {}
        if method == "Runtime.evaluate":
            expr = str(params.get("expression") or "")
            if "data-nekopilot-ref" in expr and "INTERACTIVE_SEL" in expr:
                return {
                    "result": {
                        "value": {
                            "url": self.url,
                            "title": self.title,
                            "viewport": {"width": 1280, "height": 860, "scroll_x": 0, "scroll_y": 0, "scroll_height": 1800},
                            "element_count": 2,
                            "elements": [
                                {"ref": "@e1", "tag": "input", "role": "textbox", "text": "Search"},
                                {"ref": "@e2", "tag": "button", "role": "button", "text": "Submit"},
                            ],
                            "text": "Welcome to Example Home",
                            "text_truncated": False,
                        }
                    }
                }
            if "readyState" in expr:
                return {"result": {"value": {"url": self.url, "title": self.title, "readyState": "complete"}}}
            if "el.scrollIntoView" in expr and "Math.round(r.left" in expr:
                return {"result": {"value": {"x": 120, "y": 240, "tag": "button", "text": "Submit"}}}
            if "el.focus()" in expr:
                return {"result": {"value": {"tag": "input", "type": "text"}}}
            if "el.options" in expr:
                return {"result": {"value": {"found": True, "ok": True, "value": "jp", "label": "Japan"}}}
            if "window.scrollBy" in expr:
                return {"result": {"value": {"scroll_x": 0, "scroll_y": 400, "scroll_height": 1800}}}
            if "bodyTxt.includes" in expr:
                return {"result": {"value": {"ok": True, "url": self.url, "title": self.title}}}
            if "window.location.href" in expr and "document.title" in expr:
                return {"result": {"value": {"url": self.url, "title": self.title}}}
            if "secret_demo" in expr:
                return {"result": {"value": {"token": "lpcmcp_abcdefghijklmnopqrstuvwxyz123456"}}}
            return {"result": {"value": {"ok": True}}}
        return {}

    def get_logs(self, *, kind: str = "all", only_errors: bool = False, limit: int = 50, clear: bool = False) -> list[dict[str, Any]]:
        out = [
            x
            for x in self.logs
            if (kind == "all" or x["kind"] == kind)
            and (not only_errors or x["level"] in ("error", "warning", "warn"))
        ]
        if clear:
            self.logs.clear()
        return out[:limit]


@pytest.mark.asyncio
async def test_browser_module_registration_and_disabled_state(tmp_path: Path) -> None:
    _, mcp_disabled, _ = _make_browser_server(tmp_path, enabled=False)
    names_disabled = {t.name for t in await mcp_disabled.list_tools()}
    assert "browser_tabs" not in names_disabled
    assert "browser_snapshot" not in names_disabled

    _, mcp_enabled, _ = _make_browser_server(tmp_path, enabled=True)
    names_enabled = {t.name for t in await mcp_enabled.list_tools()}
    for expected in (
        "browser_tabs",
        "browser_navigate",
        "browser_snapshot",
        "browser_screenshot",
        "browser_click",
        "browser_type",
        "browser_select",
        "browser_scroll_and_key",
        "browser_wait",
        "browser_upload_file",
        "browser_eval_js",
        "browser_inspect_logs",
    ):
        assert expected in names_enabled


@pytest.mark.asyncio
async def test_browser_tools_end_to_end_with_fake_cdp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, mcp, ws = _make_browser_server(
        tmp_path,
        enabled=True,
        turbo=False,
        allow_eval_js=False,
        allowed_domains=["example.test"],
    )
    fake_conn = _FakeCdpConn()
    fake_tab = {"tab_id": "TAB_1", "title": "Example Home", "url": fake_conn.url, "ws_url": "ws://fake"}

    async def _fake_get_active(self, tab_id: str = ""):
        return fake_tab, fake_conn

    async def _fake_list_tabs(self):
        return [fake_tab]

    monkeypatch.setattr(browser_mod.BrowserSessionManager, "get_active_conn", _fake_get_active)
    monkeypatch.setattr(browser_mod.BrowserSessionManager, "list_page_tabs", _fake_list_tabs)
    monkeypatch.setattr(
        browser_mod,
        "analyze_image_via_vision_bridge",
        lambda raw, mime, prompt: {"ok": True, "provider": "mock", "text": "Mock page description"},
    )
    monkeypatch.setattr(
        browser_mod,
        "run_winrt_ocr",
        lambda path, scale_x=1.0, scale_y=1.0: {"ok": True, "line_count": 1, "lines": [{"text": "Example"}]},
    )

    # 1. Tabs list
    res_tabs = await mcp.call_tool("browser_tabs", {"action": "list"})
    tabs_data = json.loads(res_tabs.content[0].text)
    assert tabs_data["count"] == 1 and tabs_data["tabs"][0]["tab_id"] == "TAB_1"

    # 2. Navigate allowed URL & reject forbidden admin port
    res_nav = await mcp.call_tool(
        "browser_navigate", {"url": f"{_SCHEME_HTTPS}://example.test/docs", "wait_sec": 0.1}
    )
    assert json.loads(res_nav.content[0].text)["url"] == f"{_SCHEME_HTTPS}://example.test/docs"

    with pytest.raises(Exception) as exc_admin:
        await mcp.call_tool(
            "browser_navigate", {"url": f"{_SCHEME_HTTP}://{_LOOPBACK_IP}:8766/admin/health"}
        )
    assert "BROWSER_URL_BLOCKED" in str(exc_admin.value)

    # 3. Snapshot returns @eN interactive refs
    res_snap = await mcp.call_tool("browser_snapshot", {"mode": "interactive"})
    snap = json.loads(res_snap.content[0].text)
    assert snap["element_count"] == 2
    assert snap["elements"][0]["ref"] == "@e1"

    # 4. Click, Type, Select, Scroll & Key, Wait
    res_click = await mcp.call_tool("browser_click", {"ref": "@e2"})
    assert json.loads(res_click.content[0].text)["x"] == 120

    res_type = await mcp.call_tool(
        "browser_type", {"ref": "@e1", "text": "hello world", "press_enter": True}
    )
    assert json.loads(res_type.content[0].text)["chars_typed"] == 11
    assert any(m == "Input.insertText" and p.get("text") == "hello world" for m, p in fake_conn.sent)

    res_sel = await mcp.call_tool("browser_select", {"ref": "@e3", "value": "jp"})
    assert json.loads(res_sel.content[0].text)["value"] == "jp"

    res_sk = await mcp.call_tool(
        "browser_scroll_and_key", {"scroll_y": 400, "keys": ["Control", "a"]}
    )
    sk_data = json.loads(res_sk.content[0].text)
    assert sk_data["scrolled"]["scroll_y"] == 400
    assert sk_data["keys_sent"] == ["Control", "a"]

    res_wait = await mcp.call_tool("browser_wait", {"text": "Example", "timeout_sec": 1.0})
    assert json.loads(res_wait.content[0].text)["found"] is True

    # 5. Upload file validates workspace PathGuard
    up_file = ws / "report.txt"
    up_file.write_text("demo", encoding="utf-8")
    res_up = await mcp.call_tool(
        "browser_upload_file", {"path": "workspace/report.txt", "selector": "input[type=file]"}
    )
    assert json.loads(res_up.content[0].text)["uploaded"] is True
    assert any(m == "DOM.setFileInputFiles" for m, _ in fake_conn.sent)

    with pytest.raises(Exception) as exc_escape:
        await mcp.call_tool(
            "browser_upload_file", {"path": "workspace/../outside.txt", "selector": "input[type=file]"}
        )
    assert "PATH_OUTSIDE_SANDBOX" in str(exc_escape.value)

    # 6. Screenshot with analyze_prompt returns pure-text vision + OCR
    res_shot = await mcp.call_tool("browser_screenshot", {"analyze_prompt": "Describe page"})
    shot_data = json.loads(res_shot.content[0].text)
    assert shot_data["vision"]["text"] == "Mock page description"
    assert shot_data["ocr"]["ok"] is True

    # 7. eval_js is blocked when allow_eval_js=False in strict mode
    with pytest.raises(Exception) as exc_js:
        await mcp.call_tool("browser_eval_js", {"expression": "1 + 1"})
    assert "BROWSER_JS_DISABLED" in str(exc_js.value)

    # 8. Inspect logs filters errors cleanly
    res_logs = await mcp.call_tool("browser_inspect_logs", {"kind": "all", "only_errors": True})
    logs_data = json.loads(res_logs.content[0].text)
    assert logs_data["count"] == 2
    assert all(item["level"] == "error" for item in logs_data["logs"])


@pytest.mark.asyncio
async def test_browser_eval_js_redacts_secrets_when_enabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, mcp, _ = _make_browser_server(tmp_path, enabled=True, allow_eval_js=True)
    fake_conn = _FakeCdpConn()
    fake_tab = {"tab_id": "TAB_1", "title": "T", "url": fake_conn.url, "ws_url": "ws://fake"}

    async def _fake_get_active(self, tab_id: str = ""):
        return fake_tab, fake_conn

    monkeypatch.setattr(browser_mod.BrowserSessionManager, "get_active_conn", _fake_get_active)

    res = await mcp.call_tool("browser_eval_js", {"expression": "secret_demo"})
    data = json.loads(res.content[0].text)
    assert "lpcmcp_abcdefghijklmnopqrstuvwxyz123456" not in data["result"]
    assert "REDACTED" in data["result"]
