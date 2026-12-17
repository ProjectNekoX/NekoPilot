"""GUI Recovery package (M1.4)."""

from nekopilot.modules.agent.recovery.dialog_detector import (
    classify_dialog_window,
    detect_unexpected_dialog,
)
from nekopilot.modules.agent.recovery.models import (
    DialogInfo,
    FailureKind,
    RecoveryAction,
    RecoveryDecision,
)
from nekopilot.modules.agent.recovery.policy import RecoveryPolicy

__all__ = [
    "DialogInfo",
    "FailureKind",
    "RecoveryAction",
    "RecoveryDecision",
    "RecoveryPolicy",
    "classify_dialog_window",
    "detect_unexpected_dialog",
]
