"""Closed-loop AgentStepExecutor: Preconditions -> Confirmation Gate -> Resolve -> Execute -> Verify -> Recover (M1.5)."""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

from nekopilot.modules import gui_batch, gui_capture, gui_snapshot
from nekopilot.modules.agent.context import AgentTaskContext, BudgetExceededError
from nekopilot.modules.agent.models import WorkflowStep, WorkflowTask
from nekopilot.modules.agent.planner.models import PlanStep, TargetSpec
from nekopilot.modules.agent.recovery.dialog_detector import detect_unexpected_dialog
from nekopilot.modules.agent.recovery.models import DialogInfo, FailureKind, RecoveryDecision
from nekopilot.modules.agent.recovery.policy import RecoveryPolicy
from nekopilot.modules.agent.resolver.models import ResolveResult
from nekopilot.modules.agent.resolver.resolver import GuiResolver
from nekopilot.modules.agent.verifier.models import VerificationResult
from nekopilot.modules.agent.verifier.verifier import GuiVerifier
from nekopilot.modules.gui_indicator import notify_gui_control_activity
from nekopilot.security.automation import CancellationToken, TaskCancelledError
from nekopilot.security.gui_guard import GuiGuard, WindowInfo
from nekopilot.security.path_guard import SandboxViolationError


