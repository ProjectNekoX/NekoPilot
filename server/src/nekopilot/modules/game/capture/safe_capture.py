"""Crash- and hang-isolated capture supervisor for Win32 PrintWindow and DXGI (dxcam).

Provides:
- Fast Win32 responsiveness pre-check (`is_window_responsive`: IsHungAppWindow + SendMessageTimeoutW WM_NULL)
- Per-HWND hang/crash cooldown so problematic anti-cheat / shader-loading windows fall back to MSS immediately
- Persistent isolated Python capture worker with hard wall-clock timeouts and process-tree cleanup on hang/crash
"""

from __future__ import annotations

import atexit
import ctypes
import json
import logging
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from multiprocessing.shared_memory import SharedMemory
from pathlib import Path
from typing import Any

from PIL import Image

logger = logging.getLogger("nekopilot.capture.safe")

_DEFAULT_PRINT_WINDOW_TIMEOUT_SEC = 2.5
_DEFAULT_DXGI_TIMEOUT_SEC = 2.0
_DEFAULT_HANG_COOLDOWN_SEC = 30.0
_DEFAULT_SHM_BYTES = 32 * 1024 * 1024  # 32 MB fits up to 4K RGB (24.9 MB) & 1080p BGRX (8.3 MB)
_MAX_SHM_BYTES = 64 * 1024 * 1024
_SMTO_ABORTIFHUNG = 0x0002
_SMTO_BLOCK = 0x0001
_WM_NULL = 0x0000

_COOLDOWN_LOCK = threading.RLock()
_PRINT_WINDOW_COOLDOWN_UNTIL: dict[int, float] = {}


def is_window_responsive(hwnd: int, *, timeout_ms: int = 250) -> bool:
    """Quickly verify a target Win32 window's UI thread responds to WM_NULL without hanging."""
    if os.name != "nt" or hwnd <= 0:
        return True
    try:
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        try:
            is_hung = user32.IsHungAppWindow
            is_hung.argtypes = [wintypes.HWND]
            is_hung.restype = wintypes.BOOL
            if bool(is_hung(hwnd)):
                return False
        except Exception:
            pass

        send_to = user32.SendMessageTimeoutW
        send_to.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        send_to.restype = ctypes.c_size_t
        res = ctypes.c_size_t(0)
        ok = send_to(
            hwnd,
            _WM_NULL,
            0,
            0,
            _SMTO_ABORTIFHUNG | _SMTO_BLOCK,
            max(50, int(timeout_ms)),
            ctypes.byref(res),
        )
        return bool(ok)
    except Exception:
        return True


def is_print_window_cooled_down(hwnd: int) -> bool:
    """Return True if PrintWindow recently hung/crashed on hwnd and should be skipped temporarily."""
    if hwnd <= 0:
        return False
    now = time.monotonic()
    with _COOLDOWN_LOCK:
        until = _PRINT_WINDOW_COOLDOWN_UNTIL.get(int(hwnd), 0.0)
        if until <= now:
            _PRINT_WINDOW_COOLDOWN_UNTIL.pop(int(hwnd), None)
            return False
        return True


def mark_print_window_cooldown(hwnd: int, *, cooldown_sec: float = _DEFAULT_HANG_COOLDOWN_SEC) -> None:
    if hwnd <= 0:
        return
    with _COOLDOWN_LOCK:
        _PRINT_WINDOW_COOLDOWN_UNTIL[int(hwnd)] = time.monotonic() + max(1.0, float(cooldown_sec))


def clear_capture_cooldowns() -> None:
    with _COOLDOWN_LOCK:
        _PRINT_WINDOW_COOLDOWN_UNTIL.clear()


def _terminate_proc_tree(proc: subprocess.Popen[Any] | None) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            if os.name == "nt":
                try:
                    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    subprocess.run(
                        ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                        capture_output=True,
                        timeout=3.0,
                        creationflags=creationflags,
                    )
                except Exception:
                    pass
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=1.0)
                except Exception:
                    pass
            if proc.poll() is None:
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except Exception:
                    pass
    except Exception:
        pass


