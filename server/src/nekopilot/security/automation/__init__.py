"""Automation safety infrastructure: cancellation tokens, input state tracking, and exclusive desktop input lock."""

from nekopilot.security.automation.cancellation import (
    CancellationManager,
    CancellationToken,
    TaskCancelledError,
)
from nekopilot.security.automation.execution_guard import (
    AutomationExecutionGuard,
    DesktopInputLock,
)
from nekopilot.security.automation.input_state import InputStateTracker
from nekopilot.security.automation.safety_policy import (
    ActionRiskEvaluator,
    ExecutionBudget,
    RiskAssessment,
    RiskLevel,
)

__all__ = [
    "ActionRiskEvaluator",
    "AutomationExecutionGuard",
    "CancellationManager",
    "CancellationToken",
    "DesktopInputLock",
    "ExecutionBudget",
    "InputStateTracker",
    "RiskAssessment",
    "RiskLevel",
    "TaskCancelledError",
]
