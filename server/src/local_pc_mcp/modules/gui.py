"""Strictly sandboxed Windows Desktop GUI MCP module (window-scoped isolation + UIA tree)."""

from __future__ import annotations

import base64
import ctypes
import io
import json
import logging
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver import Image
from mcp.types import ImageContent, TextContent, ToolAnnotations

from local_pc_mcp.modules.base import guarded_tool
from local_pc_mcp.modules.gui_indicator import notify_gui_control_activity
from local_pc_mcp.modules.image_utils import (
    SUPPORTED_IMAGE_EXTS,
    analyze_image_via_vision_bridge,
    copy_pil_image_to_clipboard,
    encode_pil_image,
    run_winrt_ocr,
)
from local_pc_mcp.runtime import RuntimeState
from local_pc_mcp.security.gui_guard import (
    GuiGuard,
    WindowInfo,
    ensure_dpi_aware,
    get_desktop_lock_status,
    require_desktop_unlocked,
)
from local_pc_mcp.security.path_guard import PathGuard, SandboxViolationError

logger = logging.getLogger("local_pc_mcp.gui")


def _focus_hwnd(hwnd: int) -> None:
    if os.name != "nt":
        raise SandboxViolationError("UNSUPPORTED_OS", "Desktop GUI control requires Windows.")
    ensure_dpi_aware()
    from ctypes import wintypes
    import win32con  # type: ignore
    import win32gui  # type: ignore

    # Skip redundant focus switching if the target window is already active and not minimized
    if not win32gui.IsIconic(hwnd) and win32gui.GetForegroundWindow() == hwnd:
        return

    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    try:
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        # Windows focus stealing prevention workaround: attach foreground thread briefly with typed Win32 calls
        try:
            import win32process  # type: ignore

            fg = win32gui.GetForegroundWindow()
            get_tid = ctypes.windll.kernel32.GetCurrentThreadId
            get_tid.restype = wintypes.DWORD
            cur_tid = int(get_tid())
            fg_tid = int(win32process.GetWindowThreadProcessId(fg)[0]) if fg else 0
            if fg_tid and fg_tid != cur_tid:
                attach = ctypes.windll.user32.AttachThreadInput
                attach.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
                attach.restype = wintypes.BOOL
                attached = bool(attach(cur_tid, fg_tid, True))
                try:
                    win32gui.SetForegroundWindow(hwnd)
                    win32gui.BringWindowToTop(hwnd)
                finally:
                    if attached:
                        attach(cur_tid, fg_tid, False)
            else:
                win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
                win32gui.BringWindowToTop(hwnd)
        except Exception:
            win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
            win32gui.BringWindowToTop(hwnd)
    time.sleep(0.12)


def _is_all_black(pil_img: Any) -> bool:
    try:
        extrema = pil_img.getextrema()
        if isinstance(extrema, tuple) and len(extrema) >= 3:
            return all(hi == 0 for _, hi in extrema[:3])
    except Exception:
        pass
    return False


def _compute_visual_diff(before_img: Any, after_img: Any) -> dict[str, Any]:
    """Compare two PIL images and report whether any pixels changed and their bounding box."""
    try:
        from PIL import ImageChops  # type: ignore

        b_rgb = before_img.convert("RGB")
        a_rgb = after_img.convert("RGB")
        if b_rgb.size != a_rgb.size:
            return {"changed": True, "size_changed": True, "diff_bbox": None}
        bbox = ImageChops.difference(b_rgb, a_rgb).getbbox()
        return {
            "changed": bbox is not None,
            "diff_bbox": list(bbox) if bbox is not None else None,
        }
    except Exception:
        return {"changed": None, "diff_bbox": None}


def _capture_via_print_window(hwnd: int, width: int, height: int) -> Any | None:
    """Fallback Win32 PrintWindow(PW_RENDERFULLCONTENT=2) capture for DWM/occluded/3D windows."""
    if os.name != "nt" or width <= 0 or height <= 0:
        return None
    hwnd_dc = 0
    mfc_dc = None
    save_dc = None
    bitmap = None
    try:
        from ctypes import wintypes
        import win32gui  # type: ignore
        import win32ui  # type: ignore
        from PIL import Image as PILImage  # type: ignore

        hwnd_dc = win32gui.GetWindowDC(hwnd)
        if not hwnd_dc:
            return None
        mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
        save_dc = mfc_dc.CreateCompatibleDC()
        bitmap = win32ui.CreateBitmap()
        bitmap.CreateCompatibleBitmap(mfc_dc, width, height)
        save_dc.SelectObject(bitmap)

        # Explicit 64-bit Win32 types so 64-bit HDC/HWND handles are never truncated on x64 Windows
        pw = ctypes.windll.user32.PrintWindow
        pw.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
        pw.restype = wintypes.BOOL
        ok = bool(pw(hwnd, save_dc.GetSafeHdc(), 2))
        if not ok:
            return None
        bmpinfo = bitmap.GetInfo()
        bmpstr = bitmap.GetBitmapBits(True)
        return PILImage.frombuffer(
            "RGB",
            (bmpinfo["bmWidth"], bmpinfo["bmHeight"]),
            bmpstr,
            "raw",
            "BGRX",
            0,
            1,
        )
    except Exception:
        return None
    finally:
        try:
            import win32gui  # type: ignore

            if bitmap is not None:
                win32gui.DeleteObject(bitmap.GetHandle())
            if save_dc is not None:
                save_dc.DeleteDC()
            if mfc_dc is not None:
                mfc_dc.DeleteDC()
            if hwnd_dc:
                win32gui.ReleaseDC(hwnd, hwnd_dc)
        except Exception:
            pass


def _encode_pil_image(
    pil_img: Any,
    fmt: Literal["jpeg", "png"],
    quality: int,
    max_width: int,
    max_bytes: int = 200_000,
) -> tuple[bytes, Literal["jpeg", "png"], int, int]:
    return encode_pil_image(pil_img, fmt=fmt, quality=quality, max_width=max_width, max_bytes=max_bytes)


def _save_cache_screenshot(runtime: RuntimeState, window_id: int, data: bytes, fmt: str) -> str:
    try:
        out_dir: Path = runtime.config.resolved_cache_dir() / "tmp" / "screenshots"
        out_dir.mkdir(parents=True, exist_ok=True)
        ext = "png" if fmt == "png" else "jpg"
        out_path = out_dir / f"latest_win_{window_id}.{ext}"
        out_path.write_bytes(data)
        return str(out_path)
    except Exception:
        return ""


def _is_window_foreground(hwnd: int) -> bool:
    if os.name != "nt" or not hwnd:
        return False
    try:
        import win32gui  # type: ignore

        return int(win32gui.GetForegroundWindow()) == int(hwnd)
    except Exception:
        return False


def _run_winrt_ocr(
    image_path: str,
    scale_x: float = 1.0,
    scale_y: float = 1.0,
    language: str = "",
    timeout_sec: float = 15.0,
) -> dict[str, Any]:
    """Run Windows native WinRT OCR on a saved image file and map coordinates to window-relative pixels."""
    return run_winrt_ocr(
        image_path,
        scale_x=scale_x,
        scale_y=scale_y,
        language=language,
        timeout_sec=timeout_sec,
    )


def _grab_window_pil(win: WindowInfo, *, prefer_background: bool = False) -> tuple[Any, str, bool]:
    """Capture a window as a PIL image, preferring PrintWindow when occluded or in background mode."""
    ensure_dpi_aware()
    import mss  # type: ignore
    from PIL import Image as PILImage  # type: ignore

    is_fg = _is_window_foreground(win.hwnd)

    # When background mode is requested or target window is occluded, prefer PrintWindow so we never disturb focus
    if prefer_background or not is_fg:
        fb = _capture_via_print_window(win.hwnd, win.width, win.height)
        if fb is not None and not _is_all_black(fb):
            return fb, "print_window", is_fg

    mss_cls = getattr(mss, "MSS", mss.mss)
    with mss_cls() as sct:
        virtual = sct.monitors[0]
        v_left = int(virtual["left"])
        v_top = int(virtual["top"])
        v_right = v_left + int(virtual["width"])
        v_bottom = v_top + int(virtual["height"])

        # Clamp window rect to virtual desktop bounds (handles maximized -8px DWM borders cleanly)
        c_left = max(v_left, win.left)
        c_top = max(v_top, win.top)
        c_right = min(v_right, win.left + win.width)
        c_bottom = min(v_bottom, win.top + win.height)

        monitor = {
            "left": c_left,
            "top": c_top,
            "width": max(1, c_right - c_left),
            "height": max(1, c_bottom - c_top),
        }
        shot = sct.grab(monitor)
        pil_img = PILImage.frombytes("RGB", shot.size, shot.rgb)

    capture_method = "mss"
    if is_fg and _is_all_black(pil_img):
        fb = _capture_via_print_window(win.hwnd, win.width, win.height)
        if fb is not None and not _is_all_black(fb):
            pil_img = fb
            capture_method = "print_window"

    return pil_img, capture_method, is_fg


def _capture_window_image(
    runtime: RuntimeState,
    win: WindowInfo,
    fmt: Literal["jpeg", "png"],
    quality: int,
    max_width: int,
    include_ocr: bool = False,
    prefer_background: bool = False,
    copy_to_clipboard: bool = False,
) -> list[ImageContent | TextContent]:
    pil_img, capture_method, is_fg = _grab_window_pil(win, prefer_background=prefer_background)

    orig_w, orig_h = pil_img.width, pil_img.height
    raw, actual_fmt, out_w, out_h = _encode_pil_image(pil_img, fmt, quality, max_width)
    saved_path = _save_cache_screenshot(runtime, win.hwnd, raw, actual_fmt)

    copied = False
    if copy_to_clipboard:
        copied = copy_pil_image_to_clipboard(pil_img)

    scale_x = round(orig_w / float(max(1, out_w)), 4)
    scale_y = round(orig_h / float(max(1, out_h)), 4)
    img_content = Image(data=raw, format=actual_fmt).to_image_content()
    meta: dict[str, Any] = {
        "window_id": win.hwnd,
        "title": win.title,
        "process_name": win.process_name,
        "is_foreground": is_fg,
        "window_bounds": {"left": win.left, "top": win.top, "width": win.width, "height": win.height},
        "original_size": {"width": orig_w, "height": orig_h},
        "image_size": {"width": out_w, "height": out_h},
        "coord_scale": {
            "x": scale_x,
            "y": scale_y,
        },
        "format": actual_fmt,
        "bytes": len(raw),
        "capture_method": capture_method,
        "saved_path": saved_path,
    }
    if copy_to_clipboard:
        meta["copied_to_clipboard"] = copied
    if include_ocr and saved_path:
        meta["ocr"] = _run_winrt_ocr(saved_path, scale_x=scale_x, scale_y=scale_y)
    return [img_content, TextContent(type="text", text=json.dumps(meta, ensure_ascii=False))]


def _dump_uia_tree(win: WindowInfo, max_depth: int, max_nodes: int = 120) -> dict[str, Any]:
    if os.name != "nt":
        raise SandboxViolationError("UNSUPPORTED_OS", "UI Automation requires Windows.")
    from pywinauto import Desktop  # type: ignore

    wrapper = Desktop(backend="uia").window(handle=win.hwnd).wrapper_object()
    counter = {"count": 0}
    depth_cap = max(1, min(max_depth, 6))

    def _serialize(elem: Any, depth: int) -> dict[str, Any]:
        counter["count"] += 1
        info = elem.element_info
        node: dict[str, Any] = {
            "control_type": getattr(info, "control_type", "") or "",
            "name": (getattr(info, "name", "") or "")[:120],
            "automation_id": (getattr(info, "automation_id", "") or "")[:80],
        }
        try:
            rect = elem.rectangle()
            node["rel_rect"] = {
                "x": rect.left - win.left,
                "y": rect.top - win.top,
                "w": rect.width(),
                "h": rect.height(),
                "center_x": (rect.left + rect.right) // 2 - win.left,
                "center_y": (rect.top + rect.bottom) // 2 - win.top,
            }
        except Exception:
            pass

        if depth < depth_cap and counter["count"] < max_nodes:
            children_nodes: list[dict[str, Any]] = []
            try:
                for child in elem.children():
                    if counter["count"] >= max_nodes:
                        break
                    children_nodes.append(_serialize(child, depth + 1))
            except Exception:
                pass
            if children_nodes:
                node["children"] = children_nodes
        return node

    tree = _serialize(wrapper, 1)
    return {
        "window": win.to_dict(),
        "node_count": counter["count"],
        "truncated": counter["count"] >= max_nodes,
        "tree": tree,
    }


def _capture_desktop_via_win32_dc() -> Any | None:
    """Fallback fullscreen capture via Win32 GetDesktopWindow + GetWindowDC + BitBlt."""
    if os.name != "nt":
        return None
    hwnd = 0
    hwnd_dc = 0
    mfc_dc = None
    save_dc = None
    bitmap = None
    try:
        import win32api  # type: ignore
        import win32con  # type: ignore
        import win32gui  # type: ignore
        import win32ui  # type: ignore
        from PIL import Image as PILImage  # type: ignore

        width = int(win32api.GetSystemMetrics(win32con.SM_CXSCREEN))
        height = int(win32api.GetSystemMetrics(win32con.SM_CYSCREEN))
        if width <= 0 or height <= 0:
            return None

        hwnd = win32gui.GetDesktopWindow()
        hwnd_dc = win32gui.GetWindowDC(hwnd)
        if not hwnd_dc:
            return None
        mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
        save_dc = mfc_dc.CreateCompatibleDC()
        bitmap = win32ui.CreateBitmap()
        bitmap.CreateCompatibleBitmap(mfc_dc, width, height)
        save_dc.SelectObject(bitmap)
        save_dc.BitBlt((0, 0), (width, height), mfc_dc, (0, 0), win32con.SRCCOPY)

        bmpinfo = bitmap.GetInfo()
        bmpstr = bitmap.GetBitmapBits(True)
        return PILImage.frombuffer(
            "RGB",
            (bmpinfo["bmWidth"], bmpinfo["bmHeight"]),
            bmpstr,
            "raw",
            "BGRX",
            0,
            1,
        )
    finally:
        if bitmap is not None:
            try:
                import win32gui as _w32g  # type: ignore

                _w32g.DeleteObject(bitmap.GetHandle())
            except Exception:
                pass
        if save_dc is not None:
            try:
                save_dc.DeleteDC()
            except Exception:
                pass
        if mfc_dc is not None:
            try:
                mfc_dc.DeleteDC()
            except Exception:
                pass
        if hwnd_dc:
            try:
                import win32gui as _w32g  # type: ignore

                _w32g.ReleaseDC(hwnd, hwnd_dc)
            except Exception:
                pass


