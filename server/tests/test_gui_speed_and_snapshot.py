"""Tests for desktop GUI speed optimizations: gui_snapshot (@uN), act+observe, conditional gui_action_batch, and auto foreground retry."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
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
from nekopilot.modules import gui as gui_mod
from nekopilot.modules import gui_snapshot as snap_mod
from nekopilot.runtime import RuntimeState
from nekopilot.security import gui_guard as guard_mod
from nekopilot.security.gui_guard import GuiGuard, WindowInfo
from nekopilot.server import build_capabilities_payload, build_mcp_server


def _make_server(tmp_path: Path, *, turbo: bool = False) -> tuple[RuntimeState, Any]:
    ws = tmp_path / "sandbox"
    ws.mkdir(parents=True, exist_ok=True)
    cfg = AppConfig(
        server=ServerConfig(
            turbo_mode=turbo,
            audit_log_path=str(tmp_path / "audit.jsonl"),
            cache_dir=str(tmp_path / ".cache"),
        ),
        modules=ModulesConfig(
            filesystem=FilesystemModuleConfig(enabled=True, allowed_roots={"workspace": str(ws)}),
            gui=GuiModuleConfig(
                enabled=True,
                allow_clipboard=True,
                allow_fullscreen_capture=False,
                show_control_indicator=False,
                default_background_mode=True,
                allowed_windows=[WindowRuleConfig(process_name="notepad.exe", title_regex=".*")],
            ),
        ),
        base_dir=tmp_path,
    )
    runtime = RuntimeState(cfg)
    mcp = build_mcp_server(runtime)
    return runtime, mcp


def _mock_win() -> WindowInfo:
    return WindowInfo(
        hwnd=778899,
        title="FastDemo - Notepad",
        process_name="notepad.exe",
        pid=5678,
        left=100,
        top=50,
        width=800,
        height=600,
    )


def _mock_uia_tree() -> dict[str, Any]:
    return {
        "window": _mock_win().to_dict(),
        "node_count": 4,
        "truncated": False,
        "tree": {
            "control_type": "Window",
            "name": "FastDemo - Notepad",
            "automation_id": "",
            "rel_rect": {"x": 0, "y": 0, "w": 800, "h": 600, "center_x": 400, "center_y": 300},
            "children": [
                {
                    "control_type": "Edit",
                    "name": "搜索框",
                    "automation_id": "searchInput",
                    "rel_rect": {"x": 40, "y": 30, "w": 240, "h": 32, "center_x": 160, "center_y": 46},
                },
                {
                    "control_type": "Button",
                    "name": "提交",
                    "automation_id": "submitBtn",
                    "rel_rect": {"x": 300, "y": 30, "w": 80, "h": 32, "center_x": 340, "center_y": 46},
                },
                {
                    "control_type": "Button",
                    "name": "",
                    "automation_id": "iconOnlyBtn",
                    "rel_rect": {"x": 400, "y": 30, "w": 60, "h": 32, "center_x": 430, "center_y": 46},
                },
            ],
        },
    }


def _fake_pyautogui(events: list[tuple[Any, ...]]) -> Any:
    return SimpleNamespace(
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


@pytest.mark.asyncio
async def test_gui_snapshot_dedup_and_ref_actions_with_observe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    snap_mod.clear_snapshot_cache()
    runtime, mcp = _make_server(tmp_path)
    win = _mock_win()

    caps = build_capabilities_payload(runtime)
    assert caps["gui"]["semantic_snapshot"] is True
    assert caps["gui"]["persistent_ocr_worker"] is True

    monkeypatch.setattr(guard_mod, "get_desktop_lock_status", lambda: {"locked": False, "reason": ""})
    monkeypatch.setattr(gui_mod, "get_desktop_lock_status", lambda: {"locked": False, "reason": ""})
    monkeypatch.setattr(GuiGuard, "verify_window_allowed", lambda self, wid, include_untitled=False: win)
    monkeypatch.setattr(gui_mod, "_focus_hwnd", lambda hwnd: None)
    monkeypatch.setattr(gui_mod, "ensure_dpi_aware", lambda: None)
    monkeypatch.setattr(gui_mod, "_dump_uia_tree", lambda w, max_depth=4, max_nodes=120: _mock_uia_tree())

    frame_a = PILImage.new("RGB", (800, 600), color=(240, 240, 240))
    frame_b = PILImage.new("RGB", (800, 600), color=(240, 240, 240))
    for x in range(100, 180):
        for y in range(200, 240):
            frame_b.putpixel((x, y), (40, 120, 220))
    grab_state = {"calls": 0}

    def fake_grab(w: WindowInfo, prefer_background: bool = False):
        idx = grab_state["calls"]
        grab_state["calls"] += 1
        return (frame_a if idx % 2 == 0 else frame_b), "print_window", False

    monkeypatch.setattr(gui_mod, "_grab_window_pil", fake_grab)
    monkeypatch.setattr(
        gui_mod,
        "_run_winrt_ocr",
        lambda path, scale_x=1.0, scale_y=1.0, language="": {
            "ok": True,
            "language": "zh-Hans-CN",
            "line_count": 3,
            "lines": [
                # Duplicate of UIA "提交" button -> should be deduplicated
                {"text": "提交", "rel_x": 340, "rel_y": 46, "x": 310, "y": 38, "w": 60, "h": 16},
                # Labels the unlabeled UIA icon button -> enriches it as uia+ocr
                {"text": "刷新", "rel_x": 430, "rel_y": 46, "x": 408, "y": 38, "w": 44, "h": 16},
                # Pure canvas/OCR text not in UIA -> appended as ocr element
                {"text": "开始同步", "rel_x": 200, "rel_y": 220, "x": 160, "y": 210, "w": 80, "h": 20},
            ],
            "full_text": "提交\n刷新\n开始同步",
            "dark_ui_enhanced": False,
        },
    )

    bg_events: list[tuple[Any, ...]] = []
    monkeypatch.setattr(
        gui_mod,
        "_bg_mouse_action",
        lambda w, action, ax, ay, rx, ry, scroll_delta=0: (
            bg_events.append(("bg_mouse", action, rx, ry))
            or {"window_id": w.hwnd, "action": action, "rel_x": rx, "rel_y": ry, "background": True}
        ),
    )
    monkeypatch.setattr(
        gui_mod,
        "_bg_keyboard_input",
        lambda w, text="", keys=None: (
            bg_events.append(("bg_kb", text, keys))
            or {"window_id": w.hwnd, "chars_typed": len(text), "keys_sent": keys or [], "background": True}
        ),
    )

    # 1. gui_snapshot merges UIA + OCR cleanly and caches @uN refs
    snap_res = await mcp.call_tool("gui_snapshot", {"window_id": 778899})
    snap_data = json.loads(snap_res.content[0].text)
    assert snap_data["element_count"] == 4
    refs_by_text = {el["text"]: el for el in snap_data["elements"]}
    assert refs_by_text["搜索框"]["ref"] == "@u1"
    assert refs_by_text["提交"]["ref"] == "@u2"
    assert refs_by_text["刷新"]["source"] == "uia+ocr"
    assert refs_by_text["开始同步"]["source"] == "ocr"
    assert "@u1" in snap_data["compact_text"]

    # 2. gui_mouse_action clicks by ref='@u4' (OCR item) and observes diff + ocr in same call
    click_res = await mcp.call_tool(
        "gui_mouse_action",
        {
            "window_id": 778899,
            "action": "click",
            "ref": refs_by_text["开始同步"]["ref"],
            "observe_after": "ocr",
            "observe_delay_ms": 0,
        },
    )
    click_data = json.loads(click_res.content[0].text)
    assert click_data["ref"] == refs_by_text["开始同步"]["ref"]
    assert click_data["rel_x"] == 200 and click_data["rel_y"] == 220
    assert click_data["visual_changed"] is True
    assert click_data["ocr"]["ok"] is True
    assert ("bg_mouse", "click", 200, 220) in bg_events

    # 3. gui_keyboard_input clicks ref='@u1' then types and returns observe_after='snapshot'
    bg_events.clear()
    kb_res = await mcp.call_tool(
        "gui_keyboard_input",
        {
            "window_id": 778899,
            "ref": "@u1",
            "text": "hello world",
            "observe_after": "snapshot",
            "observe_delay_ms": 0,
        },
    )
    kb_data = json.loads(kb_res.content[0].text)
    assert kb_data["ref"] == "@u1"
    assert bg_events[0] == ("bg_mouse", "click", 160, 46)
    assert bg_events[1] == ("bg_kb", "hello world", None)
    assert kb_data["snapshot"]["element_count"] == 4


@pytest.mark.asyncio
async def test_gui_action_batch_wait_until_click_text_and_auto_fg_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    snap_mod.clear_snapshot_cache()
    _, mcp = _make_server(tmp_path)
    win = _mock_win()

    monkeypatch.setattr(guard_mod, "get_desktop_lock_status", lambda: {"locked": False, "reason": ""})
    monkeypatch.setattr(gui_mod, "get_desktop_lock_status", lambda: {"locked": False, "reason": ""})
    monkeypatch.setattr(GuiGuard, "verify_window_allowed", lambda self, wid, include_untitled=False: win)
    monkeypatch.setattr(gui_mod, "_focus_hwnd", lambda hwnd: None)
    monkeypatch.setattr(gui_mod, "ensure_dpi_aware", lambda: None)
    monkeypatch.setattr(gui_mod, "_dump_uia_tree", lambda w, max_depth=4, max_nodes=120: _mock_uia_tree())

    fg_events: list[tuple[Any, ...]] = []
    monkeypatch.setitem(sys.modules, "pyautogui", _fake_pyautogui(fg_events))

    # Simulate OCR text appearing on the 2nd poll of wait_until
    ocr_calls = {"n": 0}

    def fake_ocr(path: str, scale_x: float = 1.0, scale_y: float = 1.0, language: str = ""):
        ocr_calls["n"] += 1
        if ocr_calls["n"] == 1:
            return {"ok": True, "line_count": 1, "lines": [{"text": "加载中", "rel_x": 100, "rel_y": 100, "x": 80, "y": 90, "w": 40, "h": 20}], "full_text": "加载中"}
        return {
            "ok": True,
            "line_count": 2,
            "lines": [
                {"text": "加载完成", "rel_x": 100, "rel_y": 100, "x": 80, "y": 90, "w": 60, "h": 20},
                {"text": "确认保存", "rel_x": 500, "rel_y": 400, "x": 460, "y": 390, "w": 80, "h": 20},
            ],
            "full_text": "加载完成\n确认保存",
        }

    same_frame = PILImage.new("RGB", (800, 600), color=(30, 30, 30))
    changed_frame = PILImage.new("RGB", (800, 600), color=(30, 30, 30))
    for x in range(10, 50):
        for y in range(10, 50):
            changed_frame.putpixel((x, y), (255, 255, 255))

    # Background grabs return unchanged frame; foreground grab returns changed_frame
    def fake_grab(w: WindowInfo, prefer_background: bool = False):
        if not prefer_background and fg_events:
            return changed_frame, "mss", True
        return same_frame, "print_window", False

    bg_calls: list[tuple[Any, ...]] = []
    monkeypatch.setattr(gui_mod, "_grab_window_pil", fake_grab)
    monkeypatch.setattr(gui_mod, "_run_winrt_ocr", fake_ocr)
    monkeypatch.setattr(
        gui_mod,
        "_bg_mouse_action",
        lambda w, action, ax, ay, rx, ry, scroll_delta=0: (
            bg_calls.append((action, rx, ry))
            or {"window_id": w.hwnd, "action": action, "rel_x": rx, "rel_y": ry, "background": True}
        ),
    )

    # Test wait_until + if_exists_click (missing -> skipped) + click_text (found via OCR) + retry_foreground_on_no_change
    res = await mcp.call_tool(
        "gui_action_batch",
        {
            "window_id": 778899,
            "background": True,
            "verify_visual_change": True,
            "retry_foreground_on_no_change": True,
            "observe_after": "snapshot",
            "observe_delay_ms": 0,
            "step_delay_ms": 0,
            "steps": [
                {"type": "wait_until", "target_type": "ocr_text", "query": "加载完成", "timeout_ms": 2000, "poll_ms": 80},
                {"type": "if_exists_click", "query": "不存在的广告弹窗"},
                {"type": "click_text", "query": "确认保存"},
            ],
        },
    )
    data = json.loads(res.content[0].text)
    assert data["steps_executed"] == 3
    assert data["retried_foreground"] is True
    assert data["background"] is False
    assert data["visual_changed"] is True
    assert data["results"][0]["found"] is True
    assert data["results"][1]["skipped"] is True
    assert data["results"][2]["found"] is True
    assert data["results"][2]["rel_x"] == 500 and data["results"][2]["rel_y"] == 400
    assert data["snapshot"]["element_count"] >= 3
    assert ("click", 500, 400) in bg_calls
    # Foreground retry clicked at window.left + 500 = 600, window.top + 400 = 450
    assert ("click", 600, 450) in fg_events
