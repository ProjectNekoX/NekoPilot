"""Data models for Game Automation G1 Frame Capture."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field

CaptureBackendKind = Literal["auto", "window", "mss", "dxgi", "replay"]
FrameKind = Literal["normal", "black_transition", "invalid"]


@dataclass
class CapturedFrame:
    """Single captured game frame carrying PIL Image plus timing, validity, and window geometry metadata."""

    frame_id: int
    timestamp: float
    window_id: int
    width: int
    height: int
    capture_ms: float
    backend: str
    image: Any
    source_bounds: dict[str, int] = field(default_factory=dict)
    source_label: str = ""
    backend_frame_id: int = 0
    valid: bool = True
    frame_kind: FrameKind = "normal"
    invalid_reason: str = ""

    def to_metadata_dict(self) -> dict[str, Any]:
        return {
            "frame_id": self.frame_id,
            "backend_frame_id": self.backend_frame_id,
            "timestamp": round(self.timestamp, 4),
            "window_id": self.window_id,
            "width": self.width,
            "height": self.height,
            "capture_ms": round(self.capture_ms, 2),
            "backend": self.backend,
            "source_bounds": dict(self.source_bounds),
            "source_label": self.source_label,
            "valid": self.valid,
            "frame_kind": self.frame_kind,
            "invalid_reason": self.invalid_reason,
        }


class CaptureMetrics(BaseModel):
    """Rolling capture performance metrics (FPS, latency, drop counts)."""

    backend: str = "window"
    window_id: int = 0
    initialized: bool = False
    frames_captured: int = 0
    dropped_frames: int = 0
    last_frame_id: int = 0
    last_capture_ms: float = 0.0
    avg_capture_ms: float = 0.0
    estimated_fps: float = Field(default=0.0, ge=0.0)
    backend_switches: int = 0