def _grab_fullscreen_pil() -> tuple[Any, str]:
    """Capture primary monitor fullscreen with mss -> PIL.ImageGrab -> Win32 DC fallbacks."""
    ensure_dpi_aware()
    errors: list[str] = []

    try:
        import mss  # type: ignore
        from PIL import Image as PILImage  # type: ignore

        mss_cls = getattr(mss, "MSS", mss.mss)
        with mss_cls() as sct:
            monitor = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
            shot = sct.grab(monitor)
            img = PILImage.frombytes("RGB", shot.size, shot.rgb)
            if img.width > 0 and img.height > 0:
                return img, "mss"
            errors.append("mss: returned empty image")
    except Exception as exc:
        errors.append(f"mss: {type(exc).__name__}: {exc}")
        logger.warning("Fullscreen capture via mss failed: %s", exc)

    try:
        from PIL import ImageGrab  # type: ignore

        img = ImageGrab.grab()
        if img is not None and img.width > 0 and img.height > 0:
            return img.convert("RGB"), "imagegrab"
        errors.append("imagegrab: returned empty image")
    except Exception as exc:
        errors.append(f"imagegrab: {type(exc).__name__}: {exc}")
        logger.warning("Fullscreen capture via PIL.ImageGrab failed: %s", exc)

    if os.name == "nt":
        try:
            img = _capture_desktop_via_win32_dc()
            if img is not None and img.width > 0 and img.height > 0:
                return img, "win32_dc"
            errors.append("win32_dc: returned empty image")
        except Exception as exc:
            errors.append(f"win32_dc: {type(exc).__name__}: {exc}")
            logger.warning("Fullscreen capture via Win32 DC failed: %s", exc)

    detail = "; ".join(errors) if errors else "no capture backend available"
    raise RuntimeError(
        f"Fullscreen capture failed across all backends ({detail}). "
        "On Windows this commonly happens when the workstation is locked, a UAC secure desktop is active, "
        "or an RDP session is disconnected. Try capturing a specific window via "
        "gui_screenshot(window_id=...) / gui_ocr_window(window_id=...) or inspect controls with gui_inspect_ui_tree."
    )


def _capture_fullscreen_image(
    runtime: RuntimeState,
    fmt: Literal["jpeg", "png"],
    quality: int,
    max_width: int,
    include_ocr: bool = False,
    copy_to_clipboard: bool = False,
) -> list[ImageContent | TextContent]:
    pil_img, capture_method = _grab_fullscreen_pil()

    orig_w, orig_h = pil_img.width, pil_img.height
    raw, actual_fmt, out_w, out_h = _encode_pil_image(pil_img, fmt, quality, max_width)
    saved_path = _save_cache_screenshot(runtime, 0, raw, actual_fmt)

    copied = False
    if copy_to_clipboard:
        copied = copy_pil_image_to_clipboard(pil_img)

    scale_x = round(orig_w / float(max(1, out_w)), 4)
    scale_y = round(orig_h / float(max(1, out_h)), 4)
    img_content = Image(data=raw, format=actual_fmt).to_image_content()
    meta: dict[str, Any] = {
        "window_id": 0,
        "title": "Primary Monitor Fullscreen",
        "is_foreground": True,
        "original_size": {"width": orig_w, "height": orig_h},
        "image_size": {"width": out_w, "height": out_h},
        "coord_scale": {
            "x": scale_x,
            "y": scale_y,
        },
        "format": actual_fmt,
        "bytes": len(raw),
        "capture_method": capture_method,
        "saved_path": saved_path,
    }
    if copy_to_clipboard:
        meta["copied_to_clipboard"] = copied
    if include_ocr and saved_path:
        meta["ocr"] = _run_winrt_ocr(saved_path, scale_x=scale_x, scale_y=scale_y)
    return [img_content, TextContent(type="text", text=json.dumps(meta, ensure_ascii=False))]


_WM_MOUSEMOVE = 0x0200
_WM_LBUTTONDOWN = 0x0201
_WM_LBUTTONUP = 0x0202
_WM_LBUTTONDBLCLK = 0x0203
_WM_RBUTTONDOWN = 0x0204
_WM_RBUTTONUP = 0x0205
_WM_MOUSEWHEEL = 0x020A
_WM_KEYDOWN = 0x0100
_WM_KEYUP = 0x0101
_WM_CHAR = 0x0102
_MK_LBUTTON = 0x0001
_MK_RBUTTON = 0x0002
_CWP_SKIPINVISIBLE = 0x0001
_CWP_SKIPDISABLED = 0x0002

_VK_MAP: dict[str, int] = {
    "backspace": 0x08,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "shift": 0x10,
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "pause": 0x13,
    "capslock": 0x14,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "pageup": 0x21,
    "pgup": 0x21,
    "pagedown": 0x22,
    "pgdn": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "insert": 0x2D,
    "delete": 0x2E,
    "del": 0x2E,
}
for _i in range(1, 13):
    _VK_MAP[f"f{_i}"] = 0x6F + _i


def _make_lparam(x: int, y: int) -> int:
    return ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)


def _map_key_to_vk(key: str) -> int:
    k = key.strip().lower()
    if k in _VK_MAP:
        return _VK_MAP[k]
    if len(k) == 1:
        ch = k.upper()
        if "A" <= ch <= "Z" or "0" <= ch <= "9":
            return ord(ch)
    raise ValueError(f"Unsupported background key '{key}'.")


def _resolve_child_window_at(hwnd: int, abs_x: int, abs_y: int) -> tuple[int, int, int]:
    """Walk visible child controls under screen point (abs_x, abs_y) without focusing or moving the cursor."""
    if os.name != "nt":
        raise SandboxViolationError("UNSUPPORTED_OS", "Background GUI input requires Windows.")
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    screen_to_client = user32.ScreenToClient
    screen_to_client.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    screen_to_client.restype = wintypes.BOOL

    child_from_pt = user32.ChildWindowFromPointEx
    child_from_pt.argtypes = [wintypes.HWND, wintypes.POINT, wintypes.UINT]
    child_from_pt.restype = wintypes.HWND

    cur = int(hwnd)
    flags = _CWP_SKIPINVISIBLE | _CWP_SKIPDISABLED
    for _ in range(8):
        pt = wintypes.POINT(int(abs_x), int(abs_y))
        if not screen_to_client(cur, ctypes.byref(pt)):
            break
        nxt = int(child_from_pt(cur, pt, flags) or 0)
        if not nxt or nxt == cur:
            return cur, int(pt.x), int(pt.y)
        cur = nxt

    pt = wintypes.POINT(int(abs_x), int(abs_y))
    screen_to_client(cur, ctypes.byref(pt))
    return cur, int(pt.x), int(pt.y)


_GWL_STYLE = -16
_ES_READONLY = 0x0800
_EXTENDED_VKS = frozenset({0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E})

_NATIVE_EDIT_CLASSES = frozenset(
    {
        "edit",
        "richedit",
        "richedit20w",
        "richedit20a",
        "richedit50w",
        "richeditd2dpt",
        "scintilla",
        "txguifoundation",
    }
)
_FRAMEWORK_INPUT_CLASSES = frozenset(
    {
        "chrome_renderwidgethosthwnd",
        "windows.ui.core.corewindow",
        "internet explorer_server",
        "directuihwnd",
    }
)
_WINDOWLESS_UIA_CLASS_PREFIXES = (
    "hwndwrapper",
    "applicationframewindow",
    "windows.ui.core.corewindow",
    "desktopwindowxamlsource",
    "qt5",
    "qt6",
)
_UIA_EDITABLE_CONTROL_TYPE_IDS = frozenset({50003, 50004, 50030})  # ComboBox, Edit, Document
_UIA_CONTROL_TYPE_NAMES: dict[int, str] = {
    50000: "Button",
    50002: "CheckBox",
    50003: "ComboBox",
    50004: "Edit",
    50005: "Hyperlink",
    50007: "ListItem",
    50008: "List",
    50011: "MenuItem",
    50013: "RadioButton",
    50019: "TabItem",
    50020: "Text",
    50024: "TreeItem",
    50026: "Group",
    50030: "Document",
    50031: "SplitButton",
    50032: "Window",
    50033: "Pane",
}

_BG_TARGET_LOCK = threading.Lock()
_LAST_BG_TARGET_BY_WINDOW: dict[int, int] = {}
_LAST_BG_UIA_POINT_BY_WINDOW: dict[int, tuple[int, int]] = {}
_LAST_POST_ERROR_TLS = threading.local()
_UIA_TLS = threading.local()


def _remember_bg_target(top_hwnd: int, child_hwnd: int) -> None:
    if not top_hwnd or not child_hwnd or int(top_hwnd) == int(child_hwnd):
        return
    with _BG_TARGET_LOCK:
        if len(_LAST_BG_TARGET_BY_WINDOW) >= 256:
            _LAST_BG_TARGET_BY_WINDOW.clear()
        _LAST_BG_TARGET_BY_WINDOW[int(top_hwnd)] = int(child_hwnd)


def _get_remembered_bg_target(top_hwnd: int) -> int:
    with _BG_TARGET_LOCK:
        return int(_LAST_BG_TARGET_BY_WINDOW.get(int(top_hwnd), 0))


def _remember_bg_uia_point(top_hwnd: int, abs_x: int, abs_y: int) -> None:
    if not top_hwnd:
        return
    with _BG_TARGET_LOCK:
        if len(_LAST_BG_UIA_POINT_BY_WINDOW) >= 256:
            _LAST_BG_UIA_POINT_BY_WINDOW.clear()
        _LAST_BG_UIA_POINT_BY_WINDOW[int(top_hwnd)] = (int(abs_x), int(abs_y))


def _get_remembered_bg_uia_point(top_hwnd: int) -> tuple[int, int] | None:
    with _BG_TARGET_LOCK:
        return _LAST_BG_UIA_POINT_BY_WINDOW.get(int(top_hwnd))


def _is_windowless_uia_class(cls_name: str) -> bool:
    lower = (cls_name or "").strip().lower()
    return any(lower.startswith(prefix) for prefix in _WINDOWLESS_UIA_CLASS_PREFIXES)


def _is_real_window(hwnd: int) -> bool:
    if os.name != "nt" or not hwnd:
        return False
    try:
        from ctypes import wintypes

        fn = ctypes.windll.user32.IsWindow
        fn.argtypes = [wintypes.HWND]
        fn.restype = wintypes.BOOL
        return bool(fn(int(hwnd)))
    except Exception:
        return False


def _get_foreground_hwnd() -> int:
    if os.name != "nt":
        return 0
    try:
        from ctypes import wintypes

        fn = ctypes.windll.user32.GetForegroundWindow
        fn.restype = wintypes.HWND
        return int(fn() or 0)
    except Exception:
        return 0


def _restore_foreground_if_stolen(prev_fg: int, target_hwnd: int) -> bool:
    """Restore previous foreground window if target_hwnd grabbed focus during a background UIA action.

    Returns True when foreground focus did NOT end up changed away from prev_fg.
    """
    if os.name != "nt" or not prev_fg or prev_fg == target_hwnd:
        return True
    cur_fg = _get_foreground_hwnd()
    if cur_fg != target_hwnd:
        # WPF ButtonAutomationPeer.Invoke dispatches asynchronously; wait briefly to catch deferred activation
        time.sleep(0.03)
        cur_fg = _get_foreground_hwnd()
        if cur_fg != target_hwnd:
            return cur_fg == prev_fg

    if not _is_real_window(prev_fg):
        return False
    try:
        from ctypes import wintypes
        import win32gui  # type: ignore
        import win32process  # type: ignore

        if win32gui.IsIconic(prev_fg):
            return False
        try:
            win32gui.SetForegroundWindow(prev_fg)
            if _get_foreground_hwnd() == prev_fg:
                return True
        except Exception:
            pass

        get_tid = ctypes.windll.kernel32.GetCurrentThreadId
        get_tid.restype = wintypes.DWORD
        cur_tid = int(get_tid())
        attach = ctypes.windll.user32.AttachThreadInput
        attach.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        attach.restype = wintypes.BOOL

        # Share the input queue with both the window that stole focus and the
        # original foreground window. Attaching only to the current foreground
        # thread can still leave SetForegroundWindow blocked for another app.
        attached_tids: list[int] = []
        for hwnd in (cur_fg, prev_fg):
            try:
                thread_id = int(win32process.GetWindowThreadProcessId(hwnd)[0]) if hwnd else 0
                if thread_id and thread_id != cur_tid and thread_id not in attached_tids:
                    if bool(attach(cur_tid, thread_id, True)):
                        attached_tids.append(thread_id)
            except Exception:
                continue

        try:
            win32gui.BringWindowToTop(prev_fg)
            win32gui.SetForegroundWindow(prev_fg)
            if _get_foreground_hwnd() != prev_fg:
                win32gui.SetActiveWindow(prev_fg)
                win32gui.SetFocus(prev_fg)
        except Exception:
            pass
        finally:
            for thread_id in reversed(attached_tids):
                try:
                    attach(cur_tid, thread_id, False)
                except Exception:
                    pass
    except Exception:
        pass
    return _get_foreground_hwnd() == prev_fg