class IsolatedCaptureWorker:
    """Persistent crash- and hang-isolated subprocess client for PrintWindow & DXGI captures."""

    def __init__(self, *, worker_cmd: list[str] | None = None) -> None:
        self._worker_cmd = worker_cmd
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._resp_q: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._reader: threading.Thread | None = None
        self._shm: SharedMemory | None = None

    def _close_shm_locked(self) -> None:
        shm = self._shm
        self._shm = None
        if shm is not None:
            try:
                shm.close()
            except Exception:
                pass
            try:
                shm.unlink()
            except Exception:
                pass

    def _ensure_shm_locked(self, min_bytes: int = _DEFAULT_SHM_BYTES) -> SharedMemory | None:
        needed = max(_DEFAULT_SHM_BYTES, int(min_bytes))
        if needed > _MAX_SHM_BYTES:
            return None
        if self._shm is not None and self._shm.size >= needed:
            return self._shm
        self._close_shm_locked()
        try:
            self._shm = SharedMemory(create=True, size=needed)
            return self._shm
        except Exception:
            self._shm = None
            return None

    def _default_cmd(self) -> list[str]:
        # Launch worker_main.py directly by file path instead of `-m nekopilot...`
        # to avoid importing the top-level nekopilot package tree (~800ms cold-start savings).
        worker_script = str(Path(__file__).with_name("worker_main.py"))
        return [sys.executable, "-u", worker_script]

    def _build_env(self) -> dict[str, str]:
        from nekopilot.security.auth import scrub_internal_secrets_env

        env = scrub_internal_secrets_env()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        # Ensure server/src is on PYTHONPATH even if worker is invoked outside editable install
        src_dir = str(Path(__file__).resolve().parents[4])
        existing = env.get("PYTHONPATH", "")
        if src_dir not in existing.split(os.pathsep):
            env["PYTHONPATH"] = f"{src_dir}{os.pathsep}{existing}" if existing else src_dir
        return env

    def _reader_loop(self, proc: subprocess.Popen[str], q: queue.Queue[dict[str, Any] | None]) -> None:
        try:
            assert proc.stdout is not None
            for raw in proc.stdout:
                line = raw.strip()
                if not line:
                    continue
                try:
                    q.put(json.loads(line))
                except Exception:
                    q.put({"ok": False, "reason": f"invalid_worker_json:{line[:120]}"})
        except Exception:
            pass
        finally:
            q.put(None)

    def _ensure_started_locked(self) -> subprocess.Popen[str]:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        self._kill_locked()
        cmd = list(self._worker_cmd) if self._worker_cmd is not None else self._default_cmd()
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        q: queue.Queue[dict[str, Any] | None] = queue.Queue()
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=self._build_env(),
            creationflags=creationflags,
        )
        reader = threading.Thread(
            target=self._reader_loop,
            args=(proc, q),
            name="nekopilot-capture-worker-reader",
            daemon=True,
        )
        reader.start()
        self._proc = proc
        self._resp_q = q
        self._reader = reader
        return proc

    def _kill_locked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except Exception:
                pass
            _terminate_proc_tree(proc)
            try:
                if proc.stdout is not None:
                    proc.stdout.close()
            except Exception:
                pass

    def shutdown(self) -> None:
        with self._lock:
            proc = self._proc
            if proc is not None and proc.poll() is None and proc.stdin is not None:
                try:
                    proc.stdin.write(json.dumps({"op": "quit"}) + "\n")
                    proc.stdin.flush()
                    proc.wait(timeout=1.0)
                except Exception:
                    pass
            self._kill_locked()
            self._close_shm_locked()

    def request(self, payload: dict[str, Any], *, timeout_sec: float) -> tuple[dict[str, Any] | None, str]:
        """Send one JSON command to the worker with hard timeout; kills & cleans up worker on hang/crash."""
        resp, err, _ = self.request_image(payload, timeout_sec=timeout_sec, shm_min_bytes=0)
        return resp, err

    def request_image(
        self,
        payload: dict[str, Any],
        *,
        timeout_sec: float,
        shm_min_bytes: int = 0,
    ) -> tuple[dict[str, Any] | None, str, Image.Image | None]:
        """Send one JSON command to the worker with hard timeout; optionally decode zero-copy SHM image."""
        base_timeout = max(0.2, float(timeout_sec))
        with self._lock:
            was_cold = self._proc is None or self._proc.poll() is not None
            eff_timeout = base_timeout
            # Grant a one-time cold-start grace for the production worker so heavy native
            # imports (e.g. dxcam + Direct3D11 device init) finish cleanly on the very first call,
            # while all steady-state captures stay strictly capped at base_timeout.
            if was_cold and self._worker_cmd is None:
                op_name = str(payload.get("op") or "").strip().lower()
                if op_name == "dxgi_grab":
                    eff_timeout = max(base_timeout, 5.0)
                else:
                    eff_timeout = max(base_timeout, 3.5)

            req_payload = dict(payload)
            shm: SharedMemory | None = None
            if shm_min_bytes > 0:
                shm = self._ensure_shm_locked(shm_min_bytes)
                if shm is not None:
                    req_payload["shm_name"] = shm.name
                    req_payload["shm_size"] = int(shm.size)

            try:
                proc = self._ensure_started_locked()
                q = self._resp_q
                # Drain any stale queue items
                while True:
                    try:
                        q.get_nowait()
                    except queue.Empty:
                        break
                assert proc.stdin is not None
                proc.stdin.write(json.dumps(req_payload, ensure_ascii=False) + "\n")
                proc.stdin.flush()
            except Exception as exc:
                self._kill_locked()
                return None, f"worker_send_failed:{type(exc).__name__}:{exc}", None

            try:
                resp = q.get(timeout=eff_timeout)
            except queue.Empty:
                logger.warning(
                    "Isolated capture worker timed out after %.2fs on op=%s (hwnd=%s); terminating worker.",
                    eff_timeout,
                    req_payload.get("op"),
                    req_payload.get("hwnd", 0),
                )
                self._kill_locked()
                return None, f"capture_timeout({eff_timeout:.1f}s)", None

            if resp is None:
                rc = proc.poll()
                logger.warning(
                    "Isolated capture worker exited unexpectedly (rc=%s) on op=%s (hwnd=%s).",
                    rc,
                    req_payload.get("op"),
                    req_payload.get("hwnd", 0),
                )
                self._kill_locked()
                return None, f"worker_crashed(rc={rc})", None

            shm_img: Image.Image | None = None
            if (
                shm is not None
                and isinstance(resp, dict)
                and resp.get("ok")
                and resp.get("transport") == "shm"
            ):
                try:
                    w = int(resp.get("width") or 0)
                    h = int(resp.get("height") or 0)
                    nbytes = int(resp.get("nbytes") or 0)
                    mode = str(resp.get("mode") or "RGB").upper()
                    if w > 0 and h > 0 and 0 < nbytes <= shm.size:
                        raw = bytes(shm.buf[:nbytes])
                        if mode == "RGB" and nbytes >= w * h * 3:
                            shm_img = Image.frombytes("RGB", (w, h), raw)
                        elif mode == "BGRX" and nbytes >= w * h * 4:
                            shm_img = Image.frombuffer("RGB", (w, h), raw, "raw", "BGRX", 0, 1).copy()
                    if shm_img is None:
                        logger.warning(
                            "SHM capture frame had invalid metadata/buffer (w=%s, h=%s, nbytes=%s, shm_size=%s, mode=%s).",
                            w,
                            h,
                            nbytes,
                            shm.size,
                            mode,
                        )
                        return None, f"shm_invalid_metadata(w={w},h={h},nbytes={nbytes},mode={mode})", None
                except Exception as exc:
                    logger.warning("SHM capture decode failed: %s: %s", type(exc).__name__, exc)
                    return None, f"shm_decode_failed:{type(exc).__name__}:{exc}", None

            return resp, "", shm_img


