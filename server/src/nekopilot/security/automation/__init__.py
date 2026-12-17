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

__all__ = [
    "AutomationExecutionGuard",
    "CancellationManager",
    "CancellationToken",
    "DesktopInputLock",
    "InputStateTracker",
    "TaskCancelledError",
]
