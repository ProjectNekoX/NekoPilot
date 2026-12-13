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

_WS_EX_TOPMOST = 0x00000008
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_LAYERED = 0x00080000
_WS_EX_NOACTIVATE = 0x08000000
_SW_SHOWNOACTIVATE = 4
_SW_HIDE = 0
_LWA_ALPHA = 0x00000002
_WDA_EXCLUDEFROMCAPTURE = 0x00000011
_SWP_NOACTIVATE = 0x0010
_SWP_SHOWWINDOW = 0x0040
_SM_CXSCREEN = 0
_WM_PAINT = 0x000F
_WM_ERASEBKGND = 0x0014
_WM_TIMER = 0x0113
_WM_DESTROY = 0x0002
_WM_APP_SHOW = 0x8001
_WM_APP_HIDE = 0x8002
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


def _load_win32_apis() -> tuple[Any, Any]:
    """Create private typed user32/gdi32 WinDLL handles safe for 64-bit Windows pointers/handles."""
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    # user32 prototypes
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int

    user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL

    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL

    user32.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindowAsync.restype = wintypes.BOOL

    user32.InvalidateRect.argtypes = [wintypes.HWND, ctypes.c_void_p, wintypes.BOOL]
    user32.InvalidateRect.restype = wintypes.BOOL

    user32.UpdateWindow.argtypes = [wintypes.HWND]
    user32.UpdateWindow.restype = wintypes.BOOL

    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL

    user32.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HRGN, wintypes.BOOL]
    user32.SetWindowRgn.restype = ctypes.c_int

    user32.SetLayeredWindowAttributes.argtypes = [
        wintypes.HWND,
        wintypes.COLORREF,
        wintypes.BYTE,
        wintypes.DWORD,
    ]
    user32.SetLayeredWindowAttributes.restype = wintypes.BOOL

    user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.SetWindowDisplayAffinity.restype = wintypes.BOOL

    user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
    user32.SetTimer.restype = ctypes.c_size_t

    user32.DrawTextW.argtypes = [
        wintypes.HDC,
        wintypes.LPCWSTR,
        ctypes.c_int,
        ctypes.POINTER(wintypes.RECT),
        wintypes.UINT,
    ]
    user32.DrawTextW.restype = ctypes.c_int

    # gdi32 prototypes (64-bit HFONT/HBRUSH/HPEN/HRGN/HGDIOBJ MUST NOT default to 32-bit c_int)
    gdi32.CreateFontW.argtypes = [
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPCWSTR,
    ]
    gdi32.CreateFontW.restype = wintypes.HFONT

    gdi32.CreateSolidBrush.argtypes = [wintypes.COLORREF]
    gdi32.CreateSolidBrush.restype = wintypes.HBRUSH

    gdi32.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, wintypes.COLORREF]
    gdi32.CreatePen.restype = wintypes.HPEN

    gdi32.CreateRoundRectRgn.argtypes = [
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
    ]
    gdi32.CreateRoundRectRgn.restype = wintypes.HRGN

    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ

    gdi32.RoundRect.argtypes = [
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
    ]
    gdi32.RoundRect.restype = wintypes.BOOL

    gdi32.Ellipse.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
    gdi32.Ellipse.restype = wintypes.BOOL

    gdi32.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
    gdi32.SetBkMode.restype = ctypes.c_int

    gdi32.SetTextColor.argtypes = [wintypes.HDC, wintypes.COLORREF]
    gdi32.SetTextColor.restype = wintypes.COLORREF

    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteObject.restype = wintypes.BOOL

    return user32, gdi32


class _TopBannerOverlay:
    """Dedicated Win32 GUI thread rendering a click-through rounded pill at the top center of the screen."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._hwnd: int = 0
        self._user32: Any = None
        self._text: str = "NekoPilot AI 正在操控桌面"
        self._visible: bool = False
        self._hide_at: float = 0.0
        self._width: int = 540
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
            user32 = self._user32

        if not hwnd:
            self._ready.wait(timeout=1.5)
            with self._lock:
                hwnd = self._hwnd
                user32 = self._user32

        if hwnd and user32 is not None:
            try:
                user32.PostMessageW(hwnd, _WM_APP_SHOW, 0, 0)
            except Exception as exc:
                logger.warning("GUI indicator show post failed: %s", exc)

    def hide(self) -> None:
        with self._lock:
            self._visible = False
            self._hide_at = 0.0
            hwnd = self._hwnd
            user32 = self._user32
        if hwnd and user32 is not None and os.name == "nt":
            try:
                user32.PostMessageW(hwnd, _WM_APP_HIDE, 0, 0)
            except Exception:
                pass

    def _show_on_gui_thread(self, user32: Any, hwnd: int) -> None:
        from ctypes import wintypes

        screen_w = int(user32.GetSystemMetrics(_SM_CXSCREEN) or 1920)
        x = max(8, (screen_w - self._width) // 2)
        y = 10
        ok = user32.SetWindowPos(
            hwnd,
            wintypes.HWND(-1),  # HWND_TOPMOST (must be 64-bit HWND on amd64)
            x,
            y,
            self._width,
            self._height,
            _SWP_NOACTIVATE | _SWP_SHOWWINDOW,
        )
        if not ok:
            err = ctypes.get_last_error()
            logger.warning("GUI indicator SetWindowPos failed (err=%s), falling back to ShowWindow", err)
            user32.ShowWindow(hwnd, _SW_SHOWNOACTIVATE)
        user32.InvalidateRect(hwnd, None, True)
        user32.UpdateWindow(hwnd)

    def _run_loop(self) -> None:
        font_handle = None
        bg_brush = None
        border_pen = None
        dot_brush = None
        dot_pen = None
        gdi32: Any = None
        try:
            from ctypes import wintypes
            import win32con  # type: ignore
            import win32gui  # type: ignore

            user32, gdi32 = _load_win32_apis()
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
                if msg == _WM_APP_SHOW:
                    self._show_on_gui_thread(user32, int(hwnd))
                    return 0
                if msg == _WM_APP_HIDE:
                    user32.ShowWindow(int(hwnd), _SW_HIDE)
                    return 0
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
                win32con.WS_POPUP,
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
                # SetWindowRgn transfers ownership of rgn to the OS when successful
                if not user32.SetWindowRgn(int(hwnd), rgn, True):
                    gdi32.DeleteObject(rgn)
            user32.SetLayeredWindowAttributes(int(hwnd), 0, 236, _LWA_ALPHA)
            try:
                user32.SetWindowDisplayAffinity(int(hwnd), _WDA_EXCLUDEFROMCAPTURE)
            except Exception:
                pass
            user32.SetTimer(int(hwnd), _TIMER_ID, 250, None)

            with self._lock:
                self._hwnd = int(hwnd)
                self._user32 = user32
                show_now = self._visible
            self._ready.set()

            if show_now:
                self._show_on_gui_thread(user32, int(hwnd))

            win32gui.PumpMessages()
        except Exception as exc:
            logger.warning("GUI indicator thread exited: %s", exc)
            self._ready.set()
        finally:
            if gdi32 is not None:
                for obj in (font_handle, bg_brush, border_pen, dot_brush, dot_pen):
                    if obj:
                        try:
                            gdi32.DeleteObject(obj)
                        except Exception:
                            pass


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
