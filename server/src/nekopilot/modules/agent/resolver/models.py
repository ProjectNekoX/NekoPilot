"""Unified UIElement and GUI Resolver output data models (M1.2)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

ElementSource = Literal["uia", "ocr", "uia+ocr", "vision", "template"]

ResolveStatus = Literal[
    "RESOLVED",
    "AMBIGUOUS",
    "LOW_CONFIDENCE",
    "NOT_FOUND",
    "WINDOW_MISMATCH",
]


class UIElement(BaseModel):
    """Unified semantic UI element normalized across UIA, WinRT OCR, and Vision Bridge."""

    element_id: str
    ref: str = ""
    name: str = ""
    control_type: str = "Control"
    automation_id: str = ""
    value: str = ""
    bounds: dict[str, int] = Field(default_factory=lambda: {"x": 0, "y": 0, "w": 0, "h": 0})
    rel_x: int = 0
    rel_y: int = 0
    abs_x: int | None = None
    abs_y: int | None = None
    source: ElementSource = "uia"
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)
    enabled: bool = True
    visible: bool = True
    offscreen: bool = False
    editable: bool = False
    clickable: bool = True
    parent_path: str = ""
    window_id: int = 0

    @classmethod
    def from_snapshot_dict(cls, raw: dict[str, Any], *, window_id: int = 0) -> "UIElement":
        src = str(raw.get("source") or "uia").strip().lower()
        if src not in ("uia", "ocr", "uia+ocr", "vision", "template"):
            src = "uia"
        bbox = raw.get("bbox") if isinstance(raw.get("bbox"), dict) else {}
        bounds = {
            "x": int(bbox.get("x") or 0),
            "y": int(bbox.get("y") or 0),
            "w": int(bbox.get("w") or 0),
            "h": int(bbox.get("h") or 0),
        }
        ref = str(raw.get("ref") or "")
        aid = str(raw.get("automation_id") or "")
        rx = int(raw.get("rel_x") or (bounds["x"] + bounds["w"] // 2))
        ry = int(raw.get("rel_y") or (bounds["y"] + bounds["h"] // 2))
        default_conf = 0.92 if src == "uia+ocr" else (0.88 if src == "uia" else (0.78 if src == "ocr" else 0.72))
        eid = ref or aid or f"{src}:{rx},{ry}"
        return cls(
            element_id=eid,
            ref=ref,
            name=str(raw.get("text") or raw.get("name") or ""),
            control_type=str(raw.get("role") or raw.get("control_type") or "Control"),
            automation_id=aid,
            value=str(raw.get("value") or ""),
            bounds=bounds,
            rel_x=rx,
            rel_y=ry,
            source=src,  # type: ignore[arg-type]
            confidence=float(raw.get("confidence", default_conf)),
            enabled=bool(raw.get("enabled", True)),
            visible=bool(raw.get("visible", True)) and not bool(raw.get("offscreen", False)),
            offscreen=bool(raw.get("offscreen", False)),
            editable=bool(raw.get("editable", False)),
            clickable=bool(raw.get("clickable", True)),
            parent_path=str(raw.get("parent_path") or ""),
            window_id=int(window_id or raw.get("window_id") or 0),
        )


class ResolveCandidate(BaseModel):
    """Candidate UIElement annotated with disambiguation score and rationale."""

    element: UIElement
    score: float = Field(ge=0.0, le=1.0)
    reasons: list[str] = Field(default_factory=list)


class ResolveResult(BaseModel):
    """Structured outcome of GUI Resolver target lookup."""

    status: ResolveStatus
    window_id: int = 0
    window_title: str = ""
    process_name: str = ""
    chosen: UIElement | None = None
    confidence: float = 0.0
    candidates: list[ResolveCandidate] = Field(default_factory=list)
    used_sources: list[str] = Field(default_factory=list)
    snapshot_age_ms: float = 0.0
    reason: str = ""
    needs_confirmation: bool = False
