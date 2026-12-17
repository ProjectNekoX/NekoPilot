"""Adapter mapping validated AgentPlan steps into M2 WorkflowStep / WorkflowTask records."""

from __future__ import annotations

from typing import Any

from nekopilot.modules.agent.context import AgentTaskContext
from nekopilot.modules.agent.models import WorkflowStep
from nekopilot.modules.agent.planner.models import AgentPlan, PlanStep


class PlanToWorkflowAdapter:
    """Bridges Planner structured plans onto existing M2 TaskManager + SQLite WorkflowStore."""

    @staticmethod
    def plan_step_to_workflow_dict(step: PlanStep, idx: int) -> dict[str, Any]:
        return {
            "step_id": step.step_id,
            "name": step.name.strip() or f"{step.action_kind}#{idx + 1}",
            "action": "agent_step",
            "params": {
                "plan_step": step.model_dump(),
            },
            "idempotency_key": step.idempotency_key,
            "irreversible": bool(step.irreversible or step.requires_confirmation),
            "risk_level": step.risk_level,
            "confirmation_reason": step.confirmation_reason,
            # Bounded recovery is managed explicitly by AgentRuntime + RecoveryPolicy inside agent_step
            "max_retries": 0,
            "timeout_sec": float(step.timeout_sec),
            "verify": {},
        }

    @classmethod
    def plan_to_workflow_steps(cls, plan: AgentPlan) -> list[dict[str, Any]]:
        return [cls.plan_step_to_workflow_dict(step, i) for i, step in enumerate(plan.steps)]

    @classmethod
    def plan_to_workflow_step_models(cls, plan: AgentPlan) -> list[WorkflowStep]:
        return [WorkflowStep.model_validate(d) for d in cls.plan_to_workflow_steps(plan)]

    @staticmethod
    def build_task_metadata(
        plan: AgentPlan,
        *,
        task_id: str = "",
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        ctx = AgentTaskContext(
            task_id=task_id or "pending",
            goal=plan.goal,
            plan_id=plan.plan_id,
            plan_version=plan.version,
            budget=plan.budget,
        )
        meta: dict[str, Any] = {
            "agent_mode": True,
            "goal": plan.goal,
            "plan_id": plan.plan_id,
            "plan_version": plan.version,
            "plan_source": plan.source,
            "window_query": plan.window_query,
            "assumptions": list(plan.assumptions),
            "agent_context": ctx.model_dump(),
        }
        if extra:
            meta.update(extra)
        return meta
