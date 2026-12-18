"""Isolated subprocess worker for crash- and hang-safe Win32 PrintWindow and DXGI (dxcam) frame capture.

Running PrintWindow and DXGI Desktop Duplication in this dedicated worker process protects the main
NekoPilot MCP Data Plane (8765) and Admin Plane (8766) from:
- Cross-process PrintWindow deadlocks against hung/loading/anti-cheat game windows
- COM/DXGI threading deadlocks or repeated dxcam.create/release leaks
- Native access violations (0xC0000005) inside GPU/DWM/anti-cheat hooks
"""

from __future__ import annotations

import ctypes
import json
import os
import sys
import time
from multiprocessing.shared_memory import SharedMemory
from typing import Any


class _ShmWriter:
    """Caches an attached SharedMemory handle for zero-copy frame transfer to the parent process."""

    def __init__(self) -> None:
        self._name: str = ""
        self._shm: SharedMemory | None = None

    def get(self, name: str, needed_bytes: int) -> SharedMemory | None:
        clean = str(name or "").strip()
        if not clean or needed_bytes <= 0:
            return None
        if self._shm is not None and self._name == clean:
            if self._shm.size >= needed_bytes:
                return self._shm
            return None
        self.close()
        try:
            shm = SharedMemory(name=clean, create=False)
            if shm.size < needed_bytes:
                shm.close()
                return None
            self._shm = shm
            self._name = clean
            return shm
        except Exception:
            return None

    def close(self) -> None:
        if self._shm is not None:
            try:
                self._shm.close()
            except Exception:
                pass
            self._shm = None
            self._name = ""


def _ensure_dpi_aware() -> None:
    if os.name != "nt":
        return
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def _handle_print_window(req: dict[str, Any], shm_writer: _ShmWriter | None = None) -> dict[str, Any]:
    hwnd = int(req.get("hwnd") or 0)
    width = int(req.get("width") or 0)
    height = int(req.get("height") or 0)
    out_path = str(req.get("out_path") or "").strip()
    shm_name = str(req.get("shm_name") or "").strip()
    if os.name != "nt" or hwnd <= 0 or width <= 0 or height <= 0 or (not out_path and not shm_name):
        return {"ok": False, "reason": "invalid_args"}

    hwnd_dc = 0
    mfc_dc = None
    save_dc = None
    bitmap = None
    old_bmp = None
    try:
        from ctypes import wintypes
        import win32gui  # type: ignore
        import win32ui  # type: ignore
        from PIL import Image as PILImage  # type: ignore

        hwnd_dc = win32gui.GetWindowDC(hwnd)
        if not hwnd_dc:
            return {"ok": False, "reason": "get_window_dc_failed"}
        mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
        save_dc = mfc_dc.CreateCompatibleDC()
        bitmap = win32ui.CreateBitmap()
        bitmap.CreateCompatibleBitmap(mfc_dc, width, height)
        old_bmp = save_dc.SelectObject(bitmap)

        pw = ctypes.windll.user32.PrintWindow
        pw.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
        pw.restype = wintypes.BOOL
        ok = bool(pw(hwnd, save_dc.GetSafeHdc(), 2))
        if not ok:
            return {"ok": False, "reason": "print_window_returned_false"}

        bmpinfo = bitmap.GetInfo()
        bmpstr = bitmap.GetBitmapBits(True)
        w_out = int(bmpinfo["bmWidth"])
        h_out = int(bmpinfo["bmHeight"])
        nbytes = len(bmpstr)
        if shm_name and shm_writer is not None:
            shm = shm_writer.get(shm_name, nbytes)
            if shm is not None:
                shm.buf[:nbytes] = bmpstr
                return {
                    "ok": True,
                    "width": w_out,
                    "height": h_out,
                    "mode": "BGRX",
                    "nbytes": nbytes,
                    "transport": "shm",
                }
        if not out_path:
            return {"ok": False, "reason": "no_output_target"}
        img = PILImage.frombuffer("RGB", (w_out, h_out), bmpstr, "raw", "BGRX", 0, 1)
        img.save(out_path, format="BMP")
        return {"ok": True, "width": w_out, "height": h_out, "transport": "bmp"}
    except Exception as exc:
        return {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}
    finally:
        try:
            import win32gui  # type: ignore

            # Restore previous GDI bitmap BEFORE DeleteObject so Windows actually frees the HBITMAP.
            if save_dc is not None and old_bmp is not None:
                try:
                    save_dc.SelectObject(old_bmp)
                except Exception:
                    pass
            if bitmap is not None:
                try:
                    win32gui.DeleteObject(bitmap.GetHandle())
                except Exception:
                    pass
            if save_dc is not None:
                try:
                    save_dc.DeleteDC()
                except Exception:
                    pass
            # mfc_dc wraps GetWindowDC(hwnd); release via ReleaseDC rather than DeleteDC.
            mfc_dc = None
            if hwnd_dc:
                try:
                    win32gui.ReleaseDC(hwnd, hwnd_dc)
                except Exception:
                    pass
        except Exception:
            pass


