"""Strict Desktop GUI sandbox guard: window allowlist, relative coord clamping, hotkey blocking."""

from __future__ import annotations

import ctypes
import os
import re
from dataclasses import dataclass
from typing import Any

import psutil

from nekopilot.config import AppConfig, WindowRuleConfig
from nekopilot.security.path_guard import SandboxViolationError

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


_LOCK_SCREEN_PROCESSES = frozenset({"lockapp.exe", "logonui.exe"})


def get_desktop_lock_status() -> dict[str, Any]:
    """Detect whether the Windows interactive desktop is currently locked or on a secure desktop (UAC/Lock Screen)."""
    if os.name != "nt":
        return {"locked": False, "reason": ""}

    # 1. Check whether the active input desktop is accessible (fails on Winlogon / UAC secure desktop)
    try:
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        user32.OpenInputDesktop.restype = wintypes.HANDLE
        user32.CloseDesktop.argtypes = [wintypes.HANDLE]
        user32.CloseDesktop.restype = wintypes.BOOL

        DESKTOP_SWITCHDESKTOP = 0x0100
        hdesk = user32.OpenInputDesktop(0, False, DESKTOP_SWITCHDESKTOP)
        if not hdesk:
            return {"locked": True, "reason": "secure_desktop_active"}
        try:
            user32.CloseDesktop(hdesk)
        except Exception:
            pass
    except Exception:
        pass

    # 2. Check if the foreground window belongs to Windows Lock Screen (LockApp.exe / LogonUI.exe)
    try:
        import win32gui  # type: ignore
        import win32process  # type: ignore

        fg_hwnd = int(win32gui.GetForegroundWindow() or 0)
        if fg_hwnd:
            _, pid = win32process.GetWindowThreadProcessId(fg_hwnd)
            if pid:
                try:
                    proc_name = psutil.Process(int(pid)).name().lower()
                except Exception:
                    proc_name = ""
                if proc_name in _LOCK_SCREEN_PROCESSES:
                    return {
                        "locked": True,
                        "reason": f"lock_screen_foreground:{proc_name}",
                        "foreground_process": proc_name,
                    }
    except Exception:
        pass

    return {"locked": False, "reason": ""}


def require_desktop_unlocked(operation: str = "GUI/clipboard operation") -> None:
    """Raise SandboxViolationError('DESKTOP_LOCKED') if the Windows desktop is locked."""
    status = get_desktop_lock_status()
    if status.get("locked"):
        reason = str(status.get("reason") or "desktop_locked")
        raise SandboxViolationError(
            "DESKTOP_LOCKED",
            f"Windows desktop is currently locked ({reason}); cannot execute {operation}.",
        )


def get_virtual_screen_bounds() -> tuple[int, int, int, int]:
    """Return Windows virtual desktop bounds (left, top, width, height), supporting multi-monitor layouts."""
    if os.name != "nt":
        return 0, 0, 1920, 1080
    ensure_dpi_aware()
    user32 = ctypes.windll.user32
    left = int(user32.GetSystemMetrics(76))  # SM_XVIRTUALSCREEN
    top = int(user32.GetSystemMetrics(77))  # SM_YVIRTUALSCREEN
    width = int(user32.GetSystemMetrics(78))  # SM_CXVIRTUALSCREEN
    height = int(user32.GetSystemMetrics(79))  # SM_CYVIRTUALSCREEN
    if width <= 0 or height <= 0:
        left, top = 0, 0
        width = max(1, int(user32.GetSystemMetrics(0)))
        height = max(1, int(user32.GetSystemMetrics(1)))
    return left, top, width, height


