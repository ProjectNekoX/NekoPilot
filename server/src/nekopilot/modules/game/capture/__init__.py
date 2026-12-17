"""Game Automation G1 Capture package."""

from nekopilot.modules.game.capture.backends import (
    DxgiFrameCapture,
    MssFrameCapture,
    ReplayFrameCapture,
    WindowFrameCapture,
    available_capture_backends,
    create_frame_capture,
    list_game_windows,
    validate_captured_frame,
    validate_window_geometry,
)
from nekopilot.modules.game.capture.base import FrameCapture
from nekopilot.modules.game.capture.models import (
    CaptureBackendKind,
    CapturedFrame,
    CaptureMetrics,
)

__all__ = [
    "CaptureBackendKind",
    "CapturedFrame",
    "CaptureMetrics",
    "DxgiFrameCapture",
    "FrameCapture",
    "MssFrameCapture",
    "ReplayFrameCapture",
    "WindowFrameCapture",
    "available_capture_backends",
    "create_frame_capture",
    "list_game_windows",
]