_GLOBAL_WORKER = IsolatedCaptureWorker()
atexit.register(_GLOBAL_WORKER.shutdown)


def shutdown_capture_worker() -> None:
    """Cleanly terminate the persistent isolated capture worker during server shutdown."""
    _GLOBAL_WORKER.shutdown()


def _temp_bmp_path(prefix: str) -> Path:
    tmp_dir = Path(os.environ.get("TEMP") or tempfile.gettempdir())
    tmp_dir.mkdir(parents=True, exist_ok=True)
    return tmp_dir / f"nekopilot_{prefix}_{uuid.uuid4().hex[:10]}.bmp"


def safe_print_window_capture(
    hwnd: int,
    width: int,
    height: int,
    *,
    timeout_sec: float = _DEFAULT_PRINT_WINDOW_TIMEOUT_SEC,
    worker: IsolatedCaptureWorker | None = None,
) -> Image.Image | None:
    """Execute PrintWindow(PW_RENDERFULLCONTENT=2) in the isolated worker with hang/crash protection."""
    if os.name != "nt" or hwnd <= 0 or width <= 0 or height <= 0:
        return None
    if is_print_window_cooled_down(hwnd):
        logger.debug("Skipping PrintWindow for hwnd=%d (active hang/crash cooldown).", hwnd)
        return None
    if not is_window_responsive(hwnd, timeout_ms=250):
        logger.warning(
            "Target window hwnd=%d did not respond to WM_NULL within 250ms; skipping PrintWindow to prevent hang.",
            hwnd,
        )
        mark_print_window_cooldown(hwnd, cooldown_sec=10.0)
        return None

    out_path = _temp_bmp_path("pw")
    active_worker = worker or _GLOBAL_WORKER
    needed_bytes = max(_DEFAULT_SHM_BYTES, int(width) * int(height) * 4)
    try:
        resp, err, shm_img = active_worker.request_image(
            {
                "op": "print_window",
                "hwnd": int(hwnd),
                "width": int(width),
                "height": int(height),
                "out_path": str(out_path),
            },
            timeout_sec=timeout_sec,
            shm_min_bytes=needed_bytes,
        )
        if err:
            mark_print_window_cooldown(hwnd)
            return None
        if not resp or not resp.get("ok"):
            return None
        if shm_img is not None:
            return shm_img
        if not out_path.exists():
            return None
        with Image.open(out_path) as opened:
            opened.load()
            return opened.convert("RGB")
    except Exception:
        return None
    finally:
        try:
            out_path.unlink(missing_ok=True)
        except Exception:
            pass


