"""Tests for native Windows system tray icon discovery and activation (gui_list_tray_icons / gui_tray_action)."""

from __future__ import annotations

from contextlib import contextmanager
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nekopilot.config import AppConfig, GuiModuleConfig, ModulesConfig, ServerConfig
from nekopilot.modules import gui as gui_mod
from nekopilot.modules import gui_tray as tray_mod
from nekopilot.runtime import RuntimeState
from nekopilot.security import gui_guard as guard_mod
from nekopilot.security.gui_guard import GuiGuard, WindowInfo
from nekopilot.server import build_mcp_server


def _make_tray_server(tmp_path: Path, *, turbo: bool = True, allow_fullscreen: bool = False):
    cfg = AppConfig(
        server=ServerConfig(
            turbo_mode=turbo,
            audit_log_path=str(tmp_path / "audit.jsonl"),
            cache_dir=str(tmp_path / ".cache"),
        ),
        modules=ModulesConfig(
            gui=GuiModuleConfig(
                enabled=True,
                allow_fullscreen_capture=allow_fullscreen,
                show_control_indicator=False,
            )
        ),
        base_dir=tmp_path,
    )
    runtime = RuntimeState(cfg)
    mcp = build_mcp_server(runtime)
    return runtime, mcp


@pytest.mark.asyncio
async def test_gui_tray_tools_strict_mode_blocked(tmp_path: Path) -> None:
    _, mcp = _make_tray_server(tmp_path, turbo=False, allow_fullscreen=False)
    with pytest.raises(Exception, match="TRAY_ACCESS_BLOCKED"):
        await mcp.call_tool("gui_list_tray_icons", {})
    with pytest.raises(Exception, match="TRAY_ACCESS_BLOCKED"):
        await mcp.call_tool("gui_tray_action", {"query": "QQ"})


@pytest.mark.asyncio
async def test_gui_list_tray_icons_and_desktop_locked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, mcp = _make_tray_server(tmp_path, turbo=True)
    sample_icons = [
        {
            "index": 0,
            "name": "QQ",
            "location": "overflow",
            "automation_id": "NotifyItemIcon",
            "class_name": "SystemTray.NormalButton",
            "rect": {"left": 0, "top": 0, "right": 0, "bottom": 0, "width": 0, "height": 0},
            "center_x": 0,
            "center_y": 0,
            "visible": False,
        },
        {
            "index": 1,
            "name": "NekoPilot · 本地 MCP 控制台",
            "location": "tray",
            "automation_id": "NotifyItemIcon",
            "class_name": "SystemTray.NormalButton",
            "rect": {"left": 1560, "top": 1020, "right": 1600, "bottom": 1080, "width": 40, "height": 60},
            "center_x": 1580,
            "center_y": 1050,
            "visible": True,
        },
    ]
    monkeypatch.setattr(gui_mod, "list_tray_icons", lambda include_taskbar_apps=False: sample_icons)
    monkeypatch.setattr(gui_mod, "get_desktop_lock_status", lambda: {"locked": False, "reason": ""})

    res = await mcp.call_tool("gui_list_tray_icons", {"include_taskbar_apps": True})
    data = json.loads(res.content[0].text)
    assert data["count"] == 2
    assert data["desktop_locked"] is False
    assert data["icons"][0]["name"] == "QQ"

    # When desktop is locked, gui_tray_action fails fast with DESKTOP_LOCKED
    monkeypatch.setattr(
        guard_mod,
        "get_desktop_lock_status",
        lambda: {"locked": True, "reason": "lock_screen_foreground:lockapp.exe"},
    )
    with pytest.raises(Exception, match="DESKTOP_LOCKED"):
        await mcp.call_tool("gui_tray_action", {"query": "QQ"})


