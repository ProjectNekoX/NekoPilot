"""Abstract FrameCapture base class with rolling FPS/latency telemetry (G1)."""

from __future__ import annotations

import threading
import time
from abc import ABC, abstractmethod
from collections import deque
from typing import Any

from nekopilot.modules.game.capture.models import CapturedFrame, CaptureMetrics
from nekopilot.security.gui_guard import WindowInfo


class FrameCapture(ABC):
    """Unified game frame capture interface implemented by Window, MSS, DXGI, and Replay backends."""

    backend_name: str = "base"

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._target_window: WindowInfo | None = None
        self._initialized: bool = False
        self._frame_seq: int = 0
        self._dropped: int = 0
        self._latencies_ms: deque[float] = deque(maxlen=60)
        self._timestamps: deque[float] = deque(maxlen=60)

    @property
    def target_window(self) -> WindowInfo | None:
        with self._lock:
            return self._target_window

    @abstractmethod
    def initialize(self, target_window: WindowInfo | None = None) -> None:
        """Bind capture backend to a target window (or offline replay source)."""

    @abstractmethod
    def capture(self) -> CapturedFrame:
        """Capture and return a single frame with timing telemetry."""

    def release(self) -> None:
        """Release any underlying OS/capture handles safely."""
        with self._lock:
            self._initialized = False

    def _next_frame_id(self) -> int:
        with self._lock:
            self._frame_seq += 1
            return self._frame_seq

    def _record_frame_stats(self, capture_ms: float, ts: float | None = None) -> None:
        now = ts if ts is not None else time.monotonic()
        with self._lock:
            self._latencies_ms.append(max(0.0, float(capture_ms)))
            self._timestamps.append(now)

    def _record_drop(self) -> None:
        with self._lock:
            self._dropped += 1

    def get_metrics(self) -> CaptureMetrics:
        with self._lock:
            n = self._frame_seq
            avg_ms = (
                sum(self._latencies_ms) / len(self._latencies_ms)
                if self._latencies_ms
                else 0.0
            )
            last_ms = self._latencies_ms[-1] if self._latencies_ms else 0.0
            fps = 0.0
            if len(self._timestamps) >= 2:
                span = self._timestamps[-1] - self._timestamps[0]
                if span > 1e-4:
                    fps = (len(self._timestamps) - 1) / span
            elif avg_ms > 0.0:
                fps = min(240.0, 1000.0 / avg_ms)
            wid = self._target_window.hwnd if self._target_window is not None else 0
            return CaptureMetrics(
                backend=self.backend_name,
                window_id=wid,
                initialized=self._initialized,
                frames_captured=n,
                dropped_frames=self._dropped,
                last_frame_id=n,
                last_capture_ms=round(last_ms, 2),
                avg_capture_ms=round(avg_ms, 2),
                estimated_fps=round(fps, 1),
            )
