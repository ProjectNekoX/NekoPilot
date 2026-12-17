"""Pydantic data models for M2 deterministic automation tasks, steps, and workflow templates."""

from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

TaskStatus = Literal[
    "CREATED",
    "PLANNING",
    "READY",
    "RUNNING",
    "WAITING",
    "VERIFYING",
    "RECOVERING",
    "COMPLETED",
    "FAILED",
    "CANCELLED",
]

TaskType = Literal[
    "GUI_WORKFLOW",
    "GAME_AUTOMATION",
    "BROWSER_AUTOMATION",
]

StepStatus = Literal[
    "PENDING",
    "RUNNING",
    "COMPLETED",
    "FAILED",
    "SKIPPED",
    "NEEDS_CONFIRMATION",
    "CANCELLED",
]

TERMINAL_TASK_STATUSES: frozenset[str] = frozenset({"COMPLETED", "FAILED", "CANCELLED"})


def utc_iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class WorkflowStep(BaseModel):
    """Single checkpointed step inside a workflow task."""

    step_id: str = Field(default_factory=lambda: f"step-{uuid.uuid4().hex[:8]}")
    name: str = ""
    action: str = Field(..., min_length=1)
    params: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str = ""
    irreversible: bool = False
    risk_level: str = "LOW"
    confirmation_reason: str = ""
    max_retries: int = Field(default=0, ge=0, le=5)
    timeout_sec: float = Field(default=30.0, ge=0.5, le=300.0)
    verify: dict[str, Any] = Field(default_factory=dict)

    status: StepStatus = "PENDING"
    attempts: int = 0
    result: dict[str, Any] | None = None
    verification: dict[str, Any] | None = None
    error: str = ""
    started_at: str | None = None
    finished_at: str | None = None

    def normalized_label(self, index: int) -> str:
        return self.name.strip() or f"{self.action}#{index + 1}"


class WorkflowTask(BaseModel):
    """Persistent workflow task state machine record."""

    task_id: str = Field(default_factory=lambda: f"task-{uuid.uuid4().hex[:10]}")
    name: str = "Untitled Automation Task"
    task_type: TaskType = "GUI_WORKFLOW"
    status: TaskStatus = "CREATED"
    progress: float = Field(default=0.0, ge=0.0, le=1.0)
    message: str = "Task created"
    current_step_index: int = Field(default=0, ge=0)
    steps: list[WorkflowStep] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    error: str = ""
    deadline_at: float | None = None
    deadline_duration_sec: float | None = None
    created_at: str = Field(default_factory=utc_iso_now)
    updated_at: str = Field(default_factory=utc_iso_now)

    def recompute_progress(self) -> float:
        if not self.steps:
            self.progress = 1.0 if self.status == "COMPLETED" else 0.0
            return self.progress
        done = sum(1 for s in self.steps if s.status in ("COMPLETED", "SKIPPED"))
        self.progress = round(min(1.0, max(0.0, done / float(len(self.steps)))), 4)
        return self.progress

    def touch(self, message: str | None = None) -> None:
        if message is not None:
            self.message = message
        self.updated_at = utc_iso_now()

    def is_expired(self) -> bool:
        return self.deadline_at is not None and time.time() >= self.deadline_at

    def to_api_dict(self, *, include_steps: bool = True) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "task_id": self.task_id,
            "name": self.name,
            "task_type": self.task_type,
            "status": self.status,
            "progress": self.progress,
            "message": self.message,
            "current_step_index": self.current_step_index,
            "step_count": len(self.steps),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
        if self.error:
            payload["error"] = self.error
        if self.metadata:
            payload["metadata"] = dict(self.metadata)
        if include_steps:
            payload["steps"] = [s.model_dump() for s in self.steps]
        return payload


class WorkflowTemplate(BaseModel):
    """Named reusable workflow definition."""

    workflow_id: str
    name: str
    description: str
    task_type: TaskType = "GUI_WORKFLOW"
    param_schema: dict[str, str] = Field(default_factory=dict)
