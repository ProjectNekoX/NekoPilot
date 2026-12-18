"""Concrete G1 FrameCapture backends: Window (PrintWindow/DWM), MSS, optional DXGI, and Replay."""

from __future__ import annotations

import importlib.util
import time
from pathlib import Path
from typing import Any, Callable, Sequence

from PIL import Image

from nekopilot.modules import gui_capture
from nekopilot.modules.game.addons import is_addon_enabled
from nekopilot.modules.game.capture.base import FrameCapture
from nekopilot.modules.game.capture.models import CaptureBackendKind, CapturedFrame, FrameKind
from nekopilot.security.gui_guard import GuiGuard, WindowInfo, get_virtual_screen_bounds

_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".bmp", ".webp"})
_MIN_VALID_FRAME_WIDTH = 160
_MIN_VALID_FRAME_HEIGHT = 90
_DWM_MINIMIZED_COORD_THRESHOLD = -10_000


def validate_window_geometry(win: WindowInfo) -> tuple[bool, str]:
    """Verify a target desktop/game window is not minimized, collapsed, or at DWM off-screen sentinel coords."""
    if win.is_minimized:
        return False, "window_minimized"
    if win.left <= _DWM_MINIMIZED_COORD_THRESHOLD or win.top <= _DWM_MINIMIZED_COORD_THRESHOLD:
        return False, f"dwm_offscreen_bounds({win.left},{win.top})"
    if win.width < _MIN_VALID_FRAME_WIDTH or win.height < _MIN_VALID_FRAME_HEIGHT:
        return False, f"window_too_small({win.width}x{win.height})"
    return True, ""


def classify_captured_frame(
    pil_img: Any,
    expected_window: WindowInfo | None = None,
    *,
    min_width: int = _MIN_VALID_FRAME_WIDTH,
    min_height: int = _MIN_VALID_FRAME_HEIGHT,
) -> tuple[bool, FrameKind, str]:
    """Classify a captured PIL image into ('normal' | 'black_transition' | 'invalid').

    Valid-geometry all-black frames (e.g. game loading or scene fade transitions) are preserved as
    'black_transition' rather than rejected as capture errors, while empty/tiny/mismatched frames
    are strictly marked 'invalid'.
    """
    if pil_img is None:
        return False, "invalid", "empty_image"
    w = int(getattr(pil_img, "width", 0) or 0)
    h = int(getattr(pil_img, "height", 0) or 0)
    if w < min_width or h < min_height:
        return False, "invalid", f"frame_too_small({w}x{h})"
    if expected_window is not None and expected_window.width >= min_width and expected_window.height >= min_height:
        if w < int(expected_window.width * 0.4) or h < int(expected_window.height * 0.4):
            return (
                False,
                "invalid",
                f"frame_size_mismatch(got={w}x{h}, expected={expected_window.width}x{expected_window.height})",
            )
    try:
        extrema = pil_img.convert("RGB").getextrema()
        if all(hi <= 4 for _, hi in extrema):
            return True, "black_transition", "black_transition_frame"
    except Exception:
        pass
    return True, "normal", ""


def validate_captured_frame(
    pil_img: Any,
    expected_window: WindowInfo | None = None,
    *,
    min_width: int = _MIN_VALID_FRAME_WIDTH,
    min_height: int = _MIN_VALID_FRAME_HEIGHT,
) -> tuple[bool, str]:
    """Validate captured PIL image dimensions and window ratio consistency."""
    valid_ok, frame_kind, reason = classify_captured_frame(
        pil_img,
        expected_window,
        min_width=min_width,
        min_height=min_height,
    )
    if not valid_ok:
        return False, reason
    return True, (reason if frame_kind == "black_transition" else "")


def available_capture_backends(config: Any | None = None) -> dict[str, bool]:
    """Probe which frame capture backends are installed and enabled in the current Python runtime."""
    return {
        "window": True,
        "mss": importlib.util.find_spec("mss") is not None,
        "dxgi": is_addon_enabled("dxgi", config=config)
        and importlib.util.find_spec("dxcam") is not None
        and importlib.util.find_spec("numpy") is not None,
        "replay": True,
    }


