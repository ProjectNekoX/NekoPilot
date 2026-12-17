"""Agent task execution context: active window tracking, budget enforcement, and cross-step variables."""

from __future__ import annotations

import time
from typing import Any

from pydantic import BaseModel, Field

from nekopilot.security.automation.safety_policy import ExecutionBudget


class BudgetExceededError(RuntimeError):
    """Raised when an Agent task exhausts its bounded recovery, replan, vision, or time budget."""

    def __init__(self, kind: str, message: str) -> None:
        self.kind = kind
        super().__init__(message)


class AgentTaskContext(BaseModel):
    """Mutable per-task runtime context persisted inside WorkflowTask.metadata['agent_context']."""

    task_id: str
    goal: str = ""
    plan_id: str = ""
    plan_version: int = 1
    active_window_id: int = 0
    active_window_title: str = ""
    active_process_name: str = ""
    budget: ExecutionBudget = Field(default_factory=ExecutionBudget)
    total_recoveries: int = 0
    step_recoveries: dict[str, int] = Field(default_factory=dict)
    replan_count: int = 0
    vision_calls: int = 0
    variables: dict[str, Any] = Field(default_factory=dict)
    started_at: float = Field(default_factory=time.time)

    def can_recover(self, step_id: str) -> bool:
        if self.total_recoveries >= self.budget.max_total_recoveries:
            return False
        if self.step_recoveries.get(step_id, 0) >= self.budget.max_recoveries_per_step:
            return False
        return not self.is_time_exceeded()

    def consume_recovery(self, step_id: str) -> int:
        if not self.can_recover(step_id):
            raise BudgetExceededError(
                "recovery_budget",
                f"Recovery budget exceeded (total={self.total_recoveries}/{self.budget.max_total_recoveries}, "
                f"step={self.step_recoveries.get(step_id, 0)}/{self.budget.max_recoveries_per_step}).",
            )
        self.total_recoveries += 1
        cur = self.step_recoveries.get(step_id, 0) + 1
        self.step_recoveries[step_id] = cur
        return cur

    def can_replan(self) -> bool:
        return self.replan_count < self.budget.max_replans and not self.is_time_exceeded()

    def consume_replan(self) -> int:
        if not self.can_replan():
            raise BudgetExceededError(
                "replan_budget",
                f"Replan budget exceeded ({self.replan_count}/{self.budget.max_replans}).",
            )
        self.replan_count += 1
        return self.replan_count

    def can_call_vision(self) -> bool:
        return self.vision_calls < self.budget.max_vision_calls

    def consume_vision(self) -> int:
        if not self.can_call_vision():
            raise BudgetExceededError(
                "vision_budget",
                f"Vision fallback budget exceeded ({self.vision_calls}/{self.budget.max_vision_calls}).",
            )
        self.vision_calls += 1
        return self.vision_calls

    def is_time_exceeded(self) -> bool:
        return (time.time() - self.started_at) >= float(self.budget.max_duration_sec)

    def remaining_sec(self) -> float:
        return max(0.0, float(self.budget.max_duration_sec) - (time.time() - self.started_at))

    def update_window(self, window_dict: dict[str, Any] | None) -> None:
        if not isinstance(window_dict, dict):
            return
        wid = int(window_dict.get("window_id") or 0)
        if wid > 0:
            self.active_window_id = wid
        if window_dict.get("title"):
            self.active_window_title = str(window_dict["title"])
        if window_dict.get("process_name"):
            self.active_process_name = str(window_dict["process_name"])