class AgentConfirmationRequired(Exception):
    """Raised when a step must pause safely in WAITING/NEEDS_CONFIRMATION for explicit user approval."""

    def __init__(
        self,
        reason: str,
        *,
        failure_kind: FailureKind = "IRREVERSIBLE_BLOCKED",
        candidates: list[dict[str, Any]] | None = None,
        verification: dict[str, Any] | None = None,
        dialog: dict[str, Any] | None = None,
        post_action: bool = False,
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.failure_kind = failure_kind
        self.candidates = list(candidates or [])
        self.verification = verification
        self.dialog = dialog
        self.post_action = bool(post_action)


class AgentLocalReplanRequested(Exception):
    """Raised when bounded recovery escalates to a local replan of remaining steps."""

    def __init__(
        self,
        reason: str,
        *,
        failure_kind: FailureKind,
        observation: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.failure_kind = failure_kind
        self.observation = dict(observation or {})


def _candidate_summary(res: ResolveResult) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for cand in res.candidates[:5]:
        out.append(
            {
                "element_id": cand.element.element_id,
                "ref": cand.element.ref,
                "name": cand.element.name,
                "control_type": cand.element.control_type,
                "source": cand.element.source,
                "score": cand.score,
                "rel_x": cand.element.rel_x,
                "rel_y": cand.element.rel_y,
                "reasons": list(cand.reasons),
            }
        )
    return out


class AgentStepExecutor:
    """Executes a single semantic PlanStep through Resolver -> Action -> Verifier -> RecoveryPolicy."""

    def __init__(
        self,
        runtime: Any,
        *,
        resolver: GuiResolver | None = None,
        verifier: GuiVerifier | None = None,
        recovery_policy: RecoveryPolicy | None = None,
        execute_batch_fn: Callable[..., dict[str, Any]] | None = None,
        focus_hwnd_fn: Callable[[int], Any] | None = None,
        manage_window_fn: Callable[[WindowInfo, str], dict[str, Any]] | None = None,
        launch_app_fn: Callable[[str, list[str], bool], dict[str, Any]] | None = None,
        detect_dialog_fn: Callable[..., DialogInfo | None] | None = None,
    ) -> None:
        self.runtime = runtime
        self.resolver = resolver or GuiResolver(runtime)
        self.verifier = verifier or GuiVerifier(runtime, resolver=self.resolver)
        self.recovery_policy = recovery_policy or RecoveryPolicy()
        self._execute_batch = execute_batch_fn or gui_batch.execute_gui_action_batch
        self._focus_hwnd = focus_hwnd_fn or gui_capture._focus_hwnd
        self._manage_window = manage_window_fn or self._default_manage_window
        self._launch_app = launch_app_fn or self._default_launch_app
        self._detect_dialog = detect_dialog_fn or detect_unexpected_dialog

    def _emit_event(
        self,
        task_id: str,
        event_type: str,
        message: str,
        *,
        level: str = "INFO",
        payload: dict[str, Any] | None = None,
    ) -> None:
        try:
            self.runtime.task_manager.store.append_event(
                task_id,
                event_type,
                message,
                level=level,
                payload=payload,
            )
        except Exception:
            pass

    def _notify_gui(
        self,
        action_label: str,
        *,
        target_hwnd: int = 0,
        fullscreen: bool = False,
        click_point: tuple[int, int] | None = None,
    ) -> None:
        notify_gui_control_activity(
            enabled=bool(self.runtime.config.modules.gui.show_control_indicator),
            action_label=action_label,
            panic_hotkey=self.runtime.config.server.panic_hotkey or "Ctrl+Alt+Shift+K",
            target_hwnd=target_hwnd,
            fullscreen=fullscreen,
            click_point=click_point,
        )

    def _release_inputs_safely(self, reason: str) -> None:
        try:
            self.runtime.automation.input_state.release_all(reason)
        except Exception:
            pass

    def _default_manage_window(self, win: WindowInfo, operation: str) -> dict[str, Any]:
        op = (operation or "focus").strip().lower()
        if op == "focus":
            self._focus_hwnd(win.hwnd)
            return {"ok": True, "operation": "focus", "window_id": win.hwnd, "title": win.title}
        if os.name == "nt":
            import win32con  # type: ignore
            import win32gui  # type: ignore

            if op == "minimize":
                win32gui.ShowWindow(win.hwnd, win32con.SW_MINIMIZE)
            elif op == "maximize":
                win32gui.ShowWindow(win.hwnd, win32con.SW_MAXIMIZE)
            elif op == "restore":
                win32gui.ShowWindow(win.hwnd, win32con.SW_RESTORE)
            elif op == "close":
                win32gui.PostMessage(win.hwnd, win32con.WM_CLOSE, 0, 0)
            else:
                raise ValueError(f"Unsupported window_manage operation '{op}'.")
            return {"ok": True, "operation": op, "window_id": win.hwnd, "title": win.title}
        raise RuntimeError("Window management is only supported on Windows.")

    def _default_launch_app(self, app_alias: str, args: list[str], elevate: bool) -> dict[str, Any]:
        cfg = self.runtime.config.modules.system
        turbo = bool(self.runtime.config.server.turbo_mode)
        app_rule = cfg.allowed_apps.get(app_alias)
        clean_args: list[str] = []

        if app_rule is not None:
            exe_str = str(Path(str(app_rule.executable).strip()))
            if not Path(exe_str).exists():
                raise FileNotFoundError(f"Configured executable for '{app_alias}' was not found: {exe_str}")
            if args:
                if not app_rule.allow_args and not turbo:
                    raise SandboxViolationError(
                        "APP_ARGS_FORBIDDEN",
                        f"Arguments are disabled for app alias '{app_alias}'.",
                    )
                for a in args:
                    if "\x00" in a or "\n" in a or "\r" in a:
                        raise SandboxViolationError("INVALID_ARG", "Control chars forbidden in app args.")
                    clean_args.append(str(a))
        elif turbo:
            exe_str = app_alias.strip()
            if not exe_str:
                raise ValueError("app_alias must be non-empty.")
            clean_args = [str(a) for a in args]
        else:
            raise SandboxViolationError(
                "APP_NOT_ALLOWED",
                f"Application alias '{app_alias}' is not in system.allowed_apps.",
            )

        if elevate and not (cfg.allow_elevated_launch or (app_rule is not None and app_rule.allow_elevate)):
            raise SandboxViolationError(
                "ELEVATED_LAUNCH_FORBIDDEN",
                f"Elevated launch is disabled for '{app_alias}'.",
            )

        from nekopilot.security.auth import scrub_internal_secrets_env

        creationflags = 0
        if os.name == "nt":
            creationflags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        proc = subprocess.Popen(
            [exe_str, *clean_args],
            env=scrub_internal_secrets_env(self.runtime.config.auth),
            creationflags=creationflags,
            close_fds=True,
        )
        try:
            self.runtime.track_managed_process(proc.pid, app_alias, exe_str)
        except Exception:
            pass
        return {
            "ok": True,
            "pid": proc.pid,
            "app_alias": app_alias,
            "executable": exe_str,
        }

    # ------------------------------------------------------------------
    # Recovery dispatch helper
    # ------------------------------------------------------------------

    def _apply_recovery_decision(
        self,
        *,
        task: WorkflowTask,
        plan_step: PlanStep,
        context: AgentTaskContext,
        decision: RecoveryDecision,
        candidates: list[dict[str, Any]] | None = None,
        verification: dict[str, Any] | None = None,
        token: CancellationToken,
        post_action: bool = False,
    ) -> tuple[bool, bool]:
        """Apply RecoveryDecision.

        Returns (should_continue_loop, force_refresh_next).
        Raises AgentConfirmationRequired / AgentLocalReplanRequested / RuntimeError when stopping the step.
        """
        self._emit_event(
            task.task_id,
            f"RECOVER_{decision.action}",
            decision.reason,
            level="WARNING" if decision.action in ("REQUEST_CONFIRMATION", "ABORT_SAFE") else "INFO",
            payload={
                "step_id": plan_step.step_id,
                "failure_kind": decision.failure_kind,
                "action": decision.action,
                "recoveries_used": context.total_recoveries,
                "replans_used": context.replan_count,
                "dialog": decision.dialog.model_dump() if decision.dialog else None,
            },
        )

        if decision.should_release_inputs:
            self._release_inputs_safely(f"recovery:{decision.failure_kind}")

        if decision.action == "REQUEST_CONFIRMATION":
            raise AgentConfirmationRequired(
                decision.reason,
                failure_kind=decision.failure_kind,
                candidates=candidates,
                verification=verification,
                dialog=decision.dialog.model_dump() if decision.dialog else None,
                post_action=post_action,
            )

        if decision.action == "ABORT_SAFE":
            raise RuntimeError(decision.reason)

        if decision.action == "LOCAL_REPLAN":
            raise AgentLocalReplanRequested(
                decision.reason,
                failure_kind=decision.failure_kind,
                observation={
                    "active_window_id": context.active_window_id,
                    "active_window_title": context.active_window_title,
                    "active_process_name": context.active_process_name,
                    "candidates": candidates or [],
                    "verification": verification,
                },
            )

        # Bounded in-step recovery actions
        try:
            context.consume_recovery(plan_step.step_id)
        except BudgetExceededError as exc:
            self._release_inputs_safely("budget_exceeded")
            raise RuntimeError(str(exc)) from exc

        if decision.action == "REFRESH_AND_RETRY":
            token.sleep(0.25)
            return True, True

        if decision.action == "REFOCUS_WINDOW":
            win = self.resolver.resolve_window(plan_step.target, context=context)
            if win is not None:
                try:
                    self._focus_hwnd(win.hwnd)
                    context.update_window(win.to_dict())
                except Exception:
                    pass
            token.sleep(0.25)
            return True, True

        if decision.action == "HANDLE_DIALOG" and decision.dialog is not None:
            dismissed = self._dismiss_benign_dialog(decision.dialog, token)
            if not dismissed:
                raise AgentConfirmationRequired(
                    f"Could not automatically dismiss dialog '{decision.dialog.title}'; user review required.",
                    failure_kind="UNEXPECTED_DIALOG",
                    dialog=decision.dialog.model_dump(),
                    post_action=post_action,
                )
            token.sleep(0.3)
            return True, True

        raise RuntimeError(f"Unsupported recovery action '{decision.action}'.")

    def _dismiss_benign_dialog(self, dialog: DialogInfo, token: CancellationToken) -> bool:
        """Attempt to dismiss a verified non-destructive informational dialog using its suggested button labels."""
        if dialog.is_high_risk:
            return False
        for label in dialog.suggested_dismiss_labels:
            token.raise_if_cancelled()
            res = self.resolver.resolve(
                TargetSpec(
                    window_id=dialog.window_id,
                    text=label,
                    role="Button",
                    allow_vision_fallback=False,
                    min_confidence=0.65,
                ),
                force_refresh=True,
            )
            if res.status == "RESOLVED" and res.chosen is not None:
                guard = GuiGuard(self.runtime.config)
                self._execute_batch(
                    runtime=self.runtime,
                    guard=guard,
                    cfg=self.runtime.config.modules.gui,
                    turbo=self.runtime.config.server.turbo_mode,
                    notify_gui=self._notify_gui,
                    window_id=dialog.window_id,
                    steps=[{"type": "click", "rel_x": res.chosen.rel_x, "rel_y": res.chosen.rel_y}],
                    verify_visual_change=False,
                    cancellation_token=token,
                )
                return True
        return False

    # ------------------------------------------------------------------
    # Main step execution loop
    # ------------------------------------------------------------------

    def execute_step(
        self,
        task: WorkflowTask,
        wf_step: WorkflowStep,
        plan_step: PlanStep,
        context: AgentTaskContext,
        token: CancellationToken,
        *,
        is_confirmed: bool = False,
        prior_pause_kind: str = "",
        on_confirmation_consumed: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        token.raise_if_cancelled()

        confirmation_consumed = False

        def _consume_confirmation_once() -> None:
            nonlocal confirmation_consumed
            if confirmation_consumed or not is_confirmed:
                return
            confirmation_consumed = True
            if on_confirmation_consumed is not None:
                on_confirmation_consumed()

        # 0. If this step previously paused at post-action verification/dialog confirmation
        #    (VERIFICATION_FAILED / POST_ACTION:*), approving confirms the already-executed
        #    action without replaying its side effect!
        if is_confirmed and (
            prior_pause_kind == "VERIFICATION_FAILED" or prior_pause_kind.startswith("POST_ACTION:")
        ):
            _consume_confirmation_once()
            self._emit_event(
                task.task_id,
                "VERIFY_CONFIRMED",
                f"User confirmed post-action outcome ({prior_pause_kind}) for step '{plan_step.name or plan_step.step_id}'.",
                payload={"step_id": plan_step.step_id, "action_kind": plan_step.action_kind, "prior_pause_kind": prior_pause_kind},
            )
            return {
                "ok": True,
                "action_kind": plan_step.action_kind,
                "confirmed_post_verification": True,
            }

        # 1. Input state safety check before executing any step
        if self.runtime.automation.input_state.has_held_inputs():
            decision = self.recovery_policy.decide(
                "INPUT_STATE_DIRTY",
                plan_step,
                context,
                detail="held inputs present before step start",
            )
            self._apply_recovery_decision(
                task=task,
                plan_step=plan_step,
                context=context,
                decision=decision,
                token=token,
            )

        # 2. Pre-execution confirmation gate (BEFORE side effects!)
        if (plan_step.requires_confirmation or plan_step.irreversible) and not is_confirmed:
            reason = (
                plan_step.confirmation_reason
                or f"Step '{plan_step.name or plan_step.action_kind}' is classified as {plan_step.risk_level} risk / irreversible and requires confirmation."
            )
            self._emit_event(
                task.task_id,
                "CONFIRM_REQUIRED",
                reason,
                level="WARNING",
                payload={
                    "step_id": plan_step.step_id,
                    "action_kind": plan_step.action_kind,
                    "risk_level": plan_step.risk_level,
                    "irreversible": plan_step.irreversible,
                },
            )
            raise AgentConfirmationRequired(reason, failure_kind="IRREVERSIBLE_BLOCKED")

        force_refresh = False
        while True:
            token.raise_if_cancelled()

            # 3. Check preconditions
            pre_fail = self._check_preconditions(plan_step, context, token)
            if pre_fail is not None:
                fkind, fdetail = pre_fail
                decision = self.recovery_policy.decide(fkind, plan_step, context, detail=fdetail)
                _, force_refresh = self._apply_recovery_decision(
                    task=task,
                    plan_step=plan_step,
                    context=context,
                    decision=decision,
                    token=token,
                )
                continue

            # 4. Target resolution (when step operates on a semantic UI target)
            resolve_res: ResolveResult | None = None
            needs_resolve = (
                plan_step.action_kind in ("click", "double_click", "right_click", "type_text", "scroll")
                and plan_step.target is not None
                and plan_step.target.has_selector()
            )
            if needs_resolve and plan_step.target is not None:
                resolve_res = self.resolver.resolve(
                    plan_step.target,
                    context=context,
                    action_kind=plan_step.action_kind,
                    force_refresh=force_refresh,
                )
                cands = _candidate_summary(resolve_res)
                self._emit_event(
                    task.task_id,
                    f"RESOLVE_{resolve_res.status}",
                    resolve_res.reason or f"Resolve status: {resolve_res.status}",
                    level="INFO" if resolve_res.status == "RESOLVED" else "WARNING",
                    payload={
                        "step_id": plan_step.step_id,
                        "status": resolve_res.status,
                        "confidence": resolve_res.confidence,
                        "window_id": resolve_res.window_id,
                        "used_sources": resolve_res.used_sources,
                        "candidates": cands,
                    },
                )
                if resolve_res.status != "RESOLVED" or resolve_res.chosen is None:
                    # If the user explicitly confirmed this step after an AMBIGUOUS / LOW_CONFIDENCE pause,
                    # honor the approval by selecting the top-ranked candidate instead of looping forever.
                    if (
                        is_confirmed
                        and not confirmation_consumed
                        and resolve_res.status in ("AMBIGUOUS", "LOW_CONFIDENCE")
                        and (resolve_res.chosen is not None or bool(resolve_res.candidates))
                    ):
                        picked = resolve_res.chosen or resolve_res.candidates[0].element
                        resolve_res.chosen = picked
                        resolve_res.status = "RESOLVED"
                        self._emit_event(
                            task.task_id,
                            "CONFIRM_OVERRIDE_RESOLVE",
                            f"Proceeding with top candidate '{picked.name}' after explicit user confirmation.",
                            payload={
                                "step_id": plan_step.step_id,
                                "element_id": picked.element_id,
                                "confidence": resolve_res.confidence,
                            },
                        )
                    else:
                        fkind_map: dict[str, FailureKind] = {
                            "AMBIGUOUS": "AMBIGUOUS_TARGET",
                            "LOW_CONFIDENCE": "LOW_CONFIDENCE",
                            "WINDOW_MISMATCH": "WINDOW_NOT_FOUND",
                            "NOT_FOUND": "ELEMENT_NOT_FOUND",
                        }
                        fkind = fkind_map.get(resolve_res.status, "ELEMENT_NOT_FOUND")
                        dlg: DialogInfo | None = None
                        if fkind == "ELEMENT_NOT_FOUND":
                            dlg = self._detect_dialog(
                                self.runtime,
                                expected_window_id=context.active_window_id,
                                expected_process=context.active_process_name,
                            )
                            if dlg is not None:
                                fkind = "UNEXPECTED_DIALOG"
                        decision = self.recovery_policy.decide(
                            fkind,
                            plan_step,
                            context,
                            dialog=dlg,
                            detail=resolve_res.reason,
                        )
                        _, force_refresh = self._apply_recovery_decision(
                            task=task,
                            plan_step=plan_step,
                            context=context,
                            decision=decision,
                            candidates=cands,
                            token=token,
                        )
                        continue

            # 5. Execute action
            started_at = time.time()
            before_image: Any = None
            target_win_id = (
                (resolve_res.window_id if resolve_res and resolve_res.window_id else 0)
                or (plan_step.target.window_id if plan_step.target and plan_step.target.window_id else 0)
                or context.active_window_id
            )
            if (
                plan_step.success_condition.kind == "ui_changed"
                and plan_step.action_kind not in ("click", "double_click", "right_click", "type_text", "hotkey", "scroll", "gui_batch")
                and target_win_id > 0
            ):
                try:
                    win = GuiGuard(self.runtime.config).verify_window_allowed(target_win_id)
                    before_image, _, _ = gui_capture._grab_window_pil(win, prefer_background=True)
                except Exception:
                    before_image = None

            # Consume one-time confirmation token IMMEDIATELY before triggering side effects,
            # so any post-action verification failure/pause can NEVER replay an irreversible action.
            if is_confirmed and not confirmation_consumed:
                _consume_confirmation_once()

            try:
                action_res = self._dispatch_action(plan_step, context, resolve_res, token)
            except TaskCancelledError:
                self._release_inputs_safely("step_cancelled")
                raise
            except SandboxViolationError as exc:
                decision = self.recovery_policy.decide(
                    "SANDBOX_BLOCKED",
                    plan_step,
                    context,
                    detail=f"{exc.code}: {exc}",
                )
                self._apply_recovery_decision(
                    task=task,
                    plan_step=plan_step,
                    context=context,
                    decision=decision,
                    token=token,
                )
            except TimeoutError as exc:
                decision = self.recovery_policy.decide(
                    "STEP_TIMEOUT",
                    plan_step,
                    context,
                    detail=str(exc),
                )
                self._apply_recovery_decision(
                    task=task,
                    plan_step=plan_step,
                    context=context,
                    decision=decision,
                    token=token,
                )

            self._emit_event(
                task.task_id,
                "EXECUTE_ACTION",
                f"Executed {plan_step.action_kind} for step '{plan_step.name or plan_step.step_id}'.",
                payload={
                    "step_id": plan_step.step_id,
                    "action_kind": plan_step.action_kind,
                    "window_id": context.active_window_id,
                },
            )

            # 6. Verify post-condition via GuiVerifier (M1.3)
            # Only pass explicit target.window_query (never stale context.active_window_title),
            # so dynamic title changes on the same HWND do not break post-action verification.
            vres: VerificationResult = self.verifier.verify(
                plan_step.success_condition,
                action_kind=plan_step.action_kind,
                window_id=context.active_window_id,
                window_query=(plan_step.target.window_query if plan_step.target else ""),
                action_result=action_res,
                target=plan_step.target,
                target_element=resolve_res.chosen.model_dump() if (resolve_res and resolve_res.chosen) else None,
                context=context,
                started_at=started_at,
                before_image=before_image,
                cancellation_token=token,
            )
            vdict = vres.model_dump()
            self._emit_event(
                task.task_id,
                f"VERIFY_{vres.status}",
                vres.summary or f"Verification status: {vres.status}",
                level="INFO" if vres.status == "SUCCESS" else "WARNING",
                payload={
                    "step_id": plan_step.step_id,
                    "verification": vdict,
                },
            )

            if vres.status == "SUCCESS":
                return {
                    "ok": True,
                    "action_kind": plan_step.action_kind,
                    "action_result": action_res,
                    "resolved": (
                        {
                            "element_id": resolve_res.chosen.element_id,
                            "name": resolve_res.chosen.name,
                            "source": resolve_res.chosen.source,
                            "confidence": resolve_res.confidence,
                            "rel_x": resolve_res.chosen.rel_x,
                            "rel_y": resolve_res.chosen.rel_y,
                        }
                        if resolve_res and resolve_res.chosen
                        else None
                    ),
                    "verification": vdict,
                }

            if vres.status == "NEEDS_CONFIRMATION":
                raise AgentConfirmationRequired(
                    vres.summary or "Verification requires explicit human confirmation.",
                    failure_kind="VERIFICATION_FAILED",
                    verification=vdict,
                    post_action=True,
                )

            # Verification FAILED or UNCERTAIN -> never claim SUCCESS, invoke RecoveryPolicy!
            fkind_v: FailureKind = "SANDBOX_BLOCKED" if vres.sandbox_blocked else (
                "STATE_MISMATCH" if vres.status == "UNCERTAIN" else "VERIFICATION_FAILED"
            )
            dlg_v: DialogInfo | None = None
            if not vres.sandbox_blocked:
                dlg_v = self._detect_dialog(
                    self.runtime,
                    expected_window_id=context.active_window_id,
                    expected_process=context.active_process_name,
                )
                if dlg_v is not None:
                    fkind_v = "UNEXPECTED_DIALOG"

            decision = self.recovery_policy.decide(
                fkind_v,
                plan_step,
                context,
                dialog=dlg_v,
                detail=vres.summary,
            )
            _, force_refresh = self._apply_recovery_decision(
                task=task,
                plan_step=plan_step,
                context=context,
                decision=decision,
                verification=vdict,
                token=token,
                post_action=True,
            )

    def _check_preconditions(
        self,
        plan_step: PlanStep,
        context: AgentTaskContext,
        token: CancellationToken,
    ) -> tuple[FailureKind, str] | None:
        for pre in plan_step.preconditions:
            token.raise_if_cancelled()
            if pre.kind in ("window_exists", "window_active"):
                spec = TargetSpec(
                    window_id=context.active_window_id or None,
                    window_query=pre.window_query or (plan_step.target.window_query if plan_step.target else ""),
                )
                win = self.resolver.resolve_window(spec, context=context)
                if win is None:
                    return ("WINDOW_NOT_FOUND", f"Precondition {pre.kind} failed for query={spec.window_query!r}")
                context.update_window(win.to_dict())
            elif pre.kind == "element_exists":
                spec = TargetSpec(
                    window_id=context.active_window_id or None,
                    window_query=pre.window_query,
                    text=pre.text,
                    role=pre.role,
                    automation_id=pre.automation_id,
                    allow_vision_fallback=False,
                )
                rres = self.resolver.resolve(spec, context=context)
                if rres.status != "RESOLVED":
                    return ("ELEMENT_NOT_FOUND", f"Precondition element_exists failed ({rres.status})")
        return None

    def _dispatch_action(
        self,
        plan_step: PlanStep,
        context: AgentTaskContext,
        resolve_res: ResolveResult | None,
        token: CancellationToken,
    ) -> dict[str, Any]:
        kind = plan_step.action_kind
        p = dict(plan_step.params or {})
        guard = GuiGuard(self.runtime.config)

        if kind in ("noop", "verify"):
            return {"ok": True, "action_kind": kind}

        if kind == "sleep":
            ms = float(p.get("ms") or (float(p.get("seconds", 0.5)) * 1000.0))
            ms = max(0.0, min(ms, 30_000.0))
            token.sleep(ms / 1000.0)
            return {"ok": True, "slept_ms": ms}

        if kind == "observe":
            win = self.resolver.resolve_window(plan_step.target, context=context)
            wid = win.hwnd if win is not None else 0
            if win is not None:
                context.update_window(win.to_dict())
            snap = gui_snapshot.build_gui_snapshot(
                runtime=self.runtime,
                win=win,
                window_id=wid,
                include_uia=bool(p.get("include_uia", wid != 0)),
                include_ocr=bool(p.get("include_ocr", True)),
                region=p.get("region"),
                prefer_background=bool(p.get("background", True)),
            )
            return snap

        if kind == "app_launch":
            app_alias = str(p.get("app_alias") or "").strip()
            args = [str(a) for a in (p.get("args") or [])]
            elevate = bool(p.get("elevate", False))
            return self._launch_app(app_alias, args, elevate)

        if kind == "focus_window":
            win = self.resolver.resolve_window(plan_step.target, context=context)
            if win is None:
                raise RuntimeError(f"Window not found for focus_window (target={plan_step.target}).")
            self._focus_hwnd(win.hwnd)
            context.update_window(win.to_dict())
            return {"ok": True, "window": win.to_dict()}

        if kind == "window_manage":
            win = self.resolver.resolve_window(plan_step.target, context=context)
            if win is None:
                raise RuntimeError(f"Window not found for window_manage (target={plan_step.target}).")
            op = str(p.get("operation") or p.get("action") or "focus").strip().lower()
            context.update_window(win.to_dict())
            return self._manage_window(win, op)

        if kind == "wait_for_window":
            wq = str(p.get("query") or (plan_step.target.window_query if plan_step.target else "")).strip()
            timeout_sec = max(0.2, min(float(p.get("timeout_sec", 8.0)), 30.0))
            poll_sec = max(0.1, min(float(p.get("poll_interval_sec", 0.35)), 2.0))
            deadline = time.monotonic() + timeout_sec
            while True:
                token.raise_if_cancelled()
                win = self.resolver.resolve_window(TargetSpec(window_query=wq), context=context)
                if win is not None:
                    context.update_window(win.to_dict())
                    return {"found": True, "window": win.to_dict()}
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return {"found": False, "timed_out": True, "query": wq}
                token.sleep(min(poll_sec, rem))

        if kind == "wait_for_text":
            return {"ok": True, "action_kind": "wait_for_text"}

        # All input actions go through gui_batch.execute_gui_action_batch for DesktopInputLock + InputStateTracker safety
        win_id = (
            (resolve_res.window_id if resolve_res and resolve_res.window_id else 0)
            or (plan_step.target.window_id if plan_step.target and plan_step.target.window_id else 0)
            or context.active_window_id
        )
        batch_steps: list[dict[str, Any]] = []
        if kind in ("click", "double_click", "right_click"):
            if resolve_res and resolve_res.chosen is not None:
                rx, ry = resolve_res.chosen.rel_x, resolve_res.chosen.rel_y
            else:
                rx, ry = int(p.get("rel_x", 0)), int(p.get("rel_y", 0))
            batch_steps.append({"type": kind, "rel_x": rx, "rel_y": ry})
        elif kind == "scroll":
            if resolve_res and resolve_res.chosen is not None:
                rx, ry = resolve_res.chosen.rel_x, resolve_res.chosen.rel_y
            else:
                rx, ry = int(p.get("rel_x", 0)), int(p.get("rel_y", 0))
            batch_steps.append(
                {
                    "type": "scroll",
                    "rel_x": rx,
                    "rel_y": ry,
                    "scroll_delta": int(p.get("scroll_delta", -3)),
                }
            )
        elif kind == "type_text":
            txt = str(p.get("text") or "")
            if resolve_res and resolve_res.chosen is not None:
                batch_steps.append(
                    {
                        "type": "click",
                        "rel_x": resolve_res.chosen.rel_x,
                        "rel_y": resolve_res.chosen.rel_y,
                    }
                )
            batch_steps.append(
                {
                    "type": "type",
                    "text": txt,
                    "paste_via_clipboard": bool(p.get("paste_via_clipboard", False)),
                }
            )
            if p.get("press_enter"):
                batch_steps.append({"type": "hotkey", "keys": ["enter"]})
        elif kind == "hotkey":
            keys = p.get("keys") or []
            batch_steps.append({"type": "hotkey", "keys": list(keys)})
        elif kind == "gui_batch":
            raw_steps = p.get("steps")
            if not isinstance(raw_steps, list) or not raw_steps:
                raise ValueError("gui_batch PlanStep requires non-empty params.steps.")
            batch_steps = list(raw_steps)
        else:
            raise ValueError(f"Unsupported PlanActionKind '{kind}'.")

        return self._execute_batch(
            runtime=self.runtime,
            guard=guard,
            cfg=self.runtime.config.modules.gui,
            turbo=self.runtime.config.server.turbo_mode,
            notify_gui=self._notify_gui,
            window_id=win_id,
            steps=batch_steps,
            background=p.get("background"),
            verify_visual_change=bool(p.get("verify_visual_change", plan_step.success_condition.kind == "ui_changed")),
            ocr_after=bool(p.get("ocr_after", False)),
            observe_after=str(p.get("observe_after") or "none"),  # type: ignore[arg-type]
            cancellation_token=token,
        )
