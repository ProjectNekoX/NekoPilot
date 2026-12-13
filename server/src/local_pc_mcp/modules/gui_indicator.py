"""Non-intrusive, click-through top-of-screen banner shown when MCP controls the local GUI."""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
import time
from typing import Any

logger = logging.getLogger("local_pc_mcp.gui_indicator")

_WS_POPUP = 0x80000000
_WS_EX_TOPMOST = 0x00000008
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_LAYERED = 0x00080000
_WS_EX_NOACTIVATE = 0x08000000
_SW_SHOWNOACTIVATE = 4
_SW_HIDE = 0
_LWA_ALPHA = 0x00000002
_WDA_EXCLUDEFROMCAPTURE = 0x00000011
_HWND_TOPMOST = -1
_SWP_NOACTIVATE = 0x0010
_SWP_NOMOVE = 0x0002
_SWP_NOSIZE = 0x0001
_SWP_SHOWWINDOW = 0x0040
_SM_CXSCREEN = 0
_WM_PAINT = 0x000F
_WM_ERASEBKGND = 0x0014
_WM_TIMER = 0x0113
_WM_DESTROY = 0x0002
_TIMER_ID = 1001
_DT_SINGLELINE = 0x00000020
_DT_VCENTER = 0x00000004
_DT_LEFT = 0x00000000
_DT_END_ELLIPSIS = 0x00008000
_TRANSPARENT_BK = 1


def _rgb(r: int, g: int, b: int) -> int:
    return (int(r) & 0xFF) | ((int(g) & 0xFF) << 8) | ((int(b) & 0xFF) << 16)


def _should_skip_os_overlay() -> bool:
    if os.name != "nt":
        return True
    if "pytest" in sys.modules and os.environ.get("NEKOPILOT_TEST_INDICATOR", "").strip() != "1":
        return True
    return False


