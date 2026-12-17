"""Structured failure classification and recovery decision models (M1.4)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

FailureKind = Literal[
    "ELEMENT_NOT_FOUND",
    "AMBIGUOUS_TARGET",
    "LOW_CONFIDENCE",
    "WINDOW_CHANGED",
    "WINDOW_NOT_FOUND",
    "STEP_TIMEOUT",
    "UNEXPECTED_DIALOG",
    "VERIFICATION_FAILED",
    "STATE_MISMATCH",
    "IRREVERSIBLE_BLOCKED",
    "INPUT_STATE_DIRTY",
    "SANDBOX_BLOCKED",
    "BUDGET_EXCEEDED",
]

RecoveryAction = Literal[
    "REFRESH_AND_RETRY",
    "REFOCUS_WINDOW",
    "HANDLE_DIALOG",
    "LOCAL_REPLAN",
    "REQUEST_CONFIRMATION",
    "ABORT_SAFE",
]


class DialogInfo(BaseModel):
    """Information about a detected unexpected popup or modal dialog."""

    window_id: int
    title: str = ""
    process_name: str = ""
    pid: int = 0
    width: int = 0
    height: int = 0
    is_high_risk: bool = True
    risk_reason: str = ""
    suggested_dismiss_labels: list[str] = Field(default_factory=list)


class RecoveryDecision(BaseModel):
    """Deterministic recovery action selected by RecoveryPolicy."""

    action: RecoveryAction
    failure_kind: FailureKind
    reason: str
    should_release_inputs: bool = False
    dialog: DialogInfo | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