def list_game_windows(
    runtime: Any,
    *,
    query: str = "",
    include_untitled: bool = False,
) -> list[dict[str, Any]]:
    """List sandbox-allowed desktop windows annotated for Game Automation capture."""
    guard = GuiGuard(runtime.config)
    q_low = (query or "").strip().lower()
    windows = guard.list_allowed_windows(include_untitled=include_untitled)
    out: list[dict[str, Any]] = []
    for w in windows:
        if q_low and q_low not in w.title.lower() and q_low not in w.process_name.lower():
            continue
        aspect = round(w.width / float(max(1, w.height)), 3)
        is_large = w.width >= 640 and w.height >= 360
        row = w.to_dict()
        row["aspect_ratio"] = aspect
        row["is_large_canvas"] = is_large
        row["recommended_backend"] = "mss" if (w.is_foreground and available_capture_backends()["mss"]) else "window"
        out.append(row)
    return out


class WindowFrameCapture(FrameCapture):
    """Captures a specific desktop/game window via PrintWindow/DWM background-friendly grab."""

    backend_name = "window"

    def __init__(
        self,
        *,
        prefer_background: bool = True,
        grab_fn: Callable[..., tuple[Any, str, bool]] | None = None,
    ) -> None:
        super().__init__()
        self.prefer_background = bool(prefer_background)
        self._grab_fn = grab_fn or gui_capture._grab_window_pil

    def initialize(self, target_window: WindowInfo | None = None) -> None:
        if target_window is None:
            raise ValueError("WindowFrameCapture requires a target_window.")
        with self._lock:
            self._target_window = target_window
            self._initialized = True

    def capture(self) -> CapturedFrame:
        win = self.target_window
        if win is None or not self._initialized:
            raise RuntimeError("WindowFrameCapture is not initialized.")
        geo_ok, geo_reason = validate_window_geometry(win)
        if not geo_ok:
            self._record_drop()
            raise RuntimeError(f"Cannot capture invalid/minimized window hwnd={win.hwnd}: {geo_reason}")

        t0 = time.monotonic()
        try:
            pil_img, method, _ = self._grab_fn(win, prefer_background=self.prefer_background)
            if pil_img is None:
                raise RuntimeError(f"Window capture returned empty image for hwnd={win.hwnd}.")
            valid_ok, frame_kind, note_reason = classify_captured_frame(pil_img, win)
            if not valid_ok:
                raise RuntimeError(f"Window capture produced invalid frame for hwnd={win.hwnd}: {note_reason}")
            elapsed_ms = (time.monotonic() - t0) * 1000.0
            ts = time.time()
            fid = self._next_frame_id()
            self._record_frame_stats(elapsed_ms)
            return CapturedFrame(
                frame_id=fid,
                timestamp=ts,
                window_id=win.hwnd,
                width=int(pil_img.width),
                height=int(pil_img.height),
                capture_ms=elapsed_ms,
                backend=f"window:{method or 'grab'}",
                image=pil_img,
                source_bounds={"left": win.left, "top": win.top, "width": win.width, "height": win.height},
                source_label=win.title,
                valid=True,
                frame_kind=frame_kind,
                invalid_reason="",
            )
        except Exception:
            self._record_drop()
            raise