def _is_pid_elevated(pid: int) -> bool | None:
    """Best-effort check whether a Windows process is running elevated (returns None if inaccessible)."""
    if os.name != "nt" or pid <= 4:
        return None
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

    open_process = kernel32.OpenProcess
    open_process.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    open_process.restype = wintypes.HANDLE

    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    close_handle.restype = wintypes.BOOL

    open_proc_token = advapi32.OpenProcessToken
    open_proc_token.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    open_proc_token.restype = wintypes.BOOL

    get_tok_info = advapi32.GetTokenInformation
    get_tok_info.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    get_tok_info.restype = wintypes.BOOL

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    TOKEN_QUERY = 0x0008
    TokenElevation = 20
    ERROR_ACCESS_DENIED = 5

    h_proc = open_process(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h_proc:
        return None
    h_tok = wintypes.HANDLE()
    try:
        if not open_proc_token(h_proc, TOKEN_QUERY, ctypes.byref(h_tok)):
            err = ctypes.get_last_error()
            if err == ERROR_ACCESS_DENIED:
                # Non-admin process can OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION) on an elevated
                # same-session target, but OpenProcessToken(TOKEN_QUERY) fails with ERROR_ACCESS_DENIED (5).
                try:
                    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
                    shell32.IsUserAnAdmin.argtypes = []
                    shell32.IsUserAnAdmin.restype = wintypes.BOOL
                    if not bool(shell32.IsUserAnAdmin()):
                        return True
                except Exception:
                    pass
            return None
        elev = wintypes.DWORD(0)
        ret_len = wintypes.DWORD(0)
        ok = get_tok_info(
            h_tok, TokenElevation, ctypes.byref(elev), ctypes.sizeof(elev), ctypes.byref(ret_len)
        )
        if not ok:
            return None
        return bool(elev.value)
    except Exception:
        return None
    finally:
        if h_tok.value:
            close_handle(h_tok)
        close_handle(h_proc)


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
    is_minimized: bool = False
    is_foreground: bool = False
    is_elevated: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "window_id": self.hwnd,
            "title": self.title,
            "process_name": self.process_name,
            "pid": self.pid,
            "left": self.left,
            "top": self.top,
            "width": self.width,
            "height": self.height,
            "is_minimized": self.is_minimized,
            "is_foreground": self.is_foreground,
        }
        if self.is_elevated is not None:
            data["is_elevated"] = self.is_elevated
        return data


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

    def clamp_virtual_screen_coords(self, abs_x: int, abs_y: int) -> tuple[int, int]:
        if not self._turbo:
            raise SandboxViolationError(
                "FULLSCREEN_INPUT_BLOCKED",
                "Global screen-coordinate input (window_id=0) requires Turbo Mode.",
            )
        v_left, v_top, v_w, v_h = get_virtual_screen_bounds()
        if abs_x < v_left or abs_y < v_top or abs_x >= v_left + v_w or abs_y >= v_top + v_h:
            raise SandboxViolationError(
                "COORDS_OUT_OF_SCREEN",
                f"Screen coords ({abs_x}, {abs_y}) are outside virtual desktop bounds "
                f"({v_left}, {v_top}, {v_w}x{v_h}).",
            )
        return int(abs_x), int(abs_y)

    def discover_all_windows(self, *, include_untitled: bool = False) -> list[WindowInfo]:
        """Enumerate visible top-level desktop windows (used by Admin UI discovery and gui_list_windows)."""
        if os.name != "nt":
            return []
        ensure_dpi_aware()
        import win32gui  # type: ignore
        import win32process  # type: ignore

        found: list[WindowInfo] = []
        try:
            fg_hwnd = int(win32gui.GetForegroundWindow() or 0)
        except Exception:
            fg_hwnd = 0
        elev_cache: dict[int, bool | None] = {}

        def _enum_cb(hwnd: int, _extra: Any) -> bool:
            try:
                if not win32gui.IsWindowVisible(hwnd):
                    return True
                title = win32gui.GetWindowText(hwnd) or ""
                if not include_untitled and not title.strip():
                    return True
                rect = win32gui.GetWindowRect(hwnd)
                left, top, right, bottom = rect
                width = right - left
                height = bottom - top
                if width <= 10 or height <= 10:
                    return True
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                pid_int = int(pid)
                try:
                    proc_name = psutil.Process(pid_int).name()
                except Exception:
                    proc_name = "unknown"
                if pid_int not in elev_cache:
                    elev_cache[pid_int] = _is_pid_elevated(pid_int)
                is_min = bool(win32gui.IsIconic(hwnd))
                found.append(
                    WindowInfo(
                        hwnd=int(hwnd),
                        title=title,
                        process_name=proc_name,
                        pid=pid_int,
                        left=int(left),
                        top=int(top),
                        width=int(width),
                        height=int(height),
                        is_minimized=is_min,
                        is_foreground=(int(hwnd) == fg_hwnd),
                        is_elevated=elev_cache[pid_int],
                    )
                )
            except Exception:
                pass
            return True

        win32gui.EnumWindows(_enum_cb, None)
        return found

    def list_allowed_windows(self, *, include_untitled: bool = False) -> list[WindowInfo]:
        return [
            w
            for w in self.discover_all_windows(include_untitled=include_untitled)
            if self.matches_window_rule(w.process_name, w.title)
        ]

    def verify_window_allowed(
        self, window_id: int, *, include_untitled: bool = False
    ) -> WindowInfo:
        for w in self.discover_all_windows(include_untitled=include_untitled):
            if w.hwnd == window_id:
                if not self.matches_window_rule(w.process_name, w.title):
                    raise SandboxViolationError(
                        "WINDOW_NOT_ALLOWED",
                        f"Window '{w.process_name}' is not in gui.allowed_windows.",
                    )
                return w
        if self._turbo and not include_untitled:
            for w in self.discover_all_windows(include_untitled=True):
                if w.hwnd == window_id:
                    return w
        raise SandboxViolationError(
            "WINDOW_NOT_FOUND",
            f"Visible window with id {window_id} was not found.",
        )
