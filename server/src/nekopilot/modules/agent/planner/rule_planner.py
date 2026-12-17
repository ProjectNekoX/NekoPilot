"""Deterministic rule/template planner + external structured plan adapter (M1.1)."""

from __future__ import annotations

import re
import uuid
from typing import Any

from nekopilot.modules.agent.context import AgentTaskContext
from nekopilot.modules.agent.planner.base import BasePlanner
from nekopilot.modules.agent.planner.models import (
    AgentPlan,
    PlanStep,
    Precondition,
    SuccessCondition,
    TargetSpec,
)
from nekopilot.security.automation.safety_policy import ExecutionBudget

_CLAUSE_SPLIT_RE = re.compile(r"\s*(?:然后|接着|之后|并且|并|再|->|→|；|;|，|,|\bthen\b|\band then\b)\s*", re.IGNORECASE)

_APP_ALIAS_MAP: dict[str, tuple[str, str]] = {
    "记事本": ("notepad", "记事本"),
    "notepad": ("notepad", "Notepad"),
    "计算器": ("calc", "计算器"),
    "calculator": ("calc", "Calculator"),
    "画图": ("mspaint", "画图"),
    "paint": ("mspaint", "Paint"),
    "浏览器": ("msedge", "Edge"),
    "edge": ("msedge", "Edge"),
    "chrome": ("chrome", "Chrome"),
    "资源管理器": ("explorer", "资源管理器"),
    "explorer": ("explorer", "Explorer"),
    "设置": ("ms-settings:", "设置"),
    "settings": ("ms-settings:", "Settings"),
}


def _strip_quotes(text: str) -> str:
    return (text or "").strip().strip("「」『』\"'“”‘’` ")