@pytest.mark.asyncio
async def test_gui_tray_action_expands_overflow_and_detects_woken_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, mcp = _make_tray_server(tmp_path, turbo=True)

    monkeypatch.setattr(guard_mod, "get_desktop_lock_status", lambda: {"locked": False, "reason": ""})
    monkeypatch.setattr(tray_mod, "ensure_dpi_aware", lambda: None)
    monkeypatch.setattr(tray_mod, "get_virtual_screen_bounds", lambda: (0, 0, 1920, 1080))
    monkeypatch.setattr(tray_mod.time, "sleep", lambda _s: None)

    @contextmanager
    def _fake_uia_session():
        yield object(), object()

    monkeypatch.setattr(tray_mod, "_uia_session", _fake_uia_session)

    chevron_elem = object()
    qq_hidden = (
        object(),
        {
            "name": "QQ",
            "location": "overflow",
            "automation_id": "NotifyItemIcon",
            "class_name": "SystemTray.NormalButton",
            "rect": {"left": 0, "top": 0, "right": 0, "bottom": 0, "width": 0, "height": 0},
            "center_x": 0,
            "center_y": 0,
            "visible": False,
        },
    )
    qq_shown = (
        object(),
        {
            "name": "QQ",
            "location": "overflow",
            "automation_id": "NotifyItemIcon",
            "class_name": "SystemTray.NormalButton",
            "rect": {"left": 1440, "top": 920, "right": 1480, "bottom": 960, "width": 40, "height": 40},
            "center_x": 1460,
            "center_y": 940,
            "visible": True,
        },
    )
    chevron_meta = {
        "name": "显示隐藏的图标",
        "class_name": "SystemTray.NormalButton",
        "automation_id": "SystemTrayIcon",
        "rect": {"left": 1520, "top": 1020, "right": 1560, "bottom": 1080, "width": 40, "height": 60},
    }

    state = {"overflow_open": False, "clicked": [], "woken": False}

    def _fake_collect(uia, walker, include_taskbar_apps=False):
        if state["overflow_open"]:
            return [qq_shown], chevron_elem, chevron_meta
        return [qq_hidden], chevron_elem, chevron_meta

    def _fake_invoke(elem):
        if elem is chevron_elem:
            state["overflow_open"] = True
            return True
        return False

    monkeypatch.setattr(tray_mod, "_collect_tray_entries_with_uia", _fake_collect)
    monkeypatch.setattr(tray_mod, "_try_uia_invoke", _fake_invoke)

    fake_qq_win = WindowInfo(
        hwnd=778899,
        title="QQ",
        process_name="QQ.exe",
        pid=22460,
        left=100,
        top=80,
        width=500,
        height=900,
        is_foreground=True,
    )

    def _fake_click(x, y):
        state["clicked"].append((x, y))
        state["woken"] = True

    fake_pyautogui = SimpleNamespace(
        FAILSAFE=False,
        click=_fake_click,
        doubleClick=_fake_click,
        rightClick=_fake_click,
        moveTo=lambda *a, **kw: None,
    )
    monkeypatch.setitem(sys.modules, "pyautogui", fake_pyautogui)
    monkeypatch.setattr(
        GuiGuard,
        "list_allowed_windows",
        lambda self, include_untitled=False: [fake_qq_win] if state["woken"] else [],
    )
    monkeypatch.setattr(tray_mod, "_get_foreground_hwnd_safe", lambda: 778899 if state["woken"] else 111)
    monkeypatch.setattr(tray_mod, "_is_taskbar_or_overflow_hwnd", lambda hwnd: False)

    res = await mcp.call_tool("gui_tray_action", {"query": "qq", "action": "click", "wait_window_sec": 0.5})
    data = json.loads(res.content[0].text)
    assert data["overflow_opened"] is True
    assert data["method"] == "mouse_click"
    assert state["clicked"] == [(1460, 940)]
    assert data["foreground_changed"] is True
    assert data["activated_window"]["window_id"] == 778899
    assert data["activated_window"]["process_name"] == "QQ.exe"

    # Missing icon returns TRAY_ICON_NOT_FOUND
    with pytest.raises(Exception, match="TRAY_ICON_NOT_FOUND"):
        await mcp.call_tool("gui_tray_action", {"query": "NonExistentAppXYZ"})


def test_ignored_overlay_window_filter() -> None:
    overlay = WindowInfo(
        hwnd=111, title="NekoPilot Screen Aura Top", process_name="python.exe", pid=1, left=0, top=0, width=10, height=10
    )
    overflow = WindowInfo(
        hwnd=222, title="系统托盘溢出窗口。", process_name="explorer.exe", pid=2, left=0, top=0, width=10, height=10
    )
    taskmgr = WindowInfo(
        hwnd=333, title="任务管理器", process_name="Taskmgr.exe", pid=3, left=0, top=0, width=800, height=600
    )
    assert tray_mod._is_ignored_overlay_window(overlay) is True
    assert tray_mod._is_ignored_overlay_window(overflow) is True
    assert tray_mod._is_ignored_overlay_window(taskmgr) is False
