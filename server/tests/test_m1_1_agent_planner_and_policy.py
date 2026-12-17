"""M1.1 tests: ActionRiskEvaluator, AgentTaskContext, RuleBasedPlanner, PlanValidator, and WorkflowStore plan persistence."""

from __future__ import annotations

from pathlib import Path

import pytest

from nekopilot.modules.agent.adapter import PlanToWorkflowAdapter
from nekopilot.modules.agent.context import AgentTaskContext, BudgetExceededError
from nekopilot.modules.agent.planner.base import PlanValidator
from nekopilot.modules.agent.planner.models import AgentPlan, PlanStep, TargetSpec
from nekopilot.modules.agent.planner.rule_planner import RuleBasedPlanner
from nekopilot.modules.agent.workflow_store import WorkflowStore
from nekopilot.security.automation.safety_policy import ActionRiskEvaluator, ExecutionBudget


def test_action_risk_evaluator_classifies_safe_vs_high_risk_actions() -> None:
    evaluator = ActionRiskEvaluator()

    safe = evaluator.evaluate(action_kind="click", target={"text": "设置"}, intent="点击设置按钮")
    assert safe.risk_level in ("LOW", "MEDIUM")
    assert safe.requires_confirmation is False
    assert safe.irreversible is False

    delete_btn = evaluator.evaluate(action_kind="click", target={"text": "删除文件"}, intent="点击删除")
    assert delete_btn.risk_level in ("HIGH", "IRREVERSIBLE")
    assert delete_btn.requires_confirmation is True
    assert delete_btn.irreversible is True

    send_btn = evaluator.evaluate(action_kind="click", target={"text": "Send"}, intent="Submit form")
    assert send_btn.risk_level in ("HIGH", "IRREVERSIBLE")
    assert send_btn.requires_confirmation is True
    assert send_btn.irreversible is True

    danger_hotkey = evaluator.evaluate(action_kind="hotkey", params={"keys": ["shift", "delete"]})
    assert danger_hotkey.risk_level in ("HIGH", "IRREVERSIBLE")
    assert danger_hotkey.requires_confirmation is True

    close_win = evaluator.evaluate(action_kind="window_manage", params={"operation": "close"})
    assert close_win.risk_level == "HIGH"
    assert close_win.requires_confirmation is True

    elevated = evaluator.evaluate(action_kind="app_launch", params={"app_alias": "cmd", "elevate": True})
    assert elevated.risk_level == "IRREVERSIBLE"
    assert elevated.requires_confirmation is True


def test_rule_based_planner_and_validator_cn_and_en() -> None:
    planner = RuleBasedPlanner()
    validator = PlanValidator()

    plan_cn = planner.plan("打开记事本，点击保存，输入测试内容", window_query="记事本")
    assert plan_cn.source == "rule"
    assert len(plan_cn.steps) >= 3
    kinds = [s.action_kind for s in plan_cn.steps]
    assert "click" in kinds
    assert "type_text" in kinds

    plan_cn, v_cn = validator.validate_and_enrich(plan_cn)
    assert v_cn.valid is True
    # Validator backfills non-empty default SuccessConditions on mutating steps
    for step in plan_cn.steps:
        if step.action_kind in ("click", "type_text"):
            assert step.success_condition.kind != "none"

    plan_en = planner.plan("focus Notepad, click Delete, press ctrl+s")
    plan_en, v_en = validator.validate_and_enrich(plan_en)
    assert v_en.valid is True
    del_steps = [s for s in plan_en.steps if s.target and "delete" in s.target.text.lower()]
    assert len(del_steps) == 1
    assert del_steps[0].requires_confirmation is True
    assert del_steps[0].irreversible is True
    assert del_steps[0].max_retries == 0
    assert del_steps[0].step_id in v_en.confirmation_steps