class RuleBasedPlanner(BasePlanner):
    """Deterministic local planner converting natural-language desktop goals or external drafts into AgentPlans."""

    def plan(
        self,
        goal: str,
        *,
        window_query: str = "",
        context_hints: dict[str, Any] | None = None,
        steps_override: list[dict[str, Any]] | None = None,
        budget: ExecutionBudget | None = None,
    ) -> AgentPlan:
        clean_goal = (goal or "").strip()
        if not clean_goal:
            raise ValueError("goal must be a non-empty natural language description.")
        hints = dict(context_hints or {})
        eff_window = (window_query or str(hints.get("window_query") or "")).strip()
        eff_budget = budget or ExecutionBudget()

        # 1. External caller-provided structured plan steps (e.g., from Web LLM via MCP)
        if steps_override is not None:
            parsed_steps: list[PlanStep] = []
            for idx, raw in enumerate(steps_override):
                if not isinstance(raw, dict):
                    raise ValueError(f"steps_override[{idx}] must be a dict.")
                step = PlanStep.model_validate(raw)
                if eff_window and step.target is not None and not step.target.window_query and not step.target.window_id:
                    step.target.window_query = eff_window
                if not step.name:
                    step.name = f"{step.action_kind}#{idx + 1}"
                parsed_steps.append(step)
            return AgentPlan(
                goal=clean_goal,
                source="external",
                window_query=eff_window,
                assumptions=["Steps supplied externally and normalized through PlanValidator."],
                steps=parsed_steps,
                budget=eff_budget,
            )

        # 2. Deterministic rule decomposition for common desktop automation goals
        clauses = [c.strip() for c in _CLAUSE_SPLIT_RE.split(clean_goal) if c.strip()]
        steps: list[PlanStep] = []
        assumptions: list[str] = []
        cur_window = eff_window

        if cur_window:
            steps.append(
                PlanStep(
                    name=f"Focus window '{cur_window}'",
                    intent=f"Ensure target window '{cur_window}' is visible and active.",
                    action_kind="focus_window",
                    target=TargetSpec(window_query=cur_window),
                    success_condition=SuccessCondition(kind="window_present", window_query=cur_window, timeout_sec=6.0),
                )
            )

        for clause in clauses:
            built, cur_window = self._parse_clause(clause, cur_window, hints)
            steps.extend(built)

        if not steps:
            # Safe read-only fallback: observe target window or desktop so an agent can inspect state before acting
            assumptions.append(
                "Goal did not match a specific deterministic rule; generated an initial observation step."
            )
            steps.append(
                PlanStep(
                    name="Observe current UI state",
                    intent=clean_goal,
                    action_kind="observe",
                    target=TargetSpec(window_query=cur_window) if cur_window else None,
                    params={"include_uia": True, "include_ocr": True},
                    success_condition=SuccessCondition(kind="none"),
                )
            )

        return AgentPlan(
            goal=clean_goal,
            source="rule",
            window_query=cur_window,
            assumptions=assumptions,
            steps=steps,
            budget=eff_budget,
        )

    def _parse_clause(
        self,
        clause: str,
        cur_window: str,
        hints: dict[str, Any],
    ) -> tuple[list[PlanStep], str]:
        out: list[PlanStep] = []
        c = clause.strip()

        # Pattern A: Open / Launch application
        m_open = re.match(r"^(?:(?:打开|启动|运行)\s*|(?:open|launch|start)\s+)(.+)$", c, re.IGNORECASE)
        if m_open:
            raw_app = _strip_quotes(m_open.group(1))
            low = raw_app.lower()
            alias, expected_win = _APP_ALIAS_MAP.get(low, (raw_app, raw_app))
            cur_window = expected_win
            out.append(
                PlanStep(
                    name=f"Launch application '{raw_app}'",
                    intent=c,
                    action_kind="app_launch",
                    params={"app_alias": alias, "expected_window": expected_win},
                    success_condition=SuccessCondition(
                        kind="window_present",
                        window_query=expected_win,
                        timeout_sec=10.0,
                    ),
                )
            )
            return out, cur_window

        # Pattern B: Switch / Focus window
        m_focus = re.match(r"^(?:(?:切换到|切换窗口|聚焦|激活)\s*|(?:focus|switch\s+to)\s+)(.+)$", c, re.IGNORECASE)
        if m_focus:
            wq = _strip_quotes(m_focus.group(1))
            cur_window = wq
            out.append(
                PlanStep(
                    name=f"Focus window '{wq}'",
                    intent=c,
                    action_kind="focus_window",
                    target=TargetSpec(window_query=wq),
                    success_condition=SuccessCondition(kind="window_present", window_query=wq, timeout_sec=6.0),
                )
            )
            return out, cur_window

        # Pattern C: Wait for text / window
        m_wait = re.match(r"^(?:等待\s*|wait\s+for\s+)(.+)$", c, re.IGNORECASE)
        if m_wait:
            q = _strip_quotes(m_wait.group(1))
            if any(k in c.lower() for k in ("窗口", "window")):
                wq = re.sub(r"(?:窗口|window|出现|打开|加载)", "", q, flags=re.IGNORECASE).strip() or cur_window
                cur_window = wq
                out.append(
                    PlanStep(
                        name=f"Wait for window '{wq}'",
                        intent=c,
                        action_kind="wait_for_window",
                        target=TargetSpec(window_query=wq),
                        params={"query": wq, "timeout_sec": 10.0},
                        success_condition=SuccessCondition(kind="window_present", window_query=wq, timeout_sec=10.0),
                    )
                )
            else:
                out.append(
                    PlanStep(
                        name=f"Wait for text '{q}'",
                        intent=c,
                        action_kind="wait_for_text",
                        target=TargetSpec(window_query=cur_window, text=q),
                        params={"query": q, "timeout_sec": 8.0},
                        success_condition=SuccessCondition(kind="text_present", expected_text=q, timeout_sec=8.0),
                    )
                )
            return out, cur_window

        # Pattern D: Search text (focus search box / Ctrl+F or locate search input -> type -> Enter)
        m_search = re.match(r"^(?:(?:搜索|查找)\s*|search(?:\s+for)?\s+)(.+)$", c, re.IGNORECASE)
        if m_search:
            term = _strip_quotes(m_search.group(1))
            out.append(
                PlanStep(
                    name=f"Locate & type search query '{term}'",
                    intent=c,
                    action_kind="type_text",
                    target=TargetSpec(
                        window_query=cur_window,
                        text="搜索",
                        role="Edit",
                        allow_vision_fallback=True,
                    ),
                    params={"text": term, "press_enter": True},
                    preconditions=[Precondition(kind="window_exists", window_query=cur_window)] if cur_window else [],
                    success_condition=SuccessCondition(kind="ui_changed", timeout_sec=4.0),
                )
            )
            return out, cur_window

        # Pattern E: Type text (optionally into a named field)
        m_type_in = re.match(
            r"^(?:在\s*(.+?)\s*(?:中|里)?(?:输入|填写)|type\s+(.+?)\s+into\s+(.+))\s*(.*)$",
            c,
            re.IGNORECASE,
        )
        m_type_simple = re.match(r"^(?:(?:输入|录入|写入|填写)\s*|(?:type|enter\s+text)\s+)(.+)$", c, re.IGNORECASE)
        if m_type_in and (m_type_in.group(1) or m_type_in.group(2)):
            if m_type_in.group(1):
                field_name = _strip_quotes(m_type_in.group(1))
                text_val = _strip_quotes(m_type_in.group(4))
            else:
                text_val = _strip_quotes(m_type_in.group(2))
                field_name = _strip_quotes(m_type_in.group(3))
            if text_val:
                out.append(
                    PlanStep(
                        name=f"Type into '{field_name}'",
                        intent=c,
                        action_kind="type_text",
                        target=TargetSpec(window_query=cur_window, text=field_name, role="Edit"),
                        params={"text": text_val},
                        success_condition=SuccessCondition(
                            kind="control_value_equals",
                            expected_value=text_val,
                            timeout_sec=3.5,
                        ),
                    )
                )
                return out, cur_window
        if m_type_simple:
            text_val = _strip_quotes(m_type_simple.group(1))
            if text_val:
                out.append(
                    PlanStep(
                        name=f"Type text '{text_val[:24]}'",
                        intent=c,
                        action_kind="type_text",
                        target=TargetSpec(window_query=cur_window, role="Edit") if cur_window else None,
                        params={"text": text_val},
                        success_condition=SuccessCondition(
                            kind="control_value_equals",
                            expected_value=text_val,
                            timeout_sec=3.5,
                        ),
                    )
                )
                return out, cur_window

        # Pattern F: Click / Double-click / Right-click
        m_click = re.match(r"^(?:(?:双击|右键点击|右键|点击|点按|选择)\s*|(?:double[\s_-]?click|right[\s_-]?click|click)\s+)(.+)$", c, re.IGNORECASE)
        if m_click:
            raw_target = _strip_quotes(m_click.group(1))
            low_c = c.lower()
            kind = "double_click" if ("双击" in low_c or "double" in low_c) else (
                "right_click" if ("右键" in low_c or "right" in low_c) else "click"
            )
            role_hint = ""
            if any(k in raw_target for k in ("按钮", "button")):
                role_hint = "Button"
                raw_target = re.sub(r"(?:按钮|button)$", "", raw_target, flags=re.IGNORECASE).strip()
            elif any(k in raw_target for k in ("菜单", "menu")):
                role_hint = "MenuItem"
                raw_target = re.sub(r"(?:菜单|menu)$", "", raw_target, flags=re.IGNORECASE).strip()
            out.append(
                PlanStep(
                    name=f"{kind} '{raw_target}'",
                    intent=c,
                    action_kind=kind,  # type: ignore[arg-type]
                    target=TargetSpec(window_query=cur_window, text=raw_target, role=role_hint),
                    preconditions=[Precondition(kind="window_exists", window_query=cur_window)] if cur_window else [],
                    success_condition=SuccessCondition(kind="ui_changed", timeout_sec=3.5),
                )
            )
            return out, cur_window

        # Pattern G: Press hotkey
        m_key = re.match(r"^(?:按下|按|press|hotkey)\s+([a-zA-Z0-9_+ -]+)$", c, re.IGNORECASE)
        if m_key:
            raw_combo = m_key.group(1).strip()
            keys = [k.strip().lower() for k in re.split(r"[+\s]+", raw_combo) if k.strip()]
            if keys:
                out.append(
                    PlanStep(
                        name=f"Press hotkey {'+'.join(keys)}",
                        intent=c,
                        action_kind="hotkey",
                        target=TargetSpec(window_query=cur_window) if cur_window else None,
                        params={"keys": keys},
                        success_condition=SuccessCondition(kind="ui_changed", timeout_sec=3.0),
                    )
                )
                return out, cur_window

        # Pattern H: Save file (Ctrl+S + optional file verification if path hinted)
        if re.match(r"^(?:保存|save)", c, re.IGNORECASE):
            save_path = str(hints.get("file_path") or "").strip()
            out.append(
                PlanStep(
                    name="Save document (Ctrl+S)",
                    intent=c,
                    action_kind="hotkey",
                    target=TargetSpec(window_query=cur_window) if cur_window else None,
                    params={"keys": ["ctrl", "s"]},
                    success_condition=(
                        SuccessCondition(kind="file_exists", file_path=save_path, timeout_sec=5.0)
                        if save_path
                        else SuccessCondition(kind="ui_changed", timeout_sec=3.5)
                    ),
                )
            )
            return out, cur_window

        # Pattern I: Observe / Snapshot
        if re.match(r"^(?:观察|查看|截屏|快照|读取界面|observe|snapshot|inspect)", c, re.IGNORECASE):
            out.append(
                PlanStep(
                    name="Capture UI observation snapshot",
                    intent=c,
                    action_kind="observe",
                    target=TargetSpec(window_query=cur_window) if cur_window else None,
                    params={"include_uia": True, "include_ocr": True},
                    success_condition=SuccessCondition(kind="none"),
                )
            )
            return out, cur_window

        return out, cur_window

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
        """Build a bounded local replan starting at failed_step_index while preserving prior steps."""
        if failed_step_index < 0 or failed_step_index >= len(plan.steps):
            raise ValueError(f"failed_step_index {failed_step_index} out of range for plan.")

        prefix = [s.model_copy(deep=True) for s in plan.steps[:failed_step_index]]
        failed = plan.steps[failed_step_index].model_copy(deep=True)
        tail = [s.model_copy(deep=True) for s in plan.steps[failed_step_index + 1 :]]
        replacement: list[PlanStep] = []

        wq = (
            (failed.target.window_query if failed.target else "")
            or context.active_window_title
            or plan.window_query
        )

        if failure_kind in ("WINDOW_CHANGED", "WINDOW_NOT_FOUND") and wq:
            replacement.append(
                PlanStep(
                    step_id=f"pstep-{uuid.uuid4().hex[:8]}",
                    name=f"Refocus window '{wq}' (replan)",
                    intent=f"Recover window focus before retrying '{failed.name}'",
                    action_kind="focus_window",
                    target=TargetSpec(window_query=wq),
                    success_condition=SuccessCondition(kind="window_present", window_query=wq, timeout_sec=5.0),
                )
            )
            failed.step_id = f"pstep-{uuid.uuid4().hex[:8]}"
            replacement.append(failed)
        elif failure_kind == "ELEMENT_NOT_FOUND" and failed.target is not None:
            # Refresh snapshot + relax overly strict role constraint + enable vision fallback on replan
            replacement.append(
                PlanStep(
                    step_id=f"pstep-{uuid.uuid4().hex[:8]}",
                    name="Re-observe UI before retry (replan)",
                    intent=f"Refresh UI snapshot after '{failure_kind}': {failure_reason}",
                    action_kind="observe",
                    target=TargetSpec(window_query=wq, window_id=failed.target.window_id),
                    params={"include_uia": True, "include_ocr": True, "force_refresh": True},
                    success_condition=SuccessCondition(kind="none"),
                )
            )
            relaxed_target = failed.target.model_copy(
                update={
                    "role": "",
                    "allow_vision_fallback": True,
                    "min_confidence": max(0.50, failed.target.min_confidence - 0.05),
                }
            )
            failed.step_id = f"pstep-{uuid.uuid4().hex[:8]}"
            failed.target = relaxed_target
            replacement.append(failed)
        else:
            # Generic safe local replan: observe current state before retrying the step once with fresh context
            replacement.append(
                PlanStep(
                    step_id=f"pstep-{uuid.uuid4().hex[:8]}",
                    name="Re-observe UI state (replan)",
                    intent=f"Diagnose '{failure_kind}': {failure_reason}",
                    action_kind="observe",
                    target=TargetSpec(window_query=wq) if wq else None,
                    params={"include_uia": True, "include_ocr": True, "force_refresh": True},
                    success_condition=SuccessCondition(kind="none"),
                )
            )
            failed.step_id = f"pstep-{uuid.uuid4().hex[:8]}"
            replacement.append(failed)

        return AgentPlan(
            plan_id=plan.plan_id,
            version=plan.version + 1,
            goal=plan.goal,
            source="replan",
            window_query=plan.window_query or wq,
            assumptions=[
                *plan.assumptions,
                f"Local replan v{plan.version + 1} at step #{failed_step_index + 1} due to {failure_kind}: {failure_reason}",
            ],
            steps=[*prefix, *replacement, *tail],
            budget=plan.budget,
        )
