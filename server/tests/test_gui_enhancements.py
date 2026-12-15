"""Tests for dark-UI adaptive OCR, Windows desktop lock detection, and gui_action_batch."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image as PILImage

from local_pc_mcp.config import (
    AppConfig,
    FilesystemModuleConfig,
    GuiModuleConfig,
    ModulesConfig,
    ServerConfig,
    WindowRuleConfig,
)
from local_pc_mcp.modules import filesystem as fs_mod
from local_pc_mcp.modules import gui as gui_mod
from local_pc_mcp.modules import image_utils as img_mod
from local_pc_mcp.runtime import RuntimeState
from local_pc_mcp.security import gui_guard as guard_mod
from local_pc_mcp.security.gui_guard import GuiGuard, WindowInfo
from local_pc_mcp import server as server_mod
from local_pc_mcp.server import build_capabilities_payload, build_mcp_server


def _make_server(
    tmp_path: Path,
    *,
    turbo: bool = False,
    allow_clipboard: bool = True,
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
                allow_fullscreen_capture=False,
                show_control_indicator=False,
                allowed_windows=[WindowRuleConfig(process_name="notepad.exe", title_regex=".*")],
            ),
        ),
        base_dir=tmp_path,
    )
    runtime = RuntimeState(cfg)
    mcp = build_mcp_server(runtime)
    return runtime, mcp, ws


def _mock_win() -> WindowInfo:
    return WindowInfo(
        hwnd=223344,
        title="DarkApp - Demo",
        process_name="notepad.exe",
        pid=4321,
        left=100,
        top=50,
        width=500,
        height=400,
    )


def test_dark_ui_ocr_preprocessing_and_merge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    light_path = tmp_path / "light.png"
    dark_path = tmp_path / "dark.png"
    PILImage.new("RGB", (200, 100), color=(240, 240, 240)).save(light_path, format="PNG")
    PILImage.new("RGB", (200, 100), color=(30, 32, 40)).save(dark_path, format="PNG")

    # Light image skips dark enhancement
    tmp_light, factor_light, mean_light = img_mod._prepare_dark_ui_ocr_image(str(light_path))
    assert tmp_light is None
    assert factor_light == 1.0
    assert mean_light > 200.0

    # Dark image produces upscaled inverted PNG
    tmp_dark, factor_dark, mean_dark = img_mod._prepare_dark_ui_ocr_image(str(dark_path))
    assert tmp_dark is not None
    assert factor_dark == pytest.approx(2.0, abs=0.05)
    assert mean_dark < 60.0
    try:
        with PILImage.open(tmp_dark) as enh:
            assert enh.size == (400, 200)
            assert img_mod._estimate_mean_luminance(enh) > 180.0
    finally:
        Path(tmp_dark).unlink(missing_ok=True)

    # Line merge prefers enhanced on overlapping box and keeps unique raw lines
    merged = img_mod._merge_ocr_lines(
        primary=[
            {"text": "搜索", "rel_x": 54, "rel_y": 152, "x": 30, "y": 144, "w": 48, "h": 16},
            {"text": "[图片]", "rel_x": 160, "rel_y": 235, "x": 140, "y": 227, "w": 40, "h": 16},
        ],
        secondary=[
            {"text": "倏片]", "rel_x": 160, "rel_y": 234, "x": 141, "y": 227, "w": 38, "h": 15},
            {"text": "QQ团队", "rel_x": 172, "rel_y": 926, "x": 140, "y": 918, "w": 64, "h": 17},
        ],
    )
    texts = [ln["text"] for ln in merged]
    assert texts == ["搜索", "[图片]", "QQ团队"]

    # Mock PowerShell WinRT OCR subprocess to verify dual-pass merge end-to-end
    fake_payload = {
        "ok": True,
        "language": "zh-Hans-CN",
        "line_count": 2,
        "lines": [
            {"text": "倏片]", "rel_x": 160, "rel_y": 234, "x": 141, "y": 227, "w": 38, "h": 15},
            {"text": "底部按钮", "rel_x": 100, "rel_y": 350, "x": 70, "y": 342, "w": 60, "h": 16},
        ],
        "enhanced_lines": [
            {"text": "搜索", "rel_x": 54, "rel_y": 152, "x": 30, "y": 144, "w": 48, "h": 16},
            {"text": "[图片]", "rel_x": 160, "rel_y": 235, "x": 140, "y": 227, "w": 40, "h": 16},
        ],
        "full_text": "倏片]\n底部按钮",
    }
    monkeypatch.setattr(
        img_mod.subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(
            args=a[0], returncode=0, stdout=json.dumps(fake_payload, ensure_ascii=False), stderr=""
        ),
    )
    monkeypatch.setattr(img_mod.os, "name", "nt")
    ocr_res = img_mod.run_winrt_ocr(str(dark_path))
    assert ocr_res["ok"] is True
    assert ocr_res["dark_ui_enhanced"] is True
    assert ocr_res["mean_luminance"] < 60.0
    assert [ln["text"] for ln in ocr_res["lines"]] == ["搜索", "[图片]", "底部按钮"]


@pytest.mark.asyncio
async def test_desktop_locked_guard_blocks_gui_and_clipboard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, mcp, ws = _make_server(tmp_path, turbo=True, allow_clipboard=True)
    img_path = ws / "pic.png"
    PILImage.new("RGB", (64, 64), color=(10, 20, 30)).save(img_path, format="PNG")

    locked_state = {"locked": True, "reason": "lock_screen_foreground:lockapp.exe"}
    monkeypatch.setattr(guard_mod, "get_desktop_lock_status", lambda: locked_state)
    monkeypatch.setattr(gui_mod, "get_desktop_lock_status", lambda: locked_state)
    monkeypatch.setattr(server_mod, "get_desktop_lock_status", lambda: locked_state)
    monkeypatch.setattr(GuiGuard, "list_allowed_windows", lambda self, include_untitled=False: [_mock_win()])
    monkeypatch.setattr(GuiGuard, "verify_window_allowed", lambda self, wid, include_untitled=False: _mock_win())

    # Capabilities and gui_list_windows surface desktop_locked=True
    caps = build_capabilities_payload(runtime)
    assert caps["gui"]["dark_ui_ocr_enhanced"] is True
    assert caps["gui"]["desktop_locked"] is True

    res_list = await mcp.call_tool("gui_list_windows", {})
    list_data = json.loads(res_list.content[0].text)
    assert list_data["desktop_locked"] is True
    assert "lockapp.exe" in list_data["lock_reason"]

    # Foreground mouse, keyboard, focus, clipboard, batch, and fs_read_image(copy_to_clipboard=True) all fail fast
    with pytest.raises(Exception, match="DESKTOP_LOCKED"):
        await mcp.call_tool("gui_focus_window", {"window_id": 223344})

    with pytest.raises(Exception, match="DESKTOP_LOCKED"):
        await mcp.call_tool(
            "gui_mouse_action",
            {"window_id": 223344, "action": "click", "rel_x": 50, "rel_y": 50, "background": False},
        )

    with pytest.raises(Exception, match="DESKTOP_LOCKED"):
        await mcp.call_tool(
            "gui_keyboard_input",
            {"window_id": 223344, "text": "hello", "background": False},
        )

    with pytest.raises(Exception, match="DESKTOP_LOCKED"):
        await mcp.call_tool("gui_clipboard", {"action": "write", "text": "abc"})

    with pytest.raises(Exception, match="DESKTOP_LOCKED"):
        await mcp.call_tool(
            "gui_action_batch",
            {"window_id": 223344, "steps": [{"type": "click", "rel_x": 20, "rel_y": 20}], "background": False},
        )

    with pytest.raises(Exception, match="DESKTOP_LOCKED"):
        await mcp.call_tool(
            "fs_read_image",
            {"path": "workspace/pic.png", "copy_to_clipboard": True},
        )


@pytest.mark.asyncio
async def test_gui_action_batch_executes_diff_and_ocr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, mcp, _ = _make_server(tmp_path, turbo=False, allow_clipboard=True)
    win = _mock_win()

    monkeypatch.setattr(guard_mod, "get_desktop_lock_status", lambda: {"locked": False, "reason": ""})
    monkeypatch.setattr(gui_mod, "get_desktop_lock_status", lambda: {"locked": False, "reason": ""})
    monkeypatch.setattr(GuiGuard, "verify_window_allowed", lambda self, wid, include_untitled=False: win)
    monkeypatch.setattr(gui_mod, "_focus_hwnd", lambda hwnd: None)
    monkeypatch.setattr(gui_mod, "ensure_dpi_aware", lambda: None)

    events: list[tuple[Any, ...]] = []
    fake_pyautogui = SimpleNamespace(
        FAILSAFE=False,
        click=lambda x, y: events.append(("click", x, y)),
        doubleClick=lambda x, y: events.append(("double_click", x, y)),
        rightClick=lambda x, y: events.append(("right_click", x, y)),
        middleClick=lambda x, y: events.append(("middle_click", x, y)),
        moveTo=lambda x, y, duration=0: events.append(("move", x, y)),
        scroll=lambda d: events.append(("scroll", d)),
        hscroll=lambda d: events.append(("hscroll", d)),
        dragTo=lambda x, y, duration=0, button="left": events.append(("drag", x, y)),
        mouseDown=lambda x, y, button="left": events.append(("down", x, y)),
        mouseUp=lambda x, y, button="left": events.append(("up", x, y)),
        keyDown=lambda k: events.append(("kdown", k)),
        keyUp=lambda k: events.append(("kup", k)),
        press=lambda k: events.append(("press", k)),
        hotkey=lambda *ks: events.append(("hotkey", ks)),
        write=lambda txt, interval=0: events.append(("write", txt)),
    )
    monkeypatch.setitem(sys.modules, "pyautogui", fake_pyautogui)

    # First grab returns dark frame, second grab returns changed frame -> visual_changed=True
    frames = [
        PILImage.new("RGB", (500, 400), color=(20, 20, 20)),
        PILImage.new("RGB", (500, 400), color=(20, 20, 20)),
    ]
    # Paint a changed rectangle on the after frame
    for x in range(40, 120):
        for y in range(60, 90):
            frames[1].putpixel((x, y), (220, 220, 220))
    grab_idx = {"i": 0}

    def fake_grab(w: WindowInfo, prefer_background: bool = False):
        im = frames[min(grab_idx["i"], len(frames) - 1)]
        grab_idx["i"] += 1
        return im, "mss", True

    monkeypatch.setattr(gui_mod, "_grab_window_pil", fake_grab)
    monkeypatch.setattr(
        gui_mod,
        "_run_winrt_ocr",
        lambda path, scale_x=1.0, scale_y=1.0, language="": {
            "ok": True,
            "line_count": 1,
            "lines": [{"text": "已发送", "rel_x": 80, "rel_y": 75, "x": 40, "y": 60, "w": 80, "h": 30}],
            "full_text": "已发送",
            "dark_ui_enhanced": True,
        },
    )

    res = await mcp.call_tool(
        "gui_action_batch",
        {
            "window_id": 223344,
            "background": False,
            "verify_visual_change": True,
            "ocr_after": True,
            "step_delay_ms": 0,
            "steps": [
                {"type": "click", "rel_x": 80, "rel_y": 75},
                {"type": "sleep", "ms": 10},
                {"type": "type", "text": "hello"},
                {"type": "keys", "keys": ["enter"]},
            ],
        },
    )
    data = json.loads(res.content[0].text)
    assert data["steps_executed"] == 4
    assert data["visual_changed"] is True
    assert data["diff_bbox"] == [40, 60, 120, 90]
    assert "warning" not in data
    assert data["ocr"]["full_text"] == "已发送"
    assert ("click", 180, 125) in events
    assert ("write", "hello") in events
    assert ("press", "enter") in events

    # Unchanged frame emits unresponsive warning
    same_frame = PILImage.new("RGB", (500, 400), color=(30, 30, 30))
    monkeypatch.setattr(gui_mod, "_grab_window_pil", lambda w, prefer_background=False: (same_frame, "mss", True))
    res_stale = await mcp.call_tool(
        "gui_action_batch",
        {
            "window_id": 223344,
            "background": False,
            "verify_visual_change": True,
            "step_delay_ms": 0,
            "steps": [{"type": "click", "rel_x": 50, "rel_y": 50}],
        },
    )
    stale_data = json.loads(res_stale.content[0].text)
    assert stale_data["visual_changed"] is False
    assert "warning" in stale_data

    # Pre-validation rejects blocked hotkey in strict mode without running any step
    events.clear()
    with pytest.raises(Exception, match="HOTKEY_BLOCKED"):
        await mcp.call_tool(
            "gui_action_batch",
            {
                "window_id": 223344,
                "background": False,
                "steps": [
                    {"type": "click", "rel_x": 10, "rel_y": 10},
                    {"type": "hotkey", "keys": ["ctrl", "alt", "del"]},
                ],
            },
        )
    assert events == []

    # Rejects > 15 steps
    with pytest.raises(Exception, match="at most 15"):
        await mcp.call_tool(
            "gui_action_batch",
            {"window_id": 223344, "steps": [{"type": "sleep", "ms": 1}] * 16},
        )
