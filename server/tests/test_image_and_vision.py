"""Tests for fs_read_image, gui_screenshot clipboard copy, and gui_analyze_image (Vision Bridge + OCR fallback)."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest
from PIL import Image as PILImage

from nekopilot.config import (
    AppConfig,
    FilesystemModuleConfig,
    GuiModuleConfig,
    ModulesConfig,
    ServerConfig,
    WindowRuleConfig,
)
from nekopilot.modules import filesystem as fs_mod
from nekopilot.modules import gui as gui_mod
from nekopilot.modules import gui_capture as gui_cap_mod
from nekopilot.modules import image_utils as img_mod
from nekopilot.runtime import RuntimeState
from nekopilot.security.gui_guard import WindowInfo
from nekopilot.server import build_mcp_server


def _make_image_server(
    tmp_path: Path,
    *,
    turbo: bool = False,
    allow_clipboard: bool = True,
    allow_fullscreen: bool = False,
) -> tuple[RuntimeState, Any, Path]:
    ws = tmp_path / "sandbox"
    ws.mkdir(parents=True, exist_ok=True)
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
            gui=GuiModuleConfig(
                enabled=True,
                allow_clipboard=allow_clipboard,
                allow_fullscreen_capture=allow_fullscreen,
                show_control_indicator=False,
                allowed_windows=[WindowRuleConfig(process_name="notepad.exe", title_regex=".*")],
            ),
        ),
        base_dir=tmp_path,
    )
    runtime = RuntimeState(cfg)
    mcp = build_mcp_server(runtime)
    return runtime, mcp, ws


class _FakeHTTPResponse:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._data = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._data

    def __enter__(self) -> "_FakeHTTPResponse":
        return self

    def __exit__(self, *args: Any) -> bool:
        return False


@pytest.mark.asyncio
async def test_fs_read_image_returns_image_content_ocr_and_clipboard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, mcp, ws = _make_image_server(tmp_path, allow_clipboard=True)

    # Create RGBA PNG with transparency to verify RGB flattening for JPEG output
    img_path = ws / "sample.png"
    PILImage.new("RGBA", (320, 180), color=(226, 88, 141, 200)).save(img_path, format="PNG")

    copied_sizes: list[tuple[int, int]] = []
    monkeypatch.setattr(
        fs_mod,
        "copy_pil_image_to_clipboard",
        lambda pil_img: copied_sizes.append(pil_img.size) or True,
    )
    monkeypatch.setattr(
        fs_mod,
        "run_winrt_ocr",
        lambda p, scale_x=1.0, scale_y=1.0, language="": {
            "ok": True,
            "language": "zh-Hans-CN",
            "line_count": 1,
            "lines": [{"text": "NekoPilot", "rel_x": 100, "rel_y": 50, "x": 60, "y": 40, "w": 80, "h": 20}],
            "full_text": "NekoPilot",
        },
    )

    res = await mcp.call_tool(
        "fs_read_image",
        {
            "path": "workspace/sample.png",
            "format": "jpeg",
            "include_ocr": True,
            "copy_to_clipboard": True,
        },
    )
    assert len(res.content) == 2
    assert res.content[0].type == "image"
    assert res.content[0].mime_type == "image/jpeg"
    assert res.content[1].type == "text"

    meta = json.loads(res.content[1].text)
    assert meta["path"] == "workspace/sample.png"
    assert meta["source_format"] == "png"
    assert meta["original_size"] == {"width": 320, "height": 180}
    assert meta["copied_to_clipboard"] is True
    assert meta["ocr"]["ok"] is True
    assert meta["ocr"]["full_text"] == "NekoPilot"
    assert copied_sizes == [(320, 180)]


@pytest.mark.asyncio
async def test_fs_read_image_blocks_non_image_and_disabled_clipboard(
    tmp_path: Path,
) -> None:
    _, mcp, ws = _make_image_server(tmp_path, allow_clipboard=False)
    (ws / "notes.txt").write_text("not an image", encoding="utf-8")
    PILImage.new("RGB", (64, 64), color=(10, 20, 30)).save(ws / "pic.png", format="PNG")

    with pytest.raises(Exception) as exc_ext:
        await mcp.call_tool("fs_read_image", {"path": "workspace/notes.txt"})
    assert "UNSUPPORTED_IMAGE_FORMAT" in str(exc_ext.value)

    with pytest.raises(Exception) as exc_clip:
        await mcp.call_tool(
            "fs_read_image", {"path": "workspace/pic.png", "copy_to_clipboard": True}
        )
    assert "CLIPBOARD_DISABLED" in str(exc_clip.value)


@pytest.mark.asyncio
async def test_gui_screenshot_copy_to_clipboard_and_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, mcp_allowed, _ = _make_image_server(tmp_path / "a", allow_clipboard=True)
    fake_win = WindowInfo(
        hwnd=4242,
        title="Untitled - Notepad",
        process_name="notepad.exe",
        pid=999,
        left=0,
        top=0,
        width=400,
        height=300,
    )
    fake_img = PILImage.new("RGB", (400, 300), color=(240, 220, 230))
    monkeypatch.setattr(gui_mod.GuiGuard, "verify_window_allowed", lambda self, wid: fake_win)
    monkeypatch.setattr(gui_cap_mod, "_grab_window_pil", lambda w, prefer_background=False: (fake_img, "print_window", False))
    monkeypatch.setattr(gui_mod, "_grab_window_pil", lambda w, prefer_background=False: (fake_img, "print_window", False))

    copied: list[tuple[int, int]] = []
    monkeypatch.setattr(
        gui_cap_mod,
        "copy_pil_image_to_clipboard",
        lambda pil_img: copied.append(pil_img.size) or True,
    )
    monkeypatch.setattr(
        gui_mod,
        "copy_pil_image_to_clipboard",
        lambda pil_img: copied.append(pil_img.size) or True,
    )

    res = await mcp_allowed.call_tool(
        "gui_screenshot",
        {"window_id": 4242, "background": True, "copy_to_clipboard": True},
    )
    meta = json.loads(res.content[1].text)
    assert meta["copied_to_clipboard"] is True
    assert copied == [(400, 300)]

    _, mcp_denied, _ = _make_image_server(tmp_path / "b", allow_clipboard=False)
    with pytest.raises(Exception) as exc:
        await mcp_denied.call_tool(
            "gui_screenshot",
            {"window_id": 4242, "background": True, "copy_to_clipboard": True},
        )
    assert "CLIPBOARD_DISABLED" in str(exc.value)


@pytest.mark.asyncio
async def test_gui_analyze_image_unconfigured_falls_back_to_ocr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key in (
        "NEKOPILOT_VISION_PROVIDER",
        "NEKOPILOT_VISION_BASE_URL",
        "NEKOPILOT_VISION_API_KEY",
        "NEKOPILOT_VISION_MODEL",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "OPENAI_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)

    _, mcp, ws = _make_image_server(tmp_path)
    img_path = ws / "ui.png"
    PILImage.new("RGB", (240, 120), color=(255, 255, 255)).save(img_path, format="PNG")
    monkeypatch.setattr(
        gui_mod,
        "_run_winrt_ocr",
        lambda p, scale_x=1.0, scale_y=1.0, language="": {
            "ok": True,
            "language": "zh-Hans-CN",
            "line_count": 1,
            "lines": [{"text": "设置", "rel_x": 50, "rel_y": 20, "x": 30, "y": 10, "w": 40, "h": 20}],
            "full_text": "设置",
        },
    )

    res = await mcp.call_tool(
        "gui_analyze_image",
        {"path": "workspace/ui.png", "prompt": "这是什么界面？"},
    )
    data = json.loads(res.content[0].text)
    assert data["source"] == "file"
    assert data["vision"]["ok"] is False
    assert data["vision"]["configured"] is False
    assert "setup_hint" in data["vision"]
    assert data["ocr"]["ok"] is True
    assert data["ocr"]["full_text"] == "设置"


@pytest.mark.asyncio
async def test_gui_analyze_image_gemini_and_openai_bridges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, mcp, ws = _make_image_server(tmp_path)
    img_path = ws / "chart.png"
    PILImage.new("RGB", (300, 200), color=(100, 150, 200)).save(img_path, format="PNG")

    # 1. Gemini Vision Bridge
    for key in (
        "NEKOPILOT_VISION_PROVIDER",
        "NEKOPILOT_VISION_BASE_URL",
        "NEKOPILOT_VISION_API_KEY",
        "NEKOPILOT_VISION_MODEL",
        "OPENAI_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")

    seen_requests: list[tuple[str, dict[str, str], dict[str, Any]]] = []

    def _fake_urlopen(req: Any, timeout: float = 45.0) -> _FakeHTTPResponse:
        body = json.loads(req.data.decode("utf-8"))
        headers = {k.lower(): v for k, v in req.header_items()}
        seen_requests.append((req.full_url, headers, body))
        if "generateContent" in req.full_url:
            return _FakeHTTPResponse(
                {"candidates": [{"content": {"parts": [{"text": "这是一张蓝色渐变折线图"}]}}]}
            )
        return _FakeHTTPResponse(
            {"choices": [{"message": {"content": "OpenAI/Ollama 识别结果：蓝色背景测试图"}}]}
        )

    monkeypatch.setattr(img_mod.urllib.request, "urlopen", _fake_urlopen)

    res_gemini = await mcp.call_tool(
        "gui_analyze_image",
        {"path": "workspace/chart.png", "prompt": "描述图片", "include_ocr": False},
    )
    data_g = json.loads(res_gemini.content[0].text)
    assert data_g["vision"]["ok"] is True
    assert data_g["vision"]["provider"] == "gemini"
    assert data_g["vision"]["model"] == "gemini-3.5-flash-lite"
    assert "蓝色渐变折线图" in data_g["vision"]["analysis"]
    assert seen_requests[0][1].get("x-goog-api-key") == "test-gemini-key"

    # 2. Local Ollama OpenAI-compatible Vision Bridge (no API key required for loopback)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("NEKOPILOT_VISION_BASE_URL", "http" + "://127.0.0.1:11434/v1")

    res_ollama = await mcp.call_tool(
        "gui_analyze_image",
        {"path": "workspace/chart.png", "prompt": "描述图片", "include_ocr": False},
    )
    data_o = json.loads(res_ollama.content[0].text)
    assert data_o["vision"]["ok"] is True
    assert data_o["vision"]["provider"] == "openai"
    assert data_o["vision"]["model"] == "qwen2.5vl:7b"
    assert "Ollama 识别结果" in data_o["vision"]["analysis"]
    assert seen_requests[1][0].endswith("/chat/completions")


@pytest.mark.asyncio
async def test_gui_analyze_image_window_capture_and_fullscreen_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key in (
        "NEKOPILOT_VISION_PROVIDER",
        "NEKOPILOT_VISION_BASE_URL",
        "NEKOPILOT_VISION_API_KEY",
        "NEKOPILOT_VISION_MODEL",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "OPENAI_API_KEY",
    ):
        monkeypatch.delenv(key, raising=False)

    _, mcp, _ = _make_image_server(tmp_path, allow_fullscreen=False)

    with pytest.raises(Exception) as exc_fs:
        await mcp.call_tool("gui_analyze_image", {"window_id": 0})
    assert "FULLSCREEN_CAPTURE_BLOCKED" in str(exc_fs.value)

    fake_win = WindowInfo(
        hwnd=5555,
        title="Demo Window",
        process_name="notepad.exe",
        pid=1234,
        left=0,
        top=0,
        width=320,
        height=240,
    )
    fake_img = PILImage.new("RGB", (320, 240), color=(250, 240, 245))
    monkeypatch.setattr(gui_mod.GuiGuard, "verify_window_allowed", lambda self, wid: fake_win)
    monkeypatch.setattr(
        gui_mod,
        "_grab_window_pil",
        lambda w, prefer_background=False: (fake_img, "print_window", False),
    )
    monkeypatch.setattr(
        gui_mod,
        "_run_winrt_ocr",
        lambda p, scale_x=1.0, scale_y=1.0, language="": {
            "ok": True,
            "language": "en-US",
            "line_count": 1,
            "lines": [{"text": "Hello", "rel_x": 50, "rel_y": 50, "x": 20, "y": 40, "w": 60, "h": 20}],
            "full_text": "Hello",
        },
    )

    res = await mcp.call_tool(
        "gui_analyze_image",
        {"window_id": 5555, "background": True, "include_ocr": True},
    )
    data = json.loads(res.content[0].text)
    assert data["source"] == "window"
    assert data["window_id"] == 5555
    assert data["capture_method"] == "print_window"
    assert data["ocr"]["full_text"] == "Hello"
    assert Path(data["saved_path"]).is_file()



@pytest.mark.asyncio
async def test_admin_vision_reload_and_test_endpoints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx
    from nekopilot.admin_api import create_admin_app
    from nekopilot.modules import image_utils

    monkeypatch.setenv("NEKOPILOT_ADMIN_SECRET", "vision-admin-secret")
    for k in (
        "NEKOPILOT_VISION_PROVIDER",
        "NEKOPILOT_VISION_BASE_URL",
        "NEKOPILOT_VISION_API_KEY",
        "NEKOPILOT_VISION_MODEL",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "OPENAI_API_KEY",
    ):
        monkeypatch.delenv(k, raising=False)

    ollama_url = "http" + "://127.0.0.1:11434/v1"
    env_file = tmp_path / ".env"
    env_file.write_text(
        f"NEKOPILOT_VISION_PROVIDER=openai\n"
        f"NEKOPILOT_VISION_BASE_URL={ollama_url}\n"
        f"NEKOPILOT_VISION_MODEL=qwen2.5vl:7b\n",
        encoding="utf-8",
    )

    cfg = AppConfig(
        server=ServerConfig(
            audit_log_path=str(tmp_path / "audit.jsonl"),
            cache_dir=str(tmp_path / ".cache"),
        ),
        modules=ModulesConfig(),
        base_dir=tmp_path,
    )
    runtime = RuntimeState(cfg, config_path=tmp_path / "config.yaml")
    app = create_admin_app(runtime)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        r_reload = await client.post(
            "/admin/vision/reload",
            headers={"X-Admin-Secret": "vision-admin-secret"},
        )
        assert r_reload.status_code == 200
        st = r_reload.json()
        assert st["configured"] is True
        assert st["provider"] == "openai"
        assert st["model"] == "qwen2.5vl:7b"
        assert st["base_url"] == ollama_url

        def _fake_analyze(image_bytes, mime_type, prompt, **kw):
            return {
                "ok": True,
                "configured": True,
                "provider": kw.get("provider_override") or "openai",
                "model": kw.get("model") or "qwen2.5vl:7b",
                "analysis": "OK, pink solid image.",
            }

        monkeypatch.setattr(image_utils, "analyze_image_via_vision_bridge", _fake_analyze)
        r_test = await client.post(
            "/admin/vision/test",
            headers={"X-Admin-Secret": "vision-admin-secret"},
            json={"provider": "gemini", "model": "gemini-3.5-flash-lite", "api_key": "AIzaDemo"},
        )
        assert r_test.status_code == 200
        td = r_test.json()
        assert td["ok"] is True
        assert td["provider"] == "gemini"
        assert td["model"] == "gemini-3.5-flash-lite"
        assert "OK" in td["analysis"]


@pytest.mark.asyncio
async def test_admin_vision_models_gemini_and_openai(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx
    import urllib.request
    from nekopilot.admin_api import create_admin_app

    monkeypatch.setenv("NEKOPILOT_ADMIN_SECRET", "vision-models-secret")
    cfg = AppConfig(
        server=ServerConfig(
            audit_log_path=str(tmp_path / "audit.jsonl"),
            cache_dir=str(tmp_path / ".cache"),
        ),
        modules=ModulesConfig(),
        base_dir=tmp_path,
    )
    runtime = RuntimeState(cfg, config_path=tmp_path / "config.yaml")
    app = create_admin_app(runtime)

    class _FakeResp:
        def __init__(self, payload: dict):
            self._raw = json.dumps(payload).encode("utf-8")

        def read(self):
            return self._raw

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def _fake_urlopen(req, timeout=15.0):
        url = req.full_url
        if "v1beta/models" in url:
            return _FakeResp(
                {
                    "models": [
                        {
                            "name": "models/text-embedding-004",
                            "displayName": "Text Embedding",
                            "supportedGenerationMethods": ["embedContent"],
                        },
                        {
                            "name": "models/gemini-2.5-pro",
                            "displayName": "Gemini 2.5 Pro",
                            "supportedGenerationMethods": ["generateContent"],
                        },
                        {
                            "name": "models/gemini-3.5-flash-lite",
                            "displayName": "Gemini 3.5 Flash Lite",
                            "supportedGenerationMethods": ["generateContent"],
                        },
                    ]
                }
            )
        return _FakeResp(
            {
                "data": [
                    {"id": "text-embedding-3-small"},
                    {"id": "gpt-4o-mini"},
                    {"id": "qwen2.5-coder:7b"},
                    {"id": "qwen2.5vl:7b"},
                ]
            }
        )

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        r_gem = await client.post(
            "/admin/vision/models",
            headers={"X-Admin-Secret": "vision-models-secret"},
            json={"provider": "gemini", "api_key": "AIzaTestKey"},
        )
        assert r_gem.status_code == 200
        gd = r_gem.json()
        assert gd["ok"] is True
        assert [m["id"] for m in gd["models"]] == ["gemini-3.5-flash-lite", "gemini-2.5-pro"]

        r_oai = await client.post(
            "/admin/vision/models",
            headers={"X-Admin-Secret": "vision-models-secret"},
            json={"provider": "openai", "base_url": "https://example.invalid/v1", "api_key": "sk-demo"},
        )
        assert r_oai.status_code == 200
        od = r_oai.json()
        assert od["ok"] is True
        ids = [m["id"] for m in od["models"]]
        assert "text-embedding-3-small" not in ids
        # Vision-likely models sorted ahead of text-only models
        assert ids[:2] == ["gpt-4o-mini", "qwen2.5vl:7b"]
        assert od["models"][0]["vision_likely"] is True
        assert od["models"][-1]["vision_likely"] is False


def test_vision_bridge_blocks_invalid_scheme_and_admin_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import urllib.request
    from nekopilot.modules.image_utils import (
        analyze_image_via_vision_bridge,
        list_vision_bridge_models,
    )

    def _forbid_urlopen(*args, **kwargs):
        raise AssertionError("urlopen must not be called for blocked URLs")

    monkeypatch.setattr(urllib.request, "urlopen", _forbid_urlopen)

    for bad_url in (
        "file:///C:/Windows/win.ini",
        "ftp://example.invalid/v1",
        "http" + "://127.0.0.1:8766/admin/health",
        "http" + "://localhost:8766/v1",
    ):
        res_a = analyze_image_via_vision_bridge(
            b"\x89PNG\r\n\x1a\n",
            "image/png",
            "describe",
            provider_override="openai",
            base_url_override=bad_url,
            api_key_override="sk-test",
        )
        assert res_a["ok"] is False
        assert res_a["error"]

        res_m = list_vision_bridge_models(
            provider="openai",
            base_url=bad_url,
            api_key="sk-test",
        )
        assert res_m["ok"] is False
        assert res_m["error"]