def _get_thread_uia() -> tuple[Any, Any, dict[str, tuple[int, Any]]] | None:
    """Return a thread-local (IUIAutomation, UIAutomationClient_module, pattern_ids) tuple."""
    if os.name != "nt":
        return None
    cached = getattr(_UIA_TLS, "bundle", None)
    if cached is not None:
        return cached
    try:
        import comtypes  # type: ignore
        import comtypes.client  # type: ignore
        from pywinauto import uia_defines  # type: ignore

        try:
            comtypes.CoInitialize()
        except OSError:
            pass
        # Ensure pywinauto has generated UIAutomationClient typelib and pattern table
        iuia_helper = uia_defines.IUIA()
        dll = iuia_helper.UIA_dll
        uia_obj = comtypes.client.CreateObject(
            dll.CUIAutomation,
            interface=dll.IUIAutomation,
        )
        bundle = (uia_obj, dll, uia_defines.pattern_ids)
        _UIA_TLS.bundle = bundle
        return bundle
    except Exception as exc:
        logger.debug("Thread-local UIA initialization unavailable: %s", exc)
        return None


def _rect_contains_point(rect: Any, abs_x: int, abs_y: int) -> tuple[bool, int]:
    """Check if a UIA tagRECT contains (abs_x, abs_y) and return (hit, area)."""
    try:
        left = int(rect.left)
        top = int(rect.top)
        right = int(rect.right)
        bottom = int(rect.bottom)
    except Exception:
        return False, 0
    w = right - left
    h = bottom - top
    if w <= 0 or h <= 0:
        return False, 0
    if left <= abs_x <= right and top <= abs_y <= bottom:
        return True, w * h
    return False, 0


def _try_bg_uia_click_at(
    win: WindowInfo,
    abs_x: int,
    abs_y: int,
    *,
    rel_x: int,
    rel_y: int,
    target_hwnd: int,
    target_class: str,
    client_x: int,
    client_y: int,
) -> dict[str, Any] | None:
    """Silently activate a UIA interactive control at (abs_x, abs_y) inside win.hwnd without focusing or moving the cursor.

    Works on WPF (HwndWrapper), WinUI/UWP, Qt, WebView2/Electron, and standard Win32 buttons/checkboxes/tabs,
    even when the target window is occluded behind other windows.
    """
    if os.name != "nt" or not _is_real_window(win.hwnd):
        return None
    bundle = _get_thread_uia()
    if bundle is None:
        return None
    uia, dll, pattern_ids = bundle
    try:
        root = uia.ElementFromHandle(int(win.hwnd))
        if not root:
            return None

        include_editable = _is_windowless_uia_class(target_class)
        cr = uia.CreateCacheRequest()
        cr.AddProperty(dll.UIA_BoundingRectanglePropertyId)
        cr.AddProperty(dll.UIA_NamePropertyId)
        cr.AddProperty(dll.UIA_ControlTypePropertyId)
        cr.AddProperty(dll.UIA_AutomationIdPropertyId)
        cr.AddProperty(dll.UIA_IsInvokePatternAvailablePropertyId)
        cr.AddProperty(dll.UIA_IsTogglePatternAvailablePropertyId)
        cr.AddProperty(dll.UIA_IsSelectionItemPatternAvailablePropertyId)
        cr.AddProperty(dll.UIA_IsExpandCollapsePatternAvailablePropertyId)
        if include_editable:
            cr.AddProperty(dll.UIA_IsValuePatternAvailablePropertyId)

        c_inv = uia.CreatePropertyCondition(dll.UIA_IsInvokePatternAvailablePropertyId, True)
        c_tog = uia.CreatePropertyCondition(dll.UIA_IsTogglePatternAvailablePropertyId, True)
        c_sel = uia.CreatePropertyCondition(dll.UIA_IsSelectionItemPatternAvailablePropertyId, True)
        c_exp = uia.CreatePropertyCondition(dll.UIA_IsExpandCollapsePatternAvailablePropertyId, True)
        any_pat = uia.CreateOrCondition(
            uia.CreateOrCondition(c_inv, c_tog),
            uia.CreateOrCondition(c_sel, c_exp),
        )
        if include_editable:
            c_val = uia.CreatePropertyCondition(dll.UIA_IsValuePatternAvailablePropertyId, True)
            any_pat = uia.CreateOrCondition(any_pat, c_val)
        enabled = uia.CreatePropertyCondition(dll.UIA_IsEnabledPropertyId, True)
        onscreen = uia.CreatePropertyCondition(dll.UIA_IsOffscreenPropertyId, False)
        cond = uia.CreateAndCondition(any_pat, uia.CreateAndCondition(enabled, onscreen))

        arr = root.FindAllBuildCache(dll.TreeScope_Descendants, cond, cr)
        if not arr or int(arr.Length) <= 0:
            return None

        best_el = None
        best_area = 1 << 60
        best_meta: tuple[int, str, str, bool, bool, bool, bool, bool] | None = None
        scan_cap = min(int(arr.Length), 1000)
        for idx in range(scan_cap):
            el = arr.GetElement(idx)
            hit, area = _rect_contains_point(el.CachedBoundingRectangle, abs_x, abs_y)
            if not hit or area >= best_area:
                continue
            ctrl_type_id = int(el.CachedControlType or 0)
            can_inv = bool(el.GetCachedPropertyValue(dll.UIA_IsInvokePatternAvailablePropertyId))
            can_tog = bool(el.GetCachedPropertyValue(dll.UIA_IsTogglePatternAvailablePropertyId))
            can_sel = bool(el.GetCachedPropertyValue(dll.UIA_IsSelectionItemPatternAvailablePropertyId))
            can_exp = bool(el.GetCachedPropertyValue(dll.UIA_IsExpandCollapsePatternAvailablePropertyId))
            can_val = (
                include_editable
                and ctrl_type_id in _UIA_EDITABLE_CONTROL_TYPE_IDS
                and bool(el.GetCachedPropertyValue(dll.UIA_IsValuePatternAvailablePropertyId))
            )
            if not (can_inv or can_tog or can_sel or can_exp or can_val):
                continue
            best_area = area
            best_el = el
            best_meta = (
                ctrl_type_id,
                str(el.CachedName or "")[:120],
                str(el.CachedAutomationId or "")[:80],
                can_inv,
                can_tog,
                can_sel,
                can_exp,
                can_val,
            )

        if best_el is None or best_meta is None:
            return None

        ctrl_type_id, name, auto_id, can_inv, can_tog, can_sel, can_exp, can_val = best_meta
        fg_before = _get_foreground_hwnd()
        method = ""
        if can_inv:
            pid_val, iface = pattern_ids["Invoke"]
            raw_pat = best_el.GetCurrentPattern(pid_val)
            if raw_pat:
                raw_pat.QueryInterface(iface).Invoke()
                method = "uia_invoke"
        if not method and can_tog:
            pid_val, iface = pattern_ids["Toggle"]
            raw_pat = best_el.GetCurrentPattern(pid_val)
            if raw_pat:
                raw_pat.QueryInterface(iface).Toggle()
                method = "uia_toggle"
        if not method and can_sel:
            pid_val, iface = pattern_ids["SelectionItem"]
            raw_pat = best_el.GetCurrentPattern(pid_val)
            if raw_pat:
                raw_pat.QueryInterface(iface).Select()
                method = "uia_select"
        if not method and can_exp:
            pid_val, iface = pattern_ids["ExpandCollapse"]
            raw_pat = best_el.GetCurrentPattern(pid_val)
            if raw_pat:
                exp_pat = raw_pat.QueryInterface(iface)
                if int(exp_pat.CurrentExpandCollapseState) == 0:
                    exp_pat.Expand()
                else:
                    exp_pat.Collapse()
                method = "uia_expand_collapse"
        if not method and can_val:
            # Lock editable control target silently via remembered UIA coordinates without sending WM_LBUTTONDOWN
            method = "uia_focus_target"

        if not method:
            return None

        focus_preserved = (
            True
            if method == "uia_focus_target"
            else _restore_foreground_if_stolen(fg_before, win.hwnd)
        )
        return {
            "window_id": win.hwnd,
            "target_hwnd": target_hwnd,
            "target_class": target_class,
            "action": "click",
            "method": method,
            "uia_control_type": _UIA_CONTROL_TYPE_NAMES.get(ctrl_type_id, str(ctrl_type_id)),
            "uia_name": name,
            "uia_automation_id": auto_id,
            "rel_x": rel_x,
            "rel_y": rel_y,
            "client_x": client_x,
            "client_y": client_y,
            "background": True,
            "cursor_moved": False,
            "focus_changed": not focus_preserved,
        }
    except Exception as exc:
        logger.debug("Background UIA click fallback triggered on hwnd=%s: %s", win.hwnd, exc)
        return None


def _try_bg_uia_text_input(
    win: WindowInfo,
    text: str,
    *,
    target_hwnd: int,
    target_class: str,
) -> dict[str, Any] | None:
    """Silently append text into a windowless framework (WPF/WinUI/Qt) editable control via UIA ValuePattern."""
    if os.name != "nt" or not text or not _is_real_window(win.hwnd):
        return None
    bundle = _get_thread_uia()
    if bundle is None:
        return None
    uia, dll, pattern_ids = bundle
    try:
        root = uia.ElementFromHandle(int(win.hwnd))
        if not root:
            return None

        cr = uia.CreateCacheRequest()
        cr.AddProperty(dll.UIA_BoundingRectanglePropertyId)
        cr.AddProperty(dll.UIA_NamePropertyId)
        cr.AddProperty(dll.UIA_ControlTypePropertyId)
        cr.AddProperty(dll.UIA_AutomationIdPropertyId)
        cr.AddProperty(dll.UIA_HasKeyboardFocusPropertyId)

        c_val = uia.CreatePropertyCondition(dll.UIA_IsValuePatternAvailablePropertyId, True)
        enabled = uia.CreatePropertyCondition(dll.UIA_IsEnabledPropertyId, True)
        onscreen = uia.CreatePropertyCondition(dll.UIA_IsOffscreenPropertyId, False)
        cond = uia.CreateAndCondition(c_val, uia.CreateAndCondition(enabled, onscreen))

        arr = root.FindAllBuildCache(dll.TreeScope_Descendants, cond, cr)
        if not arr or int(arr.Length) <= 0:
            return None

        last_pt = _get_remembered_bg_uia_point(win.hwnd)
        pid_val, iface = pattern_ids["Value"]

        clicked_cand: tuple[int, Any, Any, int, str, str] | None = None
        focused_cand: tuple[Any, Any, int, str, str] | None = None
        first_cand: tuple[Any, Any, int, str, str] | None = None

        scan_cap = min(int(arr.Length), 500)
        for idx in range(scan_cap):
            el = arr.GetElement(idx)
            ctrl_type_id = int(el.CachedControlType or 0)
            if ctrl_type_id not in _UIA_EDITABLE_CONTROL_TYPE_IDS:
                continue
            raw_pat = el.GetCurrentPattern(pid_val)
            if not raw_pat:
                continue
            vp = raw_pat.QueryInterface(iface)
            if bool(vp.CurrentIsReadOnly):
                continue

            name = str(el.CachedName or "")[:120]
            auto_id = str(el.CachedAutomationId or "")[:80]
            if first_cand is None:
                first_cand = (el, vp, ctrl_type_id, name, auto_id)
            if focused_cand is None and bool(el.CachedHasKeyboardFocus):
                focused_cand = (el, vp, ctrl_type_id, name, auto_id)
            if last_pt is not None:
                hit, area = _rect_contains_point(el.CachedBoundingRectangle, last_pt[0], last_pt[1])
                if hit and (clicked_cand is None or area < clicked_cand[0]):
                    clicked_cand = (area, el, vp, ctrl_type_id, name, auto_id)

        if clicked_cand is not None:
            _, _, vp, ctrl_type_id, name, auto_id = clicked_cand
            resolution = "uia_last_clicked"
        elif focused_cand is not None:
            _, vp, ctrl_type_id, name, auto_id = focused_cand
            resolution = "uia_focused"
        elif first_cand is not None:
            _, vp, ctrl_type_id, name, auto_id = first_cand
            resolution = "uia_editable_fallback"
        else:
            return None

        fg_before = _get_foreground_hwnd()
        existing = str(vp.CurrentValue or "")
        vp.SetValue(existing + text)
        focus_preserved = _restore_foreground_if_stolen(fg_before, win.hwnd)
        return {
            "window_id": win.hwnd,
            "target_hwnd": target_hwnd,
            "target_class": target_class,
            "target_resolution": resolution,
            "method": "uia_value_pattern",
            "uia_control_type": _UIA_CONTROL_TYPE_NAMES.get(ctrl_type_id, str(ctrl_type_id)),
            "uia_name": name,
            "uia_automation_id": auto_id,
            "chars_typed": len(text),
            "background": True,
            "focus_changed": not focus_preserved,
        }
    except Exception as exc:
        logger.debug("Background UIA text input fallback triggered on hwnd=%s: %s", win.hwnd, exc)
        return None


def _get_user32_with_last_error() -> Any:
    return ctypes.WinDLL("user32", use_last_error=True)


