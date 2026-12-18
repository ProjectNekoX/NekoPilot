"""GUI Agent 1.0 Closed-Loop Runtime facade (M1.5): Plan -> Run -> Verify -> Recover -> Confirm -> Trace."""

from __future__ import annotations

import logging
from typing import Any

from nekopilot.modules.agent.adapter import PlanToWorkflowAdapter
from nekopilot.modules.agent.context import AgentTaskContext
from nekopilot.modules.agent.executor import (
    AgentConfirmationRequired,
    AgentLocalReplanRequested,
    AgentStepExecutor,
)
from nekopilot.modules.agent.models import TaskType, WorkflowStep, WorkflowTask, utc_iso_now
from nekopilot.modules.agent.planner.base import BasePlanner, PlanValidator
from nekopilot.modules.agent.planner.models import AgentPlan, PlanStep
from nekopilot.modules.agent.planner.rule_planner import RuleBasedPlanner
from nekopilot.modules.agent.recovery.policy import RecoveryPolicy
from nekopilot.modules.agent.resolver.resolver import GuiResolver
from nekopilot.modules.agent.verifier.verifier import GuiVerifier
from nekopilot.security.automation import CancellationToken

logger = logging.getLogger("nekopilot.agent.runtime")


class AgentRuntime:
    """High-level GUI Agent 1.0 controller built on top of M2 TaskManager and SQLite WorkflowStore."""

    def __init__(
        self,
        runtime: Any,
        *,
        planner: BasePlanner | None = None,
        validator: PlanValidator | None = None,
        resolver: GuiResolver | None = None,
        verifier: GuiVerifier | None = None,
        recovery_policy: RecoveryPolicy | None = None,
        step_executor: AgentStepExecutor | None = None,
    ) -> None:
        self.runtime = runtime
        self.planner = planner or RuleBasedPlanner()
        self.validator = validator or PlanValidator()
        self.resolver = resolver or GuiResolver(runtime)
        self.verifier = verifier or GuiVerifier(runtime, resolver=self.resolver)
        self.recovery_policy = recovery_policy or RecoveryPolicy()
        self.executor = step_executor or AgentStepExecutor(
            runtime,
            resolver=self.resolver,
            verifier=self.verifier,
            recovery_policy=self.recovery_policy,
        )

        # Register the closed-loop agent_step handler on TaskManager
        self.runtime.task_manager.register_action_handler("agent_step", self._handle_agent_step)

    # ------------------------------------------------------------------
    # Public Agent API (exposed via MCP tools and Admin HTTP API)
    # ------------------------------------------------------------------

    def plan_task(
        self,
        goal: str,
        *,
        window_query: str = "",
        context_hints: dict[str, Any] | None = None,
        steps_override: list[dict[str, Any]] | None = None,
        task_type: TaskType = "GUI_WORKFLOW",
        timeout_sec: float | None = 180.0,
    ) -> dict[str, Any]:
        """Generate, validate, and persist a structured AgentPlan as a READY (not yet started) WorkflowTask."""
        plan = self.planner.plan(
            goal,
            window_query=window_query,
            context_hints=context_hints,
            steps_override=steps_override,
        )
        plan, validation = self.validator.validate_and_enrich(plan)
        if not validation.valid:
            raise ValueError("Invalid agent plan: " + "; ".join(validation.errors))

        wf_steps = PlanToWorkflowAdapter.plan_to_workflow_steps(plan)
        meta = PlanToWorkflowAdapter.build_task_metadata(
            plan,
            extra={
                "validation_warnings": list(validation.warnings),
                "confirmation_steps": list(validation.confirmation_steps),
                "confirmed_step_ids": [],
            },
        )
        task_dict = self.runtime.task_manager.create_task(
            name=f"Agent: {plan.goal[:64]}",
            steps=wf_steps,
            task_type=task_type,
            metadata=meta,
            timeout_sec=timeout_sec,
            auto_start=False,
        )
        task_id = str(task_dict["task_id"])

        # Backfill real task_id into agent_context metadata and persist plan version #1
        store = self.runtime.task_manager.store
        task_obj = store.get_task(task_id)
        if task_obj is not None:
            ctx_raw = task_obj.metadata.get("agent_context")
            if isinstance(ctx_raw, dict):
                ctx_raw["task_id"] = task_id
                task_obj.metadata["agent_context"] = ctx_raw
            task_obj.status = "READY"
            task_obj.touch(f"Plan v{plan.version} validated ({len(plan.steps)} steps); ready to run.")
            store.save_task(task_obj)
            task_dict = task_obj.to_api_dict()

        store.save_plan(
            plan_id=plan.plan_id,
            task_id=task_id,
            version=plan.version,
            goal=plan.goal,
            source=plan.source,
            plan_dict=plan.model_dump(),
        )
        store.append_event(
            task_id,
            "PLAN_CREATED",
            f"Generated and validated plan v{plan.version} ({len(plan.steps)} steps, source={plan.source}).",
            payload={
                "plan_id": plan.plan_id,
                "version": plan.version,
                "source": plan.source,
                "step_count": len(plan.steps),
                "confirmation_steps": validation.confirmation_steps,
                "warnings": validation.warnings,
            },
        )
        return {
            "task_id": task_id,
            "plan": plan.model_dump(),
            "validation": validation.model_dump(),
            "task": task_dict,
        }

    def run_task(
        self,
        task_id: str,
        *,
        wait_for_completion: bool = False,
        wait_timeout_sec: float = 20.0,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        """Start or resume a planned GUI Agent task."""
        return self.runtime.task_manager.resume_task(
            task_id,
            confirm_irreversible=False,
            wait_for_completion=wait_for_completion,
            wait_timeout_sec=wait_timeout_sec,
            timeout_sec=timeout_sec,
        )

    def confirm_action(
        self,
        task_id: str,
        *,
        step_id: str = "",
        approve: bool = True,
        reason: str = "",
        wait_for_completion: bool = False,
        wait_timeout_sec: float = 20.0,
    ) -> dict[str, Any]:
        """Explicitly approve or deny a paused NEEDS_CONFIRMATION step on an Agent task."""
        store = self.runtime.task_manager.store
        task = store.get_task(task_id)
        if task is None:
            raise FileNotFoundError(f"Task '{task_id}' was not found.")

        awaiting_step: WorkflowStep | None = None
        for st in task.steps:
            if st.status == "NEEDS_CONFIRMATION":
                awaiting_step = st
                break
        if awaiting_step is None and 0 <= task.current_step_index < len(task.steps):
            awaiting_step = task.steps[task.current_step_index]

        if awaiting_step is None:
            raise ValueError(f"Task '{task_id}' has no step awaiting confirmation.")

        req_step_id = step_id.strip()
        if req_step_id and req_step_id != awaiting_step.step_id:
            raise ValueError(
                f"Step '{req_step_id}' is not the step currently awaiting confirmation "
                f"(expected '{awaiting_step.step_id}')."
            )
        target_step = awaiting_step

        if not approve:
            deny_reason = reason.strip() or f"Confirmation denied for step '{target_step.name or target_step.step_id}'."
            store.append_event(
                task_id,
                "CONFIRM_DENIED",
                deny_reason,
                level="WARNING",
                payload={"step_id": target_step.step_id, "reason": deny_reason},
            )
            return self.runtime.task_manager.cancel_task(task_id, reason=deny_reason)

        confirmed = list(task.metadata.get("confirmed_step_ids") or [])
        if target_step.step_id not in confirmed:
            confirmed.append(target_step.step_id)
        task.metadata["confirmed_step_ids"] = confirmed
        store.save_task(task)
        store.append_event(
            task_id,
            "CONFIRM_APPROVED",
            reason.strip() or f"Approved step '{target_step.name or target_step.step_id}'.",
            payload={"step_id": target_step.step_id, "reason": reason.strip()},
        )
        return self.runtime.task_manager.resume_task(
            task_id,
            confirm_irreversible=True,
            wait_for_completion=wait_for_completion,
            wait_timeout_sec=wait_timeout_sec,
        )

    def get_trace(
        self,
        task_id: str,
        *,
        limit: int = 100,
        phase: str = "",
    ) -> dict[str, Any]:
        """Return full structured trace: task summary, plan versions, budget usage, and phase-filtered events."""
        store = self.runtime.task_manager.store
        task = store.get_task(task_id)
        if task is None:
            raise FileNotFoundError(f"Task '{task_id}' was not found.")
        plans = store.list_plans(task_id)
        events = store.list_trace_events(task_id, limit=limit, phase=phase)
        return {
            "task_id": task_id,
            "task": task.to_api_dict(include_steps=True),
            "plans": plans,
            "event_count": len(events),
            "events": events,
            "agent_context": task.metadata.get("agent_context") or {},
        }

    # ------------------------------------------------------------------
    # Internal TaskManager handler for action="agent_step"
    # ------------------------------------------------------------------

    def _load_context(self, task: WorkflowTask) -> AgentTaskContext:
        raw = task.metadata.get("agent_context")
        if isinstance(raw, dict):
            try:
                return AgentTaskContext.model_validate(raw)
            except Exception:
                pass
        return AgentTaskContext(
            task_id=task.task_id,
            goal=str(task.metadata.get("goal") or task.name),
            plan_id=str(task.metadata.get("plan_id") or ""),
            plan_version=int(task.metadata.get("plan_version") or 1),
        )

    def _save_context(self, task: WorkflowTask, context: AgentTaskContext) -> None:
        task.metadata["agent_context"] = context.model_dump()
        self.runtime.task_manager.store.save_task(task)

    def _handle_agent_step(
        self,
        task: WorkflowTask,
        wf_step: WorkflowStep,
        token: CancellationToken,
    ) -> dict[str, Any]:
        raw_plan_step = wf_step.params.get("plan_step")
        if not isinstance(raw_plan_step, dict):
            raise ValueError(f"WorkflowStep '{wf_step.step_id}' is missing params.plan_step.")
        plan_step = PlanStep.model_validate(raw_plan_step)
        context = self._load_context(task)

        confirmed_ids = set(str(x) for x in (task.metadata.get("confirmed_step_ids") or []))
        resume_confirmed_id = str(task.metadata.get("_resume_confirm_step_id") or "")
        is_confirmed = (plan_step.step_id in confirmed_ids) or (wf_step.step_id == resume_confirmed_id)
        pending_map = dict(task.metadata.get("pending_confirm_by_step") or {})
        prior_pause_kind = str(pending_map.get(plan_step.step_id) or "")

        def _consume_confirmation_token() -> None:
            remaining = [x for x in (task.metadata.get("confirmed_step_ids") or []) if x != plan_step.step_id]
            task.metadata["confirmed_step_ids"] = remaining
            if task.metadata.get("_resume_confirm_step_id") == wf_step.step_id:
                task.metadata.pop("_resume_confirm_step_id", None)
            pmap = dict(task.metadata.get("pending_confirm_by_step") or {})
            if plan_step.step_id in pmap:
                pmap.pop(plan_step.step_id, None)
                task.metadata["pending_confirm_by_step"] = pmap
            self.runtime.task_manager.store.save_task(task)

        try:
            result = self.executor.execute_step(
                task,
                wf_step,
                plan_step,
                context,
                token,
                is_confirmed=is_confirmed,
                prior_pause_kind=prior_pause_kind,
                on_confirmation_consumed=_consume_confirmation_token,
            )
            # Ensure one-time step confirmation token is cleared even if step had no side-effect dispatch
            if is_confirmed:
                _consume_confirmation_token()
            self._save_context(task, context)
            return result

        except AgentConfirmationRequired as pause_exc:
            if is_confirmed:
                _consume_confirmation_token()
            pmap = dict(task.metadata.get("pending_confirm_by_step") or {})
            pause_tag = str(pause_exc.failure_kind or "")
            if getattr(pause_exc, "post_action", False):
                pause_tag = f"POST_ACTION:{pause_tag or 'VERIFICATION_FAILED'}"
            pmap[plan_step.step_id] = pause_tag
            task.metadata["pending_confirm_by_step"] = pmap
            self._save_context(task, context)
            return {
                "_agent_pause_confirmation": True,
                "confirmation_reason": pause_exc.reason,
                "failure_kind": pause_exc.failure_kind,
                "post_action": bool(getattr(pause_exc, "post_action", False)),
                "candidates": pause_exc.candidates,
                "verification": pause_exc.verification,
                "dialog": pause_exc.dialog,
            }

        except AgentLocalReplanRequested as replan_exc:
            if is_confirmed:
                _consume_confirmation_token()
            return self._perform_local_replan(task, context, replan_exc)

        except Exception:
            if is_confirmed:
                _consume_confirmation_token()
            raise

    def _perform_local_replan(
        self,
        task: WorkflowTask,
        context: AgentTaskContext,
        replan_exc: AgentLocalReplanRequested,
    ) -> dict[str, Any]:
        store = self.runtime.task_manager.store
        if not context.can_replan():
            self._save_context(task, context)
            raise RuntimeError(
                f"Local replan budget exhausted ({context.replan_count}/{context.budget.max_replans}): {replan_exc.reason}"
            )

        latest_plan_dict = store.get_latest_plan(task.task_id)
        if not isinstance(latest_plan_dict, dict) or not latest_plan_dict:
            self._save_context(task, context)
            raise RuntimeError(f"Cannot replan task '{task.task_id}': no persisted AgentPlan found.")

        current_plan = AgentPlan.model_validate(latest_plan_dict)
        failed_idx = task.current_step_index
        context.consume_replan()

        new_plan = self.planner.replan(
            current_plan,
            context,
            failed_step_index=failed_idx,
            failure_kind=replan_exc.failure_kind,
            failure_reason=replan_exc.reason,
            observation=replan_exc.observation,
        )
        new_plan, validation = self.validator.validate_and_enrich(new_plan)
        if not validation.valid:
            self._save_context(task, context)
            raise RuntimeError("Replanned steps failed validation: " + "; ".join(validation.errors))

        new_wf_steps = PlanToWorkflowAdapter.plan_to_workflow_step_models(new_plan)
        # Preserve already completed steps [0:failed_idx] and replace remaining suffix
        prefix = list(task.steps[:failed_idx])
        suffix = list(new_wf_steps[failed_idx:]) if failed_idx < len(new_wf_steps) else []
        if not suffix:
            self._save_context(task, context)
            raise RuntimeError("Local replan produced no replacement steps.")

        task.steps = prefix + suffix
        context.plan_id = new_plan.plan_id
        context.plan_version = new_plan.version
        task.metadata["plan_id"] = new_plan.plan_id
        task.metadata["plan_version"] = new_plan.version
        task.metadata["agent_context"] = context.model_dump()
        task.touch(f"Replanned to v{new_plan.version} at step #{failed_idx + 1}: {replan_exc.reason}")

        store.save_plan(
            plan_id=new_plan.plan_id,
            task_id=task.task_id,
            version=new_plan.version,
            goal=new_plan.goal,
            source=new_plan.source,
            plan_dict=new_plan.model_dump(),
        )
        store.save_task(task)
        store.append_event(
            task.task_id,
            "PLAN_REPLANNED",
            f"Replanned from v{current_plan.version} to v{new_plan.version} at step #{failed_idx + 1}: {replan_exc.reason}",
            level="WARNING",
            payload={
                "old_version": current_plan.version,
                "new_version": new_plan.version,
                "failed_step_index": failed_idx,
                "failure_kind": replan_exc.failure_kind,
                "replan_count": context.replan_count,
                "new_step_count": len(task.steps),
            },
        )
        return {
            "_agent_replanned": True,
            "plan_id": new_plan.plan_id,
            "plan_version": new_plan.version,
            "reason": replan_exc.reason,
            "replanned_at": utc_iso_now(),
        }
