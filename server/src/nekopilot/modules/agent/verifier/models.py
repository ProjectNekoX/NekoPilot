"""Verification data models for GUI Agent 1.0 (M1.3)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from nekopilot.modules.agent.planner.models import SuccessCondition

VerificationStatus = Literal[
    "SUCCESS",
    "FAILED",
    "UNCERTAIN",
    "NEEDS_CONFIRMATION",
]


class VerificationRequest(BaseModel):
    """Serializable input describing what post-action evidence should be checked."""

    condition: SuccessCondition = Field(default_factory=SuccessCondition)
    action_kind: str = ""
    window_id: int = 0
    window_query: str = ""
    action_result: dict[str, Any] = Field(default_factory=dict)
    target_element: dict[str, Any] | None = None
    started_at: float | None = None


class VerificationResult(BaseModel):
    """Structured four-state verification outcome (never fakes SUCCESS without evidence)."""

    status: VerificationStatus
    condition_kind: str = "none"
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    summary: str = ""
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    elapsed_ms: float = 0.0
    should_retry: bool = False
    sandbox_blocked: bool = False