class _TopBannerOverlay:
    """Dedicated Win32 GUI thread rendering a click-through rounded pill at the top center of the screen."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._hwnd: int = 0
        self._text: str = "NekoPilot AI 正在操控桌面"
        self._visible: bool = False
        self._hide_at: float = 0.0
        self._width: int = 470
        self._height: int = 38

    def show(self, message: str, *, hold_sec: float = 3.2) -> None:
        if _should_skip_os_overlay():
            return
        with self._lock:
            self._text = message[:120]
            self._hide_at = time.monotonic() + max(0.8, min(hold_sec, 15.0))
            self._visible = True
            need_start = self._thread is None or not self._thread.is_alive()
            if need_start:
                self._ready.clear()
                self._thread = threading.Thread(
                    target=self._run_loop,
                    name="nekopilot-gui-indicator",
                    daemon=True,
                )
                self._thread.start()
            hwnd = self._hwnd

        if not hwnd:
            self._ready.wait(timeout=1.5)
            with self._lock:
                hwnd = self._hwnd

        if hwnd:
            self._trigger_show_and_repaint(hwnd)

    def hide(self) -> None:
        with self._lock:
            self._visible = False
            self._hide_at = 0.0
            hwnd = self._hwnd
        if hwnd and os.name == "nt":
            try:
                ctypes.windll.user32.ShowWindowAsync(int(hwnd), _SW_HIDE)
            except Exception:
                pass

    def _trigger_show_and_repaint(self, hwnd: int) -> None:
        try:
            user32 = ctypes.windll.user32
            screen_w = int(user32.GetSystemMetrics(_SM_CXSCREEN) or 1920)
            x = max(8, (screen_w - self._width) // 2)
            y = 10
            user32.SetWindowPos(
                int(hwnd),
                _HWND_TOPMOST,
                x,
                y,
                self._width,
                self._height,
                _SWP_NOACTIVATE | _SWP_SHOWWINDOW,
            )
            user32.InvalidateRect(int(hwnd), None, True)
        except Exception as exc:
            logger.debug("GUI indicator repaint skipped: %s", exc)

    def _run_loop(self) -> None:
        try:
            from ctypes import wintypes
            import win32con  # type: ignore
            import win32gui  # type: ignore

            user32 = ctypes.windll.user32
            gdi32 = ctypes.windll.gdi32
            hinst = win32gui.GetModuleHandle(None)
            cls_name = f"NekoPilotGuiIndicator_{os.getpid()}_{int(time.time() * 1000)}"

            font_handle = gdi32.CreateFontW(
                -14,  # height
                0,
                0,
                0,
                600,  # semibold
                0,
                0,
                0,
                1,  # DEFAULT_CHARSET
                0,
                0,
                5,  # CLEARTYPE_QUALITY
                0,
                "Microsoft YaHei UI",
            )
            bg_brush = gdi32.CreateSolidBrush(_rgb(28, 22, 58))
            border_pen = gdi32.CreatePen(0, 2, _rgb(139, 92, 246))
            dot_brush = gdi32.CreateSolidBrush(_rgb(52, 211, 153))
            dot_pen = gdi32.CreatePen(0, 1, _rgb(52, 211, 153))

            def _wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
                if msg == _WM_ERASEBKGND:
                    return 1
                if msg == _WM_PAINT:
                    hdc, ps = win32gui.BeginPaint(hwnd)
                    try:
                        w, h = self._width, self._height
                        old_brush = gdi32.SelectObject(hdc, bg_brush)
                        old_pen = gdi32.SelectObject(hdc, border_pen)
                        gdi32.RoundRect(hdc, 1, 1, w - 1, h - 1, h - 2, h - 2)

                        # Active status dot on the left
                        gdi32.SelectObject(hdc, dot_brush)
                        gdi32.SelectObject(hdc, dot_pen)
                        gdi32.Ellipse(hdc, 16, (h // 2) - 5, 26, (h // 2) + 5)

                        gdi32.SelectObject(hdc, old_brush)
                        gdi32.SelectObject(hdc, old_pen)

                        old_font = gdi32.SelectObject(hdc, font_handle)
                        gdi32.SetBkMode(hdc, _TRANSPARENT_BK)
                        gdi32.SetTextColor(hdc, _rgb(245, 243, 255))

                        with self._lock:
                            label = self._text

                        rect = wintypes.RECT(36, 0, w - 16, h)
                        user32.DrawTextW(
                            hdc,
                            label,
                            -1,
                            ctypes.byref(rect),
                            _DT_SINGLELINE | _DT_VCENTER | _DT_LEFT | _DT_END_ELLIPSIS,
                        )
                        gdi32.SelectObject(hdc, old_font)
                    finally:
                        win32gui.EndPaint(hwnd, ps)
                    return 0
                if msg == _WM_TIMER and wparam == _TIMER_ID:
                    now = time.monotonic()
                    should_hide = False
                    with self._lock:
                        if self._visible and now >= self._hide_at:
                            self._visible = False
                            should_hide = True
                    if should_hide:
                        user32.ShowWindow(int(hwnd), _SW_HIDE)
                    return 0
                if msg == _WM_DESTROY:
                    user32.PostQuitMessage(0)
                    return 0
                return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

            wc = win32gui.WNDCLASS()
            wc.hInstance = hinst
            wc.lpszClassName = cls_name
            wc.lpfnWndProc = _wnd_proc
            cls_atom = win32gui.RegisterClass(wc)

            screen_w = int(user32.GetSystemMetrics(_SM_CXSCREEN) or 1920)
            x = max(8, (screen_w - self._width) // 2)
            y = 10
            ex_style = (
                _WS_EX_TOPMOST
                | _WS_EX_TOOLWINDOW
                | _WS_EX_NOACTIVATE
                | _WS_EX_TRANSPARENT
                | _WS_EX_LAYERED
            )
            hwnd = win32gui.CreateWindowEx(
                ex_style,
                cls_atom,
                "NekoPilot GUI Control Indicator",
                _WS_POPUP,
                x,
                y,
                self._width,
                self._height,
                0,
                0,
                hinst,
                None,
            )

            # Rounded pill region + slight translucency + exclude from screen capture
            rgn = gdi32.CreateRoundRectRgn(0, 0, self._width + 1, self._height + 1, self._height, self._height)
            if rgn:
                user32.SetWindowRgn(int(hwnd), rgn, True)
            user32.SetLayeredWindowAttributes(int(hwnd), 0, 232, _LWA_ALPHA)
            try:
                user32.SetWindowDisplayAffinity(int(hwnd), _WDA_EXCLUDEFROMCAPTURE)
            except Exception:
                pass
            user32.SetTimer(int(hwnd), _TIMER_ID, 250, None)

            with self._lock:
                self._hwnd = int(hwnd)
                show_now = self._visible
            self._ready.set()

            if show_now:
                self._trigger_show_and_repaint(int(hwnd))

            win32gui.PumpMessages()
        except Exception as exc:
            logger.debug("GUI indicator thread exited: %s", exc)
            self._ready.set()


_INDICATOR = _TopBannerOverlay()


def notify_gui_control_activity(
    *,
    enabled: bool,
    action_label: str,
    panic_hotkey: str = "Ctrl+Alt+Shift+K",
    hold_sec: float = 3.2,
) -> bool:
    """Display or refresh the top-of-screen GUI control reminder when enabled.

    Returns True if enabled and notification was dispatched, False if suppressed by switch.
    """
    if not enabled:
        return False
    hotkey_disp = (panic_hotkey or "Ctrl+Alt+Shift+K").strip()
    msg = f"NekoPilot AI 正在操控桌面 · {action_label} · {hotkey_disp} 急停"
    _INDICATOR.show(msg, hold_sec=hold_sec)
    return True


def hide_gui_control_indicator() -> None:
    """Immediately hide the GUI control reminder banner (e.g. on Panic Lockdown)."""
    _INDICATOR.hide()