def _get_hwnd_class_name(hwnd: int) -> str:
    if os.name != "nt" or not hwnd:
        return ""
    try:
        from ctypes import wintypes

        buf = ctypes.create_unicode_buffer(256)
        fn = ctypes.windll.user32.GetClassNameW
        fn.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        fn.restype = ctypes.c_int
        length = int(fn(int(hwnd), buf, 256))
        return buf.value[:length] if length > 0 else ""
    except Exception:
        return ""


def _is_valid_child_of(top_hwnd: int, candidate_hwnd: int) -> bool:
    if os.name != "nt" or not top_hwnd or not candidate_hwnd:
        return False
    if int(candidate_hwnd) == int(top_hwnd):
        return False
    try:
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        for name in ("IsWindow", "IsWindowVisible", "IsWindowEnabled"):
            fn = getattr(user32, name)
            fn.argtypes = [wintypes.HWND]
            fn.restype = wintypes.BOOL
            if not fn(int(candidate_hwnd)):
                return False
        is_child = user32.IsChild
        is_child.argtypes = [wintypes.HWND, wintypes.HWND]
        is_child.restype = wintypes.BOOL
        return bool(is_child(int(top_hwnd), int(candidate_hwnd)))
    except Exception:
        return False


def _get_gui_thread_focus_targets(top_hwnd: int) -> tuple[int, int]:
    """Query GetGUIThreadInfo on the target window's thread and return (hwndFocus, hwndCaret)."""
    if os.name != "nt" or not top_hwnd:
        return 0, 0
    try:
        from ctypes import wintypes

        class _GUITHREADINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("hwndActive", wintypes.HWND),
                ("hwndFocus", wintypes.HWND),
                ("hwndCapture", wintypes.HWND),
                ("hwndMenuOwner", wintypes.HWND),
                ("hwndMoveSize", wintypes.HWND),
                ("hwndCaret", wintypes.HWND),
                ("rcCaret", wintypes.RECT),
            ]

        user32 = ctypes.windll.user32
        get_tid = user32.GetWindowThreadProcessId
        get_tid.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        get_tid.restype = wintypes.DWORD
        tid = int(get_tid(int(top_hwnd), None))
        if not tid:
            return 0, 0

        info = _GUITHREADINFO()
        info.cbSize = ctypes.sizeof(_GUITHREADINFO)
        get_gui = user32.GetGUIThreadInfo
        get_gui.argtypes = [wintypes.DWORD, ctypes.POINTER(_GUITHREADINFO)]
        get_gui.restype = wintypes.BOOL
        if not get_gui(tid, ctypes.byref(info)):
            return 0, 0
        return int(info.hwndFocus or 0), int(info.hwndCaret or 0)
    except Exception:
        return 0, 0


def _find_editable_child_hwnd(top_hwnd: int) -> tuple[int, str]:
    """Enumerate visible enabled child controls and pick the best standard editable input fallback."""
    if os.name != "nt" or not top_hwnd:
        return 0, ""
    try:
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        enum_children = user32.EnumChildWindows
        enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        enum_children.argtypes = [wintypes.HWND, enum_proc_type, wintypes.LPARAM]
        enum_children.restype = wintypes.BOOL

        is_visible = user32.IsWindowVisible
        is_visible.argtypes = [wintypes.HWND]
        is_visible.restype = wintypes.BOOL

        is_enabled = user32.IsWindowEnabled
        is_enabled.argtypes = [wintypes.HWND]
        is_enabled.restype = wintypes.BOOL

        get_style = user32.GetWindowLongW
        get_style.argtypes = [wintypes.HWND, ctypes.c_int]
        get_style.restype = wintypes.LONG

        tier1: list[tuple[int, str]] = []
        tier2: list[tuple[int, str]] = []

        @enum_proc_type
        def _callback(child_hwnd: int, _lparam: int) -> bool:
            ch = int(child_hwnd or 0)
            if not ch or not is_visible(ch) or not is_enabled(ch):
                return True
            cls = _get_hwnd_class_name(ch)
            cls_lower = cls.lower()
            if cls_lower in _NATIVE_EDIT_CLASSES or "richedit" in cls_lower:
                style = int(get_style(ch, _GWL_STYLE))
                if (style & _ES_READONLY) == 0:
                    tier1.append((ch, cls))
            elif cls_lower in _FRAMEWORK_INPUT_CLASSES:
                tier2.append((ch, cls))
            return True

        enum_children(int(top_hwnd), _callback, 0)
        if tier1:
            return tier1[0]
        if tier2:
            return tier2[0]
        return 0, ""
    except Exception:
        return 0, ""


def _resolve_bg_keyboard_target(top_hwnd: int) -> tuple[int, str, str]:
    """Resolve the best child control HWND to receive background keyboard messages.

    Returns (target_hwnd, target_class, resolution_source).
    """
    hwnd_focus, hwnd_caret = _get_gui_thread_focus_targets(top_hwnd)
    if hwnd_focus and _is_valid_child_of(top_hwnd, hwnd_focus):
        return hwnd_focus, _get_hwnd_class_name(hwnd_focus), "gui_thread_focus"
    if hwnd_caret and _is_valid_child_of(top_hwnd, hwnd_caret):
        return hwnd_caret, _get_hwnd_class_name(hwnd_caret), "gui_thread_caret"

    remembered = _get_remembered_bg_target(top_hwnd)
    if remembered and _is_valid_child_of(top_hwnd, remembered):
        return remembered, _get_hwnd_class_name(remembered), "last_clicked_child"

    editable_hwnd, editable_cls = _find_editable_child_hwnd(top_hwnd)
    if editable_hwnd:
        return editable_hwnd, editable_cls, "editable_child_fallback"

    return int(top_hwnd), _get_hwnd_class_name(top_hwnd), "top_window"


def _build_key_lparam(vk: int, *, key_up: bool = False) -> int:
    scan = 0
    if os.name == "nt" and vk:
        try:
            from ctypes import wintypes

            map_vk = ctypes.windll.user32.MapVirtualKeyW
            map_vk.argtypes = [wintypes.UINT, wintypes.UINT]
            map_vk.restype = wintypes.UINT
            scan = int(map_vk(int(vk), 0)) & 0xFF
        except Exception:
            scan = 0
    lparam = 1 | (scan << 16)
    if vk in _EXTENDED_VKS:
        lparam |= 1 << 24
    if key_up:
        lparam |= (1 << 30) | (1 << 31)
    return lparam


def _post_win_msg(hwnd: int, msg: int, wparam: int, lparam: int) -> bool:
    from ctypes import wintypes

    user32 = _get_user32_with_last_error()
    post = user32.PostMessageW
    post.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    post.restype = wintypes.BOOL
    ctypes.set_last_error(0)
    ok = bool(post(int(hwnd), int(msg), int(wparam), int(lparam)))
    _LAST_POST_ERROR_TLS.code = 0 if ok else int(ctypes.get_last_error())
    return ok


def _require_post_win_msg(
    hwnd: int,
    msg: int,
    wparam: int,
    lparam: int,
    *,
    action_desc: str,
) -> None:
    _LAST_POST_ERROR_TLS.code = 0
    ok = _post_win_msg(hwnd, msg, wparam, lparam)
    if ok:
        return
    err_code = int(getattr(_LAST_POST_ERROR_TLS, "code", 0))
    if err_code == 5:
        hint = "Win32 error 5 (ERROR_ACCESS_DENIED): blocked by Windows UIPI; run NekoPilot as Administrator or use background=False."
    elif err_code == 1400:
        hint = "Win32 error 1400 (ERROR_INVALID_WINDOW_HANDLE): target window/control handle is no longer valid."
    elif err_code == 1816:
        hint = "Win32 error 1816 (ERROR_NOT_ENOUGH_QUOTA): target window message queue is full."
    elif err_code:
        hint = f"Win32 PostMessageW failed with error code {err_code}."
    else:
        hint = "PostMessageW returned False (message was rejected or target handle is invalid)."
    raise SandboxViolationError(
        "GUI_BG_POST_FAILED",
        f"Background {action_desc} failed on hwnd={hwnd} (msg=0x{msg:04X}): {hint}",
    )


def _bg_mouse_action(
    win: WindowInfo,
    action: Literal["click", "double_click", "right_click", "move", "scroll"],
    abs_x: int,
    abs_y: int,
    rel_x: int,
    rel_y: int,
    scroll_delta: int = 0,
) -> dict[str, Any]:
    """Send silent background mouse action (UIA pattern first on click, falling back to Win32 PostMessageW)."""
    target_hwnd, client_x, client_y = _resolve_child_window_at(win.hwnd, abs_x, abs_y)
    target_class = _get_hwnd_class_name(target_hwnd)

    if action == "click":
        _remember_bg_uia_point(win.hwnd, abs_x, abs_y)
        uia_res = _try_bg_uia_click_at(
            win,
            abs_x,
            abs_y,
            rel_x=rel_x,
            rel_y=rel_y,
            target_hwnd=target_hwnd,
            target_class=target_class,
            client_x=client_x,
            client_y=client_y,
        )
        if uia_res is not None:
            _remember_bg_target(win.hwnd, target_hwnd)
            return uia_res

    lparam = _make_lparam(client_x, client_y)
    posted = 0

    def _send(msg: int, wp: int, lp: int) -> None:
        nonlocal posted
        _require_post_win_msg(target_hwnd, msg, wp, lp, action_desc=f"mouse '{action}'")
        posted += 1

    if action == "move":
        _send(_WM_MOUSEMOVE, 0, lparam)
    elif action == "click":
        _send(_WM_MOUSEMOVE, 0, lparam)
        _send(_WM_LBUTTONDOWN, _MK_LBUTTON, lparam)
        time.sleep(0.02)
        _send(_WM_LBUTTONUP, 0, lparam)
        _remember_bg_target(win.hwnd, target_hwnd)
    elif action == "double_click":
        _send(_WM_MOUSEMOVE, 0, lparam)
        _send(_WM_LBUTTONDOWN, _MK_LBUTTON, lparam)
        time.sleep(0.015)
        _send(_WM_LBUTTONUP, 0, lparam)
        time.sleep(0.02)
        _send(_WM_LBUTTONDBLCLK, _MK_LBUTTON, lparam)
        time.sleep(0.015)
        _send(_WM_LBUTTONUP, 0, lparam)
        _remember_bg_target(win.hwnd, target_hwnd)
        _remember_bg_uia_point(win.hwnd, abs_x, abs_y)
    elif action == "right_click":
        _send(_WM_MOUSEMOVE, 0, lparam)
        _send(_WM_RBUTTONDOWN, _MK_RBUTTON, lparam)
        time.sleep(0.02)
        _send(_WM_RBUTTONUP, 0, lparam)
        _remember_bg_target(win.hwnd, target_hwnd)
    elif action == "scroll":
        # WM_MOUSEWHEEL expects screen coordinates in lParam and signed wheel delta in high word of wParam
        delta_units = int(scroll_delta) if abs(int(scroll_delta)) >= 120 else int(scroll_delta) * 120
        wparam = (delta_units & 0xFFFF) << 16
        screen_lparam = _make_lparam(abs_x, abs_y)
        _send(_WM_MOUSEWHEEL, wparam, screen_lparam)

    return {
        "window_id": win.hwnd,
        "target_hwnd": target_hwnd,
        "target_class": target_class,
        "action": action,
        "method": "win32_post_message",
        "rel_x": rel_x,
        "rel_y": rel_y,
        "client_x": client_x,
        "client_y": client_y,
        "messages_posted": posted,
        "background": True,
        "cursor_moved": False,
    }


def _bg_keyboard_input(
    win: WindowInfo,
    *,
    text: str = "",
    keys: list[str] | None = None,
) -> dict[str, Any]:
    """Send silent background keyboard input (UIA ValuePattern for windowless frameworks, Win32 PostMessageW otherwise)."""
    if os.name != "nt":
        raise SandboxViolationError("UNSUPPORTED_OS", "Background GUI input requires Windows.")
    target_hwnd, target_class, resolution = _resolve_bg_keyboard_target(win.hwnd)

    if not keys and text and _is_windowless_uia_class(target_class):
        uia_res = _try_bg_uia_text_input(
            win,
            text,
            target_hwnd=target_hwnd,
            target_class=target_class,
        )
        if uia_res is not None:
            return uia_res

    posted = 0

    def _send(msg: int, wp: int, lp: int, desc: str) -> None:
        nonlocal posted
        _require_post_win_msg(target_hwnd, msg, wp, lp, action_desc=desc)
        posted += 1

    if keys:
        vks = [_map_key_to_vk(k) for k in keys]
        for vk in vks:
            _send(_WM_KEYDOWN, vk, _build_key_lparam(vk, key_up=False), "keyboard keydown")
        time.sleep(0.02)
        for vk in reversed(vks):
            _send(_WM_KEYUP, vk, _build_key_lparam(vk, key_up=True), "keyboard keyup")
        return {
            "window_id": win.hwnd,
            "target_hwnd": target_hwnd,
            "target_class": target_class,
            "target_resolution": resolution,
            "method": "win32_post_message",
            "keys_sent": list(keys),
            "messages_posted": posted,
            "background": True,
            "focus_changed": False,
        }

    for ch in text:
        if ch == "\r":
            continue
        if ch == "\n":
            _send(_WM_CHAR, 0x0D, 1, "keyboard newline")
        else:
            _send(_WM_CHAR, ord(ch), 1, "keyboard char")
    return {
        "window_id": win.hwnd,
        "target_hwnd": target_hwnd,
        "target_class": target_class,
        "target_resolution": resolution,
        "method": "win32_post_message",
        "chars_typed": len(text),
        "messages_posted": posted,
        "background": True,
        "focus_changed": False,
    }


