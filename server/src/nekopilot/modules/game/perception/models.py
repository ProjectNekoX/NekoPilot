"""Data models for Game Automation G2 Perception, Vision Bridge, Scene Analysis, and Tracking."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field

DetectionSource = Literal["template", "color", "ocr", "diff", "onnx", "vision", "hud"]

VisionCallStatus = Literal[
    "OK",
    "EMPTY",
    "ERROR",
    "SKIPPED_BUDGET",
    "SKIPPED_COOLDOWN",
    "UNCONFIGURED",
]


class VisionAnalysisResult(BaseModel):
    """Structured outcome of a Vision Bridge request distinguishing OK, EMPTY, ERROR, and budget/cooldown skips."""

    status: VisionCallStatus = "UNCONFIGURED"
    ok: bool = False
    text: str = ""
    structured: dict[str, Any] = Field(default_factory=dict)
    provider: str = ""
    model: str = ""
    error: str = ""
    elapsed_ms: float = 0.0
    cached: bool = False
    cache_age_ms: float = 0.0
    source_window_id: int = 0
    source_frame_id: int = 0
    source_backend_frame_id: int = 0
    source_timestamp: float = 0.0


class Detection(BaseModel):
    """Unified visual detection emitted by Template, Color, OCR, HUD, ONNX, or Vision detectors."""

    detection_id: str = Field(default_factory=lambda: f"det-{uuid.uuid4().hex[:8]}")
    track_id: str = ""
    label: str
    confidence: float = Field(ge=0.0, le=1.0)
    bbox: tuple[int, int, int, int]  # (x, y, w, h) relative to frame
    center: tuple[int, int]
    source: DetectionSource
    timestamp: float = 0.0
    metadata: dict[str, Any] = Field(default_factory=dict)


class ColorTargetSpec(BaseModel):
    """Specification for fast RGB color-region detection (buttons, HUD bars, test markers)."""

    label: str = Field(..., min_length=1)
    rgb: tuple[int, int, int]
    tolerance: int = Field(default=30, ge=0, le=180)
    min_pixels: int = Field(default=30, ge=4, le=100_000)
    roi: tuple[int, int, int, int] | None = None  # (x, y, w, h)


class TemplateTargetSpec(BaseModel):
    """Specification for template-matching target detection."""

    label: str = Field(..., min_length=1)
    image_path: str = ""
    threshold: float = Field(default=0.78, ge=0.3, le=0.99)
    roi: tuple[int, int, int, int] | None = None


class FrameAnalysis(BaseModel):
    """Structured perception result for a single game frame."""

    frame_id: int
    backend_frame_id: int = 0
    window_id: int = 0
    timestamp: float = 0.0
    width: int = 0
    height: int = 0
    frame_valid: bool = True
    frame_kind: Literal["normal", "black_transition", "invalid"] = "normal"
    frame_invalid_reason: str = ""
    motion_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    changed_bbox: tuple[int, int, int, int] | None = None
    detections: list[Detection] = Field(default_factory=list)
    ocr_lines: list[dict[str, Any]] = Field(default_factory=list)
    vision_summary: str = ""
    vision_result: VisionAnalysisResult | None = None
    scene_elements: dict[str, Any] = Field(default_factory=dict)
    elapsed_ms: float = 0.0
    backends_used: list[str] = Field(default_factory=list)
