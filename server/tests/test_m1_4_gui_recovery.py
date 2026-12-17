"""M1.4 tests: RecoveryPolicy bounded decisions and unexpected modal/popup dialog classification."""

from __future__ import annotations

from nekopilot.modules.agent.context import AgentTaskContext
from nekopilot.modules.agent.planner.models import PlanStep, TargetSpec
from nekopilot.modules.agent.recovery.dialog_detector import (
    classify_dialog_window,
    detect_unexpected_dialog,
)
from nekopilot.modules.agent.recovery.policy import RecoveryPolicy
from nekopilot.security.automation.safety_policy import ExecutionBudget
from nekopilot.security.gui_guard import WindowInfo


def _ctx(max_step: int = 1, max_total: int = 2, max_replans: int = 1) -> AgentTaskContext:
    return AgentTaskContext(
        task_id="t-rec",
        goal="recovery test",
        budget=ExecutionBudget(
            max_recoveries_per_step=max_step,
            max_total_recoveries=max_total,
            max_replans=max_replans,
        ),
    )


def test_recovery_policy_hard_safety_invariants() -> None:
    policy = RecoveryPolicy()
    click_step = PlanStep(action_kind="click", name="Click Save", target=TargetSpec(text="Save"))
    irrev_step = PlanStep(
        action_kind="click",
        name="Click Delete",
        target=TargetSpec(text="Delete"),
        irreversible=True,
        requires_confirmation=True,
    )
    ctx = _ctx()

    # Dirty input -> release inputs + ABORT_SAFE
    d_dirty = policy.decide("INPUT_STATE_DIRTY", click_step, ctx)
    assert d_dirty.action == "ABORT_SAFE"
    assert d_dirty.should_release_inputs is True

    # Sandbox / budget -> ABORT_SAFE
    assert policy.decide("SANDBOX_BLOCKED", click_step, ctx).action == "ABORT_SAFE"
    assert policy.decide("BUDGET_EXCEEDED", click_step, ctx).action == "ABORT_SAFE"

    # Ambiguous / Low confidence / Irreversible -> REQUEST_CONFIRMATION (never blind retry)
    assert policy.decide("AMBIGUOUS_TARGET", click_step, ctx).action == "REQUEST_CONFIRMATION"
    assert policy.decide("LOW_CONFIDENCE", click_step, ctx).action == "REQUEST_CONFIRMATION"
    assert policy.decide("IRREVERSIBLE_BLOCKED", irrev_step, ctx).action == "REQUEST_CONFIRMATION"

    # Timeout on mutating action -> REQUEST_CONFIRMATION (never blind replay)
    d_timeout = policy.decide("STEP_TIMEOUT", click_step, ctx)
    assert d_timeout.action == "REQUEST_CONFIRMATION"
    assert d_timeout.should_release_inputs is True

    # Verification failed on irreversible -> REQUEST_CONFIRMATION; on normal -> LOCAL_REPLAN then ABORT_SAFE
    assert policy.decide("VERIFICATION_FAILED", irrev_step, ctx).action == "REQUEST_CONFIRMATION"
    assert policy.decide("VERIFICATION_FAILED", click_step, ctx).action == "LOCAL_REPLAN"
    ctx.consume_replan()
    assert policy.decide("VERIFICATION_FAILED", click_step, ctx).action == "ABORT_SAFE"


def test_recovery_policy_bounded_escalation_from_retry_to_replan_to_abort() -> None:
    policy = RecoveryPolicy()
    step = PlanStep(action_kind="click", name="Click Next", target=TargetSpec(text="Next"))
    ctx = _ctx(max_step=1, max_total=2, max_replans=1)

    d1 = policy.decide("ELEMENT_NOT_FOUND", step, ctx)
    assert d1.action == "REFRESH_AND_RETRY"
    ctx.consume_recovery(step.step_id)

    # Step retry budget exhausted -> escalates to LOCAL_REPLAN
    d2 = policy.decide("ELEMENT_NOT_FOUND", step, ctx)
    assert d2.action == "LOCAL_REPLAN"
    ctx.consume_replan()

    # Replan budget also exhausted -> ABORT_SAFE
    d3 = policy.decide("ELEMENT_NOT_FOUND", step, ctx)
    assert d3.action == "ABORT_SAFE"


def test_unexpected_dialog_detection_and_risk_classification() -> None:
    main_win = WindowInfo(
        hwnd=100, title="Main App", process_name="app.exe", pid=500, left=0, top=0, width=1280, height=800
    )
    high_risk_dlg = WindowInfo(
        hwnd=201, title="确认删除文件", process_name="app.exe", pid=500, left=400, top=300, width=420, height=220
    )
    benign_dlg = WindowInfo(
        hwnd=202, title="新版本更新提示", process_name="app.exe", pid=500, left=400, top=300, width=420, height=220
    )

    info_hi = classify_dialog_window(high_risk_dlg)
    assert info_hi.is_high_risk is True
    assert info_hi.suggested_dismiss_labels == []

    info_ok = classify_dialog_window(benign_dlg)
    assert info_ok.is_high_risk is False
    assert len(info_ok.suggested_dismiss_labels) > 0

    detected_hi = detect_unexpected_dialog(
        None,
        expected_window_id=main_win.hwnd,
        expected_pid=500,
        list_windows_fn=lambda include_untitled=False: [main_win, high_risk_dlg],
    )
    assert detected_hi is not None
    assert detected_hi.window_id == 201
    assert detected_hi.is_high_risk is True

    policy = RecoveryPolicy()
    step = PlanStep(action_kind="click", name="Click Save", target=TargetSpec(text="Save"))
    ctx = _ctx()
    assert policy.decide("UNEXPECTED_DIALOG", step, ctx, dialog=info_hi).action == "REQUEST_CONFIRMATION"
    assert policy.decide("UNEXPECTED_DIALOG", step, ctx, dialog=info_ok).action == "HANDLE_DIALOG"