def _send_unicode_text_foreground(text: str) -> bool:
    """Send arbitrary Unicode text to the active foreground window via Win32 SendInput(KEYEVENTF_UNICODE).

    Bypasses IME interference and pywinauto.send_keys special-character escaping issues.
    Returns True if dispatched via SendInput, False if caller should fall back.
    """
    if os.name != "nt" or not text:
        return False
    try:
        from ctypes import wintypes

        INPUT_KEYBOARD = 1
        KEYEVENTF_KEYUP = 0x0002
        KEYEVENTF_UNICODE = 0x0004
        VK_RETURN = 0x0D
        VK_TAB = 0x09

        class _KEYBDINPUT(ctypes.Structure):
            _fields_ = [
                ("wVk", wintypes.WORD),
                ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        class _MOUSEINPUT(ctypes.Structure):
            _fields_ = [
                ("dx", wintypes.LONG),
                ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        class _HARDWAREINPUT(ctypes.Structure):
            _fields_ = [
                ("uMsg", wintypes.DWORD),
                ("wParamL", wintypes.WORD),
                ("wParamH", wintypes.WORD),
            ]

        class _INPUT_UNION(ctypes.Union):
            _fields_ = [
                ("mi", _MOUSEINPUT),
                ("ki", _KEYBDINPUT),
                ("hi", _HARDWAREINPUT),
            ]

        class _INPUT(ctypes.Structure):
            _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]

        send_input = ctypes.windll.user32.SendInput
        send_input.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
        send_input.restype = wintypes.UINT

        events: list[_INPUT] = []
        for ch in text:
            if ch == "\r":
                continue
            if ch == "\n":
                for flg in (0, KEYEVENTF_KEYUP):
                    ev = _INPUT()
                    ev.type = INPUT_KEYBOARD
                    ev.union.ki = _KEYBDINPUT(VK_RETURN, 0, flg, 0, 0)
                    events.append(ev)
                continue
            if ch == "\t":
                for flg in (0, KEYEVENTF_KEYUP):
                    ev = _INPUT()
                    ev.type = INPUT_KEYBOARD
                    ev.union.ki = _KEYBDINPUT(VK_TAB, 0, flg, 0, 0)
                    events.append(ev)
                continue
            # Encode as UTF-16 code units so supplementary-plane characters (emoji) work properly
            raw_u16 = ch.encode("utf-16-le")
            for idx in range(0, len(raw_u16), 2):
                code_unit = int.from_bytes(raw_u16[idx : idx + 2], "little")
                ev_down = _INPUT()
                ev_down.type = INPUT_KEYBOARD
                ev_down.union.ki = _KEYBDINPUT(0, code_unit, KEYEVENTF_UNICODE, 0, 0)
                ev_up = _INPUT()
                ev_up.type = INPUT_KEYBOARD
                ev_up.union.ki = _KEYBDINPUT(0, code_unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, 0)
                events.append(ev_down)
                events.append(ev_up)

        if not events:
            return True
        # Dispatch in batches of 200 INPUT structs to keep message queues responsive
        batch_size = 200
        cb_size = ctypes.sizeof(_INPUT)
        for start in range(0, len(events), batch_size):
            chunk = events[start : start + batch_size]
            arr = (_INPUT * len(chunk))(*chunk)
            sent = int(send_input(len(chunk), arr, cb_size))
            if sent == 0:
                return False
            if start + batch_size < len(events):
                time.sleep(0.01)
        return True
    except Exception as exc:
        logger.debug("SendInput Unicode fallback triggered: %s", exc)
        return False


def _paste_text_foreground(text: str, *, restore_clipboard: bool = True) -> None:
    """Paste text into the currently focused window via Ctrl+V and restore the previous clipboard text."""
    import pyautogui  # type: ignore
    import pyperclip  # type: ignore

    prev_clip: str | None = None
    if restore_clipboard:
        try:
            prev_clip = pyperclip.paste()
        except Exception:
            prev_clip = None
    pyperclip.copy(text)
    time.sleep(0.04)
    try:
        pyautogui.hotkey("ctrl", "v")
        time.sleep(0.08)
    finally:
        if restore_clipboard and prev_clip is not None:
            try:
                pyperclip.copy(prev_clip)
            except Exception:
                pass


def _manage_hwnd(
    win: WindowInfo,
    action: Literal[
        "minimize",
        "maximize",
        "restore",
        "close",
        "move",
        "resize",
        "set_topmost",
        "unset_topmost",
    ],
    *,
    x: int | None = None,
    y: int | None = None,
    width: int | None = None,
    height: int | None = None,
) -> dict[str, Any]:
    if os.name != "nt":
        raise SandboxViolationError("UNSUPPORTED_OS", "Window management requires Windows.")
    ensure_dpi_aware()
    import win32con  # type: ignore
    import win32gui  # type: ignore

    hwnd = int(win.hwnd)
    if action == "close":
        from local_pc_mcp.modules.system import _collect_protected_nekopilot_pids

        protected = _collect_protected_nekopilot_pids()
        if win.pid <= 4 or win.pid in protected or win.process_name.lower().startswith("nekopilot"):
            raise SandboxViolationError(
                "SYSTEM_PROCESS_PROTECTED",
                f"Refusing to close protected system or NekoPilot window (pid={win.pid}, process={win.process_name}).",
            )
        win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        return {"window_id": hwnd, "action": action, "process_name": win.process_name, "ok": True}

    if action == "minimize":
        win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)
    elif action == "maximize":
        win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
    elif action == "restore":
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    elif action in ("move", "resize"):
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        cur_left, cur_top, cur_right, cur_bottom = win32gui.GetWindowRect(hwnd)
        cur_w = max(50, cur_right - cur_left)
        cur_h = max(50, cur_bottom - cur_top)
        new_x = cur_left if x is None else int(x)
        new_y = cur_top if y is None else int(y)
        new_w = cur_w if width is None else max(80, int(width))
        new_h = cur_h if height is None else max(60, int(height))
        flags = win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE
        if action == "move" and width is None and height is None:
            flags |= win32con.SWP_NOSIZE
        if action == "resize" and x is None and y is None:
            flags |= win32con.SWP_NOMOVE
        win32gui.SetWindowPos(hwnd, 0, new_x, new_y, new_w, new_h, flags)
    elif action == "set_topmost":
        win32gui.SetWindowPos(
            hwnd,
            win32con.HWND_TOPMOST,
            0,
            0,
            0,
            0,
            win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE,
        )
    elif action == "unset_topmost":
        win32gui.SetWindowPos(
            hwnd,
            win32con.HWND_NOTOPMOST,
            0,
            0,
            0,
            0,
            win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE,
        )
    else:
        raise ValueError(f"Unsupported window action: {action}")

    time.sleep(0.08)
    try:
        l2, t2, r2, b2 = win32gui.GetWindowRect(hwnd)
        bounds = {"left": int(l2), "top": int(t2), "width": int(r2 - l2), "height": int(b2 - t2)}
    except Exception:
        bounds = {"left": win.left, "top": win.top, "width": win.width, "height": win.height}
    return {
        "window_id": hwnd,
        "action": action,
        "process_name": win.process_name,
        "bounds": bounds,
        "ok": True,
    }


def _find_uia_matches(node: dict[str, Any], query_low: str, out: list[dict[str, Any]]) -> None:
    name = str(node.get("name") or "")
    auto_id = str(node.get("automation_id") or "")
    ctrl_type = str(node.get("control_type") or "")
    if query_low in name.lower() or query_low in auto_id.lower():
        out.append(
            {
                "control_type": ctrl_type,
                "name": name,
                "automation_id": auto_id,
                "rel_rect": node.get("rel_rect"),
            }
        )
    for child in node.get("children") or []:
        if isinstance(child, dict):
            _find_uia_matches(child, query_low, out)


