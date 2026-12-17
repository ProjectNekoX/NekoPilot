"""Deterministic bounded RecoveryPolicy for GUI Agent 1.0 (M1.4)."""

from __future__ import annotations

from nekopilot.modules.agent.context import AgentTaskContext
from nekopilot.modules.agent.planner.models import PlanStep
from nekopilot.modules.agent.recovery.models import DialogInfo, FailureKind, RecoveryDecision

_MUTATING_ACTIONS: frozenset[str] = frozenset(
    {
        "click",
        "double_click",
        "right_click",
        "type_text",
        "hotkey",
        "scroll",
        "gui_batch",
        "window_manage",
        "app_launch",
    }
)


class RecoveryPolicy:
    """Maps structured failure kinds + runtime budget into safe, bounded recovery decisions."""

    def decide(
        self,
        failure_kind: FailureKind,
        step: PlanStep,
        context: AgentTaskContext,
        *,
        dialog: DialogInfo | None = None,
        detail: str = "",
    ) -> RecoveryDecision:
        suffix = f" ({detail})" if detail else ""

        # 1. Dirty input state -> immediate release & safe abort
        if failure_kind == "INPUT_STATE_DIRTY":
            return RecoveryDecision(
                action="ABORT_SAFE",
                failure_kind=failure_kind,
                reason=f"Held mouse/keyboard input detected; releasing inputs and aborting safely.{suffix}",
                should_release_inputs=True,
            )

        # 2. Hard security or budget boundaries -> never retry
        if failure_kind in ("SANDBOX_BLOCKED", "BUDGET_EXCEEDED"):
            return RecoveryDecision(
                action="ABORT_SAFE",
                failure_kind=failure_kind,
                reason=f"Execution halted by {failure_kind}.{suffix}",
                should_release_inputs=True,
            )

        # 3. Irreversible, ambiguous, or low-confidence -> human confirmation (never blind retry)
        if failure_kind == "IRREVERSIBLE_BLOCKED":
            return RecoveryDecision(
                action="REQUEST_CONFIRMATION",
                failure_kind=failure_kind,
                reason=f"Step '{step.name or step.action_kind}' requires explicit user confirmation.{suffix}",
            )
        if failure_kind in ("AMBIGUOUS_TARGET", "LOW_CONFIDENCE"):
            return RecoveryDecision(
                action="REQUEST_CONFIRMATION",
                failure_kind=failure_kind,
                reason=f"Target resolution stopped due to {failure_kind}; refusing to guess.{suffix}",
            )

        # 4. Step timeout -> never blindly replay mutating actions
        if failure_kind == "STEP_TIMEOUT":
            if step.irreversible or step.action_kind in _MUTATING_ACTIONS:
                return RecoveryDecision(
                    action="REQUEST_CONFIRMATION",
                    failure_kind=failure_kind,
                    reason=(
                        f"Mutating step '{step.name or step.action_kind}' timed out and may have partially executed; "
                        f"confirm before replaying.{suffix}"
                    ),
                    should_release_inputs=True,
                )
            return RecoveryDecision(
                action="ABORT_SAFE",
                failure_kind=failure_kind,
                reason=f"Step '{step.name or step.action_kind}' timed out.{suffix}",
                should_release_inputs=True,
            )

        # 5. Unexpected dialog
        if failure_kind == "UNEXPECTED_DIALOG":
            if dialog is None or dialog.is_high_risk:
                return RecoveryDecision(
                    action="REQUEST_CONFIRMATION",
                    failure_kind=failure_kind,
                    reason=(
                        f"High-risk or unknown unexpected dialog detected: "
                        f"'{dialog.title if dialog else 'unknown'}'.{suffix}"
                    ),
                    dialog=dialog,
                )
            if context.can_recover(step.step_id):
                return RecoveryDecision(
                    action="HANDLE_DIALOG",
                    failure_kind=failure_kind,
                    reason=f"Dismissing informational dialog '{dialog.title}' within recovery budget.",
                    dialog=dialog,
                )
            return RecoveryDecision(
                action="REQUEST_CONFIRMATION",
                failure_kind=failure_kind,
                reason=f"Recovery budget exhausted while handling dialog '{dialog.title}'.{suffix}",
                dialog=dialog,
            )

        # 6. Window lost or switched
        if failure_kind in ("WINDOW_CHANGED", "WINDOW_NOT_FOUND"):
            if context.can_recover(step.step_id):
                return RecoveryDecision(
                    action="REFOCUS_WINDOW",
                    failure_kind=failure_kind,
                    reason=f"Re-locating and focusing target window after {failure_kind}.{suffix}",
                )
            if not step.irreversible and context.can_replan():
                return RecoveryDecision(
                    action="LOCAL_REPLAN",
                    failure_kind=failure_kind,
                    reason=f"Window recovery budget exhausted; requesting bounded local replan.{suffix}",
                )
            return RecoveryDecision(
                action="ABORT_SAFE",
                failure_kind=failure_kind,
                reason=f"Unable to recover target window after {failure_kind}.{suffix}",
                should_release_inputs=True,
            )

        # 7. Element not found
        if failure_kind == "ELEMENT_NOT_FOUND":
            if not step.irreversible and context.can_recover(step.step_id):
                return RecoveryDecision(
                    action="REFRESH_AND_RETRY",
                    failure_kind=failure_kind,
                    reason=f"Refreshing live perception snapshot and retrying element lookup.{suffix}",
                )
            if not step.irreversible and context.can_replan():
                return RecoveryDecision(
                    action="LOCAL_REPLAN",
                    failure_kind=failure_kind,
                    reason=f"Element lookup retries exhausted; requesting bounded local replan.{suffix}",
                )
            return RecoveryDecision(
                action="ABORT_SAFE",
                failure_kind=failure_kind,
                reason=f"Target element could not be located within recovery/replan budget.{suffix}",
                should_release_inputs=True,
            )

        # 8. Verification failed or state mismatch -> NEVER advance to next step
        if failure_kind in ("VERIFICATION_FAILED", "STATE_MISMATCH"):
            if step.irreversible:
                return RecoveryDecision(
                    action="REQUEST_CONFIRMATION",
                    failure_kind=failure_kind,
                    reason=(
                        f"Irreversible step '{step.name or step.action_kind}' failed post-action verification; "
                        f"human verification required before proceeding.{suffix}"
                    ),
                )
            if context.can_replan():
                return RecoveryDecision(
                    action="LOCAL_REPLAN",
                    failure_kind=failure_kind,
                    reason=(
                        f"Step '{step.name or step.action_kind}' did not meet post-action verification; "
                        f"requesting bounded local replan.{suffix}"
                    ),
                )
            return RecoveryDecision(
                action="ABORT_SAFE",
                failure_kind=failure_kind,
                reason=f"Verification failed and replan budget is exhausted.{suffix}",
                should_release_inputs=True,
            )

        return RecoveryDecision(
            action="ABORT_SAFE",
            failure_kind=failure_kind,
            reason=f"Unhandled failure kind '{failure_kind}'; aborting safely.{suffix}",
            should_release_inputs=True,
        )
