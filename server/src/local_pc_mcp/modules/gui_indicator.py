"""Non-intrusive, click-through Windows system prismatic aurora perimeter & glass island HUD
shown when NekoPilot MCP controls the local GUI.

Visual design mirrors the NekoPilot desktop client (`desktop/frontend/src/index.css`):
- Light theme (浅色樱花粉 × 晴空晶棱): translucent pearl-lavender-sky crystal glass island,
  #E2588D -> #9B51E0 -> #4CA6FF tri-color prism rim, dual sakura-sky ambient shadow
- Dark theme  (深色暮玫夜 × 星夜极光): frosted twilight-nebula glass island,
  #F48FB1 -> #C084FC -> #38BDF8 aurora rim, deep plum-indigo shadow

Windows system-level overlay effects (all click-through, non-activating, and excluded from screenshots
via WDA_EXCLUDEFROMCAPTURE):
1. Windows system screen 4-edge prismatic aurora perimeter: 4 lightweight layered strip windows
   framing the entire display with seamless tri-color Sakura->Violet->Sky Cyan feathered glow,
   luminous corner sparkles, breathing ambient pulse, and dual orbiting aurora comets gliding
   clockwise around all 4 screen edges.
2. Top floating "Aurora Prism Island" frosted glass HUD with NekoPilot brand icon encircled by a
   rotating orbital light arc, live 3-bar AI activity waveform, mini AI prism badge, diagonal
   holographic glass sheen, styled panic hotkey capsule, tri-color countdown bar with glowing
   comet tip, and springy slide+fade transitions.
3. 2x-supersampled Sakura Starburst & Dual-Prism click ripple with rotating 4-point crystal star
   and floating starlight particles at the target screen coordinate on mouse actions.
"""

from __future__ import annotations

import ctypes
import logging
import math
import os
import sys
import threading
import time
from pathlib import Path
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
_ULW_ALPHA = 0x00000002
_AC_SRC_OVER = 0x00
_AC_SRC_ALPHA = 0x01
_BI_RGB = 0
_DIB_RGB_COLORS = 0
_WDA_EXCLUDEFROMCAPTURE = 0x00000011
_SWP_NOACTIVATE = 0x0010
_SWP_SHOWWINDOW = 0x0040
_SM_CXSCREEN = 0
_SM_CYSCREEN = 1
_WM_PAINT = 0x000F
_WM_ERASEBKGND = 0x0014
_WM_TIMER = 0x0113
_WM_DESTROY = 0x0002
_WM_APP_SHOW = 0x8001
_WM_APP_HIDE = 0x8002
_WM_APP_THEME = 0x8003
_TIMER_ID = 1001
_FRAME_INTERVAL_MS = 28  # ~36 FPS while animating, killed immediately when idle
_ENTER_DURATION_SEC = 0.28
_EXIT_DURATION_SEC = 0.26
_RIPPLE_DURATION_SEC = 0.70

_PALETTES: dict[str, dict[str, tuple[int, ...]]] = {
    "light": {
        "bg_top": (255, 253, 254, 252),
        "bg_mid": (249, 245, 255, 250),
        "bg_bottom": (242, 249, 255, 248),
        "glint": (255, 255, 255, 245),
        "border_a": (226, 88, 141, 238),    # #E2588D Sakura Rose
        "border_b": (155, 81, 224, 236),    # #9B51E0 Orchid Violet
        "border_c": (76, 166, 255, 240),    # #4CA6FF Sky Crystal
        "shadow": (176, 62, 110, 68),
        "shadow_b": (96, 130, 236, 52),
        "brand": (212, 46, 116, 255),
        "brand_b": (139, 76, 226, 255),
        "ai_bg": (147, 75, 226, 36),
        "ai_border": (147, 75, 226, 128),
        "ai_text": (104, 38, 196, 255),
        "ink": (36, 18, 42, 255),
        "muted": (122, 92, 118, 255),
        "dot": (14, 165, 122, 255),         # #0EA57A Emerald
        "dot_b": (56, 189, 248, 255),       # #38BDF8 Sky Cyan
        "chip_bg": (226, 88, 141, 30),
        "chip_border": (226, 88, 141, 138),
        "chip_text": (178, 28, 90, 255),
        "chip_dot": (225, 29, 72, 255),
        "edge_a": (226, 88, 141, 255),      # #E2588D Sakura
        "edge_b": (168, 85, 247, 255),      # #A855F7 Orchid
        "edge_c": (96, 165, 250, 255),      # #60A5FA Sky Crystal
        "edge_glint": (255, 246, 254, 255),
        "ripple_core": (255, 255, 255, 255),
    },
    "dark": {
        "bg_top": (38, 25, 62, 250),        # #26193E Twilight Plum
        "bg_mid": (30, 22, 54, 248),        # #1E1636 Starlight Indigo
        "bg_bottom": (21, 28, 56, 248),     # #151C38 Deep Aurora Navy
        "glint": (235, 222, 255, 78),
        "border_a": (244, 143, 177, 244),   # #F48FB1 Rose Sakura
        "border_b": (192, 132, 252, 244),   # #C084FC Neon Violet
        "border_c": (56, 189, 248, 244),    # #38BDF8 Aurora Cyan
        "shadow": (10, 4, 20, 170),
        "shadow_b": (32, 18, 72, 124),
        "brand": (251, 176, 216, 255),
        "brand_b": (192, 132, 252, 255),
        "ai_bg": (192, 132, 252, 54),
        "ai_border": (192, 132, 252, 155),
        "ai_text": (243, 232, 255, 255),
        "ink": (255, 248, 252, 255),
        "muted": (198, 176, 212, 255),
        "dot": (52, 211, 153, 255),         # #34D399
        "dot_b": (103, 232, 249, 255),      # #67E8F9
        "chip_bg": (244, 143, 177, 44),
        "chip_border": (244, 143, 177, 150),
        "chip_text": (255, 228, 240, 255),
        "chip_dot": (251, 113, 133, 255),
        "edge_a": (244, 143, 177, 255),     # #F48FB1 Rose
        "edge_b": (192, 132, 252, 255),     # #C084FC Violet
        "edge_c": (56, 189, 248, 255),      # #38BDF8 Cyan
        "edge_glint": (240, 250, 255, 255),
        "ripple_core": (255, 242, 252, 255),
    },
}


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _SIZE(ctypes.Structure):
    _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.c_uint32),
        ("biWidth", ctypes.c_int32),
        ("biHeight", ctypes.c_int32),
        ("biPlanes", ctypes.c_uint16),
        ("biBitCount", ctypes.c_uint16),
        ("biCompression", ctypes.c_uint32),
        ("biSizeImage", ctypes.c_uint32),
        ("biXPelsPerMeter", ctypes.c_int32),
        ("biYPelsPerMeter", ctypes.c_int32),
        ("biClrUsed", ctypes.c_uint32),
        ("biClrImportant", ctypes.c_uint32),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", _BITMAPINFOHEADER),
        ("bmiColors", ctypes.c_uint32 * 3),
    ]


def _rgb(r: int, g: int, b: int) -> int:
    return (int(r) & 0xFF) | ((int(g) & 0xFF) << 8) | ((int(b) & 0xFF) << 16)