def safe_dxgi_grab(
    region: tuple[int, int, int, int] | None = None,
    *,
    timeout_sec: float = _DEFAULT_DXGI_TIMEOUT_SEC,
    worker: IsolatedCaptureWorker | None = None,
    fresh: bool = False,
) -> tuple[Image.Image | None, str]:
    """Execute DXGI Desktop Duplication grab via dxcam inside the isolated worker with hard timeout."""
    if os.name != "nt":
        return None, "unsupported_os"
    out_path = _temp_bmp_path("dxgi")
    active_worker = worker or _GLOBAL_WORKER
    needed_bytes = _DEFAULT_SHM_BYTES
    if region is not None:
        rw = max(1, int(region[2]) - int(region[0]))
        rh = max(1, int(region[3]) - int(region[1]))
        needed_bytes = max(_DEFAULT_SHM_BYTES, rw * rh * 3)
    try:
        resp, err, shm_img = active_worker.request_image(
            {
                "op": "dxgi_grab",
                "region": list(region) if region is not None else None,
                "out_path": str(out_path),
                "fresh": bool(fresh),
            },
            timeout_sec=timeout_sec,
            shm_min_bytes=needed_bytes,
        )
        if err:
            return None, err
        if not resp or not resp.get("ok"):
            return None, str((resp or {}).get("reason") or "dxgi_failed")
        reused_flag = bool(resp.get("reused_unchanged", False))
        cache_age_ms = float(resp.get("cache_age_ms", 0.0) or 0.0)
        if shm_img is not None:
            shm_img.info["dxgi_reused_unchanged"] = reused_flag
            shm_img.info["dxgi_cache_age_ms"] = cache_age_ms
            return shm_img, ""
        if not out_path.exists():
            return None, "dxgi_missing_output"
        with Image.open(out_path) as opened:
            opened.load()
            rgb = opened.convert("RGB")
            rgb.info["dxgi_reused_unchanged"] = reused_flag
            rgb.info["dxgi_cache_age_ms"] = cache_age_ms
            return rgb, ""
    except Exception as exc:
        return None, f"{type(exc).__name__}:{exc}"
    finally:
        try:
            out_path.unlink(missing_ok=True)
        except Exception:
            pass
