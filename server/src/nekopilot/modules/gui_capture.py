"""Desktop GUI screen/window capture, visual diff, UIA inspection, and Win32 window management helpers."""

from __future__ import annotations

import ctypes
import io
import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Literal

from mcp.server.mcpserver import Image
from mcp.types import ImageContent, TextContent

from nekopilot.modules.image_utils import (
    copy_pil_image_to_clipboard,
    encode_pil_image,
    run_winrt_ocr,
)
from nekopilot.runtime import RuntimeState
from nekopilot.security.gui_guard import WindowInfo, ensure_dpi_aware
from nekopilot.security.path_guard import SandboxViolationError

logger = logging.getLogger("nekopilot.gui")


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


def _prune_old_cache_screenshots(out_dir: Path, keep_latest: int = 24) -> None:
    """Best-effort cleanup of old unique screenshot files to keep cache bounded."""
    try:
        files = [p for p in out_dir.iterdir() if p.is_file() and p.name.startswith("win_")]
        if len(files) <= keep_latest:
            return
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for stale in files[keep_latest:]:
            try:
                stale.unlink(missing_ok=True)
            except Exception:
                pass
    except Exception:
        pass


def _save_cache_screenshot(
    runtime: RuntimeState,
    window_id: int,
    data: bytes,
    fmt: str,
    *,
    unique: bool = False,
) -> str:
    try:
        import time as _time
        import uuid as _uuid

        out_dir: Path = runtime.config.resolved_cache_dir() / "tmp" / "screenshots"
        out_dir.mkdir(parents=True, exist_ok=True)
        ext = "png" if fmt == "png" else "jpg"
        nonce = _uuid.uuid4().hex[:8]
        if unique:
            out_path = out_dir / f"win_{window_id}_{int(_time.time() * 1000)}_{nonce}.{ext}"
            tmp_path = out_dir / f".tmp_{nonce}.{ext}"
            tmp_path.write_bytes(data)
            os.replace(tmp_path, out_path)
            _prune_old_cache_screenshots(out_dir, keep_latest=24)
            return str(out_path)

        out_path = out_dir / f"latest_win_{window_id}.{ext}"
        tmp_path = out_dir / f".tmp_{window_id}_{nonce}.{ext}"
        tmp_path.write_bytes(data)
        try:
            os.replace(tmp_path, out_path)
            return str(out_path)
        except OSError:
            # Target file may be momentarily locked by a concurrent reader on Windows; fall back to unique path
            fallback = out_dir / f"win_{window_id}_{int(_time.time() * 1000)}_{nonce}.{ext}"
            os.replace(tmp_path, fallback)
            _prune_old_cache_screenshots(out_dir, keep_latest=24)
            return str(fallback)
    except Exception:
        return ""


def _save_fast_png_to_cache(runtime: RuntimeState, window_id: int, pil_img: Any) -> str:
    """Fast PNG cache write (compress_level=1) with unique atomic filename for concurrent OCR/snapshot safety."""
    try:
        buf = io.BytesIO()
        pil_img.save(buf, format="PNG", compress_level=1)
        return _save_cache_screenshot(runtime, window_id, buf.getvalue(), "png", unique=True)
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
    from nekopilot.modules.gui_com import com_mta_scope

    with com_mta_scope():
        from pywinauto import Desktop  # type: ignore

        wrapper = Desktop(backend="uia").window(handle=win.hwnd).wrapper_object()
        counter = {"count": 0}
        depth_cap = max(1, min(max_depth, 6))

        def _serialize(elem: Any, depth: int, parent_path: str = "") -> dict[str, Any]:
            counter["count"] += 1
            info = elem.element_info
            ctrl_type = getattr(info, "control_type", "") or ""
            ctrl_name = (getattr(info, "name", "") or "")[:120]
            enabled = True
            visible = True
            offscreen = False
            try:
                raw_en = getattr(info, "enabled", None)
                if raw_en is not None:
                    enabled = bool(raw_en)
            except Exception:
                pass
            try:
                raw_vis = getattr(info, "visible", None)
                if raw_vis is not None:
                    visible = bool(raw_vis)
            except Exception:
                pass
            try:
                raw_el = getattr(info, "element", None)
                if raw_el is not None and hasattr(raw_el, "CurrentIsOffscreen"):
                    offscreen = bool(raw_el.CurrentIsOffscreen)
                    if offscreen:
                        visible = False
            except Exception:
                pass

            node: dict[str, Any] = {
                "control_type": ctrl_type,
                "name": ctrl_name,
                "automation_id": (getattr(info, "automation_id", "") or "")[:80],
                "enabled": enabled,
                "visible": visible,
                "offscreen": offscreen,
            }
            if parent_path:
                node["parent_path"] = parent_path[:200]

            if ctrl_type in ("Edit", "ComboBox", "Document"):
                try:
                    val_iface = getattr(elem, "iface_value", None)
                    if val_iface is not None and hasattr(val_iface, "CurrentValue"):
                        val = val_iface.CurrentValue
                        if isinstance(val, str):
                            node["value"] = val[:500]
                except Exception:
                    try:
                        val_fn = getattr(elem, "get_value", None)
                        if callable(val_fn):
                            val = val_fn()
                            if isinstance(val, str):
                                node["value"] = val[:500]
                    except Exception:
                        pass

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
                seg = f"{ctrl_type}:{ctrl_name[:32]}" if ctrl_name else ctrl_type
                next_parent = f"{parent_path} > {seg}" if (parent_path and seg) else (seg or parent_path)
                children_nodes: list[dict[str, Any]] = []
                try:
                    for child in elem.children():
                        if counter["count"] >= max_nodes:
                            break
                        children_nodes.append(_serialize(child, depth + 1, next_parent))
                except Exception:
                    pass
                if children_nodes:
                    node["children"] = children_nodes
            return node

        try:
            tree = _serialize(wrapper, 1)
        finally:
            wrapper = None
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
        from nekopilot.modules.system import _collect_protected_nekopilot_pids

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
