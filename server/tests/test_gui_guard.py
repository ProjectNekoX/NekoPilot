"""Security tests for GuiGuard: window rules, relative coord clamping, hotkey blocking."""

from __future__ import annotations

import pytest

from local_pc_mcp.config import AppConfig, GuiModuleConfig, ModulesConfig, WindowRuleConfig
from local_pc_mcp.security.gui_guard import GuiGuard, WindowInfo
from local_pc_mcp.security.path_guard import SandboxViolationError


def _make_gui_guard() -> GuiGuard:
    cfg = AppConfig(
        modules=ModulesConfig(
            gui=GuiModuleConfig(
                enabled=True,
                allowed_windows=[
                    WindowRuleConfig(process_name="notepad.exe", title_regex=r".*Notepad.*"),
                ],
                blocked_hotkeys=["win+r", "alt+f4", "alt+tab"],
            )
        )
    )
    return GuiGuard(cfg)


def test_window_matching() -> None:
    guard = _make_gui_guard()
    assert guard.matches_window_rule("Notepad.exe", "Untitled - Notepad") is True
    assert guard.matches_window_rule("cmd.exe", "Command Prompt") is False
    assert guard.matches_window_rule("notepad.exe", "Secret Dialog") is False


def test_coordinate_clamping() -> None:
    guard = _make_gui_guard()
    win = WindowInfo(
        hwnd=1001,
        title="Untitled - Notepad",
        process_name="notepad.exe",
        pid=1234,
        left=100,
        top=200,
        width=800,
        height=600,
    )
    assert guard.clamp_and_convert_coords(win, 50, 80) == (150, 280)

    for bad_x, bad_y in ((-1, 10), (10, -5), (800, 10), (10, 600)):
        with pytest.raises(SandboxViolationError) as exc:
            guard.clamp_and_convert_coords(win, bad_x, bad_y)
        assert exc.value.code == "COORDS_OUT_OF_WINDOW"


def test_hotkey_blocking() -> None:
    guard = _make_gui_guard()
    assert guard.validate_hotkey(["Control", "s"]) == ["ctrl", "s"]

    for blocked in (
        ["win", "r"],
        ["LWin", "e"],
        ["Alt", "F4"],
        ["Ctrl", "Alt", "Delete"],
        ["Ctrl", "Shift", "Escape"],
    ):
        with pytest.raises(SandboxViolationError):
            guard.validate_hotkey(blocked)


def test_virtual_screen_coords_require_turbo_and_validate_bounds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from local_pc_mcp.config import ServerConfig
    from local_pc_mcp.security import gui_guard as gg_mod

    monkeypatch.setattr(gg_mod, "get_virtual_screen_bounds", lambda: (-1920, 0, 3840, 1080))

    strict_guard = _make_gui_guard()
    with pytest.raises(SandboxViolationError) as exc:
        strict_guard.clamp_virtual_screen_coords(100, 100)
    assert exc.value.code == "FULLSCREEN_INPUT_BLOCKED"

    turbo_cfg = AppConfig(
        server=ServerConfig(turbo_mode=True),
        modules=ModulesConfig(gui=GuiModuleConfig(enabled=True)),
    )
    turbo_guard = GuiGuard(turbo_cfg)
    assert turbo_guard.clamp_virtual_screen_coords(-500, 300) == (-500, 300)
    assert turbo_guard.clamp_virtual_screen_coords(1919, 1079) == (1919, 1079)
    with pytest.raises(SandboxViolationError) as exc_oob:
        turbo_guard.clamp_virtual_screen_coords(1920, 100)
    assert exc_oob.value.code == "COORDS_OUT_OF_SCREEN"