class MssFrameCapture(FrameCapture):
    """Low-latency desktop region capture using MSS cropped to target window bounds."""

    backend_name = "mss"

    def __init__(
        self,
        *,
        fallback_window_capture: WindowFrameCapture | None = None,
    ) -> None:
        super().__init__()
        self._sct: Any = None
        self._fallback = fallback_window_capture or WindowFrameCapture(prefer_background=True)

    def initialize(self, target_window: WindowInfo | None = None) -> None:
        if target_window is None:
            raise ValueError("MssFrameCapture requires a target_window.")
        with self._lock:
            self._target_window = target_window
            self._fallback.initialize(target_window)
            self._initialized = True

    def capture(self) -> CapturedFrame:
        win = self.target_window
        if win is None or not self._initialized:
            raise RuntimeError("MssFrameCapture is not initialized.")
        geo_ok, geo_reason = validate_window_geometry(win)
        if not geo_ok:
            self._record_drop()
            raise RuntimeError(f"Cannot capture invalid/minimized window hwnd={win.hwnd}: {geo_reason}")

        t0 = time.monotonic()
        try:
            import mss  # type: ignore

            # Clamp target rect safely against virtual desktop bounds (handles maximized -8px DWM borders cleanly)
            v_left, v_top, v_width, v_height = get_virtual_screen_bounds()
            v_right = v_left + v_width
            v_bottom = v_top + v_height
            c_left = max(v_left, int(win.left))
            c_top = max(v_top, int(win.top))
            c_right = min(v_right, int(win.left + win.width))
            c_bottom = min(v_bottom, int(win.top + win.height))
            c_width = c_right - c_left
            c_height = c_bottom - c_top
            if c_width < _MIN_VALID_FRAME_WIDTH or c_height < _MIN_VALID_FRAME_HEIGHT:
                raise RuntimeError(f"Clamped MSS capture region too small ({c_width}x{c_height}).")

            with mss.mss() as sct:
                region = {
                    "left": c_left,
                    "top": c_top,
                    "width": c_width,
                    "height": c_height,
                }
                raw = sct.grab(region)
                pil_img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

            valid_ok, frame_kind, note_reason = classify_captured_frame(pil_img, win)
            if not valid_ok:
                raise RuntimeError(f"MSS captured invalid frame: {note_reason}")

            elapsed_ms = (time.monotonic() - t0) * 1000.0
            ts = time.time()
            fid = self._next_frame_id()
            self._record_frame_stats(elapsed_ms)
            return CapturedFrame(
                frame_id=fid,
                timestamp=ts,
                window_id=win.hwnd,
                width=int(pil_img.width),
                height=int(pil_img.height),
                capture_ms=elapsed_ms,
                backend="mss",
                image=pil_img,
                source_bounds={"left": c_left, "top": c_top, "width": c_width, "height": c_height},
                source_label=win.title,
                valid=True,
                frame_kind=frame_kind,
                invalid_reason="",
            )
        except Exception:
            # Automatic fallback to PrintWindow/DWM window capture (which also validates frame)
            frame = self._fallback.capture()
            frame.backend = f"mss_fallback:{frame.backend}"
            self._record_frame_stats(frame.capture_ms)
            self._next_frame_id()
            return frame

    def release(self) -> None:
        super().release()
        self._fallback.release()