def register_gui_module(mcp: MCPServer, runtime: RuntimeState) -> None:
    cfg = runtime.config.modules.gui
    if not cfg.enabled:
        return

    turbo = runtime.config.server.turbo_mode
    guard = GuiGuard(runtime.config)
    disabled = set(cfg.disabled_tools)

    def _enabled(name: str) -> bool:
        return name not in disabled

    panic_hk = runtime.config.server.panic_hotkey or "Ctrl+Alt+Shift+K"

    def _notify_gui(
        action_label: str,
        *,
        target_hwnd: int = 0,
        fullscreen: bool = False,
        click_point: tuple[int, int] | None = None,
    ) -> None:
        notify_gui_control_activity(
            enabled=bool(cfg.show_control_indicator),
            action_label=action_label,
            panic_hotkey=panic_hk,
            target_hwnd=target_hwnd,
            fullscreen=fullscreen,
            click_point=click_point,
        )

    if _enabled("gui_list_windows"):

        @mcp.tool(
            name="gui_list_windows",
            description=(
                "List visible desktop windows matching the GUI sandbox allowlist (all windows in Turbo Mode). "
                "Includes window bounds, is_minimized, is_foreground, and is_elevated status. "
                "Set include_untitled=true in Turbo Mode to also discover untitled popups, menus, or toolbars."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "gui_list_windows")
        def gui_list_windows(include_untitled: bool = False) -> dict[str, Any]:
            allow_untitled = bool(include_untitled and turbo)
            wins = [w.to_dict() for w in guard.list_allowed_windows(include_untitled=allow_untitled)]
            lock_status = get_desktop_lock_status()
            out: dict[str, Any] = {
                "count": len(wins),
                "windows": wins,
                "desktop_locked": bool(lock_status.get("locked")),
            }
            if lock_status.get("locked") and lock_status.get("reason"):
                out["lock_reason"] = str(lock_status["reason"])
            return out

    if _enabled("gui_focus_window"):

        @mcp.tool(
            name="gui_focus_window",
            description="Restore and focus an allowlisted window by window_id.",
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "gui_focus_window")
        def gui_focus_window(window_id: int) -> dict[str, Any]:
            require_desktop_unlocked("focus window")
            win = guard.verify_window_allowed(window_id)
            _notify_gui(f"切换焦点 · {win.process_name}", target_hwnd=win.hwnd)
            _focus_hwnd(win.hwnd)
            is_fg_after = _is_window_foreground(win.hwnd)
            focused_dict = win.to_dict()
            focused_dict["is_foreground"] = is_fg_after
            res_focus: dict[str, Any] = {"focused": focused_dict, "is_foreground_after": is_fg_after}
            if not is_fg_after:
                res_focus["warning"] = (
                    "Window did not become foreground after focus attempt; it may be elevated (UIPI), "
                    "minimized to system tray, or blocked by OS foreground lock."
                )
            return res_focus

    if _enabled("gui_screenshot"):

        @mcp.tool(
            name="gui_screenshot",
            description=(
                "Capture a screenshot of a window by window_id (pass window_id=0 for fullscreen capture when enabled / in Turbo Mode). "
                "Set include_ocr=true to also attach local OCR text lines with window-relative click coordinates in the text metadata. "
                "Set background=true to capture via PrintWindow without focusing or disturbing the active window. "
                "Set copy_to_clipboard=true to also place the screenshot bitmap on the Windows clipboard for direct Ctrl+V paste. "
                "Note: some web MCP hosts filter binary image blocks; in those environments prefer gui_analyze_image, gui_ocr_window, or gui_inspect_ui_tree."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "gui_screenshot")
        def gui_screenshot(
            window_id: int = 0,
            format: Literal["jpeg", "png"] = "jpeg",
            quality: int = 75,
            max_width: int = 1280,
            include_ocr: bool = False,
            background: bool | None = None,
            copy_to_clipboard: bool = False,
        ) -> list[ImageContent | TextContent]:
            if copy_to_clipboard and not (cfg.allow_clipboard or turbo):
                raise SandboxViolationError(
                    "CLIPBOARD_DISABLED",
                    "Clipboard access is disabled; enable allow_clipboard or Turbo Mode to copy screenshots.",
                )
            if copy_to_clipboard:
                require_desktop_unlocked("clipboard screenshot copy")
            if window_id == 0:
                if not turbo and not cfg.allow_fullscreen_capture:
                    raise SandboxViolationError(
                        "FULLSCREEN_CAPTURE_BLOCKED",
                        "Fullscreen screenshot is blocked in strict sandbox mode; pass an allowlisted window_id.",
                    )
                _notify_gui("全屏截图", fullscreen=True)
                return _capture_fullscreen_image(
                    runtime,
                    format,
                    quality,
                    max_width,
                    include_ocr=include_ocr,
                    copy_to_clipboard=copy_to_clipboard,
                )
            use_bg = cfg.default_background_mode if background is None else bool(background)
            win = guard.verify_window_allowed(window_id)
            _notify_gui(f"{'后台' if use_bg else '前台'}截屏 · {win.process_name}", target_hwnd=win.hwnd)
            if not use_bg:
                _focus_hwnd(win.hwnd)
                # Refresh geometry after restoring/focusing
                win = guard.verify_window_allowed(window_id)
            return _capture_window_image(
                runtime,
                win,
                format,
                quality,
                max_width,
                include_ocr=include_ocr,
                prefer_background=use_bg,
                copy_to_clipboard=copy_to_clipboard,
            )

    if _enabled("gui_analyze_image"):

        @mcp.tool(
            name="gui_analyze_image",
            description=(
                "Analyze a local image file (via path) or a live window/fullscreen screenshot (via window_id) and return "
                "pure-text visual understanding plus optional Windows OCR. Designed for Web MCP hosts that strip binary "
                "ImageContent blocks: routes the image through the configured Vision Bridge (.env GEMINI_API_KEY, "
                "OpenAI-compatible Vision API, or local Ollama VLM) and falls back cleanly to local OCR when unconfigured."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True
            ),
        )
        @guarded_tool(runtime, "gui", "gui_analyze_image")
        def gui_analyze_image(
            prompt: str = "请详细描述这张图片的内容、关键文字、界面布局和重要细节。",
            path: str = "",
            window_id: int | None = None,
            background: bool | None = None,
            include_ocr: bool = True,
            ocr_language: str = "",
            model: str = "",
            copy_to_clipboard: bool = False,
        ) -> dict[str, Any]:
            if not path and window_id is None:
                raise ValueError("Provide either 'path' (local image file) or 'window_id' (0 for fullscreen or window ID).")
            if copy_to_clipboard and not (cfg.allow_clipboard or turbo):
                raise SandboxViolationError(
                    "CLIPBOARD_DISABLED",
                    "Clipboard access is disabled; enable allow_clipboard or Turbo Mode to copy images.",
                )
            if copy_to_clipboard:
                require_desktop_unlocked("clipboard image copy")

            result_meta: dict[str, Any] = {}
            ocr_target_path = ""
            pil_img: Any = None

            if path:
                path_guard = PathGuard(runtime.config)
                alias, target = path_guard.resolve_and_validate(path, allow_root=False)
                if not target.exists() or not target.is_file():
                    raise FileNotFoundError(f"Image file not found: {path}")
                ext = target.suffix.lower()
                if ext not in SUPPORTED_IMAGE_EXTS:
                    raise SandboxViolationError(
                        "UNSUPPORTED_IMAGE_FORMAT",
                        f"Unsupported image extension '{ext or '(none)'}'.",
                    )
                max_image_bytes = max(runtime.config.modules.filesystem.max_file_size_bytes, 30_000_000)
                if target.stat().st_size > max_image_bytes:
                    raise SandboxViolationError(
                        "FILE_TOO_LARGE",
                        f"Image file size exceeds limit ({max_image_bytes} bytes).",
                    )
                from PIL import Image as PILImage  # type: ignore

                with PILImage.open(target) as opened:
                    opened.load()
                    pil_img = opened.copy()
                ocr_target_path = str(target)
                result_meta["source"] = "file"
                result_meta["path"] = path_guard.format_sandbox_path(alias, target)
            else:
                wid = int(window_id or 0)
                if wid == 0:
                    if not turbo and not cfg.allow_fullscreen_capture:
                        raise SandboxViolationError(
                            "FULLSCREEN_CAPTURE_BLOCKED",
                            "Fullscreen capture is blocked in strict sandbox mode; pass an allowlisted window_id.",
                        )
                    _notify_gui("全屏视觉分析", fullscreen=True)
                    pil_img, capture_method = _grab_fullscreen_pil()
                    result_meta["source"] = "fullscreen"
                    result_meta["window_id"] = 0
                    result_meta["capture_method"] = capture_method
                else:
                    use_bg = cfg.default_background_mode if background is None else bool(background)
                    win = guard.verify_window_allowed(wid)
                    _notify_gui(f"{'后台' if use_bg else '前台'}视觉分析 · {win.process_name}", target_hwnd=win.hwnd)
                    if not use_bg:
                        _focus_hwnd(win.hwnd)
                        win = guard.verify_window_allowed(wid)
                        pil_img, capture_method, is_fg = _grab_window_pil(win)
                    else:
                        pil_img, capture_method, is_fg = _grab_window_pil(win, prefer_background=True)
                    result_meta["source"] = "window"
                    result_meta["window_id"] = win.hwnd
                    result_meta["title"] = win.title
                    result_meta["process_name"] = win.process_name
                    result_meta["is_foreground"] = is_fg
                    result_meta["background"] = use_bg
                    result_meta["capture_method"] = capture_method
                buf = io.BytesIO()
                pil_img.save(buf, format="PNG")
                ocr_target_path = _save_cache_screenshot(runtime, wid, buf.getvalue(), "png")
                result_meta["saved_path"] = ocr_target_path

            orig_w, orig_h = pil_img.width, pil_img.height
            raw, actual_fmt, out_w, out_h = _encode_pil_image(pil_img, "jpeg", 80, 1280, max_bytes=350_000)
            mime_type = "image/png" if actual_fmt == "png" else "image/jpeg"

            result_meta["original_size"] = {"width": orig_w, "height": orig_h}
            result_meta["image_size"] = {"width": out_w, "height": out_h}
            result_meta["bytes"] = len(raw)

            if copy_to_clipboard:
                result_meta["copied_to_clipboard"] = copy_pil_image_to_clipboard(pil_img)

            vision = analyze_image_via_vision_bridge(raw, mime_type, prompt, model=model)
            result_meta["vision"] = vision

            if include_ocr and ocr_target_path:
                result_meta["ocr"] = _run_winrt_ocr(
                    ocr_target_path, scale_x=1.0, scale_y=1.0, language=ocr_language
                )

            return result_meta

    if _enabled("gui_ocr_window"):

        @mcp.tool(
            name="gui_ocr_window",
            description=(
                "Capture a window (or fullscreen when window_id=0 in Turbo Mode) and extract visible text lines "
                "with window-relative center coordinates (rel_x, rel_y) via local Windows OCR "
                "(automatically applies 2x upscaling + color inversion + contrast boost on dark-themed UIs). "
                "Set background=true to capture silently without focusing the window."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "gui_ocr_window")
        def gui_ocr_window(
            window_id: int = 0,
            language: str = "",
            background: bool | None = None,
        ) -> dict[str, Any]:
            if window_id == 0:
                if not turbo and not cfg.allow_fullscreen_capture:
                    raise SandboxViolationError(
                        "FULLSCREEN_CAPTURE_BLOCKED",
                        "Fullscreen OCR is blocked in strict sandbox mode; pass an allowlisted window_id.",
                    )
                _notify_gui("全屏 OCR 识别", fullscreen=True)
                pil_img, capture_method = _grab_fullscreen_pil()
                buf = io.BytesIO()
                pil_img.save(buf, format="PNG")
                saved_path = _save_cache_screenshot(runtime, 0, buf.getvalue(), "png")
                ocr = _run_winrt_ocr(saved_path, scale_x=1.0, scale_y=1.0, language=language)
                return {
                    "window_id": 0,
                    "title": "Primary Monitor Fullscreen",
                    "is_foreground": True,
                    "original_size": {"width": pil_img.width, "height": pil_img.height},
                    "capture_method": capture_method,
                    "saved_path": saved_path,
                    **ocr,
                }

            use_bg = cfg.default_background_mode if background is None else bool(background)
            win = guard.verify_window_allowed(window_id)
            _notify_gui(f"{'后台' if use_bg else '前台'} OCR · {win.process_name}", target_hwnd=win.hwnd)
            if not use_bg:
                _focus_hwnd(win.hwnd)
                win = guard.verify_window_allowed(window_id)
                pil_img, capture_method, is_fg = _grab_window_pil(win)
            else:
                pil_img, capture_method, is_fg = _grab_window_pil(win, prefer_background=True)
            buf = io.BytesIO()
            pil_img.save(buf, format="PNG")
            saved_path = _save_cache_screenshot(runtime, win.hwnd, buf.getvalue(), "png")
            ocr = _run_winrt_ocr(saved_path, scale_x=1.0, scale_y=1.0, language=language)
            return {
                "window_id": win.hwnd,
                "title": win.title,
                "process_name": win.process_name,
                "is_foreground": is_fg,
                "background": use_bg,
                "window_bounds": {
                    "left": win.left,
                    "top": win.top,
                    "width": win.width,
                    "height": win.height,
                },
                "original_size": {"width": pil_img.width, "height": pil_img.height},
                "capture_method": capture_method,
                "saved_path": saved_path,
                **ocr,
            }

    if _enabled("gui_inspect_ui_tree"):

        @mcp.tool(
            name="gui_inspect_ui_tree",
            description="Inspect the Windows UI Automation control tree of an allowlisted window with window-relative coordinates.",
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "gui_inspect_ui_tree")
        def gui_inspect_ui_tree(window_id: int, max_depth: int = 4) -> dict[str, Any]:
            win = guard.verify_window_allowed(window_id)
            return _dump_uia_tree(win, max_depth=max_depth)

    if _enabled("gui_mouse_action"):

        @mcp.tool(
            name="gui_mouse_action",
            description=(
                "Perform a mouse action (click, double_click, right_click, middle_click, move, scroll, hscroll, drag, "
                "mouse_down, mouse_up) using window-relative coordinates on an allowlisted window, OR pass window_id=0 "
                "in Turbo Mode to act at virtual desktop absolute screen coordinates (e.g. taskbar, context menus, "
                "tray icons, multi-monitor layouts). Supports optional modifiers (e.g. ['ctrl']) and drag endpoints "
                "(end_rel_x, end_rel_y). Defaults to background=true for standard single-window actions (click/double_click/"
                "right_click/move/scroll) without stealing focus; window_id=0 or advanced actions (drag/middle_click/"
                "hscroll/modifiers) automatically run in foreground."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "gui_mouse_action")
        def gui_mouse_action(
            window_id: int,
            action: Literal[
                "click",
                "double_click",
                "right_click",
                "middle_click",
                "move",
                "scroll",
                "hscroll",
                "drag",
                "mouse_down",
                "mouse_up",
            ],
            rel_x: int,
            rel_y: int,
            scroll_delta: int = 0,
            background: bool | None = None,
            end_rel_x: int | None = None,
            end_rel_y: int | None = None,
            modifiers: list[str] | None = None,
            duration: float = 0.15,
        ) -> dict[str, Any]:
            ensure_dpi_aware()
            clean_mods = guard.validate_hotkey(modifiers) if modifiers else []
            bg_capable_action = action in ("click", "double_click", "right_click", "move", "scroll") and not clean_mods
            use_bg = (cfg.default_background_mode if background is None else bool(background)) and bg_capable_action and window_id != 0

            if window_id == 0:
                require_desktop_unlocked(f"global mouse {action}")
                abs_x, abs_y = guard.clamp_virtual_screen_coords(rel_x, rel_y)
                end_abs: tuple[int, int] | None = None
                if action == "drag":
                    if end_rel_x is None or end_rel_y is None:
                        raise ValueError("drag action requires end_rel_x and end_rel_y.")
                    end_abs = guard.clamp_virtual_screen_coords(end_rel_x, end_rel_y)
                _notify_gui(
                    f"全局桌面鼠标 {action}",
                    fullscreen=True,
                    click_point=(abs_x, abs_y),
                )
                import pyautogui  # type: ignore

                pyautogui.FAILSAFE = False
                held: list[str] = []
                try:
                    for mod in clean_mods:
                        pyautogui.keyDown(mod)
                        held.append(mod)
                    if action == "click":
                        pyautogui.click(abs_x, abs_y)
                    elif action == "double_click":
                        pyautogui.doubleClick(abs_x, abs_y)
                    elif action == "right_click":
                        pyautogui.rightClick(abs_x, abs_y)
                    elif action == "middle_click":
                        pyautogui.middleClick(abs_x, abs_y)
                    elif action == "move":
                        pyautogui.moveTo(abs_x, abs_y, duration=max(0.0, min(duration, 2.0)))
                    elif action == "scroll":
                        pyautogui.moveTo(abs_x, abs_y)
                        pyautogui.scroll(scroll_delta)
                    elif action == "hscroll":
                        pyautogui.moveTo(abs_x, abs_y)
                        pyautogui.hscroll(scroll_delta)
                    elif action == "drag" and end_abs is not None:
                        pyautogui.moveTo(abs_x, abs_y)
                        pyautogui.dragTo(end_abs[0], end_abs[1], duration=max(0.05, min(duration, 3.0)), button="left")
                    elif action == "mouse_down":
                        pyautogui.mouseDown(abs_x, abs_y, button="left")
                    elif action == "mouse_up":
                        pyautogui.mouseUp(abs_x, abs_y, button="left")
                finally:
                    for mod in reversed(held):
                        try:
                            pyautogui.keyUp(mod)
                        except Exception:
                            pass

                res_global: dict[str, Any] = {
                    "window_id": 0,
                    "scope": "virtual_screen",
                    "action": action,
                    "abs_x": abs_x,
                    "abs_y": abs_y,
                    "background": False,
                    "cursor_moved": True,
                }
                if end_abs is not None:
                    res_global["end_abs_x"] = end_abs[0]
                    res_global["end_abs_y"] = end_abs[1]
                if clean_mods:
                    res_global["modifiers"] = clean_mods
                return res_global

            win = guard.verify_window_allowed(window_id)
            if use_bg:
                abs_x, abs_y = guard.clamp_and_convert_coords(win, rel_x, rel_y)
                _notify_gui(
                    f"后台鼠标 {action} · {win.process_name}",
                    target_hwnd=win.hwnd,
                    click_point=(abs_x, abs_y),
                )
                return _bg_mouse_action(
                    win, action, abs_x, abs_y, rel_x, rel_y, scroll_delta=scroll_delta
                )

            require_desktop_unlocked(f"foreground mouse {action}")
            import pyautogui  # type: ignore

            pyautogui.FAILSAFE = not turbo
            _focus_hwnd(win.hwnd)
            win = guard.verify_window_allowed(window_id)
            abs_x, abs_y = guard.clamp_and_convert_coords(win, rel_x, rel_y)
            end_abs_win: tuple[int, int] | None = None
            if action == "drag":
                if end_rel_x is None or end_rel_y is None:
                    raise ValueError("drag action requires end_rel_x and end_rel_y.")
                end_abs_win = guard.clamp_and_convert_coords(win, end_rel_x, end_rel_y)

            _notify_gui(
                f"前台鼠标 {action} · {win.process_name}",
                target_hwnd=win.hwnd,
                click_point=(abs_x, abs_y),
            )

            held_mods: list[str] = []
            try:
                for mod in clean_mods:
                    pyautogui.keyDown(mod)
                    held_mods.append(mod)
                if action == "click":
                    pyautogui.click(abs_x, abs_y)
                elif action == "double_click":
                    pyautogui.doubleClick(abs_x, abs_y)
                elif action == "right_click":
                    pyautogui.rightClick(abs_x, abs_y)
                elif action == "middle_click":
                    pyautogui.middleClick(abs_x, abs_y)
                elif action == "move":
                    pyautogui.moveTo(abs_x, abs_y, duration=max(0.0, min(duration, 2.0)))
                elif action == "scroll":
                    pyautogui.moveTo(abs_x, abs_y)
                    pyautogui.scroll(scroll_delta)
                elif action == "hscroll":
                    pyautogui.moveTo(abs_x, abs_y)
                    pyautogui.hscroll(scroll_delta)
                elif action == "drag" and end_abs_win is not None:
                    pyautogui.moveTo(abs_x, abs_y)
                    pyautogui.dragTo(end_abs_win[0], end_abs_win[1], duration=max(0.05, min(duration, 3.0)), button="left")
                elif action == "mouse_down":
                    pyautogui.mouseDown(abs_x, abs_y, button="left")
                elif action == "mouse_up":
                    pyautogui.mouseUp(abs_x, abs_y, button="left")
            finally:
                for mod in reversed(held_mods):
                    try:
                        pyautogui.keyUp(mod)
                    except Exception:
                        pass

            out: dict[str, Any] = {
                "window_id": win.hwnd,
                "action": action,
                "rel_x": rel_x,
                "rel_y": rel_y,
                "background": False,
                "cursor_moved": True,
            }
            if end_abs_win is not None:
                out["end_rel_x"] = end_rel_x
                out["end_rel_y"] = end_rel_y
            if clean_mods:
                out["modifiers"] = clean_mods
            return out

    if _enabled("gui_keyboard_input"):

        @mcp.tool(
            name="gui_keyboard_input",
            description=(
                "Type text or press an allowed key combination into an allowlisted window, OR pass window_id=0 in Turbo Mode "
                "to send global hotkeys/text to the currently focused desktop window (e.g. Win+S, Alt+Tab). "
                "Set background=true to input silently without stealing focus (uses UIA ValuePattern / Win32 WM_CHAR). "
                "Foreground non-ASCII text uses Win32 SendInput(KEYEVENTF_UNICODE); set paste_via_clipboard=true for "
                "instant bulk text paste with automatic clipboard restoration."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "gui_keyboard_input")
        def gui_keyboard_input(
            window_id: int,
            text: str = "",
            keys: list[str] | None = None,
            background: bool | None = None,
            paste_via_clipboard: bool = False,
        ) -> dict[str, Any]:
            if not text and not keys:
                raise ValueError("Provide either 'text' or 'keys'.")
            max_chars = 20_000 if turbo else 2_000
            if text and len(text) > max_chars:
                raise SandboxViolationError(
                    "TEXT_TOO_LONG", f"Text input exceeds {max_chars} character limit."
                )

            if window_id == 0:
                if not turbo:
                    raise SandboxViolationError(
                        "FULLSCREEN_INPUT_BLOCKED",
                        "Global keyboard input (window_id=0) requires Turbo Mode.",
                    )
                require_desktop_unlocked("global keyboard input")
                _notify_gui("全局键盘输入", fullscreen=True)
                import pyautogui  # type: ignore

                pyautogui.FAILSAFE = False
                if keys:
                    validated = guard.validate_hotkey(keys)
                    if len(validated) == 1:
                        pyautogui.press(validated[0])
                    else:
                        pyautogui.hotkey(*validated)
                    return {
                        "window_id": 0,
                        "scope": "global_foreground",
                        "keys_sent": validated,
                        "background": False,
                    }
                if paste_via_clipboard:
                    _paste_text_foreground(text, restore_clipboard=True)
                    return {
                        "window_id": 0,
                        "scope": "global_foreground",
                        "chars_typed": len(text),
                        "method": "clipboard_paste",
                        "background": False,
                    }
                if all(ord(ch) < 128 for ch in text):
                    pyautogui.write(text, interval=0.005)
                    method = "pyautogui_write"
                elif _send_unicode_text_foreground(text):
                    method = "win32_sendinput_unicode"
                else:
                    _paste_text_foreground(text, restore_clipboard=True)
                    method = "clipboard_paste"
                return {
                    "window_id": 0,
                    "scope": "global_foreground",
                    "chars_typed": len(text),
                    "method": method,
                    "background": False,
                }

            use_bg = (cfg.default_background_mode if background is None else bool(background)) and not paste_via_clipboard
            win = guard.verify_window_allowed(window_id)
            _notify_gui(f"{'后台' if use_bg else '前台'}键盘输入 · {win.process_name}", target_hwnd=win.hwnd)

            if use_bg:
                if keys:
                    validated = guard.validate_hotkey(keys)
                    return _bg_keyboard_input(win, keys=validated)
                return _bg_keyboard_input(win, text=text)

            require_desktop_unlocked("foreground keyboard input")
            import pyautogui  # type: ignore

            pyautogui.FAILSAFE = not turbo
            _focus_hwnd(win.hwnd)
            guard.verify_window_allowed(window_id)

            if keys:
                validated = guard.validate_hotkey(keys)
                if len(validated) == 1:
                    pyautogui.press(validated[0])
                else:
                    pyautogui.hotkey(*validated)
                return {"window_id": win.hwnd, "keys_sent": validated, "background": False}

            if paste_via_clipboard:
                if not (cfg.allow_clipboard or turbo):
                    raise SandboxViolationError(
                        "CLIPBOARD_DISABLED",
                        "Clipboard access is disabled; enable allow_clipboard or Turbo Mode to paste text.",
                    )
                _paste_text_foreground(text, restore_clipboard=True)
                return {
                    "window_id": win.hwnd,
                    "chars_typed": len(text),
                    "method": "clipboard_paste",
                    "background": False,
                }

            if all(ord(ch) < 128 for ch in text):
                pyautogui.write(text, interval=0.01)
                return {"window_id": win.hwnd, "chars_typed": len(text), "background": False}
            if _send_unicode_text_foreground(text):
                return {
                    "window_id": win.hwnd,
                    "chars_typed": len(text),
                    "method": "win32_sendinput_unicode",
                    "background": False,
                }
            from pywinauto.keyboard import send_keys  # type: ignore

            escaped = (
                text.replace("{", "{{}")
                .replace("}", "{}}")
                .replace("+", "{+}")
                .replace("^", "{^}")
                .replace("%", "{%}")
                .replace("~", "{~}")
            )
            send_keys(escaped, with_spaces=True)
            return {"window_id": win.hwnd, "chars_typed": len(text), "background": False}

    if _enabled("gui_action_batch"):

        @mcp.tool(
            name="gui_action_batch",
            description=(
                "Execute a short sequence (1-15) of GUI micro-steps in a single tool call to avoid multi-turn latency "
                "(e.g. click input box -> sleep -> type/paste -> press Enter). Each step dict needs 'type' (or 'action'): "
                "'click' | 'double_click' | 'right_click' | 'middle_click' | 'move' | 'scroll' | 'hscroll' | 'drag' | "
                "'type' (text, optional paste_via_clipboard) | 'keys' / 'hotkey' (keys list) | 'sleep' / 'wait' (ms) | 'focus'. "
                "When window_id != 0 and verify_visual_change=true, compares before/after window pixels and warns if the "
                "window did not visually respond (e.g. stale tray-restored Electron frame). Set ocr_after=true to also "
                "return adaptive WinRT OCR of the final window state."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "gui_action_batch")
        def gui_action_batch(
            window_id: int,
            steps: list[dict[str, Any]],
            background: bool | None = None,
            verify_visual_change: bool = True,
            ocr_after: bool = False,
            ocr_language: str = "",
            step_delay_ms: int = 80,
        ) -> dict[str, Any]:
            ensure_dpi_aware()
            if not isinstance(steps, list) or not steps:
                raise ValueError("steps must be a non-empty list of action step dicts.")
            if len(steps) > 15:
                raise ValueError("gui_action_batch accepts at most 15 steps per call.")

            mouse_types = {
                "click",
                "double_click",
                "right_click",
                "middle_click",
                "move",
                "scroll",
                "hscroll",
                "drag",
                "mouse_down",
                "mouse_up",
            }
            bg_mouse_types = {"click", "double_click", "right_click", "move", "scroll"}
            max_chars = 20_000 if turbo else 2_000
            default_delay_sec = max(0.0, min(float(step_delay_ms), 1000.0)) / 1000.0

            # Pre-validate all steps before performing any side effects
            normalized_steps: list[dict[str, Any]] = []
            total_sleep_ms = 0.0
            requires_fg = window_id == 0
            has_mutating_step = False

            for idx, raw_step in enumerate(steps):
                if not isinstance(raw_step, dict):
                    raise ValueError(f"Step #{idx + 1} must be a dict.")
                stype = str(raw_step.get("type") or raw_step.get("action") or "").strip().lower()
                if not stype:
                    raise ValueError(f"Step #{idx + 1} is missing 'type' (or 'action').")

                if stype in ("sleep", "wait"):
                    if "ms" in raw_step and raw_step["ms"] is not None:
                        ms_val = float(raw_step["ms"])
                    elif "seconds" in raw_step and raw_step["seconds"] is not None:
                        ms_val = float(raw_step["seconds"]) * 1000.0
                    else:
                        ms_val = 200.0
                    if ms_val < 0 or ms_val > 5000.0:
                        raise ValueError(f"Step #{idx + 1} sleep duration must be between 0 and 5000 ms.")
                    total_sleep_ms += ms_val
                    if total_sleep_ms > 15000.0:
                        raise ValueError("Total sleep duration across gui_action_batch cannot exceed 15000 ms.")
                    normalized_steps.append({"type": "sleep", "ms": ms_val})
                elif stype == "focus":
                    if window_id == 0:
                        raise ValueError("Step 'focus' requires a non-zero window_id.")
                    requires_fg = True
                    normalized_steps.append({"type": "focus"})
                elif stype in mouse_types:
                    if raw_step.get("rel_x") is None or raw_step.get("rel_y") is None:
                        raise ValueError(f"Step #{idx + 1} ('{stype}') requires 'rel_x' and 'rel_y'.")
                    rx = int(raw_step["rel_x"])
                    ry = int(raw_step["rel_y"])
                    mods = raw_step.get("modifiers")
                    clean_mods = guard.validate_hotkey(list(mods)) if mods else []
                    end_rx = int(raw_step["end_rel_x"]) if raw_step.get("end_rel_x") is not None else None
                    end_ry = int(raw_step["end_rel_y"]) if raw_step.get("end_rel_y") is not None else None
                    if stype == "drag" and (end_rx is None or end_ry is None):
                        raise ValueError(f"Step #{idx + 1} ('drag') requires 'end_rel_x' and 'end_rel_y'.")
                    if stype not in bg_mouse_types or clean_mods:
                        requires_fg = True
                    has_mutating_step = True
                    normalized_steps.append(
                        {
                            "type": stype,
                            "rel_x": rx,
                            "rel_y": ry,
                            "scroll_delta": int(raw_step.get("scroll_delta") or 0),
                            "end_rel_x": end_rx,
                            "end_rel_y": end_ry,
                            "modifiers": clean_mods,
                            "duration": float(raw_step.get("duration") if raw_step.get("duration") is not None else 0.15),
                        }
                    )
                elif stype == "type":
                    txt = str(raw_step.get("text") or "")
                    if not txt:
                        raise ValueError(f"Step #{idx + 1} ('type') requires non-empty 'text'.")
                    if len(txt) > max_chars:
                        raise SandboxViolationError(
                            "TEXT_TOO_LONG", f"Text input exceeds {max_chars} character limit."
                        )
                    paste = bool(raw_step.get("paste_via_clipboard", False))
                    if paste:
                        if not (cfg.allow_clipboard or turbo):
                            raise SandboxViolationError(
                                "CLIPBOARD_DISABLED",
                                "Clipboard access is disabled; enable allow_clipboard or Turbo Mode to paste text.",
                            )
                        requires_fg = True
                    has_mutating_step = True
                    normalized_steps.append({"type": "type", "text": txt, "paste_via_clipboard": paste})
                elif stype in ("keys", "hotkey"):
                    raw_keys = raw_step.get("keys")
                    if not isinstance(raw_keys, list) or not raw_keys:
                        raise ValueError(f"Step #{idx + 1} ('{stype}') requires a non-empty 'keys' list.")
                    validated_keys = guard.validate_hotkey([str(k) for k in raw_keys])
                    has_mutating_step = True
                    normalized_steps.append({"type": "keys", "keys": validated_keys})
                else:
                    raise ValueError(f"Step #{idx + 1} has unsupported action type '{stype}'.")

            if window_id == 0 and not turbo:
                raise SandboxViolationError(
                    "FULLSCREEN_INPUT_BLOCKED",
                    "Global desktop batch actions (window_id=0) require Turbo Mode.",
                )

            use_bg = (
                (cfg.default_background_mode if background is None else bool(background))
                and not requires_fg
                and window_id != 0
            )
            if not use_bg:
                require_desktop_unlocked("gui_action_batch")

            win: WindowInfo | None = None
            if window_id != 0:
                win = guard.verify_window_allowed(window_id)
                _notify_gui(
                    f"{'后台' if use_bg else '前台'}批量操作 ({len(normalized_steps)}步) · {win.process_name}",
                    target_hwnd=win.hwnd,
                )
            else:
                _notify_gui(f"全局桌面批量操作 ({len(normalized_steps)}步)", fullscreen=True)

            # Validate coords against current bounds before executing
            for idx, step in enumerate(normalized_steps):
                if step["type"] in mouse_types:
                    if window_id == 0:
                        guard.clamp_virtual_screen_coords(step["rel_x"], step["rel_y"])
                        if step["type"] == "drag":
                            guard.clamp_virtual_screen_coords(step["end_rel_x"], step["end_rel_y"])
                    elif win is not None:
                        guard.clamp_and_convert_coords(win, step["rel_x"], step["rel_y"])
                        if step["type"] == "drag":
                            guard.clamp_and_convert_coords(win, step["end_rel_x"], step["end_rel_y"])

            # Optional before-frame capture for visual response verification
            before_img: Any = None
            if verify_visual_change and win is not None:
                try:
                    before_img, _, _ = _grab_window_pil(win, prefer_background=use_bg)
                except Exception:
                    before_img = None

            # Focus once up front for foreground window batch
            if not use_bg and win is not None:
                _focus_hwnd(win.hwnd)
                win = guard.verify_window_allowed(window_id)
                if verify_visual_change and before_img is None:
                    try:
                        before_img, _, _ = _grab_window_pil(win, prefer_background=False)
                    except Exception:
                        before_img = None

            pyautogui: Any = None
            if not use_bg:
                import pyautogui as _pyautogui  # type: ignore

                pyautogui = _pyautogui
                pyautogui.FAILSAFE = False if window_id == 0 else (not turbo)

            step_results: list[dict[str, Any]] = []
            for idx, step in enumerate(normalized_steps):
                stype = step["type"]
                if stype == "sleep":
                    time.sleep(step["ms"] / 1000.0)
                    step_results.append({"step": idx + 1, "type": "sleep", "ms": step["ms"]})
                    continue

                if stype == "focus" and win is not None:
                    _focus_hwnd(win.hwnd)
                    win = guard.verify_window_allowed(window_id)
                    step_results.append({"step": idx + 1, "type": "focus", "window_id": win.hwnd})
                elif stype in mouse_types:
                    rx, ry = step["rel_x"], step["rel_y"]
                    if window_id == 0:
                        abs_x, abs_y = guard.clamp_virtual_screen_coords(rx, ry)
                        end_abs = (
                            guard.clamp_virtual_screen_coords(step["end_rel_x"], step["end_rel_y"])
                            if stype == "drag"
                            else None
                        )
                    else:
                        assert win is not None
                        abs_x, abs_y = guard.clamp_and_convert_coords(win, rx, ry)
                        end_abs = (
                            guard.clamp_and_convert_coords(win, step["end_rel_x"], step["end_rel_y"])
                            if stype == "drag"
                            else None
                        )

                    if use_bg and win is not None:
                        res_m = _bg_mouse_action(
                            win, stype, abs_x, abs_y, rx, ry, scroll_delta=step["scroll_delta"]
                        )
                        step_results.append({"step": idx + 1, "type": stype, **res_m})
                    else:
                        held: list[str] = []
                        try:
                            for mod in step["modifiers"]:
                                pyautogui.keyDown(mod)
                                held.append(mod)
                            if stype == "click":
                                pyautogui.click(abs_x, abs_y)
                            elif stype == "double_click":
                                pyautogui.doubleClick(abs_x, abs_y)
                            elif stype == "right_click":
                                pyautogui.rightClick(abs_x, abs_y)
                            elif stype == "middle_click":
                                pyautogui.middleClick(abs_x, abs_y)
                            elif stype == "move":
                                pyautogui.moveTo(abs_x, abs_y, duration=max(0.0, min(step["duration"], 2.0)))
                            elif stype == "scroll":
                                pyautogui.moveTo(abs_x, abs_y)
                                pyautogui.scroll(step["scroll_delta"])
                            elif stype == "hscroll":
                                pyautogui.moveTo(abs_x, abs_y)
                                pyautogui.hscroll(step["scroll_delta"])
                            elif stype == "drag" and end_abs is not None:
                                pyautogui.moveTo(abs_x, abs_y)
                                pyautogui.dragTo(
                                    end_abs[0],
                                    end_abs[1],
                                    duration=max(0.05, min(step["duration"], 3.0)),
                                    button="left",
                                )
                            elif stype == "mouse_down":
                                pyautogui.mouseDown(abs_x, abs_y, button="left")
                            elif stype == "mouse_up":
                                pyautogui.mouseUp(abs_x, abs_y, button="left")
                        finally:
                            for mod in reversed(held):
                                try:
                                    pyautogui.keyUp(mod)
                                except Exception:
                                    pass
                        step_results.append(
                            {
                                "step": idx + 1,
                                "type": stype,
                                "rel_x": rx,
                                "rel_y": ry,
                                "abs_x": abs_x,
                                "abs_y": abs_y,
                                "background": False,
                            }
                        )
                elif stype == "keys":
                    validated = step["keys"]
                    if use_bg and win is not None:
                        res_k = _bg_keyboard_input(win, keys=validated)
                        step_results.append({"step": idx + 1, "type": "keys", **res_k})
                    else:
                        if len(validated) == 1:
                            pyautogui.press(validated[0])
                        else:
                            pyautogui.hotkey(*validated)
                        step_results.append(
                            {"step": idx + 1, "type": "keys", "keys_sent": validated, "background": False}
                        )
                elif stype == "type":
                    txt = step["text"]
                    if use_bg and win is not None:
                        res_t = _bg_keyboard_input(win, text=txt)
                        step_results.append({"step": idx + 1, "type": "type", **res_t})
                    elif step["paste_via_clipboard"]:
                        _paste_text_foreground(txt, restore_clipboard=True)
                        step_results.append(
                            {
                                "step": idx + 1,
                                "type": "type",
                                "chars_typed": len(txt),
                                "method": "clipboard_paste",
                                "background": False,
                            }
                        )
                    elif all(ord(ch) < 128 for ch in txt):
                        pyautogui.write(txt, interval=0.008)
                        step_results.append(
                            {
                                "step": idx + 1,
                                "type": "type",
                                "chars_typed": len(txt),
                                "method": "pyautogui_write",
                                "background": False,
                            }
                        )
                    elif _send_unicode_text_foreground(txt):
                        step_results.append(
                            {
                                "step": idx + 1,
                                "type": "type",
                                "chars_typed": len(txt),
                                "method": "win32_sendinput_unicode",
                                "background": False,
                            }
                        )
                    else:
                        _paste_text_foreground(txt, restore_clipboard=True)
                        step_results.append(
                            {
                                "step": idx + 1,
                                "type": "type",
                                "chars_typed": len(txt),
                                "method": "clipboard_paste",
                                "background": False,
                            }
                        )

                if default_delay_sec > 0 and idx < len(normalized_steps) - 1:
                    next_type = normalized_steps[idx + 1]["type"]
                    if next_type != "sleep":
                        time.sleep(default_delay_sec)

            out: dict[str, Any] = {
                "window_id": win.hwnd if win is not None else 0,
                "steps_executed": len(step_results),
                "background": use_bg,
                "results": step_results,
            }

            after_img: Any = None
            if (verify_visual_change or ocr_after) and (win is not None or window_id == 0):
                if has_mutating_step:
                    time.sleep(0.15)
                try:
                    if win is not None:
                        after_img, _, _ = _grab_window_pil(win, prefer_background=use_bg)
                    elif ocr_after:
                        after_img, _ = _grab_fullscreen_pil()
                except Exception:
                    after_img = None

            if verify_visual_change and before_img is not None and after_img is not None:
                diff = _compute_visual_diff(before_img, after_img)
                out["visual_changed"] = diff.get("changed")
                out["diff_bbox"] = diff.get("diff_bbox")
                if diff.get("changed") is False and has_mutating_step:
                    out["warning"] = (
                        "Window pixels did not change after batch execution; the target window may be "
                        "unresponsive, occluded, elevated (UIPI), or a stale tray-restored Electron frame."
                    )

            if ocr_after and after_img is not None:
                buf = io.BytesIO()
                after_img.save(buf, format="PNG")
                wid_save = win.hwnd if win is not None else 0
                saved_path = _save_cache_screenshot(runtime, wid_save, buf.getvalue(), "png")
                out["saved_path"] = saved_path
                out["ocr"] = _run_winrt_ocr(saved_path, scale_x=1.0, scale_y=1.0, language=ocr_language)

            return out

    if _enabled("gui_manage_window"):

        @mcp.tool(
            name="gui_manage_window",
            description=(
                "Manage a desktop window's state or geometry: minimize, maximize, restore, close, move, resize, "
                "set_topmost, or unset_topmost. Protected system and NekoPilot windows can never be closed."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "gui_manage_window")
        def gui_manage_window(
            window_id: int,
            action: Literal[
                "minimize",
                "maximize",
                "restore",
                "close",
                "move",
                "resize",
                "set_topmost",
                "unset_topmost",
            ],
            x: int | None = None,
            y: int | None = None,
            width: int | None = None,
            height: int | None = None,
        ) -> dict[str, Any]:
            win = guard.verify_window_allowed(window_id)
            _notify_gui(f"窗口管理 {action} · {win.process_name}", target_hwnd=win.hwnd)
            return _manage_hwnd(win, action, x=x, y=y, width=width, height=height)

    if _enabled("gui_wait_for"):

        @mcp.tool(
            name="gui_wait_for",
            description=(
                "Poll and wait up to timeout_sec (max 30s) until a matching window (by title/process substring), "
                "visible OCR text line, or UIA control appears. Reduces redundant screenshots and polling turns."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "gui_wait_for")
        def gui_wait_for(
            target_type: Literal["window", "ocr_text", "ui_element"],
            query: str,
            window_id: int = 0,
            timeout_sec: float = 10.0,
            poll_interval_sec: float = 0.5,
            background: bool | None = None,
        ) -> dict[str, Any]:
            q_clean = (query or "").strip()
            if not q_clean:
                raise ValueError("query must be non-empty.")
            q_low = q_clean.lower()
            max_wait = max(0.5, min(float(timeout_sec), 30.0))
            interval = max(0.2, min(float(poll_interval_sec), 3.0))
            started = time.monotonic()
            deadline = started + max_wait
            attempts = 0

            while True:
                attempts += 1
                if target_type == "window":
                    wins = guard.list_allowed_windows(include_untitled=False)
                    for w in wins:
                        if q_low in w.title.lower() or q_low in w.process_name.lower():
                            return {
                                "found": True,
                                "target_type": target_type,
                                "query": q_clean,
                                "elapsed_ms": round((time.monotonic() - started) * 1000.0, 1),
                                "attempts": attempts,
                                "window": w.to_dict(),
                            }
                elif target_type == "ui_element":
                    if window_id == 0:
                        raise ValueError("ui_element wait requires a specific non-zero window_id.")
                    win = guard.verify_window_allowed(window_id)
                    tree_res = _dump_uia_tree(win, max_depth=4)
                    matches: list[dict[str, Any]] = []
                    root_tree = tree_res.get("tree")
                    if isinstance(root_tree, dict):
                        _find_uia_matches(root_tree, q_low, matches)
                    if matches:
                        return {
                            "found": True,
                            "target_type": target_type,
                            "query": q_clean,
                            "window_id": win.hwnd,
                            "elapsed_ms": round((time.monotonic() - started) * 1000.0, 1),
                            "attempts": attempts,
                            "matches": matches[:10],
                        }
                elif target_type == "ocr_text":
                    if window_id == 0:
                        if not turbo and not cfg.allow_fullscreen_capture:
                            raise SandboxViolationError(
                                "FULLSCREEN_CAPTURE_BLOCKED",
                                "Fullscreen OCR wait requires allow_fullscreen_capture or Turbo Mode.",
                            )
                        pil_img, _ = _grab_fullscreen_pil()
                        buf = io.BytesIO()
                        pil_img.save(buf, format="PNG")
                        saved_path = _save_cache_screenshot(runtime, 0, buf.getvalue(), "png")
                    else:
                        use_bg = cfg.default_background_mode if background is None else bool(background)
                        win = guard.verify_window_allowed(window_id)
                        if not use_bg:
                            _focus_hwnd(win.hwnd)
                            win = guard.verify_window_allowed(window_id)
                            pil_img, _, _ = _grab_window_pil(win)
                        else:
                            pil_img, _, _ = _grab_window_pil(win, prefer_background=True)
                        buf = io.BytesIO()
                        pil_img.save(buf, format="PNG")
                        saved_path = _save_cache_screenshot(runtime, win.hwnd, buf.getvalue(), "png")
                    ocr = _run_winrt_ocr(saved_path, scale_x=1.0, scale_y=1.0)
                    matched_lines = [
                        ln
                        for ln in (ocr.get("lines") or [])
                        if q_low in str(ln.get("text") or "").lower()
                    ]
                    if matched_lines:
                        return {
                            "found": True,
                            "target_type": target_type,
                            "query": q_clean,
                            "window_id": window_id,
                            "elapsed_ms": round((time.monotonic() - started) * 1000.0, 1),
                            "attempts": attempts,
                            "matches": matched_lines[:10],
                        }

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return {
                        "found": False,
                        "timed_out": True,
                        "target_type": target_type,
                        "query": q_clean,
                        "window_id": window_id,
                        "elapsed_ms": round((time.monotonic() - started) * 1000.0, 1),
                        "attempts": attempts,
                    }
                time.sleep(min(interval, remaining))

    if (cfg.allow_clipboard or turbo) and _enabled("gui_clipboard"):

        @mcp.tool(
            name="gui_clipboard",
            description="Read or write plain text on the local clipboard (opt-in only, no length limit).",
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "gui_clipboard")
        def gui_clipboard(
            action: Literal["read", "write"],
            text: str = "",
        ) -> dict[str, Any]:
            require_desktop_unlocked(f"clipboard {action}")
            import pyperclip  # type: ignore

            _notify_gui(f"剪贴板 {'读取' if action == 'read' else '写入'}")
            if action == "read":
                content = pyperclip.paste() or ""
                return {
                    "action": "read",
                    "text": content,
                    "truncated": False,
                    "chars_read": len(content),
                }
            pyperclip.copy(text)
            return {"action": "write", "chars_written": len(text)}