def test_plan_validator_rejects_invalid_plans_and_exceeded_step_budget() -> None:
    validator = PlanValidator()
    empty_plan = AgentPlan(goal="empty", steps=[])
    _, res_empty = validator.validate_and_enrich(empty_plan)
    assert res_empty.valid is False
    assert any("at least 1 step" in e for e in res_empty.errors)

    too_many = AgentPlan(
        goal="too many",
        budget=ExecutionBudget(max_steps=2),
        steps=[
            PlanStep(action_kind="noop", name="1"),
            PlanStep(action_kind="noop", name="2"),
            PlanStep(action_kind="noop", name="3"),
        ],
    )
    _, res_many = validator.validate_and_enrich(too_many)
    assert res_many.valid is False
    assert any("exceeding budget.max_steps" in e for e in res_many.errors)

    missing_target = AgentPlan(
        goal="click without target",
        steps=[PlanStep(action_kind="click", name="bad click")],
    )
    _, res_missing = validator.validate_and_enrich(missing_target)
    assert res_missing.valid is False
    assert any("requires target" in e for e in res_missing.errors)


def test_agent_task_context_budget_enforcement() -> None:
    ctx = AgentTaskContext(
        task_id="task-b1",
        goal="budget test",
        budget=ExecutionBudget(
            max_recoveries_per_step=1,
            max_total_recoveries=2,
            max_replans=1,
            max_vision_calls=1,
        ),
    )
    assert ctx.can_recover("s1") is True
    ctx.consume_recovery("s1")
    assert ctx.can_recover("s1") is False
    with pytest.raises(BudgetExceededError):
        ctx.consume_recovery("s1")

    assert ctx.can_recover("s2") is True
    ctx.consume_recovery("s2")
    assert ctx.can_recover("s3") is False

    assert ctx.can_replan() is True
    ctx.consume_replan()
    assert ctx.can_replan() is False
    with pytest.raises(BudgetExceededError):
        ctx.consume_replan()

    assert ctx.can_call_vision() is True
    ctx.consume_vision()
    assert ctx.can_call_vision() is False


def test_workflow_store_persists_versioned_plans_and_phase_filtered_trace(tmp_path: Path) -> None:
    store = WorkflowStore(tmp_path / "workflows.db")
    plan1 = AgentPlan(
        goal="Test persistence",
        version=1,
        steps=[PlanStep(action_kind="click", name="Click OK", target=TargetSpec(text="OK"))],
    )
    store.save_plan(
        plan_id=plan1.plan_id,
        task_id="task-1",
        version=plan1.version,
        goal=plan1.goal,
        source=plan1.source,
        plan_dict=plan1.model_dump(),
    )

    plan2 = plan1.model_copy(update={"plan_id": "plan-v2", "version": 2, "source": "replan"})
    store.save_plan(
        plan_id=plan2.plan_id,
        task_id="task-1",
        version=plan2.version,
        goal=plan2.goal,
        source=plan2.source,
        plan_dict=plan2.model_dump(),
    )

    latest = store.get_latest_plan("task-1")
    assert latest is not None
    assert latest["version"] == 2
    assert latest["plan_id"] == "plan-v2"

    all_plans = store.list_plans("task-1")
    assert [p["version"] for p in all_plans] == [1, 2]

    store.append_event("task-1", "PLAN_CREATED", "v1 created")
    store.append_event("task-1", "RESOLVE_RESOLVED", "found OK")
    store.append_event("task-1", "VERIFY_SUCCESS", "verified")
    store.append_event("task-1", "RECOVER_REFRESH_AND_RETRY", "retried")

    assert len(store.list_trace_events("task-1", phase="resolve")) == 1
    assert len(store.list_trace_events("task-1", phase="verify")) == 1
    assert len(store.list_trace_events("task-1", phase="recover")) == 1
    assert len(store.list_trace_events("task-1")) == 4

    wf_steps = PlanToWorkflowAdapter.plan_to_workflow_steps(plan1)
    assert wf_steps[0]["action"] == "agent_step"
    assert wf_steps[0]["params"]["plan_step"]["action_kind"] == "click"