def _clamp(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return lo if v < lo else (hi if v > hi else v)


def _ease_out_cubic(t: float) -> float:
    x = 1.0 - _clamp(t)
    return 1.0 - x * x * x


def _ease_out_back(t: float, overshoot: float = 1.35) -> float:
    x = _clamp(t) - 1.0
    return 1.0 + (overshoot + 1.0) * (x * x * x) + overshoot * (x * x)


def _ease_in_cubic(t: float) -> float:
    x = _clamp(t)
    return x * x * x


def _lerp_color(
    c1: tuple[int, ...],
    c2: tuple[int, ...],
    t: float,
    alpha_override: int | None = None,
) -> tuple[int, int, int, int]:
    k = _clamp(t)
    r = int(round(c1[0] + (c2[0] - c1[0]) * k))
    g = int(round(c1[1] + (c2[1] - c1[1]) * k))
    b = int(round(c1[2] + (c2[2] - c1[2]) * k))
    if alpha_override is not None:
        a = max(0, min(255, int(alpha_override)))
    else:
        a1 = c1[3] if len(c1) > 3 else 255
        a2 = c2[3] if len(c2) > 3 else 255
        a = int(round(a1 + (a2 - a1) * k))
    return (r, g, b, a)


def _sample_tri_gradient(
    c_a: tuple[int, ...],
    c_b: tuple[int, ...],
    c_c: tuple[int, ...],
    t: float,
    alpha_override: int | None = None,
) -> tuple[int, int, int, int]:
    k = _clamp(t)
    if k <= 0.5:
        return _lerp_color(c_a, c_b, k * 2.0, alpha_override=alpha_override)
    return _lerp_color(c_b, c_c, (k - 0.5) * 2.0, alpha_override=alpha_override)


def _sample_cyclic_aurora(
    c_a: tuple[int, ...],
    c_b: tuple[int, ...],
    c_c: tuple[int, ...],
    phase: float,
    alpha_override: int | None = None,
) -> tuple[int, int, int, int]:
    """Seamless 3-stop cyclic color wheel (A -> B -> C -> A) for continuous perimeter glow."""
    p = (phase % 1.0) * 3.0
    if p < 1.0:
        return _lerp_color(c_a, c_b, p, alpha_override=alpha_override)
    if p < 2.0:
        return _lerp_color(c_b, c_c, p - 1.0, alpha_override=alpha_override)
    return _lerp_color(c_c, c_a, p - 2.0, alpha_override=alpha_override)


def _should_skip_os_overlay() -> bool:
    if os.name != "nt":
        return True
    if "pytest" in sys.modules and os.environ.get("NEKOPILOT_TEST_INDICATOR", "").strip() != "1":
        return True
    return False


def _repo_root_guess() -> Path:
    try:
        return Path(__file__).resolve().parents[4]
    except Exception:
        return Path.cwd()


def _theme_state_file(cache_dir: Path | None = None) -> Path:
    if cache_dir is not None:
        return Path(cache_dir) / "ui_theme.txt"
    return _repo_root_guess() / ".cache" / "ui_theme.txt"


def _read_persisted_theme(cache_dir: Path | None = None) -> str:
    try:
        p = _theme_state_file(cache_dir)
        if p.is_file():
            val = p.read_text(encoding="utf-8", errors="ignore").strip().lower()
            if val in ("light", "dark"):
                return val
    except Exception:
        pass
    return "light"


def _load_win32_apis() -> tuple[Any, Any]:
    """Create private typed user32/gdi32 WinDLL handles safe for 64-bit Windows pointers/handles."""
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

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

    user32.UpdateLayeredWindow.argtypes = [
        wintypes.HWND,
        wintypes.HDC,
        ctypes.POINTER(_POINT),
        ctypes.POINTER(_SIZE),
        wintypes.HDC,
        ctypes.POINTER(_POINT),
        wintypes.COLORREF,
        ctypes.POINTER(_BLENDFUNCTION),
        wintypes.DWORD,
    ]
    user32.UpdateLayeredWindow.restype = wintypes.BOOL

    user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.SetWindowDisplayAffinity.restype = wintypes.BOOL

    user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
    user32.SetTimer.restype = ctypes.c_size_t

    user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
    user32.KillTimer.restype = wintypes.BOOL

    user32.GetDC.argtypes = [wintypes.HWND]
    user32.GetDC.restype = wintypes.HDC

    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.ReleaseDC.restype = ctypes.c_int

    user32.DrawTextW.argtypes = [
        wintypes.HDC,
        wintypes.LPCWSTR,
        ctypes.c_int,
        ctypes.POINTER(wintypes.RECT),
        wintypes.UINT,
    ]
    user32.DrawTextW.restype = ctypes.c_int

    try:
        user32.GetDpiForSystem.argtypes = []
        user32.GetDpiForSystem.restype = wintypes.UINT
    except Exception:
        pass

    # gdi32 prototypes (64-bit handles MUST NOT default to signed 32-bit c_int)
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

    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC

    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.DeleteDC.restype = wintypes.BOOL

    gdi32.CreateDIBSection.argtypes = [
        wintypes.HDC,
        ctypes.POINTER(_BITMAPINFO),
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.HANDLE,
        wintypes.DWORD,
    ]
    gdi32.CreateDIBSection.restype = wintypes.HBITMAP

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


class _LayeredSurface:
    """Reusable 32-bit premultiplied BGRA DIB surface for flicker-free UpdateLayeredWindow uploads."""

    def __init__(self, user32: Any, gdi32: Any) -> None:
        self._user32 = user32
        self._gdi32 = gdi32
        self._hdc_mem: int = 0
        self._hbmp: int = 0
        self._old_obj: int = 0
        self._bits_ptr: int = 0
        self._w: int = 0
        self._h: int = 0

    def _ensure_size(self, w: int, h: int) -> bool:
        if w <= 0 or h <= 0:
            return False
        if self._hdc_mem and self._hbmp and self._w == w and self._h == h:
            return True
        self.release()
        hdc_screen = self._user32.GetDC(0)
        if not hdc_screen:
            return False
        try:
            hdc_mem = self._gdi32.CreateCompatibleDC(hdc_screen)
            if not hdc_mem:
                return False
            bmi = _BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = w
            bmi.bmiHeader.biHeight = -h  # top-down DIB
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = _BI_RGB
            bits = ctypes.c_void_p()
            hbmp = self._gdi32.CreateDIBSection(
                hdc_mem,
                ctypes.byref(bmi),
                _DIB_RGB_COLORS,
                ctypes.byref(bits),
                None,
                0,
            )
            if not hbmp or not bits.value:
                self._gdi32.DeleteDC(hdc_mem)
                return False
            old_obj = self._gdi32.SelectObject(hdc_mem, hbmp)
            self._hdc_mem = int(hdc_mem)
            self._hbmp = int(hbmp)
            self._old_obj = int(old_obj) if old_obj else 0
            self._bits_ptr = int(bits.value)
            self._w = w
            self._h = h
            return True
        finally:
            self._user32.ReleaseDC(0, hdc_screen)

    def upload_image(self, rgba_img: Any) -> bool:
        """Convert PIL RGBA image to premultiplied BGRA bytes and copy into the DIB section."""
        w, h = rgba_img.size
        if not self._ensure_size(w, h):
            return False
        raw = rgba_img.convert("RGBa").tobytes("raw", "BGRa")
        ctypes.memmove(self._bits_ptr, raw, len(raw))
        return True

    def present(self, hwnd: int, x: int, y: int, *, alpha: int = 255) -> bool:
        """Blit current DIB surface to layered hwnd with hardware-composited global alpha."""
        if not self._hdc_mem or self._w <= 0 or self._h <= 0:
            return False
        pt_dst = _POINT(int(x), int(y))
        pt_src = _POINT(0, 0)
        sz = _SIZE(self._w, self._h)
        blend = _BLENDFUNCTION(
            _AC_SRC_OVER,
            0,
            max(0, min(255, int(alpha))),
            _AC_SRC_ALPHA,
        )
        ok = self._user32.UpdateLayeredWindow(
            hwnd,
            0,
            ctypes.byref(pt_dst),
            ctypes.byref(sz),
            self._hdc_mem,
            ctypes.byref(pt_src),
            0,
            ctypes.byref(blend),
            _ULW_ALPHA,
        )
        return bool(ok)

    def release(self) -> None:
        if self._hdc_mem:
            if self._old_obj:
                try:
                    self._gdi32.SelectObject(self._hdc_mem, self._old_obj)
                except Exception:
                    pass
            if self._hbmp:
                try:
                    self._gdi32.DeleteObject(self._hbmp)
                except Exception:
                    pass
            try:
                self._gdi32.DeleteDC(self._hdc_mem)
            except Exception:
                pass
        self._hdc_mem = 0
        self._hbmp = 0
        self._old_obj = 0
        self._bits_ptr = 0
        self._w = 0
        self._h = 0


class _GlassRenderer:
    """High-DPI Pillow renderer for NekoPilot's Sakura-Pink & Twilight Rose-Plum Windows system overlays."""

    def __init__(self) -> None:
        self._font_cache: dict[tuple[str, int], Any] = {}
        self._mark_cache: dict[tuple[int, str], Any] = {}
        self._banner_base_cache_key: tuple[Any, ...] | None = None
        self._banner_base_img: Any = None
        self._banner_metrics: dict[str, Any] = {}
        self._edges_cache_key: tuple[Any, ...] | None = None
        self._edges_imgs: dict[str, Any] = {}

    @staticmethod
    def _draw_four_point_star(
        draw: Any,
        cx: float,
        cy: float,
        outer_r: float,
        inner_r: float,
        angle_rad: float,
        fill: tuple[int, int, int, int],
    ) -> None:
        if outer_r <= 0.5:
            return
        pts: list[tuple[float, float]] = []
        for idx in range(8):
            r = outer_r if idx % 2 == 0 else inner_r
            ang = angle_rad + idx * (math.pi / 4.0)
            pts.append((cx + math.cos(ang) * r, cy + math.sin(ang) * r))
        draw.polygon(pts, fill=fill)

    def _font(self, weight: str, px: int) -> Any:
        from PIL import ImageFont  # type: ignore

        key = (weight, max(9, int(px)))
        cached = self._font_cache.get(key)
        if cached is not None:
            return cached

        win_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        if weight == "bold":
            candidates = [
                win_fonts / "HarmonyOS_Sans_SC_Bold.ttf",
                win_fonts / "msyhbd.ttc",
                win_fonts / "seguisb.ttf",
                win_fonts / "msyh.ttc",
            ]
        elif weight == "mono":
            candidates = [
                win_fonts / "msyhbd.ttc",
                win_fonts / "msyh.ttc",
                win_fonts / "HarmonyOS_Sans_SC_Bold.ttf",
                win_fonts / "seguisb.ttf",
            ]
        else:
            candidates = [
                win_fonts / "msyh.ttc",
                win_fonts / "msyhbd.ttc",
                win_fonts / "HarmonyOS_Sans_SC_Bold.ttf",
                win_fonts / "segoeui.ttf",
            ]
        font = None
        for path in candidates:
            if path.is_file():
                try:
                    font = ImageFont.truetype(str(path), size=key[1])
                    break
                except Exception:
                    continue
        if font is None:
            font = ImageFont.load_default()
        self._font_cache[key] = font
        return font

    def _brand_avatar(self, size: int, theme: str) -> Any:
        from PIL import Image, ImageDraw  # type: ignore

        key = (size, theme)
        cached = self._mark_cache.get(key)
        if cached is not None:
            return cached

        pal = _PALETTES.get(theme, _PALETTES["light"])
        ss = 2
        sz = size * ss
        out = Image.new("RGBA", (sz, sz), (0, 0, 0, 0))
        mark_candidates = [
            _repo_root_guess() / "desktop" / "frontend" / "public" / "mark.png",
            _repo_root_guess() / "desktop" / "build" / "appicon.png",
        ]
        loaded = None
        for mp in mark_candidates:
            if mp.is_file():
                try:
                    loaded = Image.open(mp).convert("RGBA")
                    break
                except Exception:
                    continue

        if loaded is not None:
            inner = max(4, sz - 4)
            loaded = loaded.resize((inner, inner), Image.Resampling.LANCZOS)
            mask = Image.new("L", (inner, inner), 0)
            ImageDraw.Draw(mask).ellipse((0, 0, inner - 1, inner - 1), fill=255)
            out.paste(loaded, (2, 2), mask)
            ImageDraw.Draw(out).ellipse(
                (1, 1, sz - 2, sz - 2),
                outline=pal["border_a"],
                width=2,
            )
        else:
            d = ImageDraw.Draw(out)
            d.ellipse((1, 1, sz - 2, sz - 2), fill=pal["brand"], outline=pal["border_b"], width=2)
            cx = cy = sz // 2
            r = max(4, sz // 4)
            d.polygon(
                [
                    (cx, cy - r),
                    (cx + r // 3, cy - r // 3),
                    (cx + r, cy),
                    (cx + r // 3, cy + r // 3),
                    (cx, cy + r),
                    (cx - r // 3, cy + r // 3),
                    (cx - r, cy),
                    (cx - r // 3, cy - r // 3),
                ],
                fill=(255, 255, 255, 245),
            )

        res = out.resize((size, size), Image.Resampling.LANCZOS)
        self._mark_cache[key] = res
        return res

    @staticmethod
    def _text_size(draw: Any, text: str, font: Any) -> tuple[int, int]:
        bbox = draw.textbbox((0, 0), text, font=font)
        return max(0, bbox[2] - bbox[0]), max(0, bbox[3] - bbox[1])

    def _truncate_text(self, draw: Any, text: str, font: Any, max_w: int) -> str:
        if not text:
            return ""
        w, _ = self._text_size(draw, text, font)
        if w <= max_w:
            return text
        ell = "…"
        lo, hi = 0, len(text)
        best = ell
        while lo <= hi:
            mid = (lo + hi) // 2
            cand = text[:mid].rstrip() + ell
            cw, _ = self._text_size(draw, cand, font)
            if cw <= max_w:
                best = cand
                lo = mid + 1
            else:
                hi = mid - 1
        return best

    def _build_banner_base(
        self,
        action_text: str,
        hotkey_text: str,
        theme: str,
        scale: float,
        max_screen_w: int,
    ) -> tuple[Any, dict[str, Any]]:
        from PIL import Image, ImageDraw, ImageFilter  # type: ignore

        key = (action_text, hotkey_text, theme, round(scale, 2), max_screen_w)
        if self._banner_base_cache_key == key and self._banner_base_img is not None:
            return self._banner_base_img, self._banner_metrics

        pal = _PALETTES.get(theme, _PALETTES["light"])
        s = max(1.0, float(scale))
        pad_x = int(round(18 * s))
        pad_top = int(round(12 * s))
        pad_bottom = int(round(20 * s))
        pill_h = int(round(44 * s))
        avatar_sz = int(round(25 * s))

        f_brand = self._font("bold", int(round(13.5 * s)))
        f_tag = self._font("bold", int(round(10.5 * s)))
        f_body = self._font("regular", int(round(13.2 * s)))
        f_chip = self._font("mono", int(round(11.0 * s)))

        scratch = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
        sd = ImageDraw.Draw(scratch)

        brand_label = "NekoPilot"
        tag_label = "AI 操控"
        chip_label = f"{hotkey_text} 急停" if hotkey_text else ""

        brand_w, _ = self._text_size(sd, brand_label, f_brand)
        tag_text_w, _ = self._text_size(sd, tag_label, f_tag)
        tag_pad_x = int(round(8 * s))
        tag_w = tag_text_w + tag_pad_x * 2
        tag_h = int(round(20 * s))

        chip_text_w, _ = self._text_size(sd, chip_label, f_chip) if chip_label else (0, 0)
        chip_dot_r = max(2, int(round(2.6 * s)))
        chip_dot_gap = int(round(6 * s))
        chip_pad_x = int(round(10 * s))
        chip_w = (chip_pad_x + chip_dot_r * 2 + chip_dot_gap + chip_text_w + chip_pad_x) if chip_label else 0
        chip_h = int(round(25 * s))

        left_pad = int(round(11 * s))
        right_pad = int(round(10 * s))
        gap_sm = int(round(7 * s))
        gap_md = int(round(10 * s))
        wave_slot = int(round(18 * s))

        fixed_w = (
            left_pad
            + avatar_sz
            + gap_sm
            + wave_slot
            + int(round(5 * s))
            + brand_w
            + int(round(7 * s))
            + tag_w
            + int(round(7 * s))
        )
        if chip_w > 0:
            fixed_w += gap_md + chip_w
        fixed_w += right_pad

        max_pill_w = min(int(round(760 * s)), max(int(round(390 * s)), max_screen_w - pad_x * 2 - 24))
        avail_action_w = max(int(round(88 * s)), max_pill_w - fixed_w - int(round(14 * s)))
        action_clean = self._truncate_text(sd, action_text or "AI 正在操控桌面", f_body, avail_action_w)
        action_w, _ = self._text_size(sd, action_clean, f_body)

        sep_w, _ = self._text_size(sd, "·", f_body)
        pill_w = min(max_pill_w, fixed_w + sep_w + int(round(7 * s)) + action_w + int(round(6 * s)))
        pill_w = max(pill_w, int(round(350 * s)))

        canvas_w = pill_w + pad_x * 2
        canvas_h = pill_h + pad_top + pad_bottom
        px0, py0 = pad_x, pad_top
        px1, py1 = px0 + pill_w, py0 + pill_h
        radius = pill_h // 2

        canvas = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))

        # 1. Dual-tone Sakura-Rose & Sky-Indigo ambient drop shadow
        shadow_layer = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
        sd_draw = ImageDraw.Draw(shadow_layer)
        sh_off = int(round(4.5 * s))
        mid_x = (px0 + px1) // 2
        sd_draw.rounded_rectangle(
            (px0 + 2, py0 + sh_off, mid_x + int(round(24 * s)), py1 + sh_off),
            radius=radius,
            fill=pal["shadow"],
        )
        sd_draw.rounded_rectangle(
            (mid_x - int(round(24 * s)), py0 + sh_off, px1 - 2, py1 + sh_off),
            radius=radius,
            fill=pal["shadow_b"],
        )
        shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=max(3.5, 7.5 * s)))
        canvas.alpha_composite(shadow_layer)

        # 2. 2x supersampled Prismatic Crystal Glass pill fill
        ss = 2
        mask_hi = Image.new("L", (pill_w * ss, pill_h * ss), 0)
        ImageDraw.Draw(mask_hi).rounded_rectangle(
            (0, 0, pill_w * ss - 1, pill_h * ss - 1),
            radius=radius * ss,
            fill=255,
        )
        pill_mask = mask_hi.resize((pill_w, pill_h), Image.Resampling.LANCZOS)

        fill_img = Image.new("RGBA", (pill_w, pill_h), (0, 0, 0, 0))
        fd = ImageDraw.Draw(fill_img)
        bg_top, bg_mid, bg_bot = pal["bg_top"], pal["bg_mid"], pal["bg_bottom"]
        for row in range(pill_h):
            t = row / max(1, pill_h - 1)
            fd.line((0, row, pill_w - 1, row), fill=_sample_tri_gradient(bg_top, bg_mid, bg_bot, t))

        # Soft internal aurora nebula orbs (rose left, violet center, sky-cyan right)
        tint_layer = Image.new("RGBA", (pill_w, pill_h), (0, 0, 0, 0))
        td = ImageDraw.Draw(tint_layer)
        a_orb = 28 if theme == "light" else 42
        td.ellipse(
            (-int(round(24 * s)), -int(round(14 * s)), int(round(150 * s)), pill_h + int(round(16 * s))),
            fill=(pal["border_a"][0], pal["border_a"][1], pal["border_a"][2], a_orb),
        )
        td.ellipse(
            (pill_w // 2 - int(round(90 * s)), -int(round(16 * s)), pill_w // 2 + int(round(90 * s)), pill_h + int(round(12 * s))),
            fill=(pal["border_b"][0], pal["border_b"][1], pal["border_b"][2], max(16, a_orb - 8)),
        )
        td.ellipse(
            (pill_w - int(round(155 * s)), -int(round(14 * s)), pill_w + int(round(24 * s)), pill_h + int(round(16 * s))),
            fill=(pal["border_c"][0], pal["border_c"][1], pal["border_c"][2], a_orb),
        )
        tint_layer = tint_layer.filter(ImageFilter.GaussianBlur(radius=max(5.0, 14.0 * s)))
        fill_img.alpha_composite(tint_layer)
        fill_img.putalpha(
            Image.composite(fill_img.getchannel("A"), Image.new("L", (pill_w, pill_h), 0), pill_mask)
        )
        canvas.alpha_composite(fill_img, (px0, py0))

        # 3. Tri-color prismatic crystal border + top inner specular bevel (2x supersampled)
        rim_hi = Image.new("RGBA", (pill_w * ss, pill_h * ss), (0, 0, 0, 0))
        grad_hi = Image.new("RGBA", (pill_w * ss, pill_h * ss), (0, 0, 0, 0))
        gd = ImageDraw.Draw(grad_hi)
        b_a, b_b, b_c = pal["border_a"], pal["border_b"], pal["border_c"]
        for col in range(pill_w * ss):
            t = col / max(1, pill_w * ss - 1)
            gd.line((col, 0, col, pill_h * ss - 1), fill=_sample_tri_gradient(b_a, b_b, b_c, t))

        stroke_mask_hi = Image.new("L", (pill_w * ss, pill_h * ss), 0)
        smd = ImageDraw.Draw(stroke_mask_hi)
        bw = max(2, int(round(1.6 * s * ss)))
        smd.rounded_rectangle(
            (1, 1, pill_w * ss - 2, pill_h * ss - 2),
            radius=radius * ss - 1,
            outline=255,
            width=bw,
        )
        rim_hi.paste(grad_hi, (0, 0), stroke_mask_hi)

        glint_hi = Image.new("RGBA", (pill_w * ss, pill_h * ss), (0, 0, 0, 0))
        gld = ImageDraw.Draw(glint_hi)
        gld.rounded_rectangle(
            (bw + 1, bw + 1, pill_w * ss - bw - 2, pill_h * ss - bw - 2),
            radius=max(2, radius * ss - bw - 1),
            outline=pal["glint"],
            width=max(1, int(round(1.1 * s * ss))),
        )
        glint_alpha = glint_hi.getchannel("A")
        fade_mask = Image.new("L", (pill_w * ss, pill_h * ss), 0)
        fmd = ImageDraw.Draw(fade_mask)
        fade_h = max(4, (pill_h * ss) // 3)
        for row in range(fade_h):
            val = int(round(255 * (1.0 - row / fade_h)))
            fmd.line((0, row, pill_w * ss - 1, row), fill=val)
        glint_hi.putalpha(
            Image.composite(glint_alpha, Image.new("L", (pill_w * ss, pill_h * ss), 0), fade_mask)
        )
        rim_hi.alpha_composite(glint_hi)

        rim_img = rim_hi.resize((pill_w, pill_h), Image.Resampling.LANCZOS)
        canvas.alpha_composite(rim_img, (px0, py0))

        # 4. Brand avatar icon (mark.png)
        cy = py0 + pill_h // 2
        cur_x = px0 + left_pad
        avatar_cx = cur_x + avatar_sz // 2
        avatar_cy = cy
        avatar = self._brand_avatar(avatar_sz, theme)
        canvas.alpha_composite(avatar, (cur_x, cy - avatar_sz // 2))
        cur_x += avatar_sz + gap_sm

        # Slot for live 3-bar AI activity waveform
        wave_cx = cur_x + wave_slot // 2
        wave_cy = cy
        cur_x += wave_slot + int(round(5 * s))

        # 5. Composite crisp 2x-supersampled badge/chip capsules & anti-aliased text via alpha_composite
        # (NEVER draw semi-transparent fills directly onto `canvas` with ImageDraw, or RGBA overwrite
        # would punch transparent holes through the frosted glass background!)
        badge_hi = Image.new("RGBA", (canvas_w * ss, canvas_h * ss), (0, 0, 0, 0))
        bd_hi = ImageDraw.Draw(badge_hi)
        text_layer = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
        td_txt = ImageDraw.Draw(text_layer)

        # Brand title
        td_txt.text((cur_x, cy), brand_label, font=f_brand, fill=pal["brand"], anchor="lm")
        cur_x += brand_w + int(round(7 * s))

        # AI prism tag capsule (2x supersampled)
        tag_x0, tag_x1 = cur_x, cur_x + tag_w
        tag_y0 = cy - tag_h // 2
        tag_y1 = tag_y0 + tag_h
        bd_hi.rounded_rectangle(
            (tag_x0 * ss, tag_y0 * ss, tag_x1 * ss, tag_y1 * ss),
            radius=(tag_h * ss) // 2,
            fill=pal["ai_bg"],
            outline=pal["ai_border"],
            width=max(2, int(round(1.1 * s * ss))),
        )
        td_txt.text(
            ((tag_x0 + tag_x1) // 2, cy),
            tag_label,
            font=f_tag,
            fill=pal["ai_text"],
            anchor="mm",
        )
        cur_x += tag_w + int(round(7 * s))

        # Separator + action label
        td_txt.text((cur_x, cy), "·", font=f_body, fill=pal["muted"], anchor="lm")
        cur_x += sep_w + int(round(7 * s))
        td_txt.text((cur_x, cy), action_clean, font=f_body, fill=pal["ink"], anchor="lm")

        # 6. Panic hotkey capsule chip with crisp alert dot (2x supersampled)
        chip_box = None
        if chip_w > 0:
            cx1 = px1 - right_pad
            cx0 = cx1 - chip_w
            cy0 = cy - chip_h // 2
            cy1 = cy0 + chip_h
            chip_box = (cx0, cy0, cx1, cy1)
            bd_hi.rounded_rectangle(
                (cx0 * ss, cy0 * ss, cx1 * ss, cy1 * ss),
                radius=(chip_h * ss) // 2,
                fill=pal["chip_bg"],
                outline=pal["chip_border"],
                width=max(2, int(round(1.1 * s * ss))),
            )
            cdot_x = cx0 + chip_pad_x + chip_dot_r
            bd_hi.ellipse(
                (
                    (cdot_x - chip_dot_r) * ss,
                    (cy - chip_dot_r) * ss,
                    (cdot_x + chip_dot_r) * ss,
                    (cy + chip_dot_r) * ss,
                ),
                fill=pal["chip_dot"],
            )
            td_txt.text(
                (cdot_x + chip_dot_r + chip_dot_gap, cy),
                chip_label,
                font=f_chip,
                fill=pal["chip_text"],
                anchor="lm",
            )

        badge_layer = badge_hi.resize((canvas_w, canvas_h), Image.Resampling.LANCZOS)
        canvas.alpha_composite(badge_layer)
        canvas.alpha_composite(text_layer)

        metrics = {
            "canvas_w": canvas_w,
            "canvas_h": canvas_h,
            "px0": px0,
            "py0": py0,
            "px1": px1,
            "py1": py1,
            "pill_w": pill_w,
            "pill_h": pill_h,
            "pill_mask": pill_mask,
            "avatar_cx": avatar_cx,
            "avatar_cy": avatar_cy,
            "avatar_r": avatar_sz / 2.0,
            "wave_cx": wave_cx,
            "wave_cy": wave_cy,
            "tag_box": (tag_x0, tag_y0, tag_x1, tag_y1),
            "chip_box": chip_box,
            "scale": s,
            "theme": theme,
        }
        self._banner_base_cache_key = key
        self._banner_base_img = canvas
        self._banner_metrics = metrics
        return canvas, metrics

    def render_banner_frame(
        self,
        action_text: str,
        hotkey_text: str,
        theme: str,
        scale: float,
        max_screen_w: int,
        *,
        elapsed_sec: float,
        progress_remaining: float,
    ) -> tuple[Any, int, int]:
        """Compose one animated Aurora Prism Island frame on top of the cached glass base."""
        from PIL import Image, ImageDraw  # type: ignore

        base, m = self._build_banner_base(action_text, hotkey_text, theme, scale, max_screen_w)
        frame = base.copy()
        pal = _PALETTES.get(theme, _PALETTES["light"])
        s = m["scale"]
        px0, py0, px1, py1 = m["px0"], m["py0"], m["px1"], m["py1"]
        pill_w, pill_h = m["pill_w"], m["pill_h"]

        fx = Image.new("RGBA", frame.size, (0, 0, 0, 0))
        fd = ImageDraw.Draw(fx)

        # A. Rotating prismatic orbital arc + starlight head around NekoPilot avatar
        acx, acy = m["avatar_cx"], m["avatar_cy"]
        orbit_r = m["avatar_r"] + 2.2 * s
        arc_steps = 18
        base_deg = (elapsed_sec * 165.0) % 360.0
        arc_span_deg = 210.0
        for i in range(arc_steps):
            t0 = i / arc_steps
            t1 = (i + 1) / arc_steps
            a0 = math.radians(base_deg + t0 * arc_span_deg)
            a1 = math.radians(base_deg + t1 * arc_span_deg)
            alpha = int(round(235 * (t1 ** 1.5)))
            col = _sample_tri_gradient(pal["border_a"], pal["border_b"], pal["border_c"], t1, alpha_override=alpha)
            fd.line(
                (
                    acx + math.cos(a0) * orbit_r,
                    acy + math.sin(a0) * orbit_r,
                    acx + math.cos(a1) * orbit_r,
                    acy + math.sin(a1) * orbit_r,
                ),
                fill=col,
                width=max(2, int(round(1.9 * s))),
            )
        head_ang = math.radians(base_deg + arc_span_deg)
        hx = acx + math.cos(head_ang) * orbit_r
        hy = acy + math.sin(head_ang) * orbit_r
        hr = max(1.6, 2.1 * s)
        fd.ellipse((hx - hr, hy - hr, hx + hr, hy + hr), fill=(255, 255, 255, 245))

        # B. Live 3-bar AI activity harmonic waveform
        wcx, wcy = m["wave_cx"], m["wave_cy"]
        bar_w = max(2, int(round(2.4 * s)))
        bar_gap = int(round(4.4 * s))
        for idx, phase_off in enumerate((-0.9, 0.0, 0.95)):
            osc = (math.sin(elapsed_sec * 6.8 + phase_off) + 1.0) * 0.5
            half_h = int(round((3.0 + osc * 5.2) * s))
            bx = wcx + (idx - 1) * bar_gap
            bar_col = _lerp_color(pal["dot"], pal["dot_b"], idx / 2.0)
            fd.rounded_rectangle(
                (bx - bar_w // 2, wcy - half_h, bx + (bar_w + 1) // 2, wcy + half_h),
                radius=max(1, bar_w // 2),
                fill=bar_col,
            )

        # C. Diagonal 18-degree holographic prism glass sheen gliding smoothly across the pill
        sheen_cycle = (elapsed_sec * 0.42) % 1.35
        if sheen_cycle <= 1.0:
            sheen_img = Image.new("RGBA", (pill_w, pill_h), (0, 0, 0, 0))
            sh_d = ImageDraw.Draw(sheen_img)
            beam_w = int(round(88 * s))
            skew_dx = int(round(pill_h * 0.36))
            center_x = -beam_w + int(round((pill_w + beam_w * 2) * sheen_cycle))
            half_b = max(1.0, beam_w / 2.0)
            peak_a = 62 if theme == "light" else 44
            for dx in range(-beam_w // 2, beam_w // 2, 2):
                falloff = max(0.0, 1.0 - abs(dx) / half_b)
                smooth = falloff * falloff * (3.0 - 2.0 * falloff)
                a = int(round(peak_a * smooth))
                if a <= 1:
                    continue
                x_top = center_x + dx + skew_dx
                x_bot = center_x + dx - skew_dx
                col = _lerp_color(pal["glint"], pal["border_c"], abs(dx) / half_b * 0.35, alpha_override=a)
                sh_d.line((x_top, 0, x_bot, pill_h - 1), fill=col, width=2)
            sheen_img.putalpha(
                Image.composite(sheen_img.getchannel("A"), Image.new("L", (pill_w, pill_h), 0), m["pill_mask"])
            )
            fx.alpha_composite(sheen_img, (px0, py0))

        # D. Tri-color remaining-time progress accent bar + glowing starlight tip
        rem = _clamp(progress_remaining)
        bar_inset = int(round(20 * s))
        bar_max_w = max(0, pill_w - bar_inset * 2)
        bar_w_px = int(round(bar_max_w * rem))
        if bar_w_px >= 4:
            bx0 = px0 + bar_inset
            by1 = py1 - max(2, int(round(2.6 * s)))
            by0 = by1 - max(2, int(round(2.2 * s)))
            bar_h_px = max(2, by1 - by0)
            bar_img = Image.new("RGBA", (bar_w_px, bar_h_px), (0, 0, 0, 0))
            bd = ImageDraw.Draw(bar_img)
            bar_a = 195 if theme == "light" else 225
            for col_i in range(bar_w_px):
                t = col_i / max(1, bar_max_w - 1)
                c = _sample_tri_gradient(
                    pal["border_a"], pal["border_b"], pal["border_c"], t, alpha_override=bar_a
                )
                bd.line((col_i, 0, col_i, bar_h_px - 1), fill=c)
            bmask = Image.new("L", (bar_w_px, bar_h_px), 0)
            ImageDraw.Draw(bmask).rounded_rectangle(
                (0, 0, bar_w_px - 1, bar_h_px - 1),
                radius=max(1, bar_h_px // 2),
                fill=255,
            )
            bar_img.putalpha(
                Image.composite(bar_img.getchannel("A"), Image.new("L", (bar_w_px, bar_h_px), 0), bmask)
            )
            fx.alpha_composite(bar_img, (bx0, by0))

            # Glowing star comet head at the leading edge of the countdown bar
            tip_x = bx0 + bar_w_px
            tip_y = (by0 + by1) / 2.0
            glow_r = max(3, int(round(4.5 * s)))
            fd.ellipse(
                (tip_x - glow_r, tip_y - glow_r, tip_x + glow_r, tip_y + glow_r),
                fill=(pal["border_c"][0], pal["border_c"][1], pal["border_c"][2], 125),
            )
            core_r = max(1.5, 2.1 * s)
            fd.ellipse(
                (tip_x - core_r, tip_y - core_r, tip_x + core_r, tip_y + core_r),
                fill=(255, 255, 255, 250),
            )

        frame.alpha_composite(fx)
        return frame, m["canvas_w"], m["canvas_h"]

    def build_screen_edge_strips(
        self,
        screen_w: int,
        screen_h: int,
        theme: str,
        scale: float,
    ) -> tuple[dict[str, Any], int]:
        """Build 4 prismatic Sakura->Violet->Sky Cyan aurora aura strips framing the entire display."""
        from PIL import Image, ImageDraw  # type: ignore

        s = max(1.0, float(scale))
        thickness = max(16, int(round(20 * s)))
        rim_px = max(2, int(round(2.5 * s)))
        inner_h = max(1, screen_h - thickness * 2)
        key = (screen_w, screen_h, thickness, theme, round(s, 2))
        if self._edges_cache_key == key and self._edges_imgs:
            return self._edges_imgs, thickness

        pal = _PALETTES.get(theme, _PALETTES["light"])
        c_a, c_b, c_c = pal["edge_a"], pal["edge_b"], pal["edge_c"]
        max_glow_alpha = 118 if theme == "light" else 138
        perim = max(1.0, float(2 * screen_w + 2 * screen_h))

        def _depth_alpha(d: int) -> int:
            if d < rim_px:
                return 240 if d == 0 else 212
            t = (d - rim_px + 1) / max(1, thickness - rim_px)
            falloff = max(0.0, 1.0 - t)
            return int(round(max_glow_alpha * (falloff ** 2.35)))

        top_img = Image.new("RGBA", (screen_w, thickness), (0, 0, 0, 0))
        bot_img = Image.new("RGBA", (screen_w, thickness), (0, 0, 0, 0))
        td = ImageDraw.Draw(top_img)
        bd = ImageDraw.Draw(bot_img)

        segs = 72
        seg_w = screen_w / segs
        for idx in range(segs):
            x0 = int(round(idx * seg_w))
            x1 = max(x0, int(round((idx + 1) * seg_w)) - 1)
            mid_x = (x0 + x1) * 0.5
            phase_top = mid_x / perim
            phase_bot = (screen_w + screen_h + (screen_w - mid_x)) / perim
            for d in range(thickness):
                a = _depth_alpha(d)
                if a <= 0:
                    continue
                td.line(
                    (x0, d, x1, d),
                    fill=_sample_cyclic_aurora(c_a, c_b, c_c, phase_top, alpha_override=a),
                )
                bd.line(
                    (x0, thickness - 1 - d, x1, thickness - 1 - d),
                    fill=_sample_cyclic_aurora(c_a, c_b, c_c, phase_bot, alpha_override=a),
                )

        # Bright luminous corner brackets + 4-point crystal star sparkles on all 4 corners
        corner_arm = int(round(52 * s))
        cb_w = max(3, int(round(3.2 * s)))
        corner_tl = (c_a[0], c_a[1], c_a[2], 252)
        corner_tr = (c_b[0], c_b[1], c_b[2], 252)
        corner_br = (c_c[0], c_c[1], c_c[2], 252)
        corner_bl = (c_b[0], c_b[1], c_b[2], 252)

        td.line((0, 0, corner_arm, 0), fill=corner_tl, width=cb_w)
        td.line((0, 0, 0, thickness - 1), fill=corner_tl, width=cb_w)
        td.line((screen_w - corner_arm, 0, screen_w - 1, 0), fill=corner_tr, width=cb_w)
        td.line((screen_w - 1, 0, screen_w - 1, thickness - 1), fill=corner_tr, width=cb_w)

        bd.line((0, thickness - 1, corner_arm, thickness - 1), fill=corner_bl, width=cb_w)
        bd.line((0, 0, 0, thickness - 1), fill=corner_bl, width=cb_w)
        bd.line((screen_w - corner_arm, thickness - 1, screen_w - 1, thickness - 1), fill=corner_br, width=cb_w)
        bd.line((screen_w - 1, 0, screen_w - 1, thickness - 1), fill=corner_br, width=cb_w)

        star_out = 6.5 * s
        star_in = 2.0 * s
        star_fill = (255, 255, 255, 240)
        self._draw_four_point_star(td, 4.0 * s, 4.0 * s, star_out, star_in, 0.0, star_fill)
        self._draw_four_point_star(td, screen_w - 1 - 4.0 * s, 4.0 * s, star_out, star_in, 0.0, star_fill)
        self._draw_four_point_star(bd, 4.0 * s, thickness - 1 - 4.0 * s, star_out, star_in, 0.0, star_fill)
        self._draw_four_point_star(
            bd, screen_w - 1 - 4.0 * s, thickness - 1 - 4.0 * s, star_out, star_in, 0.0, star_fill
        )

        # Left & Right strips (strictly between top & bottom strips)
        left_img = Image.new("RGBA", (thickness, inner_h), (0, 0, 0, 0))
        right_img = Image.new("RGBA", (thickness, inner_h), (0, 0, 0, 0))
        ld = ImageDraw.Draw(left_img)
        rd = ImageDraw.Draw(right_img)

        vsegs = 54
        seg_h = inner_h / vsegs
        for idx in range(vsegs):
            y0 = int(round(idx * seg_h))
            y1 = max(y0, int(round((idx + 1) * seg_h)) - 1)
            mid_y = thickness + (y0 + y1) * 0.5
            phase_right = (screen_w + mid_y) / perim
            phase_left = (2 * screen_w + screen_h + (screen_h - mid_y)) / perim
            for d in range(thickness):
                a = _depth_alpha(d)
                if a <= 0:
                    continue
                ld.line(
                    (d, y0, d, y1),
                    fill=_sample_cyclic_aurora(c_a, c_b, c_c, phase_left, alpha_override=a),
                )
                rd.line(
                    (thickness - 1 - d, y0, thickness - 1 - d, y1),
                    fill=_sample_cyclic_aurora(c_a, c_b, c_c, phase_right, alpha_override=a),
                )

        v_arm = max(6, corner_arm - thickness)
        if v_arm > 0 and inner_h > v_arm * 2:
            ld.line((0, 0, 0, v_arm), fill=corner_tl, width=cb_w)
            ld.line((0, inner_h - v_arm, 0, inner_h - 1), fill=corner_bl, width=cb_w)
            rd.line((thickness - 1, 0, thickness - 1, v_arm), fill=corner_tr, width=cb_w)
            rd.line((thickness - 1, inner_h - v_arm, thickness - 1, inner_h - 1), fill=corner_br, width=cb_w)

        strips = {
            "top": top_img,
            "bottom": bot_img,
            "left": left_img,
            "right": right_img,
        }
        self._edges_cache_key = key
        self._edges_imgs = strips
        return strips, thickness

    def render_top_edge_wave(
        self,
        base_top_img: Any,
        theme: str,
        scale: float,
        *,
        elapsed_sec: float,
    ) -> Any:
        """Overlay a smooth gliding prismatic aurora sheen along the top edge of the display."""
        from PIL import Image, ImageDraw  # type: ignore

        s = max(1.0, float(scale))
        w, h = base_top_img.size
        frame = base_top_img.copy()
        pal = _PALETTES.get(theme, _PALETTES["light"])
        glint = pal["edge_glint"]

        span = int(round(280 * s))
        phase = (math.sin(elapsed_sec * 1.45 - math.pi / 2.0) + 1.0) * 0.5
        cx = int(round(span * 0.35 + (w - span * 0.7) * phase))
        x0 = max(0, cx - span // 2)
        x1 = min(w - 1, cx + span // 2)
        if x1 > x0 + 6:
            fx = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            fd = ImageDraw.Draw(fx)
            half = max(1.0, (x1 - x0) / 2.0)
            mid = (x0 + x1) / 2.0
            rim_h = max(3, int(round(4.0 * s)))
            step = 4
            for x in range(x0, x1, step):
                falloff = max(0.0, 1.0 - abs(x + step * 0.5 - mid) / half)
                peak = falloff * falloff
                a_rim = int(round(220 * peak))
                if a_rim > 2:
                    fd.rectangle((x, 0, min(x1, x + step - 1), rim_h), fill=(glint[0], glint[1], glint[2], a_rim))
                a_glow = int(round(82 * peak))
                if a_glow > 2 and h > rim_h + 2:
                    fd.rectangle(
                        (x, rim_h + 1, min(x1, x + step - 1), min(h - 1, rim_h + int(round(7 * s)))),
                        fill=(glint[0], glint[1], glint[2], a_glow),
                    )
            frame.alpha_composite(fx)
        return frame

    def render_perimeter_frame(
        self,
        base_strips: dict[str, Any],
        theme: str,
        scale: float,
        *,
        elapsed_sec: float,
    ) -> dict[str, Any]:
        """Animate dual opposing aurora comets orbiting clockwise around all 4 screen edges."""
        from PIL import Image, ImageDraw  # type: ignore

        s = max(1.0, float(scale))
        top_w, edge_t = base_strips["top"].size
        _, inner_h = base_strips["left"].size
        screen_w = top_w
        screen_h = inner_h + edge_t * 2
        perim = float(2 * screen_w + 2 * screen_h)
        if perim <= 0:
            return base_strips

        pal = _PALETTES.get(theme, _PALETTES["light"])
        glint = pal["edge_glint"]
        comet_len = 340.0 * s
        step = 6.0

        layers: dict[str, Any] = {}
        draws: dict[str, Any] = {}

        def _get_draw(side: str) -> Any:
            if side not in draws:
                img = Image.new("RGBA", base_strips[side].size, (0, 0, 0, 0))
                layers[side] = img
                draws[side] = ImageDraw.Draw(img)
            return draws[side]

        rim_h = max(3, int(round(4.0 * s)))
        glow_h = min(edge_t - 1, rim_h + int(round(8 * s)))

        # Two opposing comets traveling clockwise around the entire 4-edge display perimeter
        base_pos = (elapsed_sec * perim * 0.24) % perim
        for offset in (0.0, perim * 0.5):
            head = (base_pos + offset) % perim
            dist = 0.0
            while dist < comet_len:
                pos = (head - dist) % perim
                norm = 1.0 - (dist / comet_len)
                peak = norm * norm
                a_rim = int(round(225 * peak))
                a_glow = int(round(88 * peak))
                if a_rim > 2:
                    c_tint = _sample_cyclic_aurora(
                        pal["edge_a"], pal["edge_b"], pal["edge_c"], pos / perim
                    )
                    col_rim = _lerp_color(c_tint, glint, 0.65, alpha_override=a_rim)
                    col_glow = _lerp_color(c_tint, glint, 0.35, alpha_override=a_glow)

                    if pos < screen_w:
                        d = _get_draw("top")
                        x0 = max(0, int(round(pos - step * 0.5)))
                        x1 = min(screen_w - 1, int(round(pos + step * 0.5)))
                        d.rectangle((x0, 0, x1, rim_h), fill=col_rim)
                        if glow_h > rim_h + 1:
                            d.rectangle((x0, rim_h + 1, x1, glow_h), fill=col_glow)
                    elif pos < screen_w + screen_h:
                        y_scr = pos - screen_w
                        if edge_t <= y_scr < screen_h - edge_t:
                            d = _get_draw("right")
                            yl = y_scr - edge_t
                            y0 = max(0, int(round(yl - step * 0.5)))
                            y1 = min(inner_h - 1, int(round(yl + step * 0.5)))
                            d.rectangle((edge_t - 1 - rim_h, y0, edge_t - 1, y1), fill=col_rim)
                            if glow_h > rim_h + 1:
                                d.rectangle((edge_t - 1 - glow_h, y0, edge_t - 2 - rim_h, y1), fill=col_glow)
                    elif pos < 2 * screen_w + screen_h:
                        x_scr = screen_w - (pos - screen_w - screen_h)
                        d = _get_draw("bottom")
                        x0 = max(0, int(round(x_scr - step * 0.5)))
                        x1 = min(screen_w - 1, int(round(x_scr + step * 0.5)))
                        d.rectangle((x0, edge_t - 1 - rim_h, x1, edge_t - 1), fill=col_rim)
                        if glow_h > rim_h + 1:
                            d.rectangle((x0, edge_t - 1 - glow_h, x1, edge_t - 2 - rim_h), fill=col_glow)
                    else:
                        y_scr = screen_h - (pos - 2 * screen_w - screen_h)
                        if edge_t <= y_scr < screen_h - edge_t:
                            d = _get_draw("left")
                            yl = y_scr - edge_t
                            y0 = max(0, int(round(yl - step * 0.5)))
                            y1 = min(inner_h - 1, int(round(yl + step * 0.5)))
                            d.rectangle((0, y0, rim_h, y1), fill=col_rim)
                            if glow_h > rim_h + 1:
                                d.rectangle((rim_h + 1, y0, glow_h, y1), fill=col_glow)
                dist += step

        out: dict[str, Any] = {}
        for side in ("top", "bottom", "left", "right"):
            if side in layers:
                comp = base_strips[side].copy()
                comp.alpha_composite(layers[side])
                out[side] = comp
            else:
                out[side] = base_strips[side]
        return out

    def render_ripple_frame(self, progress: float, theme: str, scale: float) -> Any:
        """Render a 2x-supersampled Sakura Starburst & Dual-Prism click ripple at the cursor target."""
        from PIL import Image, ImageDraw  # type: ignore

        s = max(1.0, float(scale))
        size = int(round(92 * s))
        ss = 2
        sz = size * ss
        img_hi = Image.new("RGBA", (sz, sz), (0, 0, 0, 0))
        d = ImageDraw.Draw(img_hi)
        pal = _PALETTES.get(theme, _PALETTES["light"])

        t = _clamp(progress)
        eased = _ease_out_cubic(t)
        fade = 1.0 - eased
        cx = cy = sz / 2.0

        # 1. Soft radial aurora wash inside the wave
        wash_r = (6.0 + 30.0 * eased) * s * ss
        wash_a = int(round(48 * fade * fade))
        if wash_a > 2 and wash_r > 2:
            cb = pal["edge_b"]
            d.ellipse(
                (cx - wash_r, cy - wash_r, cx + wash_r, cy + wash_r),
                fill=(cb[0], cb[1], cb[2], wash_a),
            )

        # 2. Primary Sakura-Violet outer expanding ring
        r1 = (5.0 + 35.0 * eased) * s * ss
        a1 = int(round(240 * fade))
        if a1 > 2 and r1 > 2:
            w1 = max(2, int(round((3.0 - 1.4 * eased) * s * ss)))
            c1 = _lerp_color(pal["edge_a"], pal["edge_b"], eased * 0.65, alpha_override=a1)
            d.ellipse((cx - r1, cy - r1, cx + r1, cy + r1), outline=c1, width=w1)

        # 3. Staggered Sky-Cyan inner prism ring
        t2 = _clamp((t - 0.13) / 0.87)
        if t2 > 0.0:
            e2 = _ease_out_cubic(t2)
            r2 = (3.5 + 25.0 * e2) * s * ss
            a2 = int(round(205 * (1.0 - e2)))
            if a2 > 2 and r2 > 2:
                c2 = _lerp_color(pal["edge_b"], pal["edge_c"], e2, alpha_override=a2)
                d.ellipse(
                    (cx - r2, cy - r2, cx + r2, cy + r2),
                    outline=c2,
                    width=max(2, int(round(2.0 * s * ss))),
                )

        # 4. Rotating 4-point crystal starburst at the click origin
        if t < 0.62:
            sf = 1.0 - (t / 0.62)
            star_out = (5.0 + 9.5 * (1.0 - sf * sf)) * s * ss
            star_in = star_out * 0.34
            rot = t * 1.45
            sa = int(round(245 * sf))
            sc = _lerp_color(pal["edge_a"], pal["edge_c"], 1.0 - sf, alpha_override=sa)
            self._draw_four_point_star(d, cx, cy, star_out, star_in, rot, sc)
            self._draw_four_point_star(
                d,
                cx,
                cy,
                star_out * 0.56,
                star_in * 0.56,
                rot + math.pi / 4.0,
                (pal["ripple_core"][0], pal["ripple_core"][1], pal["ripple_core"][2], sa),
            )

        # 5. Four radiating starlight particles
        p_dist = (6.0 + 28.0 * eased) * s * ss
        p_r = max(1.5, (2.4 * (1.0 - t * 0.7)) * s * ss)
        p_a = int(round(225 * fade))
        if p_a > 4:
            for idx in range(4):
                ang = math.pi / 4.0 + idx * (math.pi / 2.0) + t * 0.45
                px = cx + math.cos(ang) * p_dist
                py = cy + math.sin(ang) * p_dist
                pc = _sample_cyclic_aurora(
                    pal["edge_a"], pal["edge_b"], pal["edge_c"], idx * 0.25 + t * 0.5, alpha_override=p_a
                )
                d.ellipse((px - p_r, py - p_r, px + p_r, py + p_r), fill=pc)

        return img_hi.resize((size, size), Image.Resampling.LANCZOS)


def _split_message_parts(message: str) -> tuple[str, str]:
    raw = (message or "").strip()
    hotkey = ""
    parts = [p.strip() for p in raw.split("·") if p.strip()]
    if parts and parts[0].startswith("NekoPilot"):
        parts = parts[1:]
    if parts and parts[-1].endswith("急停"):
        hotkey = parts[-1][:-2].strip()
        parts = parts[:-1]
    action = " · ".join(parts) if parts else raw or "AI 正在操控桌面"
    return action, hotkey


class _TopBannerOverlay:
    """Dedicated Win32 GUI thread rendering the Windows system screen-edge sakura aura,
    top frosted glass pill HUD, and click ripple effects."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._hwnd: int = 0
        self._edge_hwnds: dict[str, int] = {}
        self._ripple_hwnd: int = 0
        self._user32: Any = None
        self._theme: str = _read_persisted_theme()

        # Banner & Windows screen aura state
        self._text: str = "NekoPilot AI 正在操控桌面"
        self._action_label: str = "AI 正在操控桌面"
        self._panic_hotkey: str = "Ctrl+Alt+Shift+K"
        self._visible: bool = False
        self._phase: str = "idle"  # idle | entering | active | exiting
        self._phase_started_at: float = 0.0
        self._shown_at: float = 0.0
        self._hold_sec: float = 3.2
        self._hide_at: float = 0.0
        self._width: int = 540
        self._height: int = 42

        # Click ripple state
        self._click_point: tuple[int, int] | None = None
        self._ripple_started_at: float = 0.0
        self._ripple_pending: bool = False
        self._pending_context: dict[str, Any] | None = None

    def set_theme(self, theme: str, *, cache_dir: Path | None = None) -> str:
        norm = "dark" if str(theme).strip().lower() == "dark" else "light"
        with self._lock:
            self._theme = norm
            hwnd = self._hwnd
            user32 = self._user32
        try:
            p = _theme_state_file(cache_dir)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(norm, encoding="utf-8")
        except Exception:
            pass
        if hwnd and user32 is not None and os.name == "nt":
            try:
                user32.PostMessageW(hwnd, _WM_APP_THEME, 0, 0)
            except Exception:
                pass
        return norm

    def get_theme(self) -> str:
        with self._lock:
            return self._theme

    def configure_context(
        self,
        *,
        action_label: str = "",
        panic_hotkey: str = "",
        target_hwnd: int = 0,
        fullscreen: bool = False,
        click_point: tuple[int, int] | None = None,
    ) -> None:
        with self._lock:
            self._pending_context = {
                "action_label": action_label.strip(),
                "panic_hotkey": panic_hotkey.strip(),
                "target_hwnd": int(target_hwnd or 0),
                "fullscreen": bool(fullscreen),
                "click_point": (int(click_point[0]), int(click_point[1])) if click_point else None,
            }

    def show(self, message: str, *, hold_sec: float = 3.2) -> None:
        if _should_skip_os_overlay():
            with self._lock:
                self._pending_context = None
            return

        now = time.monotonic()
        clamped_hold = max(0.8, min(float(hold_sec), 15.0))
        with self._lock:
            ctx = self._pending_context
            self._pending_context = None

            self._text = (message or "")[:140]
            if ctx and ctx.get("action_label"):
                self._action_label = str(ctx["action_label"])[:96]
                self._panic_hotkey = str(ctx.get("panic_hotkey") or "Ctrl+Alt+Shift+K")[:40]
            else:
                parsed_action, parsed_hk = _split_message_parts(self._text)
                self._action_label = parsed_action[:96]
                self._panic_hotkey = parsed_hk or "Ctrl+Alt+Shift+K"

            if ctx is not None and ctx.get("click_point") is not None:
                self._click_point = ctx["click_point"]
                self._ripple_started_at = 0.0
                self._ripple_pending = True

            was_visible = self._visible and self._phase in ("entering", "active")
            self._shown_at = now
            self._hold_sec = clamped_hold
            self._hide_at = now + clamped_hold
            self._visible = True
            if not was_visible:
                self._phase = "entering"
                self._phase_started_at = now
            else:
                self._phase = "active"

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
            self._phase = "idle"
            self._hide_at = 0.0
            self._click_point = None
            self._ripple_started_at = 0.0
            self._ripple_pending = False
            hwnd = self._hwnd
            user32 = self._user32
        if hwnd and user32 is not None and os.name == "nt":
            try:
                user32.PostMessageW(hwnd, _WM_APP_HIDE, 0, 0)
            except Exception:
                pass

    def _run_loop(self) -> None:
        banner_surface: _LayeredSurface | None = None
        edge_surfaces: dict[str, _LayeredSurface] = {}
        ripple_surface: _LayeredSurface | None = None
        try:
            from ctypes import wintypes
            import win32con  # type: ignore
            import win32gui  # type: ignore

            try:
                from local_pc_mcp.security.gui_guard import ensure_dpi_aware

                ensure_dpi_aware()
            except Exception:
                pass

            user32, gdi32 = _load_win32_apis()
            renderer = _GlassRenderer()
            banner_surface = _LayeredSurface(user32, gdi32)
            edge_surfaces = {
                side: _LayeredSurface(user32, gdi32)
                for side in ("top", "bottom", "left", "right")
            }
            ripple_surface = _LayeredSurface(user32, gdi32)

            timer_running = False
            banner_shown = False
            edges_shown = False
            ripple_shown = False

            def _dpi_scale() -> float:
                try:
                    dpi = int(user32.GetDpiForSystem())
                    if dpi >= 96:
                        return max(1.0, min(2.5, dpi / 96.0))
                except Exception:
                    pass
                return 1.0

            def _ensure_topmost(hwnd: int, x: int, y: int, w: int, h: int, *, show: bool) -> None:
                flags = _SWP_NOACTIVATE | (_SWP_SHOWWINDOW if show else 0)
                ok = user32.SetWindowPos(hwnd, wintypes.HWND(-1), int(x), int(y), int(w), int(h), flags)
                if not ok and show:
                    user32.ShowWindow(hwnd, _SW_SHOWNOACTIVATE)

            def _hide_all() -> None:
                nonlocal timer_running, banner_shown, edges_shown, ripple_shown
                if timer_running and banner_hwnd:
                    user32.KillTimer(banner_hwnd, _TIMER_ID)
                    timer_running = False
                if banner_shown and banner_hwnd:
                    user32.ShowWindow(banner_hwnd, _SW_HIDE)
                    banner_shown = False
                if edges_shown:
                    for hw in edge_hwnds.values():
                        if hw:
                            user32.ShowWindow(hw, _SW_HIDE)
                    edges_shown = False
                if ripple_shown and ripple_hwnd:
                    user32.ShowWindow(ripple_hwnd, _SW_HIDE)
                    ripple_shown = False

            def _start_timer() -> None:
                nonlocal timer_running
                if not timer_running and banner_hwnd:
                    user32.SetTimer(banner_hwnd, _TIMER_ID, _FRAME_INTERVAL_MS, None)
                    timer_running = True

            def _tick() -> None:
                nonlocal banner_shown, edges_shown, ripple_shown

                now = time.monotonic()
                with self._lock:
                    phase = self._phase
                    phase_started = self._phase_started_at
                    shown_at = self._shown_at
                    hold_sec = self._hold_sec
                    hide_at = self._hide_at
                    action_text = self._action_label
                    hotkey_text = self._panic_hotkey
                    theme = self._theme
                    click_pt = self._click_point
                    if click_pt is not None and self._ripple_pending:
                        self._ripple_started_at = now
                        self._ripple_pending = False
                    ripple_started = self._ripple_started_at

                    if phase == "entering" and (now - phase_started) >= _ENTER_DURATION_SEC:
                        phase = "active"
                        self._phase = "active"
                    if phase in ("entering", "active") and now >= hide_at:
                        phase = "exiting"
                        phase_started = now
                        self._phase = "exiting"
                        self._phase_started_at = now
                    if phase == "exiting" and (now - phase_started) >= _EXIT_DURATION_SEC:
                        phase = "idle"
                        self._phase = "idle"
                        self._visible = False

                ripple_active = click_pt is not None and (now - ripple_started) < _RIPPLE_DURATION_SEC
                if not ripple_active and click_pt is not None:
                    with self._lock:
                        self._click_point = None
                    if ripple_shown:
                        user32.ShowWindow(ripple_hwnd, _SW_HIDE)
                        ripple_shown = False

                if phase == "idle" and not ripple_active:
                    _hide_all()
                    return

                scale = _dpi_scale()
                screen_w = int(user32.GetSystemMetrics(_SM_CXSCREEN) or 1920)
                screen_h = int(user32.GetSystemMetrics(_SM_CYSCREEN) or 1080)

                if phase == "entering":
                    raw_t = (now - phase_started) / _ENTER_DURATION_SEC
                    t_alpha = _ease_out_cubic(raw_t)
                    t_slide = _ease_out_back(raw_t, overshoot=1.12)
                    global_alpha = int(round(255 * t_alpha))
                    slide_y = int(round(-24 * scale * (1.0 - t_slide)))
                elif phase == "exiting":
                    t = _ease_in_cubic((now - phase_started) / _EXIT_DURATION_SEC)
                    global_alpha = int(round(255 * (1.0 - t)))
                    slide_y = int(round(-18 * scale * t))
                elif phase == "active":
                    global_alpha = 255
                    slide_y = 0
                else:
                    global_alpha = 0
                    slide_y = 0

                elapsed = max(0.0, now - shown_at)

                # 1. Update Windows System Screen 4-Edge Prismatic Aurora Perimeter + Orbiting Comets
                if phase != "idle" and global_alpha > 0:
                    strips, edge_t = renderer.build_screen_edge_strips(screen_w, screen_h, theme, scale)
                    animated_strips = renderer.render_perimeter_frame(
                        strips, theme, scale, elapsed_sec=elapsed
                    )
                    for side in ("top", "bottom", "left", "right"):
                        edge_surfaces[side].upload_image(animated_strips[side])

                    # Gentle breathing ambient pulse via hardware-composited global alpha
                    breath = 0.80 + 0.20 * ((math.sin(elapsed * 3.2) + 1.0) * 0.5)
                    edge_alpha = int(round(global_alpha * breath))

                    positions = {
                        "top": (0, 0, screen_w, edge_t),
                        "bottom": (0, screen_h - edge_t, screen_w, edge_t),
                        "left": (0, edge_t, edge_t, max(1, screen_h - edge_t * 2)),
                        "right": (screen_w - edge_t, edge_t, edge_t, max(1, screen_h - edge_t * 2)),
                    }
                    for side, (ex, ey, ew, eh) in positions.items():
                        hw = edge_hwnds[side]
                        edge_surfaces[side].present(hw, ex, ey, alpha=edge_alpha)
                        if not edges_shown:
                            _ensure_topmost(hw, ex, ey, ew, eh, show=True)
                    edges_shown = True
                elif edges_shown:
                    for hw in edge_hwnds.values():
                        user32.ShowWindow(hw, _SW_HIDE)
                    edges_shown = False

                # 2. Update Top Floating Sakura Glass Pill Banner (above top screen rim)
                if phase != "idle" and global_alpha > 0:
                    rem = _clamp((hide_at - now) / max(0.2, hold_sec))
                    banner_img, cw, ch = renderer.render_banner_frame(
                        action_text,
                        hotkey_text,
                        theme,
                        scale,
                        screen_w,
                        elapsed_sec=elapsed,
                        progress_remaining=rem,
                    )
                    bx = max(4, (screen_w - cw) // 2)
                    by = int(round(8 * scale)) + slide_y
                    if banner_surface is not None and banner_surface.upload_image(banner_img):
                        banner_surface.present(banner_hwnd, bx, by, alpha=global_alpha)
                        if not banner_shown:
                            _ensure_topmost(banner_hwnd, bx, by, cw, ch, show=True)
                            banner_shown = True
                        with self._lock:
                            self._width = cw
                            self._height = ch

                # 3. Update Expanding Sakura Click Ripple
                if ripple_active and click_pt is not None and ripple_surface is not None:
                    rp = (now - ripple_started) / _RIPPLE_DURATION_SEC
                    r_img = renderer.render_ripple_frame(rp, theme, scale)
                    rw, rh = r_img.size
                    rx = int(click_pt[0]) - rw // 2
                    ry = int(click_pt[1]) - rh // 2
                    if ripple_surface.upload_image(r_img):
                        ripple_surface.present(ripple_hwnd, rx, ry, alpha=255)
                        if not ripple_shown:
                            _ensure_topmost(ripple_hwnd, rx, ry, rw, rh, show=True)
                            ripple_shown = True

            def _wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
                if msg == _WM_ERASEBKGND:
                    return 1
                if msg == _WM_APP_SHOW:
                    _start_timer()
                    _tick()
                    return 0
                if msg == _WM_APP_HIDE:
                    _hide_all()
                    return 0
                if msg == _WM_APP_THEME:
                    if banner_shown or edges_shown:
                        _tick()
                    return 0
                if msg == _WM_TIMER and wparam == _TIMER_ID:
                    _tick()
                    return 0
                if msg == _WM_DESTROY:
                    _hide_all()
                    user32.PostQuitMessage(0)
                    return 0
                return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

            hinst = win32gui.GetModuleHandle(None)
            cls_name = f"NekoPilotGuiIndicator_{os.getpid()}_{int(time.time() * 1000)}"
            wc = win32gui.WNDCLASS()
            wc.hInstance = hinst
            wc.lpszClassName = cls_name
            wc.lpfnWndProc = _wnd_proc
            cls_atom = win32gui.RegisterClass(wc)

            ex_style = (
                _WS_EX_TOPMOST
                | _WS_EX_TOOLWINDOW
                | _WS_EX_NOACTIVATE
                | _WS_EX_TRANSPARENT
                | _WS_EX_LAYERED
            )

            def _create_overlay_hwnd(title: str, w: int, h: int) -> int:
                hw = int(
                    win32gui.CreateWindowEx(
                        ex_style,
                        cls_atom,
                        title,
                        win32con.WS_POPUP,
                        -2000,
                        -2000,
                        w,
                        h,
                        0,
                        0,
                        hinst,
                        None,
                    )
                )
                try:
                    user32.SetWindowDisplayAffinity(hw, _WDA_EXCLUDEFROMCAPTURE)
                except Exception:
                    pass
                return hw

            edge_hwnds = {
                "top": _create_overlay_hwnd("NekoPilot Screen Aura Top", 320, 20),
                "bottom": _create_overlay_hwnd("NekoPilot Screen Aura Bottom", 320, 20),
                "left": _create_overlay_hwnd("NekoPilot Screen Aura Left", 20, 320),
                "right": _create_overlay_hwnd("NekoPilot Screen Aura Right", 20, 320),
            }
            ripple_hwnd = _create_overlay_hwnd("NekoPilot Click Ripple Overlay", 96, 96)
            banner_hwnd = _create_overlay_hwnd("NekoPilot GUI Control Indicator", 540, 68)

            with self._lock:
                self._hwnd = banner_hwnd
                self._edge_hwnds = dict(edge_hwnds)
                self._ripple_hwnd = ripple_hwnd
                self._user32 = user32
                show_now = self._visible
            self._ready.set()

            if show_now:
                _start_timer()
                _tick()

            win32gui.PumpMessages()
        except Exception as exc:
            logger.warning("GUI indicator thread exited: %s", exc)
            self._ready.set()
        finally:
            all_surfs = [banner_surface, ripple_surface, *edge_surfaces.values()]
            for surf in all_surfs:
                if surf is not None:
                    try:
                        surf.release()
                    except Exception:
                        pass


_INDICATOR = _TopBannerOverlay()


def set_gui_indicator_theme(theme: str, *, cache_dir: Path | None = None) -> str:
    """Switch the Windows screen aura & glass HUD theme ('light' Sakura-Pink or 'dark' Twilight Rose-Plum)."""
    return _INDICATOR.set_theme(theme, cache_dir=cache_dir)


def get_gui_indicator_theme() -> str:
    """Return the active on-screen GUI indicator theme ('light' or 'dark')."""
    return _INDICATOR.get_theme()


def notify_gui_control_activity(
    *,
    enabled: bool,
    action_label: str,
    panic_hotkey: str = "Ctrl+Alt+Shift+K",
    hold_sec: float = 3.2,
    target_hwnd: int = 0,
    fullscreen: bool = False,
    click_point: tuple[int, int] | None = None,
) -> bool:
    """Display or refresh the Windows system screen aura, top glass banner, and optional click ripple.

    Returns True if enabled and notification was dispatched, False if suppressed by switch.
    """
    if not enabled:
        return False
    hotkey_disp = (panic_hotkey or "Ctrl+Alt+Shift+K").strip()
    msg = f"NekoPilot AI 正在操控桌面 · {action_label} · {hotkey_disp} 急停"
    _INDICATOR.configure_context(
        action_label=action_label,
        panic_hotkey=hotkey_disp,
        target_hwnd=target_hwnd,
        fullscreen=fullscreen,
        click_point=click_point,
    )
    _INDICATOR.show(msg, hold_sec=hold_sec)
    return True


def hide_gui_control_indicator() -> None:
    """Immediately hide the Windows system screen aura, banner, and click ripple (e.g. on Panic Lockdown)."""
    _INDICATOR.hide()
