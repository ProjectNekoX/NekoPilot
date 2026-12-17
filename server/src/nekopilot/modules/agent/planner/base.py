"""Abstract Planner interface and strict pre-execution PlanValidator (M1.1)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from nekopilot.modules.agent.context import AgentTaskContext
from nekopilot.modules.agent.planner.models import (
    ALLOWED_PLAN_ACTION_KINDS,
    AgentPlan,
    PlanStep,
    PlanValidationResult,
    SuccessCondition,
)
from nekopilot.security.automation.safety_policy import ActionRiskEvaluator, ExecutionBudget

_TARGET_REQUIRED_ACTIONS: frozenset[str] = frozenset({"click", "double_click", "right_click"})
_KEY_MUTATING_ACTIONS: frozenset[str] = frozenset(
    {"app_launch", "click", "double_click", "right_click", "type_text", "hotkey", "window_manage"}
)


class BasePlanner(ABC):
    """Planner abstraction isolating planning strategy (rule/template/external/LLM) from desktop execution."""

    @abstractmethod
    def plan(
        self,
        goal: str,
        *,
        window_query: str = "",
        context_hints: dict[str, Any] | None = None,
        steps_override: list[dict[str, Any]] | None = None,
        budget: ExecutionBudget | None = None,
    ) -> AgentPlan:
        """Convert a natural-language goal (or structured override) into a structured AgentPlan."""

    @abstractmethod
    def replan(
        self,
        plan: AgentPlan,
        context: AgentTaskContext,
        *,
        failed_step_index: int,
        failure_kind: str,
        failure_reason: str,
        observation: dict[str, Any] | None = None,
    ) -> AgentPlan:
        """Produce a bounded local replan starting from failed_step_index without touching completed steps."""


class PlanValidator:
    """Validates and normalizes an AgentPlan before it is allowed to enter Workflow execution."""

    def __init__(self, risk_evaluator: ActionRiskEvaluator | None = None) -> None:
        self.risk_evaluator = risk_evaluator or ActionRiskEvaluator()

    def validate_and_enrich(self, plan: AgentPlan) -> tuple[AgentPlan, PlanValidationResult]:
        errors: list[str] = []
        warnings: list[str] = []
        confirmation_steps: list[str] = []

        if not (plan.goal or "").strip():
            errors.append("Plan goal must be non-empty.")
        if not plan.steps:
            errors.append("Plan must contain at least 1 step.")
        if len(plan.steps) > plan.budget.max_steps:
            errors.append(
                f"Plan has {len(plan.steps)} steps, exceeding budget.max_steps ({plan.budget.max_steps})."
            )

        enriched_steps: list[PlanStep] = []
        seen_ids: set[str] = set()
        for idx, raw_step in enumerate(plan.steps):
            step = raw_step.model_copy(deep=True)
            label = step.name.strip() or f"Step #{idx + 1} ({step.action_kind})"

            if step.step_id in seen_ids:
                errors.append(f"Duplicate step_id '{step.step_id}' at index {idx}.")
            seen_ids.add(step.step_id)

            if step.action_kind not in ALLOWED_PLAN_ACTION_KINDS:
                errors.append(f"{label}: unsupported action_kind '{step.action_kind}'.")
                continue

            # Action-specific parameter & target checks
            if step.action_kind in _TARGET_REQUIRED_ACTIONS:
                if step.target is None or not step.target.has_selector():
                    errors.append(
                        f"{label}: action '{step.action_kind}' requires target with text, role, automation_id, or fallback_ref."
                    )
            elif step.action_kind == "type_text":
                if not str(step.params.get("text") or ""):
                    errors.append(f"{label}: action 'type_text' requires non-empty params.text.")
            elif step.action_kind == "hotkey":
                keys = step.params.get("keys")
                if not isinstance(keys, list) or not keys:
                    errors.append(f"{label}: action 'hotkey' requires non-empty params.keys list.")
            elif step.action_kind == "app_launch":
                if not str(step.params.get("app_alias") or step.params.get("executable") or "").strip():
                    errors.append(f"{label}: action 'app_launch' requires params.app_alias or params.executable.")
            elif step.action_kind in ("focus_window", "wait_for_window"):
                wq = (
                    (step.target.window_query if step.target else "")
                    or str(step.params.get("window_query") or step.params.get("query") or "")
                    or plan.window_query
                ).strip()
                wid = (step.target.window_id if step.target else None) or step.params.get("window_id")
                if not wq and not wid:
                    errors.append(f"{label}: action '{step.action_kind}' requires window_query or window_id.")
            elif step.action_kind == "wait_for_text":
                q = str(step.params.get("query") or (step.target.text if step.target else "") or "").strip()
                if not q:
                    errors.append(f"{label}: action 'wait_for_text' requires query or target.text.")
            elif step.action_kind == "gui_batch":
                substeps = step.params.get("steps")
                if not isinstance(substeps, list) or not substeps:
                    errors.append(f"{label}: action 'gui_batch' requires non-empty params.steps.")

            # Backfill safe default verification conditions on key mutating actions when omitted
            if step.action_kind in _KEY_MUTATING_ACTIONS and step.success_condition.kind == "none":
                step.success_condition = self._default_success_condition(step, plan.window_query)
                warnings.append(
                    f"{label}: auto-assigned default success_condition '{step.success_condition.kind}'."
                )

            # Evaluate action risk & enforce irreversible confirmation gate
            assessment = self.risk_evaluator.evaluate(
                action_kind=step.action_kind,
                name=step.name,
                intent=step.intent,
                target=step.target.model_dump() if step.target is not None else None,
                params=step.params,
                declared_irreversible=step.irreversible,
                declared_risk=step.risk_level,
            )
            step.risk_level = assessment.risk_level
            step.irreversible = assessment.irreversible
            step.requires_confirmation = bool(step.requires_confirmation or assessment.requires_confirmation)
            if assessment.reasons and not step.confirmation_reason:
                step.confirmation_reason = "; ".join(assessment.reasons)
            if step.irreversible:
                step.max_retries = 0
            if step.requires_confirmation:
                confirmation_steps.append(step.step_id)

            enriched_steps.append(step)

        enriched_plan = plan.model_copy(update={"steps": enriched_steps})
        return enriched_plan, PlanValidationResult(
            valid=len(errors) == 0,
            errors=errors,
            warnings=warnings,
            confirmation_steps=confirmation_steps,
        )

    def _default_success_condition(self, step: PlanStep, default_window_query: str) -> SuccessCondition:
        kind = step.action_kind
        if kind == "app_launch":
            wq = str(
                step.params.get("expected_window")
                or step.params.get("window_query")
                or step.params.get("app_alias")
                or default_window_query
                or ""
            ).strip()
            return SuccessCondition(kind="window_present", window_query=wq, timeout_sec=8.0)
        if kind == "type_text":
            return SuccessCondition(
                kind="control_value_equals",
                expected_value=str(step.params.get("text") or ""),
                role=(step.target.role if step.target else ""),
                automation_id=(step.target.automation_id if step.target else ""),
                timeout_sec=3.0,
            )
        if kind in ("click", "double_click", "right_click", "hotkey", "window_manage"):
            return SuccessCondition(kind="ui_changed", timeout_sec=3.0)
        return SuccessCondition(kind="none")
