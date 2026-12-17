"""M2 deterministic workflow TaskManager with SQLite checkpoints, idempotency protection, and M0 Panic integration."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

from nekopilot.modules.agent.models import (
    TERMINAL_TASK_STATUSES,
    TaskType,
    WorkflowStep,
    WorkflowTask,
    WorkflowTemplate,
    utc_iso_now,
)
from nekopilot.modules.agent.workflow_store import WorkflowStore
from nekopilot.security.automation import CancellationToken, TaskCancelledError
from nekopilot.security.path_guard import SandboxViolationError

logger = logging.getLogger("nekopilot.agent.task_manager")

ActionHandler = Callable[[WorkflowTask, WorkflowStep, CancellationToken], dict[str, Any]]
TemplateBuilder = Callable[[dict[str, Any]], tuple[str, list[dict[str, Any]]]]


class TaskManager:
    """Runs multi-step automation tasks with step-level SQLite persistence, idempotency, and safe resume."""

    def __init__(self, runtime: Any, store: WorkflowStore | None = None) -> None:
        self.runtime = runtime
        self.store = store or WorkflowStore(runtime.cache_dir / "workflows.db")
        self._lock = threading.RLock()
        self._threads: dict[str, threading.Thread] = {}
        self._handlers: dict[str, ActionHandler] = {}
        self._templates: dict[str, tuple[WorkflowTemplate, TemplateBuilder]] = {}

        self._register_builtin_handlers()
        self._register_builtin_templates()

    def register_action_handler(self, action: str, handler: ActionHandler) -> None:
        key = (action or "").strip().lower()
        if not key:
            raise ValueError("Action name must be non-empty.")
        with self._lock:
            self._handlers[key] = handler

    def register_workflow_template(
        self,
        template: WorkflowTemplate,
        builder: TemplateBuilder,
    ) -> None:
        with self._lock:
            self._templates[template.workflow_id] = (template, builder)

    def _register_builtin_handlers(self) -> None:
        self.register_action_handler("noop", self._handle_noop)
        self.register_action_handler("checkpoint", self._handle_noop)
        self.register_action_handler("sleep", self._handle_sleep)
        self.register_action_handler("gui_snapshot", self._handle_gui_snapshot)
        self.register_action_handler("gui_batch", self._handle_gui_batch)
        self.register_action_handler("gui_wait_for", self._handle_gui_wait_for)

    def _register_builtin_templates(self) -> None:
        def _build_focus_and_snapshot(params: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
            query = str(params.get("window_query") or "").strip()
            if not query:
                raise ValueError("Template 'wait_and_snapshot' requires param 'window_query'.")
            timeout_sec = float(params.get("timeout_sec") or 10.0)
            region = str(params.get("region") or "").strip()
            return (
                f"Wait & Snapshot ({query})",
                [
                    {
                        "name": f"Wait for window '{query}'",
                        "action": "gui_wait_for",
                        "params": {
                            "target_type": "window",
                            "query": query,
                            "timeout_sec": timeout_sec,
                        },
                        "verify": {"expect_found": True},
                    },
                    {
                        "name": "Capture semantic snapshot",
                        "action": "gui_snapshot",
                        "params": {
                            "window_id": "$prev.window.window_id",
                            "region": region,
                        },
                    },
                ],
            )

        self.register_workflow_template(
            WorkflowTemplate(
                workflow_id="wait_and_snapshot",
                name="Wait for Window & Capture Snapshot",
                description="Wait until a target desktop window appears, then capture a @uN semantic snapshot (supports optional ROI region).",
                task_type="GUI_WORKFLOW",
                param_schema={
                    "window_query": "Substring of target window title or process name (required)",
                    "timeout_sec": "Wait timeout in seconds (optional, default 10)",
                    "region": "Optional ROI preset ('bottom_right', 'bottom', etc.) or 'x,y,w,h'",
                },
            ),
            _build_focus_and_snapshot,
        )

    # ------------------------------------------------------------------
    # Built-in step handlers
    # ------------------------------------------------------------------

    def _resolve_param_refs(self, params: dict[str, Any], prev_result: dict[str, Any] | None) -> dict[str, Any]:
        """Resolve simple '$prev.a.b' references from the previous step's result dict."""
        if not prev_result:
            return dict(params)

        def _lookup(path: str) -> Any:
            cur: Any = prev_result
            for part in path.split("."):
                if isinstance(cur, dict) and part in cur:
                    cur = cur[part]
                else:
                    return None
            return cur

        resolved: dict[str, Any] = {}
        for k, v in params.items():
            if isinstance(v, str) and v.startswith("$prev."):
                val = _lookup(v[len("$prev.") :])
                resolved[k] = val if val is not None else v
            else:
                resolved[k] = v
        return resolved

    def _handle_noop(
        self, task: WorkflowTask, step: WorkflowStep, token: CancellationToken
    ) -> dict[str, Any]:
        token.raise_if_cancelled()
        return {"ok": True, "action": step.action, "params": dict(step.params)}

    def _handle_sleep(
        self, task: WorkflowTask, step: WorkflowStep, token: CancellationToken
    ) -> dict[str, Any]:
        ms = float(step.params.get("ms", 0.0))
        if ms <= 0 and "seconds" in step.params:
            ms = float(step.params["seconds"]) * 1000.0
        ms = max(0.0, min(ms, 30_000.0))
        token.sleep(ms / 1000.0)
        return {"ok": True, "slept_ms": ms}

    def _handle_gui_snapshot(
        self, task: WorkflowTask, step: WorkflowStep, token: CancellationToken
    ) -> dict[str, Any]:
        token.raise_if_cancelled()
        from nekopilot.modules import gui_snapshot as snap_mod
        from nekopilot.security.gui_guard import GuiGuard

        p = step.params
        wid = int(p.get("window_id") or 0)
        guard = GuiGuard(self.runtime.config)
        win = guard.verify_window_allowed(wid) if wid != 0 else None
        return snap_mod.build_gui_snapshot(
            runtime=self.runtime,
            win=win,
            window_id=wid,
            include_uia=bool(p.get("include_uia", wid != 0)),
            include_ocr=bool(p.get("include_ocr", True)),
            max_depth=int(p.get("max_depth", 5)),
            max_elements=int(p.get("max_elements", 150)),
            query=str(p.get("query") or ""),
            region=p.get("region") or None,
            ocr_upscale=float(p.get("ocr_upscale") or 0.0),
            ocr_language=str(p.get("ocr_language") or ""),
            prefer_background=bool(p.get("background", True)),
        )

    def _handle_gui_batch(
        self, task: WorkflowTask, step: WorkflowStep, token: CancellationToken
    ) -> dict[str, Any]:
        token.raise_if_cancelled()
        from nekopilot.modules import gui_batch
        from nekopilot.security.gui_guard import GuiGuard

        p = step.params
        wid = int(p.get("window_id") or 0)
        steps_list = p.get("steps")
        if not isinstance(steps_list, list) or not steps_list:
            raise ValueError("gui_batch step requires non-empty params.steps list.")
        guard = GuiGuard(self.runtime.config)
        return gui_batch.execute_gui_action_batch(
            runtime=self.runtime,
            guard=guard,
            cfg=self.runtime.config.modules.gui,
            turbo=self.runtime.config.server.turbo_mode,
            window_id=wid,
            steps=steps_list,
            background=p.get("background"),
            step_delay_ms=int(p.get("step_delay_ms", 80)),
            verify_visual_change=bool(p.get("verify_visual_change", True)),
            ocr_after=bool(p.get("ocr_after", False)),
            observe_after=str(p.get("observe_after") or "none"),  # type: ignore[arg-type]
            observe_delay_ms=int(p.get("observe_delay_ms", 150)),
            ocr_language=str(p.get("ocr_language") or ""),
            retry_foreground_on_no_change=bool(p.get("retry_foreground_on_no_change", False)),
        )

    def _handle_gui_wait_for(
        self, task: WorkflowTask, step: WorkflowStep, token: CancellationToken
    ) -> dict[str, Any]:
        from nekopilot.security.gui_guard import GuiGuard

        p = step.params
        target_type = str(p.get("target_type") or "window").strip().lower()
        query = str(p.get("query") or "").strip()
        if not query:
            raise ValueError("gui_wait_for step requires non-empty params.query.")
        timeout_sec = max(0.2, min(float(p.get("timeout_sec", 10.0)), 30.0))
        poll_sec = max(0.1, min(float(p.get("poll_interval_sec", 0.4)), 2.0))
        guard = GuiGuard(self.runtime.config)
        q_low = query.lower()
        started = time.monotonic()
        deadline = started + timeout_sec
        attempts = 0
        while True:
            token.raise_if_cancelled()
            attempts += 1
            if target_type == "window":
                for w in guard.list_allowed_windows(include_untitled=False):
                    if q_low in w.title.lower() or q_low in w.process_name.lower():
                        return {
                            "found": True,
                            "target_type": target_type,
                            "query": query,
                            "attempts": attempts,
                            "elapsed_ms": round((time.monotonic() - started) * 1000.0, 1),
                            "window": w.to_dict(),
                        }
            else:
                raise ValueError(f"Unsupported gui_wait_for target_type '{target_type}' in workflow step.")

            rem = deadline - time.monotonic()
            if rem <= 0:
                return {
                    "found": False,
                    "timed_out": True,
                    "target_type": target_type,
                    "query": query,
                    "attempts": attempts,
                    "elapsed_ms": round((time.monotonic() - started) * 1000.0, 1),
                }
            token.sleep(min(poll_sec, rem))

    # ------------------------------------------------------------------
    # Verification helper
    # ------------------------------------------------------------------

    def _verify_step_result(self, step: WorkflowStep, result: dict[str, Any]) -> tuple[bool, str]:
        rules = step.verify or {}
        if not rules:
            return True, ""
        if rules.get("expect_found") is True and result.get("found") is not True:
            return False, "Verification failed: expected 'found' == True."
        if rules.get("expect_visual_changed") is True and result.get("visual_changed") is not True:
            return False, "Verification failed: expected 'visual_changed' == True."
        expected_text = str(rules.get("expect_text_contains") or "").strip().lower()
        if expected_text:
            blob = (
                str(result.get("compact_text") or "")
                + "\n"
                + str(result.get("message") or "")
                + "\n"
                + str((result.get("ocr") or {}).get("full_text") if isinstance(result.get("ocr"), dict) else "")
            ).lower()
            if expected_text not in blob:
                return False, f"Verification failed: expected text containing '{expected_text}'."
        return True, ""

    # ------------------------------------------------------------------
    # Public task lifecycle API
    # ------------------------------------------------------------------

    def create_task(
        self,
        *,
        name: str,
        steps: list[dict[str, Any]],
        task_type: TaskType = "GUI_WORKFLOW",
        metadata: dict[str, Any] | None = None,
        timeout_sec: float | None = None,
        auto_start: bool = True,
        wait_for_completion: bool = False,
        wait_timeout_sec: float = 15.0,
    ) -> dict[str, Any]:
        if not isinstance(steps, list) or not steps:
            raise ValueError("steps must be a non-empty list of step definitions.")
        if len(steps) > 50:
            raise ValueError("A workflow task accepts at most 50 steps.")

        parsed_steps: list[WorkflowStep] = []
        for idx, raw in enumerate(steps):
            if not isinstance(raw, dict):
                raise ValueError(f"Step #{idx + 1} must be a dict.")
            step = WorkflowStep.model_validate(raw)
            action_key = step.action.strip().lower()
            with self._lock:
                if action_key not in self._handlers:
                    avail = ", ".join(sorted(self._handlers.keys()))
                    raise ValueError(f"Step #{idx + 1} has unsupported action '{step.action}'. Available: {avail}")
            step.action = action_key
            parsed_steps.append(step)

        deadline_at = (
            time.time() + max(1.0, float(timeout_sec))
            if timeout_sec is not None and float(timeout_sec) > 0
            else None
        )
        task = WorkflowTask(
            name=(name or "Automation Task").strip(),
            task_type=task_type,
            status="READY" if auto_start else "CREATED",
            progress=0.0,
            message="Task ready to start" if auto_start else "Task created",
            steps=parsed_steps,
            metadata=dict(metadata or {}),
            deadline_at=deadline_at,
        )
        self.store.save_task(task)
        self.store.append_event(task.task_id, "TASK_CREATED", f"Created task '{task.name}' ({len(parsed_steps)} steps).")

        if auto_start:
            self._spawn_worker(task.task_id, confirm_irreversible=False)
            if wait_for_completion:
                self._wait_worker(task.task_id, timeout_sec=wait_timeout_sec)

        latest = self.store.get_task(task.task_id) or task
        return latest.to_api_dict()

    def get_task(self, task_id: str, *, include_events: bool = False) -> dict[str, Any]:
        task = self.store.get_task(task_id)
        if task is None:
            raise FileNotFoundError(f"Task '{task_id}' was not found.")
        payload = task.to_api_dict(include_steps=True)
        if include_events:
            payload["events"] = self.store.list_events(task_id, limit=50)
        return payload

    def list_tasks(self, *, status: str = "", limit: int = 30) -> dict[str, Any]:
        tasks = self.store.list_tasks(status=status, limit=limit)
        return {
            "count": len(tasks),
            "tasks": [t.to_api_dict(include_steps=False) for t in tasks],
        }

    def list_workflows(self) -> dict[str, Any]:
        with self._lock:
            templates = [tpl.model_dump() for tpl, _ in self._templates.values()]
        return {
            "count": len(templates),
            "workflows": templates,
        }

    def run_workflow(
        self,
        workflow_id: str,
        params: dict[str, Any] | None = None,
        *,
        wait_for_completion: bool = False,
        wait_timeout_sec: float = 15.0,
    ) -> dict[str, Any]:
        wid = (workflow_id or "").strip()
        with self._lock:
            entry = self._templates.get(wid)
        if entry is None:
            raise FileNotFoundError(f"Workflow template '{wid}' was not found.")
        tpl, builder = entry
        task_name, step_dicts = builder(dict(params or {}))
        return self.create_task(
            name=task_name,
            steps=step_dicts,
            task_type=tpl.task_type,
            metadata={"workflow_id": wid, "params": dict(params or {})},
            auto_start=True,
            wait_for_completion=wait_for_completion,
            wait_timeout_sec=wait_timeout_sec,
        )

    def cancel_task(self, task_id: str, reason: str = "Cancelled by request") -> dict[str, Any]:
        task = self.store.get_task(task_id)
        if task is None:
            raise FileNotFoundError(f"Task '{task_id}' was not found.")
        if task.status in TERMINAL_TASK_STATUSES:
            return task.to_api_dict()

        # Signal active M0 cancellation token immediately
        self.runtime.automation.cancellations.cancel_task(task_id, reason, is_panic=False)
        self._wait_worker(task_id, timeout_sec=1.5)

        latest = self.store.get_task(task_id) or task
        if latest.status not in TERMINAL_TASK_STATUSES:
            latest.status = "CANCELLED"
            latest.error = reason
            latest.touch(f"Task cancelled: {reason}")
            self.store.save_task(latest)
            self.store.append_event(task_id, "TASK_CANCELLED", reason, level="WARNING")
        return latest.to_api_dict()

    def resume_task(
        self,
        task_id: str,
        *,
        confirm_irreversible: bool = False,
        wait_for_completion: bool = False,
        wait_timeout_sec: float = 15.0,
    ) -> dict[str, Any]:
        task = self.store.get_task(task_id)
        if task is None:
            raise FileNotFoundError(f"Task '{task_id}' was not found.")
        if task.status == "COMPLETED":
            return task.to_api_dict()

        with self._lock:
            existing_thread = self._threads.get(task_id)
            if existing_thread is not None and existing_thread.is_alive():
                return task.to_api_dict()

        # Check safe checkpoint before resuming
        next_idx = self._find_next_step_index(task)
        if next_idx < len(task.steps):
            step = task.steps[next_idx]
            if (
                step.irreversible
                and step.status in ("RUNNING", "FAILED", "NEEDS_CONFIRMATION")
                and not confirm_irreversible
            ):
                step.status = "NEEDS_CONFIRMATION"
                task.current_step_index = next_idx
                task.status = "WAITING"
                task.touch(
                    f"Irreversible step '{step.normalized_label(next_idx)}' was interrupted/failed; "
                    "pass confirm_irreversible=true to explicitly allow replay."
                )
                self.store.save_task(task)
                self.store.append_event(
                    task_id,
                    "RESUME_CONFIRMATION_REQUIRED",
                    task.message,
                    level="WARNING",
                    payload={"step_id": step.step_id, "step_index": next_idx},
                )
                return task.to_api_dict()

        task.status = "READY"
        task.error = ""
        task.touch(f"Resuming from step #{next_idx + 1}")
        self.store.save_task(task)
        self.store.append_event(
            task_id,
            "TASK_RESUMED",
            f"Resumed task from step #{next_idx + 1} (confirm_irreversible={confirm_irreversible}).",
        )
        self._spawn_worker(task_id, confirm_irreversible=confirm_irreversible)
        if wait_for_completion:
            self._wait_worker(task_id, timeout_sec=wait_timeout_sec)
        latest = self.store.get_task(task_id) or task
        return latest.to_api_dict()

    # ------------------------------------------------------------------
    # Internal worker execution loop
    # ------------------------------------------------------------------

    def _find_next_step_index(self, task: WorkflowTask) -> int:
        for idx, step in enumerate(task.steps):
            if step.status not in ("COMPLETED", "SKIPPED"):
                return idx
        return len(task.steps)

    def _spawn_worker(self, task_id: str, *, confirm_irreversible: bool) -> None:
        t = threading.Thread(
            target=self._run_task_worker,
            args=(task_id, confirm_irreversible),
            name=f"nekopilot-task-{task_id}",
            daemon=True,
        )
        with self._lock:
            self._threads[task_id] = t
        t.start()

    def _wait_worker(self, task_id: str, timeout_sec: float = 15.0) -> None:
        with self._lock:
            t = self._threads.get(task_id)
        if t is not None and t.is_alive():
            t.join(timeout=max(0.1, float(timeout_sec)))

    def _run_task_worker(self, task_id: str, confirm_irreversible: bool) -> None:
        task = self.store.get_task(task_id)
        if task is None:
            return

        remaining_deadline = (
            max(0.5, task.deadline_at - time.time()) if task.deadline_at is not None else None
        )
        try:
            with self.runtime.automation.cancellations.scoped_token(
                f"workflow:{task.name}",
                task_id=task.task_id,
                timeout_sec=remaining_deadline,
            ) as token:
                task.status = "RUNNING"
                task.touch("Executing workflow steps")
                self.store.save_task(task)

                prev_result: dict[str, Any] | None = None
                start_idx = self._find_next_step_index(task)
                if start_idx > 0 and task.steps[start_idx - 1].result:
                    prev_result = task.steps[start_idx - 1].result

                for idx in range(start_idx, len(task.steps)):
                    token.raise_if_cancelled()
                    step = task.steps[idx]
                    task.current_step_index = idx
                    label = step.normalized_label(idx)

                    # 1. Idempotency ledger check
                    if step.idempotency_key:
                        idem = self.store.get_idempotency(step.idempotency_key)
                        if idem is not None and idem.get("status") == "COMPLETED":
                            step.status = "SKIPPED"
                            step.result = {
                                "skipped_idempotent": True,
                                "idempotency_key": step.idempotency_key,
                                "cached_result": idem.get("result"),
                            }
                            step.finished_at = utc_iso_now()
                            prev_result = idem.get("result") if isinstance(idem.get("result"), dict) else step.result
                            task.recompute_progress()
                            task.touch(f"Skipped already-completed idempotent step '{label}'")
                            self.store.save_task(task)
                            self.store.append_event(
                                task_id,
                                "STEP_SKIPPED_IDEMPOTENT",
                                f"Step '{label}' skipped via idempotency key '{step.idempotency_key}'.",
                            )
                            continue

                    # 2. Execute with retry + verification loop
                    max_attempts = 1 if step.irreversible else (1 + int(step.max_retries))
                    step_succeeded = False
                    last_err = ""

                    for attempt in range(1, max_attempts + 1):
                        token.raise_if_cancelled()
                        step.attempts += 1
                        step.status = "RUNNING"
                        step.error = ""
                        step.started_at = utc_iso_now()
                        task.status = "RECOVERING" if attempt > 1 else "RUNNING"
                        task.touch(f"Running step {idx + 1}/{len(task.steps)}: {label} (attempt {attempt}/{max_attempts})")
                        self.store.save_task(task)

                        with self._lock:
                            handler = self._handlers.get(step.action)
                        if handler is None:
                            raise ValueError(f"No handler registered for action '{step.action}'.")

                        resolved_params = self._resolve_param_refs(step.params, prev_result)
                        exec_step = step.model_copy(update={"params": resolved_params})

                        try:
                            res = handler(task, exec_step, token)
                            if not isinstance(res, dict):
                                res = {"value": res}
                        except TaskCancelledError:
                            raise
                        except Exception as exc:
                            last_err = f"{type(exc).__name__}: {exc}"
                            step.error = last_err
                            step.status = "FAILED"
                            self.store.save_task(task)
                            self.store.append_event(
                                task_id,
                                "STEP_ATTEMPT_FAILED",
                                f"Step '{label}' attempt {attempt} failed: {last_err}",
                                level="WARNING",
                            )
                            if attempt < max_attempts:
                                token.sleep(min(0.25 * attempt, 1.0))
                                continue
                            break

                        # 3. Verify step output
                        task.status = "VERIFYING"
                        task.touch(f"Verifying step {idx + 1}/{len(task.steps)}: {label}")
                        self.store.save_task(task)

                        ok_verify, verify_err = self._verify_step_result(step, res)
                        if ok_verify:
                            step.status = "COMPLETED"
                            step.result = res
                            step.error = ""
                            step.finished_at = utc_iso_now()
                            prev_result = res
                            if step.idempotency_key:
                                self.store.record_idempotency(
                                    step.idempotency_key,
                                    task_id=task.task_id,
                                    step_id=step.step_id,
                                    status="COMPLETED",
                                    result=res,
                                )
                            task.recompute_progress()
                            task.touch(f"Completed step {idx + 1}/{len(task.steps)}: {label}")
                            self.store.save_task(task)
                            self.store.append_event(
                                task_id,
                                "STEP_COMPLETED",
                                f"Step '{label}' completed.",
                            )
                            step_succeeded = True
                            break

                        last_err = verify_err
                        step.error = verify_err
                        step.result = res
                        step.status = "NEEDS_CONFIRMATION" if step.irreversible else "FAILED"
                        self.store.save_task(task)
                        self.store.append_event(
                            task_id,
                            "STEP_VERIFY_FAILED",
                            f"Step '{label}' verification failed: {verify_err}",
                            level="WARNING",
                        )
                        if attempt < max_attempts:
                            token.sleep(min(0.25 * attempt, 1.0))

                    if not step_succeeded:
                        if step.irreversible:
                            step.status = "NEEDS_CONFIRMATION"
                            task.status = "WAITING"
                            task.error = last_err
                            task.touch(f"Paused on irreversible step '{label}': {last_err}")
                        else:
                            task.status = "FAILED"
                            task.error = last_err
                            task.touch(f"Failed at step '{label}': {last_err}")
                        self.store.save_task(task)
                        return

                task.current_step_index = len(task.steps)
                task.status = "COMPLETED"
                task.recompute_progress()
                task.touch("Workflow completed successfully")
                self.store.save_task(task)
                self.store.append_event(task_id, "TASK_COMPLETED", "All steps completed.")

        except TaskCancelledError as exc:
            task.status = "CANCELLED"
            task.error = exc.reason or str(exc)
            task.touch(f"Cancelled: {task.error}")
            self.store.save_task(task)
            self.store.append_event(task_id, "TASK_CANCELLED", task.error, level="WARNING")
        except SandboxViolationError as exc:
            task.status = "FAILED"
            task.error = f"{exc.code}: {exc}"
            task.touch(f"Blocked by sandbox: {exc.code}")
            self.store.save_task(task)
            self.store.append_event(task_id, "TASK_FAILED", task.error, level="ERROR")
        except Exception as exc:
            task.status = "FAILED"
            task.error = f"{type(exc).__name__}: {exc}"
            task.touch(f"Unexpected error: {task.error}")
            self.store.save_task(task)
            self.store.append_event(task_id, "TASK_FAILED", task.error, level="ERROR")
        finally:
            with self._lock:
                self._threads.pop(task_id, None)