class DxgiFrameCapture(FrameCapture):
    """High-FPS DXGI desktop duplication capture via isolated dxcam worker, gracefully falling back to MSS/Window."""

    backend_name = "dxgi"

    def __init__(
        self,
        *,
        timeout_sec: float = 2.0,
        dxgi_grab_fn: Callable[..., tuple[Any | None, str]] | None = None,
    ) -> None:
        super().__init__()
        self._timeout_sec = max(0.3, float(timeout_sec))
        self._dxgi_grab_fn = dxgi_grab_fn
        self._dxgi_ready = False
        self._delegate: FrameCapture | None = None

    def _ensure_fallback(self, target_window: WindowInfo) -> FrameCapture:
        if self._delegate is None:
            avail = available_capture_backends()
            if avail["mss"]:
                self._delegate = MssFrameCapture()
            else:
                self._delegate = WindowFrameCapture()
            self._delegate.initialize(target_window)
        return self._delegate

    def initialize(self, target_window: WindowInfo | None = None) -> None:
        if target_window is None:
            raise ValueError("DxgiFrameCapture requires a target_window.")
        with self._lock:
            self._target_window = target_window
            self._delegate = None
            dxgi_avail = (
                is_addon_enabled("dxgi")
                and importlib.util.find_spec("dxcam") is not None
                and importlib.util.find_spec("numpy") is not None
            )
            if self._dxgi_grab_fn is not None or dxgi_avail:
                self._dxgi_ready = True
                self.backend_name = "dxgi"
            else:
                self._dxgi_ready = False
                fb = self._ensure_fallback(target_window)
                self.backend_name = f"dxgi_fallback:{fb.backend_name}"
            self._initialized = True

    def capture(self) -> CapturedFrame:
        win = self.target_window
        if win is None or not self._initialized:
            raise RuntimeError("DxgiFrameCapture is not initialized.")
        geo_ok, geo_reason = validate_window_geometry(win)
        if not geo_ok:
            self._record_drop()
            raise RuntimeError(f"Cannot capture invalid/minimized window hwnd={win.hwnd}: {geo_reason}")

        if not self._dxgi_ready:
            fb = self._ensure_fallback(win)
            frame = fb.capture()
            frame.backend = f"dxgi_fallback:{frame.backend}"
            self._record_frame_stats(frame.capture_ms)
            self._next_frame_id()
            return frame

        t0 = time.monotonic()
        v_left, v_top, v_width, v_height = get_virtual_screen_bounds()
        c_left = max(0, max(v_left, int(win.left)))
        c_top = max(0, max(v_top, int(win.top)))
        c_right = min(v_left + v_width, int(win.left + win.width))
        c_bottom = min(v_top + v_height, int(win.top + win.height))
        region = (c_left, c_top, c_right, c_bottom) if (c_right - c_left >= _MIN_VALID_FRAME_WIDTH and c_bottom - c_top >= _MIN_VALID_FRAME_HEIGHT) else None

        grab_fn = self._dxgi_grab_fn
        if grab_fn is None:
            from nekopilot.modules.game.capture.safe_capture import safe_dxgi_grab

            grab_fn = safe_dxgi_grab

        pil_img: Any = None
        err = ""
        if region is not None:
            pil_img, err = grab_fn(region=region, timeout_sec=self._timeout_sec)
        else:
            err = "region_outside_primary_monitor"

        if pil_img is not None:
            valid_ok, frame_kind, note_reason = classify_captured_frame(pil_img, win)
            if valid_ok:
                elapsed_ms = (time.monotonic() - t0) * 1000.0
                fid = self._next_frame_id()
                self._record_frame_stats(elapsed_ms)
                return CapturedFrame(
                    frame_id=fid,
                    timestamp=time.time(),
                    window_id=win.hwnd,
                    width=int(pil_img.width),
                    height=int(pil_img.height),
                    capture_ms=elapsed_ms,
                    backend="dxgi",
                    image=pil_img,
                    source_bounds={
                        "left": region[0] if region else win.left,
                        "top": region[1] if region else win.top,
                        "width": int(pil_img.width),
                        "height": int(pil_img.height),
                    },
                    source_label=win.title,
                    valid=True,
                    frame_kind=frame_kind,
                    invalid_reason="",
                )
            err = note_reason or "invalid_dxgi_frame"

        # Graceful degradation to MSS / Window whenever DXGI times out, crashes, or returns no_new_frame
        fb = self._ensure_fallback(win)
        frame = fb.capture()
        frame.backend = f"dxgi_fallback:{frame.backend}"
        self._record_frame_stats(frame.capture_ms)
        self._next_frame_id()
        return frame

    def release(self) -> None:
        super().release()
        if self._delegate is not None:
            self._delegate.release()
            self._delegate = None


