"""Strict Desktop GUI sandbox guard: window allowlist, relative coord clamping, hotkey blocking."""

from __future__ import annotations

import ctypes
import os
import re
from dataclasses import dataclass
from typing import Any

import psutil

from local_pc_mcp.config import AppConfig, WindowRuleConfig
from local_pc_mcp.security.path_guard import SandboxViolationError

_DPI_INITIALIZED = False


def ensure_dpi_aware() -> None:
    """Enable Windows Per-Monitor V2 DPI awareness once so Win32, UIA, mss, and pyautogui share identical physical coordinates."""
    global _DPI_INITIALIZED
    if _DPI_INITIALIZED or os.name != "nt":
        return
    _DPI_INITIALIZED = True
    try:
        from ctypes import wintypes

        fn = ctypes.windll.user32.SetProcessDpiAwarenessContext
        fn.argtypes = [ctypes.c_void_p]
        fn.restype = wintypes.BOOL
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        fn(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        fn2 = ctypes.windll.shcore.SetProcessDpiAwareness
        fn2.argtypes = [ctypes.c_int]
        fn2.restype = ctypes.c_long
        fn2(2)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

_KEY_ALIASES = {
    "control": "ctrl",
    "lctrl": "ctrl",
    "rctrl": "ctrl",
    "windows": "win",
    "lwin": "win",
    "rwin": "win",
    "meta": "win",
    "super": "win",
    "cmd": "win",
    "menu": "alt",
    "lalt": "alt",
    "ralt": "alt",
    "lshift": "shift",
    "rshift": "shift",
    "delete": "del",
    "escape": "esc",
}

_HARD_BLOCKED_HOTKEYS = {
    frozenset({"ctrl", "alt", "del"}),
    frozenset({"win", "l"}),
    frozenset({"ctrl", "shift", "esc"}),
}


@dataclass
class WindowInfo:
    hwnd: int
    title: str
    process_name: str
    pid: int
    left: int
    top: int
    width: int
    height: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "window_id": self.hwnd,
            "title": self.title,
            "process_name": self.process_name,
            "pid": self.pid,
            "left": self.left,
            "top": self.top,
            "width": self.width,
            "height": self.height,
        }


def normalize_hotkey(keys: list[str]) -> frozenset[str]:
    norm: set[str] = set()
    for raw in keys:
        k = raw.strip().lower()
        if not k:
            continue
        k = _KEY_ALIASES.get(k, k)
        norm.add(k)
    return frozenset(norm)


def parse_hotkey_string(combo: str) -> frozenset[str]:
    return normalize_hotkey(combo.split("+"))


class GuiGuard:
    """Enforces window-scoped GUI isolation, coordinate clamping, and hotkey blocking."""

    def __init__(self, config: AppConfig) -> None:
        self._cfg = config.modules.gui
        self._turbo = config.server.turbo_mode
        self._compiled_rules: list[tuple[WindowRuleConfig, re.Pattern[str]]] = []
        for rule in self._cfg.allowed_windows:
            self._compiled_rules.append((rule, re.compile(rule.title_regex, re.IGNORECASE)))
        self._blocked_sets: set[frozenset[str]] = set(_HARD_BLOCKED_HOTKEYS)
        for combo in self._cfg.blocked_hotkeys:
            parsed = parse_hotkey_string(combo)
            if parsed:
                self._blocked_sets.add(parsed)

    def matches_window_rule(self, process_name: str, title: str) -> bool:
        if self._turbo:
            return True
        proc_low = process_name.lower().strip()
        for rule, regex in self._compiled_rules:
            if rule.process_name.lower().strip() == proc_low and regex.search(title):
                return True
        return False

    def validate_hotkey(self, keys: list[str]) -> list[str]:
        if not keys:
            raise SandboxViolationError("INVALID_HOTKEY", "Hotkey list cannot be empty.")
        normalized = normalize_hotkey(keys)
        if not normalized:
            raise SandboxViolationError("INVALID_HOTKEY", "No valid keys provided.")
        if not self._turbo:
            if normalized in self._blocked_sets:
                raise SandboxViolationError(
                    "HOTKEY_BLOCKED",
                    f"Hotkey combination '{'+'.join(sorted(normalized))}' is blocked by GUI sandbox.",
                )
            # Also block any combo containing win key unless explicitly allowed (strict sandbox)
            if "win" in normalized:
                raise SandboxViolationError(
                    "WIN_KEY_BLOCKED",
                    "System Windows-key shortcuts are forbidden in strict GUI sandbox mode.",
                )
        return [_KEY_ALIASES.get(k.strip().lower(), k.strip().lower()) for k in keys if k.strip()]

    def clamp_and_convert_coords(
        self, win: WindowInfo, rel_x: int, rel_y: int
    ) -> tuple[int, int]:
        if win.width <= 0 or win.height <= 0:
            raise SandboxViolationError(
                "WINDOW_INVALID_BOUNDS", "Target window has zero size or is minimized."
            )
        if rel_x < 0 or rel_y < 0 or rel_x >= win.width or rel_y >= win.height:
            raise SandboxViolationError(
                "COORDS_OUT_OF_WINDOW",
                f"Relative coords ({rel_x}, {rel_y}) are outside window bounds ({win.width}x{win.height}).",
            )
        return win.left + rel_x, win.top + rel_y

    def discover_all_windows(self) -> list[WindowInfo]:
        """Enumerate all visible top-level desktop windows (used by Admin UI discovery)."""
        if os.name != "nt":
            return []
        ensure_dpi_aware()
        import win32gui  # type: ignore
        import win32process  # type: ignore

        found: list[WindowInfo] = []

        def _enum_cb(hwnd: int, _extra: Any) -> bool:
            try:
                if not win32gui.IsWindowVisible(hwnd):
                    return True
                title = win32gui.GetWindowText(hwnd) or ""
                if not title.strip():
                    return True
                rect = win32gui.GetWindowRect(hwnd)
                left, top, right, bottom = rect
                width = right - left
                height = bottom - top
                if width <= 10 or height <= 10:
                    return True
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                try:
                    proc_name = psutil.Process(pid).name()
                except Exception:
                    proc_name = "unknown"
                found.append(
                    WindowInfo(
                        hwnd=int(hwnd),
                        title=title,
                        process_name=proc_name,
                        pid=int(pid),
                        left=int(left),
                        top=int(top),
                        width=int(width),
                        height=int(height),
                    )
                )
            except Exception:
                pass
            return True

        win32gui.EnumWindows(_enum_cb, None)
        return found

    def list_allowed_windows(self) -> list[WindowInfo]:
        return [
            w
            for w in self.discover_all_windows()
            if self.matches_window_rule(w.process_name, w.title)
        ]

    def verify_window_allowed(self, window_id: int) -> WindowInfo:
        for w in self.discover_all_windows():
            if w.hwnd == window_id:
                if not self.matches_window_rule(w.process_name, w.title):
                    raise SandboxViolationError(
                        "WINDOW_NOT_ALLOWED",
                        f"Window '{w.process_name}' is not in gui.allowed_windows.",
                    )
                return w
        raise SandboxViolationError(
            "WINDOW_NOT_FOUND",
            f"Visible window with id {window_id} was not found.",
        )
