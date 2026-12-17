"""Post-action GUI Verifier (M1.3): four-state evidence verification with cooperative polling."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable

from nekopilot.modules import gui_capture, gui_snapshot
from nekopilot.modules.agent.context import AgentTaskContext
from nekopilot.modules.agent.planner.models import SuccessCondition, TargetSpec
from nekopilot.modules.agent.resolver.resolver import GuiResolver
from nekopilot.modules.agent.verifier.models import VerificationResult
from nekopilot.security.gui_guard import GuiGuard, WindowInfo
from nekopilot.security.path_guard import PathGuard, SandboxViolationError


def _norm(text: str) -> str:
    return " ".join((text or "").strip().lower().split())


def _extract_snapshot_text_blob(snap: dict[str, Any]) -> str:
    parts: list[str] = []
    if not isinstance(snap, dict):
        return ""
    for key in ("compact_text", "message"):
        val = snap.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(val)
    ocr = snap.get("ocr")
    if isinstance(ocr, dict):
        ft = ocr.get("full_text")
        if isinstance(ft, str) and ft.strip():
            parts.append(ft)
    elements = snap.get("elements")
    if isinstance(elements, list):
        for el in elements:
            if not isinstance(el, dict):
                continue
            for k in ("text", "name", "value"):
                v = el.get(k)
                if isinstance(v, str) and v.strip():
                    parts.append(v)
    return "\n".join(parts)


def _boxes_overlap(a: dict[str, Any], b: dict[str, Any], pad: int = 12) -> bool:
    try:
        ax1, ay1 = int(a.get("x", 0)) - pad, int(a.get("y", 0)) - pad
        ax2, ay2 = int(a.get("x", 0)) + int(a.get("w", 0)) + pad, int(a.get("y", 0)) + int(a.get("h", 0)) + pad
        bx1, by1 = int(b.get("x", 0)), int(b.get("y", 0))
        bx2, by2 = bx1 + int(b.get("w", 0)), by1 + int(b.get("h", 0))
        return not (ax2 < bx1 or bx2 < ax1 or ay2 < by1 or by2 < ay1)
    except Exception:
        return False


class GuiVerifier:
    """Verifies whether a GUI action achieved its intended post-condition using multi-source evidence."""

    def __init__(
        self,
        runtime: Any,
        *,
        resolver: GuiResolver | None = None,
        build_snapshot_fn: Callable[..., dict[str, Any]] | None = None,
        grab_window_fn: Callable[..., Any] | None = None,
        compute_diff_fn: Callable[[Any, Any], dict[str, Any]] | None = None,
        list_windows_fn: Callable[..., list[WindowInfo]] | None = None,
        verify_window_fn: Callable[[int], WindowInfo] | None = None,
        resolve_path_fn: Callable[[str], Path] | None = None,
    ) -> None:
        self.runtime = runtime
        self._resolver = resolver or GuiResolver(runtime, build_snapshot_fn=build_snapshot_fn)
        self._build_snapshot = build_snapshot_fn or gui_snapshot.build_gui_snapshot
        self._grab_window = grab_window_fn or gui_capture._grab_window_pil
        self._compute_diff = compute_diff_fn or gui_capture._compute_visual_diff
        self._list_windows = list_windows_fn
        self._verify_window = verify_window_fn
        self._resolve_path = resolve_path_fn

    def _sleep(self, seconds: float, cancellation_token: Any | None) -> None:
        if seconds <= 0:
            return
        if cancellation_token is not None and hasattr(cancellation_token, "sleep"):
            cancellation_token.sleep(seconds)
        else:
            time.sleep(seconds)

    def _check_cancel(self, cancellation_token: Any | None) -> None:
        if cancellation_token is not None and hasattr(cancellation_token, "raise_if_cancelled"):
            cancellation_token.raise_if_cancelled()

    def _get_allowed_windows(self) -> list[WindowInfo]:
        if self._list_windows is not None:
            return self._list_windows(include_untitled=False)
        guard = GuiGuard(self.runtime.config)
        return guard.list_allowed_windows(include_untitled=False)

    def _get_window_by_id(self, window_id: int) -> WindowInfo | None:
        if window_id <= 0:
            return None
        try:
            if self._verify_window is not None:
                return self._verify_window(window_id)
            guard = GuiGuard(self.runtime.config)
            return guard.verify_window_allowed(window_id)
        except Exception:
            return None

    def _find_target_window(
        self,
        *,
        window_id: int,
        window_query: str,
        context: AgentTaskContext | None,
    ) -> WindowInfo | None:
        q = (window_query or "").strip()
        if q:
            q_low = q.lower()
            for w in self._get_allowed_windows():
                if q_low in w.title.lower() or q_low in w.process_name.lower():
                    return w
            if window_id > 0:
                win = self._get_window_by_id(window_id)
                if win and (q_low in win.title.lower() or q_low in win.process_name.lower()):
                    return win
            return None

        wid = window_id or (context.active_window_id if context else 0)
        if wid > 0:
            return self._get_window_by_id(wid)

        ctx_q = ((context.active_window_title if context else "") or (context.active_process_name if context else "")).strip()
        if ctx_q:
            q_low = ctx_q.lower()
            for w in self._get_allowed_windows():
                if q_low in w.title.lower() or q_low in w.process_name.lower():
                    return w
        return None

    def _capture_snapshot(self, win: WindowInfo) -> dict[str, Any]:
        return self._build_snapshot(
            runtime=self.runtime,
            win=win,
            window_id=win.hwnd,
            include_uia=True,
            include_ocr=True,
            max_depth=5,
            max_elements=180,
            prefer_background=True,
        )

    def verify(
        self,
        condition: SuccessCondition,
        *,
        action_kind: str = "",
        window_id: int = 0,
        window_query: str = "",
        action_result: dict[str, Any] | None = None,
        target: TargetSpec | None = None,
        target_element: dict[str, Any] | None = None,
        context: AgentTaskContext | None = None,
        started_at: float | None = None,
        before_image: Any = None,
        cancellation_token: Any | None = None,
    ) -> VerificationResult:
        t0 = time.monotonic()
        res_dict = action_result if isinstance(action_result, dict) else {}
        eff_query = (condition.window_query or window_query or (target.window_query if target else "")).strip()
        eff_wid = window_id or (target.window_id if target and target.window_id else 0) or (
            context.active_window_id if context else 0
        )

        kind = condition.kind
        if kind == "none":
            return VerificationResult(
                status="SUCCESS",
                condition_kind="none",
                confidence=1.0,
                summary="No post-action condition required.",
                evidence=[{"kind": "none"}],
                elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
            )

        timeout_sec = max(0.2, min(float(condition.timeout_sec), 30.0))
        poll_sec = max(0.1, min(float(condition.poll_interval_sec), 2.0))
        deadline = t0 + timeout_sec

        if kind == "window_present":
            return self._verify_window_present(
                condition, eff_wid, eff_query, context, t0, deadline, poll_sec, cancellation_token
            )
        if kind == "title_contains":
            return self._verify_title_contains(
                condition, eff_wid, eff_query, context, t0, deadline, poll_sec, cancellation_token
            )
        if kind == "ui_changed":
            return self._verify_ui_changed(
                condition, eff_wid, eff_query, res_dict, before_image, context, t0, deadline, poll_sec, cancellation_token
            )
        if kind in ("text_present", "text_absent"):
            return self._verify_text_condition(
                condition, eff_wid, eff_query, res_dict, context, t0, deadline, poll_sec, cancellation_token
            )
        if kind == "element_exists":
            return self._verify_element_exists(
                condition, eff_wid, eff_query, context, t0, deadline, poll_sec, cancellation_token
            )
        if kind == "control_value_equals":
            return self._verify_control_value(
                condition, eff_wid, eff_query, target, target_element, context, t0, deadline, poll_sec, cancellation_token
            )
        if kind == "file_exists":
            return self._verify_file_exists(
                condition, started_at, t0, deadline, poll_sec, cancellation_token
            )

        return VerificationResult(
            status="UNCERTAIN",
            condition_kind=str(kind),
            confidence=0.0,
            summary=f"Unsupported verification condition kind '{kind}'.",
            evidence=[{"kind": str(kind)}],
            elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
        )

    # ------------------------------------------------------------------
    # Condition-specific verifiers
    # ------------------------------------------------------------------

    def _verify_window_present(
        self,
        condition: SuccessCondition,
        window_id: int,
        window_query: str,
        context: AgentTaskContext | None,
        t0: float,
        deadline: float,
        poll_sec: float,
        token: Any | None,
    ) -> VerificationResult:
        attempts = 0
        while True:
            self._check_cancel(token)
            attempts += 1
            win = self._find_target_window(window_id=window_id, window_query=window_query, context=context)
            if win is not None and win.width > 0 and win.height > 0:
                if context is not None:
                    context.update_window(win.to_dict())
                return VerificationResult(
                    status="SUCCESS",
                    condition_kind="window_present",
                    confidence=0.98,
                    summary=f"Window '{win.title}' ({win.process_name}, hwnd={win.hwnd}) is present.",
                    evidence=[{"kind": "window_present", "window": win.to_dict(), "attempts": attempts}],
                    elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
                )
            rem = deadline - time.monotonic()
            if rem <= 0:
                return VerificationResult(
                    status="FAILED",
                    condition_kind="window_present",
                    confidence=0.0,
                    summary=f"Target window not found within {condition.timeout_sec:.1f}s (query={window_query!r}, window_id={window_id}).",
                    evidence=[{"kind": "window_present", "query": window_query, "window_id": window_id, "attempts": attempts}],
                    elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
                    should_retry=True,
                )
            self._sleep(min(poll_sec, rem), token)

    def _verify_title_contains(
        self,
        condition: SuccessCondition,
        window_id: int,
        window_query: str,
        context: AgentTaskContext | None,
        t0: float,
        deadline: float,
        poll_sec: float,
        token: Any | None,
    ) -> VerificationResult:
        expected = (condition.expected_text or "").strip()
        if not expected:
            return VerificationResult(
                status="UNCERTAIN",
                condition_kind="title_contains",
                confidence=0.0,
                summary="title_contains condition missing expected_text.",
                elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
            )
        exp_low = expected.lower()
        attempts = 0
        last_title = ""
        while True:
            self._check_cancel(token)
            attempts += 1
            win = self._find_target_window(window_id=window_id, window_query=window_query, context=context)
            if win is not None:
                last_title = win.title
                if exp_low in win.title.lower():
                    return VerificationResult(
                        status="SUCCESS",
                        condition_kind="title_contains",
                        confidence=0.98,
                        summary=f"Window title '{win.title}' contains '{expected}'.",
                        evidence=[{"kind": "title_contains", "title": win.title, "expected": expected, "attempts": attempts}],
                        elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
                    )
            rem = deadline - time.monotonic()
            if rem <= 0:
                return VerificationResult(
                    status="FAILED",
                    condition_kind="title_contains",
                    confidence=0.0,
                    summary=f"Window title did not contain '{expected}' (last title: {last_title!r}).",
                    evidence=[{"kind": "title_contains", "last_title": last_title, "expected": expected, "attempts": attempts}],
                    elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
                    should_retry=True,
                )
            self._sleep(min(poll_sec, rem), token)

    def _verify_ui_changed(
        self,
        condition: SuccessCondition,
        window_id: int,
        window_query: str,
        action_result: dict[str, Any],
        before_image: Any,
        context: AgentTaskContext | None,
        t0: float,
        deadline: float,
        poll_sec: float,
        token: Any | None,
    ) -> VerificationResult:
        if isinstance(action_result.get("visual_changed"), bool):
            vc = bool(action_result["visual_changed"])
            diff_info = action_result.get("visual_diff")
            if vc:
                return VerificationResult(
                    status="SUCCESS",
                    condition_kind="ui_changed",
                    confidence=0.86,
                    summary="Visual change confirmed by post-action diff.",
                    evidence=[{"kind": "visual_diff", "visual_changed": True, "diff": diff_info}],
                    elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
                )
            # If before_image wasn't passed separately, respect the explicit False
            if before_image is None:
                return VerificationResult(
                    status="FAILED",
                    condition_kind="ui_changed",
                    confidence=0.0,
                    summary="No visual change detected after action (visual_changed=False).",
                    evidence=[{"kind": "visual_diff", "visual_changed": False, "diff": diff_info}],
                    elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
                    should_retry=True,
                )

        if before_image is not None:
            win = self._find_target_window(window_id=window_id, window_query=window_query, context=context)
            if win is not None:
                attempts = 0
                last_diff: dict[str, Any] = {}
                # Cap ui_changed live polling to 2.0s so failed clicks fail fast
                capped_deadline = min(deadline, t0 + 2.0)
                while True:
                    self._check_cancel(token)
                    attempts += 1
                    try:
                        after_img, _, _ = self._grab_window(win, prefer_background=True)
                        if after_img is not None:
                            last_diff = self._compute_diff(before_image, after_img)
                            changed_val = last_diff.get("changed")
                            if changed_val is None and "visual_changed" in last_diff:
                                changed_val = last_diff.get("visual_changed")
                            if changed_val is True:
                                return VerificationResult(
                                    status="SUCCESS",
                                    condition_kind="ui_changed",
                                    confidence=0.85,
                                    summary="Live post-action screenshot diff confirmed UI change.",
                                    evidence=[{"kind": "live_visual_diff", "diff": last_diff, "attempts": attempts}],
                                    elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
                                )
                            if changed_val is None:
                                return VerificationResult(
                                    status="UNCERTAIN",
                                    condition_kind="ui_changed",
                                    confidence=0.0,
                                    summary="Visual diff could not be computed reliably.",
                                    evidence=[{"kind": "live_visual_diff_inconclusive", "diff": last_diff, "attempts": attempts}],
                                    elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
                                )
                    except Exception as exc:
                        return VerificationResult(
                            status="UNCERTAIN",
                            condition_kind="ui_changed",
                            confidence=0.0,
                            summary=f"Could not capture post-action screenshot for visual diff: {exc}",
                            evidence=[{"kind": "capture_error", "error": str(exc)}],
                            elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
                        )
                    rem = capped_deadline - time.monotonic()
                    if rem <= 0:
                        return VerificationResult(
                            status="FAILED",
                            condition_kind="ui_changed",
                            confidence=0.0,
                            summary="Live screenshot diff detected no UI change after action.",
                            evidence=[{"kind": "live_visual_diff", "diff": last_diff, "attempts": attempts}],
                            elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
                            should_retry=True,
                        )
                    self._sleep(min(poll_sec, rem), token)

        # No visual_changed flag and no before_image -> never claim SUCCESS without evidence
        return VerificationResult(
            status="UNCERTAIN",
            condition_kind="ui_changed",
            confidence=0.0,
            summary="No before/after visual evidence available to confirm UI change.",
            evidence=[{"kind": "missing_visual_evidence"}],
            elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
        )

    def _verify_text_condition(
        self,
        condition: SuccessCondition,
        window_id: int,
        window_query: str,
        action_result: dict[str, Any],
        context: AgentTaskContext | None,
        t0: float,
        deadline: float,
        poll_sec: float,
        token: Any | None,
    ) -> VerificationResult:
        expected = (condition.expected_text or "").strip()
        if not expected:
            return VerificationResult(
                status="UNCERTAIN",
                condition_kind=condition.kind,
                confidence=0.0,
                summary=f"{condition.kind} condition is missing expected_text.",
                elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
            )
        exp_low = expected.lower()
        want_present = condition.kind == "text_present"

        # Fast-path check on action_result when text_present is already directly observed
        if want_present and action_result:
            blob = _extract_snapshot_text_blob(action_result)
            if blob and exp_low in blob.lower():
                return VerificationResult(
                    status="SUCCESS",
                    condition_kind="text_present",
                    confidence=0.92,
                    summary=f"Expected text '{expected}' found in action observation.",
                    evidence=[{"kind": "action_result_text", "expected": expected}],
                    elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
                )

        attempts = 0
        had_valid_snapshot = False
        last_error = ""
        while True:
            self._check_cancel(token)
            attempts += 1
            win = self._find_target_window(window_id=window_id, window_query=window_query, context=context)
            if win is None:
                last_error = "target window not found"
            else:
                try:
                    snap = self._capture_snapshot(win)
                    blob = _extract_snapshot_text_blob(snap)
                    element_count = len(snap.get("elements") or [])
                    if blob.strip() or element_count > 0:
                        had_valid_snapshot = True
                    found = exp_low in blob.lower()
                    if want_present and found:
                        return VerificationResult(
                            status="SUCCESS",
                            condition_kind="text_present",
                            confidence=0.94,
                            summary=f"Verified text '{expected}' is visible in '{win.title}'.",
                            evidence=[{"kind": "snapshot_text", "expected": expected, "window_id": win.hwnd, "attempts": attempts}],
                            elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
                        )
                    if not want_present and had_valid_snapshot and not found:
                        return VerificationResult(
                            status="SUCCESS",
                            condition_kind="text_absent",
                            confidence=0.90,
                            summary=f"Verified text '{expected}' is no longer present in '{win.title}'.",
                            evidence=[{"kind": "snapshot_text_absent", "expected": expected, "window_id": win.hwnd, "attempts": attempts}],
                            elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
                        )
                except Exception as exc:
                    last_error = str(exc)

            rem = deadline - time.monotonic()
            if rem <= 0:
                if not had_valid_snapshot:
                    return VerificationResult(
                        status="UNCERTAIN",
                        condition_kind=condition.kind,
                        confidence=0.0,
                        summary=f"Could not capture valid UI snapshot to verify {condition.kind} '{expected}' ({last_error or 'empty snapshot'}).",
                        evidence=[{"kind": "snapshot_unavailable", "error": last_error, "attempts": attempts}],
                        elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
                    )
                msg = (
                    f"Expected text '{expected}' did not appear within {condition.timeout_sec:.1f}s."
                    if want_present
                    else f"Text '{expected}' was still present after {condition.timeout_sec:.1f}s."
                )
                return VerificationResult(
                    status="FAILED",
                    condition_kind=condition.kind,
                    confidence=0.0,
                    summary=msg,
                    evidence=[{"kind": condition.kind, "expected": expected, "attempts": attempts}],
                    elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
                    should_retry=True,
                )
            self._sleep(min(poll_sec, rem), token)

    def _verify_element_exists(
        self,
        condition: SuccessCondition,
        window_id: int,
        window_query: str,
        context: AgentTaskContext | None,
        t0: float,
        deadline: float,
        poll_sec: float,
        token: Any | None,
    ) -> VerificationResult:
        spec = TargetSpec(
            window_id=window_id or None,
            window_query=window_query,
            text=condition.expected_text,
            role=condition.role,
            automation_id=condition.automation_id,
            allow_vision_fallback=False,
        )
        attempts = 0
        last_status = "NOT_FOUND"
        while True:
            self._check_cancel(token)
            attempts += 1
            rres = self._resolver.resolve(spec, context=context, force_refresh=True)
            last_status = rres.status
            if rres.status == "RESOLVED" and rres.chosen is not None:
                return VerificationResult(
                    status="SUCCESS",
                    condition_kind="element_exists",
                    confidence=rres.confidence,
                    summary=f"Verified UI element '{rres.chosen.name or rres.chosen.control_type}' exists.",
                    evidence=[
                        {
                            "kind": "element_exists",
                            "element_id": rres.chosen.element_id,
                            "name": rres.chosen.name,
                            "confidence": rres.confidence,
                            "attempts": attempts,
                        }
                    ],
                    elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
                )
            if rres.status == "AMBIGUOUS":
                return VerificationResult(
                    status="UNCERTAIN",
                    condition_kind="element_exists",
                    confidence=rres.confidence,
                    summary=f"Multiple candidate elements matched verification target ({len(rres.candidates)} candidates).",
                    evidence=[{"kind": "element_ambiguous", "count": len(rres.candidates), "attempts": attempts}],
                    elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
                )

            rem = deadline - time.monotonic()
            if rem <= 0:
                return VerificationResult(
                    status="FAILED",
                    condition_kind="element_exists",
                    confidence=0.0,
                    summary=f"Expected UI element not found within {condition.timeout_sec:.1f}s (status={last_status}).",
                    evidence=[{"kind": "element_exists", "last_status": last_status, "attempts": attempts}],
                    elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
                    should_retry=True,
                )
            self._sleep(min(poll_sec, rem), token)

    def _verify_control_value(
        self,
        condition: SuccessCondition,
        window_id: int,
        window_query: str,
        target: TargetSpec | None,
        target_element: dict[str, Any] | None,
        context: AgentTaskContext | None,
        t0: float,
        deadline: float,
        poll_sec: float,
        token: Any | None,
    ) -> VerificationResult:
        expected = (condition.expected_value or condition.expected_text or "").strip()
        if not expected:
            return VerificationResult(
                status="UNCERTAIN",
                condition_kind="control_value_equals",
                confidence=0.0,
                summary="control_value_equals condition missing expected_value.",
                elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
            )
        exp_norm = _norm(expected)
        target_aid = (
            condition.automation_id
            or (target.automation_id if target else "")
            or (str(target_element.get("automation_id") or "") if isinstance(target_element, dict) else "")
        ).strip().lower()
        target_name = (
            (target.text if target else "")
            or (str(target_element.get("name") or "") if isinstance(target_element, dict) else "")
        ).strip().lower()
        target_bounds = target_element.get("bounds") if isinstance(target_element, dict) else None

        attempts = 0
        observed_values: list[str] = []
        had_observable_control = False
        last_error = ""

        while True:
            self._check_cancel(token)
            attempts += 1
            win = self._find_target_window(window_id=window_id, window_query=window_query, context=context)
            if win is None:
                last_error = "target window not found"
            else:
                try:
                    snap = self._capture_snapshot(win)
                    elements = snap.get("elements") if isinstance(snap.get("elements"), list) else []
                    observed_values = []
                    for el in elements:
                        if not isinstance(el, dict):
                            continue
                        aid = str(el.get("automation_id") or "").strip().lower()
                        name = str(el.get("text") or el.get("name") or "").strip()
                        val = str(el.get("value") or "").strip()
                        role = str(el.get("role") or el.get("control_type") or "").strip().lower()
                        bbox = el.get("bbox") if isinstance(el.get("bbox"), dict) else None

                        is_match_control = False
                        if target_aid and aid == target_aid:
                            is_match_control = True
                        elif isinstance(target_bounds, dict) and isinstance(bbox, dict) and _boxes_overlap(target_bounds, bbox):
                            is_match_control = True
                        elif target_name and target_name in name.lower():
                            is_match_control = True
                        elif not target_aid and not target_bounds and role in ("edit", "document", "combobox"):
                            is_match_control = True

                        if not is_match_control:
                            continue

                        if val:
                            had_observable_control = True
                            observed_values.append(val)
                            if exp_norm == _norm(val) or exp_norm in _norm(val):
                                return VerificationResult(
                                    status="SUCCESS",
                                    condition_kind="control_value_equals",
                                    confidence=0.96,
                                    summary=f"Control value verified via UIA value ('{val[:60]}').",
                                    evidence=[{"kind": "uia_value", "observed": val[:120], "expected": expected, "attempts": attempts}],
                                    elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
                                )
                        elif name and (
                            str(el.get("source") or "").lower() == "ocr"
                            or role in ("edit", "document", "combobox", "text")
                        ):
                            had_observable_control = True
                            observed_values.append(name)
                            if exp_norm == _norm(name) or exp_norm in _norm(name):
                                return VerificationResult(
                                    status="SUCCESS",
                                    condition_kind="control_value_equals",
                                    confidence=0.86,
                                    summary=f"Control value verified via overlapping OCR/text ('{name[:60]}').",
                                    evidence=[{"kind": "ocr_control_value", "observed": name[:120], "expected": expected, "attempts": attempts}],
                                    elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
                                )
                except Exception as exc:
                    last_error = str(exc)

            rem = deadline - time.monotonic()
            if rem <= 0:
                if not had_observable_control:
                    return VerificationResult(
                        status="UNCERTAIN",
                        condition_kind="control_value_equals",
                        confidence=0.0,
                        summary=f"Unable to read control value for verification ({last_error or 'no readable value exposed'}).",
                        evidence=[{"kind": "control_unreadable", "error": last_error, "attempts": attempts}],
                        elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
                    )
                return VerificationResult(
                    status="FAILED",
                    condition_kind="control_value_equals",
                    confidence=0.0,
                    summary=f"Control value mismatch: expected '{expected}', observed {observed_values[:3]!r}.",
                    evidence=[
                        {
                            "kind": "control_value_mismatch",
                            "expected": expected,
                            "observed": observed_values[:5],
                            "attempts": attempts,
                        }
                    ],
                    elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
                    should_retry=True,
                )
            self._sleep(min(poll_sec, rem), token)

    def _verify_file_exists(
        self,
        condition: SuccessCondition,
        started_at: float | None,
        t0: float,
        deadline: float,
        poll_sec: float,
        token: Any | None,
    ) -> VerificationResult:
        raw_path = (condition.file_path or "").strip()
        if not raw_path:
            return VerificationResult(
                status="UNCERTAIN",
                condition_kind="file_exists",
                confidence=0.0,
                summary="file_exists condition missing file_path.",
                elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
            )

        try:
            if self._resolve_path is not None:
                resolved = self._resolve_path(raw_path)
            else:
                pg = PathGuard(self.runtime.config)
                _, resolved = pg.resolve_and_validate(raw_path)
        except SandboxViolationError as exc:
            return VerificationResult(
                status="FAILED",
                condition_kind="file_exists",
                confidence=0.0,
                summary=f"File verification blocked by sandbox ({exc.code}): {exc}",
                evidence=[{"kind": "sandbox_blocked", "code": exc.code, "path": raw_path}],
                elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
                should_retry=False,
                sandbox_blocked=True,
            )

        attempts = 0
        while True:
            self._check_cancel(token)
            attempts += 1
            if resolved.exists() and resolved.is_file():
                st = resolved.stat()
                fresh_ok = started_at is None or st.st_mtime >= (started_at - 1.5)
                if st.st_size > 0 and fresh_ok:
                    return VerificationResult(
                        status="SUCCESS",
                        condition_kind="file_exists",
                        confidence=0.99,
                        summary=f"Verified file exists ({st.st_size} bytes): {resolved}",
                        evidence=[
                            {
                                "kind": "file_exists",
                                "path": str(resolved),
                                "size": st.st_size,
                                "mtime": st.st_mtime,
                                "attempts": attempts,
                            }
                        ],
                        elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
                    )
                if st.st_size == 0 and deadline <= time.monotonic():
                    return VerificationResult(
                        status="UNCERTAIN",
                        condition_kind="file_exists",
                        confidence=0.3,
                        summary=f"File exists but is empty (0 bytes): {resolved}",
                        evidence=[{"kind": "file_empty", "path": str(resolved), "size": 0}],
                        elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
                    )
            rem = deadline - time.monotonic()
            if rem <= 0:
                return VerificationResult(
                    status="FAILED",
                    condition_kind="file_exists",
                    confidence=0.0,
                    summary=f"Expected file was not created/updated within {condition.timeout_sec:.1f}s: {resolved}",
                    evidence=[{"kind": "file_missing", "path": str(resolved), "attempts": attempts}],
                    elapsed_ms=round((time.monotonic() - t0) * 1000.0, 1),
                    should_retry=True,
                )
            self._sleep(min(poll_sec, rem), token)