class ReplayFrameCapture(FrameCapture):
    """Deterministic offline frame replay capture from in-memory PIL images or a directory of image files."""

    backend_name = "replay"

    def __init__(
        self,
        *,
        frames: Sequence[Any] | None = None,
        replay_dir: str | Path | None = None,
        loop: bool = True,
    ) -> None:
        super().__init__()
        self._in_memory_frames: list[Any] = list(frames or [])
        self._replay_dir = Path(replay_dir) if replay_dir is not None else None
        self._loop = bool(loop)
        self._paths: list[Path] = []
        self._cursor: int = 0

    def initialize(self, target_window: WindowInfo | None = None) -> None:
        with self._lock:
            self._target_window = target_window
            self._cursor = 0
            if not self._in_memory_frames and self._replay_dir is not None:
                if not self._replay_dir.exists() or not self._replay_dir.is_dir():
                    raise FileNotFoundError(f"Replay directory not found: {self._replay_dir}")
                self._paths = sorted(
                    p for p in self._replay_dir.iterdir() if p.is_file() and p.suffix.lower() in _IMAGE_EXTS
                )
                if not self._paths:
                    raise ValueError(f"Replay directory contains no image files: {self._replay_dir}")
            elif not self._in_memory_frames:
                raise ValueError("ReplayFrameCapture requires either 'frames' or 'replay_dir'.")
            self._initialized = True

    @property
    def total_frames(self) -> int:
        return len(self._in_memory_frames) if self._in_memory_frames else len(self._paths)

    def capture(self) -> CapturedFrame:
        with self._lock:
            if not self._initialized:
                raise RuntimeError("ReplayFrameCapture is not initialized.")
            total = self.total_frames
            if total <= 0:
                raise RuntimeError("ReplayFrameCapture has no frames.")
            if self._cursor >= total:
                if self._loop:
                    self._cursor = 0
                else:
                    raise StopIteration("ReplayFrameCapture reached end of frame sequence.")
            idx = self._cursor
            self._cursor += 1

        t0 = time.monotonic()
        if self._in_memory_frames:
            img = self._in_memory_frames[idx].copy()
            label = f"memory_frame_{idx}"
        else:
            p = self._paths[idx]
            with Image.open(p) as opened:
                img = opened.convert("RGB")
            label = p.name

        elapsed_ms = (time.monotonic() - t0) * 1000.0
        fid = self._next_frame_id()
        self._record_frame_stats(elapsed_ms)
        win = self.target_window
        wid = win.hwnd if win is not None else 0
        bounds = (
            {"left": win.left, "top": win.top, "width": win.width, "height": win.height}
            if win is not None
            else {"left": 0, "top": 0, "width": img.width, "height": img.height}
        )
        return CapturedFrame(
            frame_id=fid,
            timestamp=time.time(),
            window_id=wid,
            width=int(img.width),
            height=int(img.height),
            capture_ms=elapsed_ms,
            backend="replay",
            image=img,
            source_bounds=bounds,
            source_label=label,
        )


def create_frame_capture(
    backend: CaptureBackendKind = "auto",
    *,
    prefer_background: bool = True,
    replay_frames: Sequence[Any] | None = None,
    replay_dir: str | Path | None = None,
    loop_replay: bool = True,
    grab_fn: Callable[..., tuple[Any, str, bool]] | None = None,
) -> FrameCapture:
    """Factory creating the requested (or best available) FrameCapture implementation."""
    b = (backend or "auto").strip().lower()
    if b == "replay" or replay_frames is not None or replay_dir is not None:
        return ReplayFrameCapture(frames=replay_frames, replay_dir=replay_dir, loop=loop_replay)
    if b == "dxgi":
        return DxgiFrameCapture()
    if b == "mss":
        return MssFrameCapture(fallback_window_capture=WindowFrameCapture(prefer_background=prefer_background, grab_fn=grab_fn))
    if b == "window":
        return WindowFrameCapture(prefer_background=prefer_background, grab_fn=grab_fn)

    # "auto": prefer WindowFrameCapture for safe background-capable capture (works even when occluded/3D),
    # or MSS when explicitly requested for high-FPS foreground polling.
    if prefer_background:
        return WindowFrameCapture(prefer_background=True, grab_fn=grab_fn)
    avail = available_capture_backends()
    if avail["dxgi"]:
        return DxgiFrameCapture()
    if avail["mss"]:
        return MssFrameCapture(fallback_window_capture=WindowFrameCapture(prefer_background=False, grab_fn=grab_fn))
    return WindowFrameCapture(prefer_background=False, grab_fn=grab_fn)