class _DxgiHolder:
    """Single-threaded lazy dxcam camera holder living inside the isolated capture worker.

    DXGI Desktop Duplication returns None whenever DWM has not painted a new desktop frame
    since the previous grab. Bounded caching of the last full-desktop RGB frame allows
    fast delivery on static frames while expiring stale frames (TTL + max consecutive reuse)
    so lock-screen / UAC / output-reset stalls degrade cleanly to MSS instead of looping forever.
    """

    _CACHE_TTL_SEC: float = 2.0
    _MAX_CONSECUTIVE_REUSES: int = 8

    def __init__(self) -> None:
        self._camera: Any = None
        self._last_full_arr: Any = None
        self._last_fresh_ts: float = 0.0
        self._consecutive_reuses: int = 0

    def _reset_cache(self) -> None:
        self._last_full_arr = None
        self._last_fresh_ts = 0.0
        self._consecutive_reuses = 0

    def grab(self, req: dict[str, Any], shm_writer: _ShmWriter | None = None) -> dict[str, Any]:
        out_path = str(req.get("out_path") or "").strip()
        shm_name = str(req.get("shm_name") or "").strip()
        want_fresh = bool(req.get("fresh", False))
        if os.name != "nt" or (not out_path and not shm_name):
            return {"ok": False, "reason": "invalid_args"}
        try:
            import dxcam  # type: ignore
            import numpy as np  # type: ignore

            if self._camera is None:
                self._camera = dxcam.create(output_color="RGB")
                self._reset_cache()
                if self._camera is None:
                    return {"ok": False, "reason": "dxcam_create_none"}

            cam_w = int(getattr(self._camera, "width", 0) or 0)
            cam_h = int(getattr(self._camera, "height", 0) or 0)
            raw_region = req.get("region")
            region: tuple[int, int, int, int] | None = None
            if isinstance(raw_region, (list, tuple)) and len(raw_region) == 4:
                x1, y1, x2, y2 = (int(raw_region[0]), int(raw_region[1]), int(raw_region[2]), int(raw_region[3]))
                x1 = max(0, x1)
                y1 = max(0, y1)
                if cam_w > 0:
                    x2 = min(cam_w, x2)
                if cam_h > 0:
                    y2 = min(cam_h, y2)
                if x2 - x1 < 16 or y2 - y1 < 16:
                    return {"ok": False, "reason": f"clamped_dxgi_region_too_small({x1},{y1},{x2},{y2})"}
                region = (x1, y1, x2, y2)

            reused_unchanged = False
            cache_age_ms = 0.0
            arr = self._camera.grab()
            if arr is None and (self._last_full_arr is None or want_fresh):
                # Brief poll on first frame or explicit fresh capture request (e.g. post-action verify)
                polls = 3 if self._last_full_arr is None else 2
                for _ in range(polls):
                    time.sleep(0.015)
                    arr = self._camera.grab()
                    if arr is not None:
                        break

            now_mono = time.monotonic()
            if arr is not None:
                self._last_full_arr = arr
                self._last_fresh_ts = now_mono
                self._consecutive_reuses = 0
            elif self._last_full_arr is not None:
                age_sec = max(0.0, now_mono - self._last_fresh_ts)
                if (
                    not want_fresh
                    and age_sec <= self._CACHE_TTL_SEC
                    and self._consecutive_reuses < self._MAX_CONSECUTIVE_REUSES
                ):
                    arr = self._last_full_arr
                    self._consecutive_reuses += 1
                    reused_unchanged = True
                    cache_age_ms = round(age_sec * 1000.0, 1)
                else:
                    # Cache expired or reuse budget reached — drop stale frame & force clean fallback
                    self._reset_cache()
                    return {"ok": False, "reason": "dxgi_cache_stale"}
            else:
                return {"ok": False, "reason": "no_new_frame"}

            frame_arr = arr
            if region is not None:
                x1, y1, x2, y2 = region
                h_arr, w_arr = frame_arr.shape[:2]
                rx1 = max(0, min(x1, w_arr - 1))
                ry1 = max(0, min(y1, h_arr - 1))
                rx2 = max(rx1 + 1, min(x2, w_arr))
                ry2 = max(ry1 + 1, min(y2, h_arr))
                frame_arr = frame_arr[ry1:ry2, rx1:rx2]

            h_out, w_out = int(frame_arr.shape[0]), int(frame_arr.shape[1])
            nbytes = w_out * h_out * 3
            if shm_name and shm_writer is not None and frame_arr.ndim == 3 and frame_arr.shape[2] == 3:
                shm = shm_writer.get(shm_name, nbytes)
                if shm is not None:
                    dst = np.ndarray((h_out, w_out, 3), dtype=np.uint8, buffer=shm.buf[:nbytes])
                    np.copyto(dst, frame_arr)
                    return {
                        "ok": True,
                        "width": w_out,
                        "height": h_out,
                        "mode": "RGB",
                        "nbytes": nbytes,
                        "transport": "shm",
                        "reused_unchanged": reused_unchanged,
                        "cache_age_ms": cache_age_ms,
                    }

            if not out_path:
                return {"ok": False, "reason": "no_output_target"}
            from PIL import Image as PILImage  # type: ignore

            img = PILImage.fromarray(frame_arr)
            if img.mode != "RGB":
                img = img.convert("RGB")
            img.save(out_path, format="BMP")
            return {
                "ok": True,
                "width": int(img.width),
                "height": int(img.height),
                "transport": "bmp",
                "reused_unchanged": reused_unchanged,
                "cache_age_ms": cache_age_ms,
            }
        except Exception as exc:
            self.release()
            return {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}

    def release(self) -> None:
        self._reset_cache()
        if self._camera is not None:
            try:
                self._camera.release()
            except Exception:
                pass
            self._camera = None


def main() -> None:
    _ensure_dpi_aware()
    dxgi = _DxgiHolder()
    shm_writer = _ShmWriter()
    try:
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except Exception as exc:
                resp = {"ok": False, "reason": f"bad_json: {exc}"}
            else:
                op = str(req.get("op") or "").strip().lower()
                if op == "quit":
                    sys.stdout.write(json.dumps({"ok": True}) + "\n")
                    sys.stdout.flush()
                    break
                if op == "ping":
                    resp = {"ok": True, "pid": os.getpid()}
                elif op == "print_window":
                    resp = _handle_print_window(req, shm_writer=shm_writer)
                elif op == "dxgi_grab":
                    resp = dxgi.grab(req, shm_writer=shm_writer)
                else:
                    resp = {"ok": False, "reason": f"unknown_op:{op}"}
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    finally:
        dxgi.release()
        shm_writer.close()


if __name__ == "__main__":
    main()
