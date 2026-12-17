"""Concrete G1 FrameCapture backends: Window (PrintWindow/DWM), MSS, optional DXGI, and Replay."""

from __future__ import annotations

import importlib.util
import time
from pathlib import Path
from typing import Any, Callable, Sequence

from PIL import Image

from nekopilot.modules import gui_capture
from nekopilot.modules.game.capture.base import FrameCapture
from nekopilot.modules.game.capture.models import CaptureBackendKind, CapturedFrame
from nekopilot.security.gui_guard import GuiGuard, WindowInfo

_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".bmp", ".webp"})


def available_capture_backends() -> dict[str, bool]:
    """Probe which frame capture backends are available in the current Python runtime."""
    return {
        "window": True,
        "mss": importlib.util.find_spec("mss") is not None,
        "dxgi": importlib.util.find_spec("dxcam") is not None,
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
        t0 = time.monotonic()
        try:
            pil_img, method, _ = self._grab_fn(win, prefer_background=self.prefer_background)
            if pil_img is None:
                self._record_drop()
                raise RuntimeError(f"Window capture returned empty image for hwnd={win.hwnd}.")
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
        if win.width <= 0 or win.height <= 0 or win.is_minimized:
            return self._fallback.capture()

        t0 = time.monotonic()
        try:
            import mss  # type: ignore

            with mss.mss() as sct:
                region = {
                    "left": int(win.left),
                    "top": int(win.top),
                    "width": int(win.width),
                    "height": int(win.height),
                }
                raw = sct.grab(region)
                pil_img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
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
                source_bounds={"left": win.left, "top": win.top, "width": win.width, "height": win.height},
                source_label=win.title,
            )
        except Exception:
            # Automatic fallback to PrintWindow/DWM window capture
            frame = self._fallback.capture()
            frame.backend = f"mss_fallback:{frame.backend}"
            self._record_frame_stats(frame.capture_ms)
            self._next_frame_id()
            return frame

    def release(self) -> None:
        super().release()
        self._fallback.release()


class DxgiFrameCapture(FrameCapture):
    """High-FPS DXGI desktop duplication capture via optional dxcam, gracefully falling back to MSS/Window."""

    backend_name = "dxgi"

    def __init__(self) -> None:
        super().__init__()
        self._camera: Any = None
        self._delegate: FrameCapture | None = None

    def initialize(self, target_window: WindowInfo | None = None) -> None:
        if target_window is None:
            raise ValueError("DxgiFrameCapture requires a target_window.")
        with self._lock:
            self._target_window = target_window
            self._camera = None
            self._delegate = None
            try:
                import dxcam  # type: ignore

                self._camera = dxcam.create(output_color="RGB")
                if self._camera is None:
                    raise RuntimeError("dxcam.create returned None")
                self.backend_name = "dxgi"
            except Exception:
                # Graceful degradation to MSS or Window capture when dxcam is absent/unavailable
                avail = available_capture_backends()
                if avail["mss"]:
                    self._delegate = MssFrameCapture()
                    self.backend_name = "dxgi_fallback:mss"
                else:
                    self._delegate = WindowFrameCapture()
                    self.backend_name = "dxgi_fallback:window"
                self._delegate.initialize(target_window)
            self._initialized = True

    def capture(self) -> CapturedFrame:
        win = self.target_window
        if win is None or not self._initialized:
            raise RuntimeError("DxgiFrameCapture is not initialized.")
        if self._delegate is not None:
            frame = self._delegate.capture()
            frame.backend = self.backend_name
            self._record_frame_stats(frame.capture_ms)
            self._next_frame_id()
            return frame

        t0 = time.monotonic()
        region = (
            max(0, int(win.left)),
            max(0, int(win.top)),
            max(1, int(win.left + win.width)),
            max(1, int(win.top + win.height)),
        )
        arr = self._camera.grab(region=region)
        if arr is None:
            self._record_drop()
            raise RuntimeError("DXGI grab returned None (no new frame available).")
        pil_img = Image.fromarray(arr)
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
            source_bounds={"left": win.left, "top": win.top, "width": win.width, "height": win.height},
            source_label=win.title,
        )

    def release(self) -> None:
        super().release()
        if self._delegate is not None:
            self._delegate.release()
            self._delegate = None
        if self._camera is not None:
            try:
                self._camera.release()
            except Exception:
                pass
            self._camera = None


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
