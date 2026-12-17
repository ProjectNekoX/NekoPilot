"""Batched GUI micro-action execution engine with @uN ref support, conditional waits, auto foreground fallback, and post-action observation."""

from __future__ import annotations

import contextlib
import time
from typing import Any, Callable, Literal

from nekopilot.modules import gui_capture, gui_input, gui_snapshot
from nekopilot.runtime import RuntimeState
from nekopilot.security.gui_guard import (
    GuiGuard,
    WindowInfo,
    ensure_dpi_aware,
    get_desktop_lock_status,
    require_desktop_unlocked,
)
from nekopilot.security.path_guard import SandboxViolationError

MAX_BATCH_STEPS = 25


def execute_gui_action_batch(
    *,
    runtime: RuntimeState,
    guard: GuiGuard,
    cfg: Any,
    turbo: bool,
    notify_gui: Callable[..., None],
    window_id: int,
    steps: list[dict[str, Any]],
    background: bool | None = None,
    verify_visual_change: bool = True,
    ocr_after: bool = False,
    observe_after: Literal["none", "diff", "ocr", "snapshot"] = "none",
    observe_delay_ms: int = 150,
    retry_foreground_on_no_change: bool = False,
    ocr_language: str = "",
    step_delay_ms: int = 80,
    cancellation_token: Any | None = None,
    focus_hwnd_fn: Callable[[int], None] | None = None,
    grab_window_pil_fn: Callable[..., Any] | None = None,
    grab_fullscreen_pil_fn: Callable[..., Any] | None = None,
    run_winrt_ocr_fn: Callable[..., dict[str, Any]] | None = None,
    dump_uia_tree_fn: Callable[..., dict[str, Any]] | None = None,
    bg_mouse_action_fn: Callable[..., dict[str, Any]] | None = None,
    bg_keyboard_input_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    _notify_gui = notify_gui
    _focus_hwnd = focus_hwnd_fn or gui_capture._focus_hwnd
    _grab_window_pil = grab_window_pil_fn or gui_capture._grab_window_pil
    _grab_fullscreen_pil = grab_fullscreen_pil_fn or gui_capture._grab_fullscreen_pil
    _run_winrt_ocr = run_winrt_ocr_fn or gui_capture._run_winrt_ocr
    _dump_uia_tree = dump_uia_tree_fn or gui_capture._dump_uia_tree
    _compute_visual_diff = gui_capture._compute_visual_diff
    _bg_mouse_action = bg_mouse_action_fn or gui_input._bg_mouse_action
    _bg_keyboard_input = bg_keyboard_input_fn or gui_input._bg_keyboard_input
    _paste_text_foreground = gui_input._paste_text_foreground
    _send_unicode_text_foreground = gui_input._send_unicode_text_foreground

    ensure_dpi_aware()
    if not isinstance(steps, list) or not steps:
        raise ValueError("steps must be a non-empty list of action step dicts.")
    if len(steps) > MAX_BATCH_STEPS:
        raise ValueError(f"gui_action_batch accepts at most {MAX_BATCH_STEPS} steps per call.")

    effective_observe: Literal["none", "diff", "ocr", "snapshot"] = observe_after
    if effective_observe == "none" and ocr_after:
        effective_observe = "ocr"

    mouse_types = {
        "click",
        "double_click",
        "right_click",
        "middle_click",
        "move",
        "scroll",
        "hscroll",
        "drag",
        "mouse_down",
        "mouse_up",
    }
    bg_mouse_types = {"click", "double_click", "right_click", "move", "scroll"}
    max_chars = 20_000 if turbo else 2_000
    default_delay_sec = max(0.0, min(float(step_delay_ms), 1000.0)) / 1000.0

    # Pre-validate all steps before performing any side effects
    normalized_steps: list[dict[str, Any]] = []
    total_sleep_ms = 0.0
    total_wait_budget_ms = 0.0
    requires_fg = window_id == 0
    has_mutating_step = False
    pre_win: WindowInfo | None = None

    def _get_pre_win() -> WindowInfo | None:
        nonlocal pre_win
        if window_id == 0:
            return None
        if pre_win is None:
            pre_win = guard.verify_window_allowed(window_id)
        return pre_win

    for idx, raw_step in enumerate(steps):
        if not isinstance(raw_step, dict):
            raise ValueError(f"Step #{idx + 1} must be a dict.")
        stype = str(raw_step.get("type") or raw_step.get("action") or "").strip().lower()
        if not stype:
            raise ValueError(f"Step #{idx + 1} is missing 'type' (or 'action').")

        if stype in ("sleep", "wait"):
            if "ms" in raw_step and raw_step["ms"] is not None:
                ms_val = float(raw_step["ms"])
            elif "seconds" in raw_step and raw_step["seconds"] is not None:
                ms_val = float(raw_step["seconds"]) * 1000.0
            else:
                ms_val = 200.0
            if ms_val < 0 or ms_val > 5000.0:
                raise ValueError(f"Step #{idx + 1} sleep duration must be between 0 and 5000 ms.")
            total_sleep_ms += ms_val
            if total_sleep_ms > 15000.0:
                raise ValueError("Total sleep duration across gui_action_batch cannot exceed 15000 ms.")
            normalized_steps.append({"type": "sleep", "ms": ms_val})
        elif stype == "wait_until":
            target_type = str(raw_step.get("target_type") or "ocr_text").strip().lower()
            if target_type not in {"ocr_text", "ui_element", "pixel_changed"}:
                raise ValueError(
                    f"Step #{idx + 1} ('wait_until') target_type must be 'ocr_text', 'ui_element', or 'pixel_changed'."
                )
            query = str(raw_step.get("query") or raw_step.get("text") or "").strip()
            if target_type in {"ocr_text", "ui_element"} and not query:
                raise ValueError(f"Step #{idx + 1} ('wait_until' {target_type}) requires non-empty 'query'.")
            if target_type == "ui_element" and window_id == 0:
                raise ValueError(f"Step #{idx + 1} ('wait_until' ui_element) requires a non-zero window_id.")
            timeout_ms = float(raw_step.get("timeout_ms") if raw_step.get("timeout_ms") is not None else 3000.0)
            poll_ms = float(raw_step.get("poll_ms") if raw_step.get("poll_ms") is not None else 150.0)
            if timeout_ms < 100.0 or timeout_ms > 15000.0:
                raise ValueError(f"Step #{idx + 1} ('wait_until') timeout_ms must be between 100 and 15000.")
            poll_ms = max(80.0, min(poll_ms, 2000.0))
            total_wait_budget_ms += timeout_ms
            if total_wait_budget_ms > 30000.0:
                raise ValueError("Total wait_until timeout budget across gui_action_batch cannot exceed 30000 ms.")
            normalized_steps.append(
                {
                    "type": "wait_until",
                    "target_type": target_type,
                    "query": query,
                    "timeout_ms": timeout_ms,
                    "poll_ms": poll_ms,
                    "optional": bool(raw_step.get("optional", False)),
                }
            )
        elif stype in ("click_text", "if_exists_click"):
            query = str(raw_step.get("query") or raw_step.get("text") or "").strip()
            if not query:
                raise ValueError(f"Step #{idx + 1} ('{stype}') requires non-empty 'query' (or 'text').")
            default_opt = stype == "if_exists_click"
            click_kind = str(raw_step.get("click_action") or "click").strip().lower()
            if click_kind not in {"click", "double_click", "right_click"}:
                raise ValueError(f"Step #{idx + 1} ('{stype}') click_action must be click/double_click/right_click.")
            has_mutating_step = True
            normalized_steps.append(
                {
                    "type": stype,
                    "query": query,
                    "click_action": click_kind,
                    "optional": bool(raw_step.get("optional", default_opt)),
                }
            )
        elif stype == "focus":
            if window_id == 0:
                raise ValueError("Step 'focus' requires a non-zero window_id.")
            requires_fg = True
            normalized_steps.append({"type": "focus"})
        elif stype in mouse_types:
            ref_str = str(raw_step.get("ref") or "").strip()
            end_ref_str = str(raw_step.get("end_ref") or "").strip()
            if ref_str:
                resolved = gui_snapshot.resolve_gui_ref(window_id, ref_str, current_win=_get_pre_win())
                rx = int(resolved["rel_x"])
                ry = int(resolved["rel_y"])
            else:
                if raw_step.get("rel_x") is None or raw_step.get("rel_y") is None:
                    raise ValueError(
                        f"Step #{idx + 1} ('{stype}') requires 'rel_x'/'rel_y' or a semantic 'ref' (e.g. '@u5')."
                    )
                rx = int(raw_step["rel_x"])
                ry = int(raw_step["rel_y"])
            mods = raw_step.get("modifiers")
            clean_mods = guard.validate_hotkey(list(mods)) if mods else []
            if end_ref_str:
                end_resolved = gui_snapshot.resolve_gui_ref(window_id, end_ref_str, current_win=_get_pre_win())
                end_rx: int | None = int(end_resolved["rel_x"])
                end_ry: int | None = int(end_resolved["rel_y"])
            else:
                end_rx = int(raw_step["end_rel_x"]) if raw_step.get("end_rel_x") is not None else None
                end_ry = int(raw_step["end_rel_y"]) if raw_step.get("end_rel_y") is not None else None
            if stype == "drag" and (end_rx is None or end_ry is None):
                raise ValueError(
                    f"Step #{idx + 1} ('drag') requires 'end_rel_x'/'end_rel_y' or 'end_ref'."
                )
            if stype not in bg_mouse_types or clean_mods:
                requires_fg = True
            has_mutating_step = True
            normalized_steps.append(
                {
                    "type": stype,
                    "rel_x": rx,
                    "rel_y": ry,
                    "ref": gui_snapshot.normalize_gui_ref(ref_str) if ref_str else "",
                    "end_ref": gui_snapshot.normalize_gui_ref(end_ref_str) if end_ref_str else "",
                    "scroll_delta": int(raw_step.get("scroll_delta") or 0),
                    "end_rel_x": end_rx,
                    "end_rel_y": end_ry,
                    "modifiers": clean_mods,
                    "duration": float(raw_step.get("duration") if raw_step.get("duration") is not None else 0.15),
                }
            )
        elif stype == "type":
            txt = str(raw_step.get("text") or "")
            if not txt:
                raise ValueError(f"Step #{idx + 1} ('type') requires non-empty 'text'.")
            if len(txt) > max_chars:
                raise SandboxViolationError(
                    "TEXT_TOO_LONG", f"Text input exceeds {max_chars} character limit."
                )
            ref_str = str(raw_step.get("ref") or "").strip()
            ref_coords: tuple[int, int] | None = None
            if ref_str:
                resolved = gui_snapshot.resolve_gui_ref(window_id, ref_str, current_win=_get_pre_win())
                ref_coords = (int(resolved["rel_x"]), int(resolved["rel_y"]))
            paste = bool(raw_step.get("paste_via_clipboard", False))
            if paste:
                if not (cfg.allow_clipboard or turbo):
                    raise SandboxViolationError(
                        "CLIPBOARD_DISABLED",
                        "Clipboard access is disabled; enable allow_clipboard or Turbo Mode to paste text.",
                    )
                requires_fg = True
            has_mutating_step = True
            normalized_steps.append(
                {
                    "type": "type",
                    "text": txt,
                    "paste_via_clipboard": paste,
                    "ref": gui_snapshot.normalize_gui_ref(ref_str) if ref_str else "",
                    "ref_coords": ref_coords,
                }
            )
        elif stype in ("keys", "hotkey"):
            raw_keys = raw_step.get("keys")
            if not isinstance(raw_keys, list) or not raw_keys:
                raise ValueError(f"Step #{idx + 1} ('{stype}') requires a non-empty 'keys' list.")
            validated_keys = guard.validate_hotkey([str(k) for k in raw_keys])
            has_mutating_step = True
            normalized_steps.append({"type": "keys", "keys": validated_keys})
        else:
            raise ValueError(f"Step #{idx + 1} has unsupported action type '{stype}'.")

    if window_id == 0 and not turbo:
        raise SandboxViolationError(
            "FULLSCREEN_INPUT_BLOCKED",
            "Global desktop batch actions (window_id=0) require Turbo Mode.",
        )

    use_bg = (
        (cfg.default_background_mode if background is None else bool(background))
        and not requires_fg
        and window_id != 0
    )
    if not use_bg:
        require_desktop_unlocked("gui_action_batch")

    win: WindowInfo | None = None
    if window_id != 0:
        win = guard.verify_window_allowed(window_id)
        _notify_gui(
            f"{'后台' if use_bg else '前台'}批量操作 ({len(normalized_steps)}步) · {win.process_name}",
            target_hwnd=win.hwnd,
        )
    else:
        _notify_gui(f"全局桌面批量操作 ({len(normalized_steps)}步)", fullscreen=True)

    # Validate static coords against current bounds before executing
    for step in normalized_steps:
        if step["type"] in mouse_types:
            if window_id == 0:
                guard.clamp_virtual_screen_coords(step["rel_x"], step["rel_y"])
                if step["type"] == "drag":
                    guard.clamp_virtual_screen_coords(step["end_rel_x"], step["end_rel_y"])
            elif win is not None:
                guard.clamp_and_convert_coords(win, step["rel_x"], step["rel_y"])
                if step["type"] == "drag":
                    guard.clamp_and_convert_coords(win, step["end_rel_x"], step["end_rel_y"])
        elif step["type"] == "type" and step.get("ref_coords") is not None:
            rcx, rcy = step["ref_coords"]
            if window_id == 0:
                guard.clamp_virtual_screen_coords(rcx, rcy)
            elif win is not None:
                guard.clamp_and_convert_coords(win, rcx, rcy)

    need_before_frame = (verify_visual_change or effective_observe != "none") and win is not None
    input_state = runtime.automation.input_state
    batch_label = f"gui_action_batch:{win.process_name if win is not None else 'desktop'}({len(normalized_steps)}steps)"

    token_scope = (
        contextlib.nullcontext(cancellation_token)
        if cancellation_token is not None
        else runtime.automation.cancellations.scoped_token(batch_label)
    )
    with token_scope as cancel_token:
        def _execute_batch_body() -> dict[str, Any]:
            nonlocal win, use_bg
            cancel_token.raise_if_cancelled()

            before_img: Any = None
            if need_before_frame and win is not None:
                try:
                    before_img, _, _ = _grab_window_pil(win, prefer_background=use_bg)
                except Exception:
                    before_img = None

            def _run_sequence(run_bg: bool, cur_win: WindowInfo | None) -> tuple[list[dict[str, Any]], WindowInfo | None]:
                nonlocal before_img
                cancel_token.raise_if_cancelled()
                if not run_bg and cur_win is not None:
                    _focus_hwnd(cur_win.hwnd)
                    cur_win = guard.verify_window_allowed(window_id)
                    if need_before_frame and before_img is None:
                        try:
                            before_img, _, _ = _grab_window_pil(cur_win, prefer_background=False)
                        except Exception:
                            before_img = None

                pyautogui: Any = None
                if not run_bg:
                    import pyautogui as _pyautogui  # type: ignore

                    pyautogui = _pyautogui
                    pyautogui.FAILSAFE = False if window_id == 0 else (not turbo)

                def _dispatch_mouse(
                    mtype: str,
                    rx: int,
                    ry: int,
                    *,
                    scroll_delta: int = 0,
                    end_rx: int | None = None,
                    end_ry: int | None = None,
                    modifiers: list[str] | None = None,
                    duration: float = 0.15,
                ) -> dict[str, Any]:
                    cancel_token.raise_if_cancelled()
                    if window_id == 0:
                        abs_x, abs_y = guard.clamp_virtual_screen_coords(rx, ry)
                        end_abs = (
                            guard.clamp_virtual_screen_coords(end_rx, end_ry)
                            if mtype == "drag" and end_rx is not None and end_ry is not None
                            else None
                        )
                    else:
                        assert cur_win is not None
                        abs_x, abs_y = guard.clamp_and_convert_coords(cur_win, rx, ry)
                        end_abs = (
                            guard.clamp_and_convert_coords(cur_win, end_rx, end_ry)
                            if mtype == "drag" and end_rx is not None and end_ry is not None
                            else None
                        )

                    if run_bg and cur_win is not None:
                        return _bg_mouse_action(
                            cur_win, mtype, abs_x, abs_y, rx, ry, scroll_delta=scroll_delta
                        )

                    held: list[str] = []
                    try:
                        for mod in modifiers or []:
                            cancel_token.raise_if_cancelled()
                            pyautogui.keyDown(mod)
                            input_state.mark_key_down(mod)
                            held.append(mod)
                        if mtype == "click":
                            pyautogui.click(abs_x, abs_y)
                        elif mtype == "double_click":
                            pyautogui.doubleClick(abs_x, abs_y)
                        elif mtype == "right_click":
                            pyautogui.rightClick(abs_x, abs_y)
                        elif mtype == "middle_click":
                            pyautogui.middleClick(abs_x, abs_y)
                        elif mtype == "move":
                            pyautogui.moveTo(abs_x, abs_y, duration=max(0.0, min(duration, 2.0)))
                        elif mtype == "scroll":
                            pyautogui.moveTo(abs_x, abs_y)
                            pyautogui.scroll(scroll_delta)
                        elif mtype == "hscroll":
                            pyautogui.moveTo(abs_x, abs_y)
                            pyautogui.hscroll(scroll_delta)
                        elif mtype == "drag" and end_abs is not None:
                            pyautogui.moveTo(abs_x, abs_y)
                            input_state.mark_mouse_down("left")
                            try:
                                pyautogui.dragTo(
                                    end_abs[0],
                                    end_abs[1],
                                    duration=max(0.05, min(duration, 3.0)),
                                    button="left",
                                )
                            finally:
                                input_state.mark_mouse_up("left")
                        elif mtype == "mouse_down":
                            pyautogui.mouseDown(abs_x, abs_y, button="left")
                            input_state.mark_mouse_down("left")
                        elif mtype == "mouse_up":
                            pyautogui.mouseUp(abs_x, abs_y, button="left")
                            input_state.mark_mouse_up("left")
                    finally:
                        for mod in reversed(held):
                            try:
                                pyautogui.keyUp(mod)
                            except Exception:
                                pass
                            input_state.mark_key_up(mod)
                    return {
                        "rel_x": rx,
                        "rel_y": ry,
                        "abs_x": abs_x,
                        "abs_y": abs_y,
                        "background": False,
                    }

                results_local: list[dict[str, Any]] = []
                for idx, step in enumerate(normalized_steps):
                    cancel_token.raise_if_cancelled()
                    stype = step["type"]
                    if stype == "sleep":
                        cancel_token.sleep(step["ms"] / 1000.0)
                        results_local.append({"step": idx + 1, "type": "sleep", "ms": step["ms"]})
                        continue

                    if stype == "wait_until":
                        target_type = step["target_type"]
                        q_low = step["query"].lower()
                        started = time.monotonic()
                        deadline = started + step["timeout_ms"] / 1000.0
                        poll_sec = step["poll_ms"] / 1000.0
                        attempts = 0
                        matched = False
                        baseline_img: Any = None
                        if target_type == "pixel_changed":
                            try:
                                if cur_win is not None:
                                    baseline_img, _, _ = _grab_window_pil(cur_win, prefer_background=run_bg)
                                else:
                                    baseline_img, _ = _grab_fullscreen_pil()
                            except Exception:
                                baseline_img = before_img

                        match_info: dict[str, Any] = {}
                        while True:
                            cancel_token.raise_if_cancelled()
                            attempts += 1
                            if target_type == "pixel_changed":
                                cur_img: Any = None
                                try:
                                    if cur_win is not None:
                                        cur_img, _, _ = _grab_window_pil(cur_win, prefer_background=run_bg)
                                    else:
                                        cur_img, _ = _grab_fullscreen_pil()
                                except Exception:
                                    cur_img = None
                                if baseline_img is not None and cur_img is not None:
                                    diff_w = _compute_visual_diff(baseline_img, cur_img)
                                    if diff_w.get("changed") is True:
                                        matched = True
                                        match_info = {"diff_bbox": diff_w.get("diff_bbox")}
                                        break
                            elif target_type == "ui_element" and cur_win is not None:
                                tree_res = _dump_uia_tree(cur_win, max_depth=4)
                                matches: list[dict[str, Any]] = []
                                root_tree = tree_res.get("tree")
                                if isinstance(root_tree, dict):
                                    gui_capture._find_uia_matches(root_tree, q_low, matches)
                                if matches:
                                    matched = True
                                    match_info = {"match": matches[0]}
                                    break
                            elif target_type == "ocr_text":
                                cur_img = None
                                if cur_win is not None:
                                    cur_img, _, _ = _grab_window_pil(cur_win, prefer_background=run_bg)
                                else:
                                    cur_img, _ = _grab_fullscreen_pil()
                                if cur_img is not None:
                                    wid_save = cur_win.hwnd if cur_win is not None else 0
                                    saved_p = gui_capture._save_fast_png_to_cache(runtime, wid_save, cur_img)
                                    if saved_p:
                                        ocr_w = _run_winrt_ocr(saved_p, scale_x=1.0, scale_y=1.0, language=ocr_language)
                                        m_lines = [
                                            ln
                                            for ln in (ocr_w.get("lines") or [])
                                            if q_low in str(ln.get("text") or "").lower()
                                        ]
                                        if m_lines:
                                            matched = True
                                            match_info = {"match": m_lines[0]}
                                            break

                            rem = deadline - time.monotonic()
                            if rem <= 0:
                                break
                            cancel_token.sleep(min(poll_sec, rem))

                        elapsed_w = round((time.monotonic() - started) * 1000.0, 1)
                        if not matched and not step["optional"]:
                            raise TimeoutError(
                                f"Step #{idx + 1} wait_until({target_type}, query={step['query']!r}) "
                                f"timed out after {elapsed_w}ms ({attempts} attempts)."
                            )
                        results_local.append(
                            {
                                "step": idx + 1,
                                "type": "wait_until",
                                "target_type": target_type,
                                "query": step["query"],
                                "found": matched,
                                "timed_out": not matched,
                                "attempts": attempts,
                                "elapsed_ms": elapsed_w,
                                **match_info,
                            }
                        )
                        continue

                    if stype in ("click_text", "if_exists_click"):
                        target = gui_snapshot.find_target_by_text(
                            runtime=runtime,
                            win=cur_win,
                            window_id=window_id,
                            query=step["query"],
                            prefer_background=run_bg,
                            ocr_language=ocr_language,
                            dump_uia_tree_fn=_dump_uia_tree,
                            grab_window_pil_fn=_grab_window_pil,
                            grab_fullscreen_pil_fn=_grab_fullscreen_pil,
                            run_winrt_ocr_fn=_run_winrt_ocr,
                        )
                        if target is None:
                            if not step["optional"]:
                                raise LookupError(
                                    f"Step #{idx + 1} ({stype}): target text {step['query']!r} not found in window."
                                )
                            results_local.append(
                                {
                                    "step": idx + 1,
                                    "type": stype,
                                    "query": step["query"],
                                    "found": False,
                                    "skipped": True,
                                }
                            )
                            continue
                        res_ct = _dispatch_mouse(
                            step["click_action"],
                            int(target["rel_x"]),
                            int(target["rel_y"]),
                        )
                        results_local.append(
                            {
                                "step": idx + 1,
                                "type": stype,
                                "query": step["query"],
                                "found": True,
                                "matched_text": target.get("text", ""),
                                "matched_source": target.get("source", ""),
                                **res_ct,
                            }
                        )
                    elif stype == "focus" and cur_win is not None:
                        _focus_hwnd(cur_win.hwnd)
                        cur_win = guard.verify_window_allowed(window_id)
                        results_local.append({"step": idx + 1, "type": "focus", "window_id": cur_win.hwnd})
                    elif stype in mouse_types:
                        res_m = _dispatch_mouse(
                            stype,
                            step["rel_x"],
                            step["rel_y"],
                            scroll_delta=step["scroll_delta"],
                            end_rx=step["end_rel_x"],
                            end_ry=step["end_rel_y"],
                            modifiers=step["modifiers"],
                            duration=step["duration"],
                        )
                        rec_m: dict[str, Any] = {"step": idx + 1, "type": stype, **res_m}
                        if step.get("ref"):
                            rec_m["ref"] = step["ref"]
                        if step.get("end_ref"):
                            rec_m["end_ref"] = step["end_ref"]
                        results_local.append(rec_m)
                    elif stype == "keys":
                        validated = step["keys"]
                        if run_bg and cur_win is not None:
                            res_k = _bg_keyboard_input(cur_win, keys=validated)
                            results_local.append({"step": idx + 1, "type": "keys", **res_k})
                        else:
                            if len(validated) == 1:
                                pyautogui.press(validated[0])
                            else:
                                pyautogui.hotkey(*validated)
                            results_local.append(
                                {"step": idx + 1, "type": "keys", "keys_sent": validated, "background": False}
                            )
                    elif stype == "type":
                        if step.get("ref_coords") is not None:
                            rcx, rcy = step["ref_coords"]
                            _dispatch_mouse("click", rcx, rcy)
                            cancel_token.sleep(0.05)
                        txt = step["text"]
                        if run_bg and cur_win is not None:
                            res_t = _bg_keyboard_input(cur_win, text=txt)
                            rec_t = {"step": idx + 1, "type": "type", **res_t}
                        elif step["paste_via_clipboard"]:
                            _paste_text_foreground(txt, restore_clipboard=True)
                            rec_t = {
                                "step": idx + 1,
                                "type": "type",
                                "chars_typed": len(txt),
                                "method": "clipboard_paste",
                                "background": False,
                            }
                        elif all(ord(ch) < 128 for ch in txt):
                            pyautogui.write(txt, interval=0.008)
                            rec_t = {
                                "step": idx + 1,
                                "type": "type",
                                "chars_typed": len(txt),
                                "method": "pyautogui_write",
                                "background": False,
                            }
                        elif _send_unicode_text_foreground(txt):
                            rec_t = {
                                "step": idx + 1,
                                "type": "type",
                                "chars_typed": len(txt),
                                "method": "win32_sendinput_unicode",
                                "background": False,
                            }
                        else:
                            _paste_text_foreground(txt, restore_clipboard=True)
                            rec_t = {
                                "step": idx + 1,
                                "type": "type",
                                "chars_typed": len(txt),
                                "method": "clipboard_paste",
                                "background": False,
                            }
                        if step.get("ref"):
                            rec_t["ref"] = step["ref"]
                        results_local.append(rec_t)

                    if default_delay_sec > 0 and idx < len(normalized_steps) - 1:
                        next_type = normalized_steps[idx + 1]["type"]
                        if next_type not in ("sleep", "wait_until"):
                            cancel_token.sleep(default_delay_sec)
                return results_local, cur_win

            step_results, win = _run_sequence(use_bg, win)

            after_img: Any = None
            delay_sec = max(0.0, min(float(observe_delay_ms), 2000.0)) / 1000.0
            if (verify_visual_change or effective_observe != "none") and (win is not None or window_id == 0):
                if has_mutating_step and delay_sec > 0:
                    cancel_token.sleep(delay_sec)
                cancel_token.raise_if_cancelled()
                try:
                    if win is not None:
                        after_img, _, _ = _grab_window_pil(win, prefer_background=use_bg)
                    elif effective_observe in ("ocr", "snapshot"):
                        after_img, _ = _grab_fullscreen_pil()
                except Exception:
                    after_img = None

            diff: dict[str, Any] = {}
            if (verify_visual_change or effective_observe != "none") and before_img is not None and after_img is not None:
                diff = _compute_visual_diff(before_img, after_img)

            retried_foreground = False
            retry_skipped_reason = ""
            if (
                retry_foreground_on_no_change
                and use_bg
                and win is not None
                and has_mutating_step
                and diff.get("changed") is False
            ):
                cancel_token.raise_if_cancelled()
                lock_st = get_desktop_lock_status()
                if lock_st.get("locked"):
                    retry_skipped_reason = f"desktop_locked:{lock_st.get('reason', '')}"
                else:
                    retried_foreground = True
                    use_bg = False
                    _notify_gui(
                        f"后台无响应，自动前台重试 ({len(normalized_steps)}步) · {win.process_name}",
                        target_hwnd=win.hwnd,
                    )
                    step_results, win = _run_sequence(False, win)
                    if delay_sec > 0:
                        cancel_token.sleep(delay_sec)
                    cancel_token.raise_if_cancelled()
                    try:
                        if win is not None:
                            after_img, _, _ = _grab_window_pil(win, prefer_background=False)
                            if before_img is not None and after_img is not None:
                                diff = _compute_visual_diff(before_img, after_img)
                    except Exception:
                        pass

            out: dict[str, Any] = {
                "window_id": win.hwnd if win is not None else 0,
                "steps_executed": len(step_results),
                "background": use_bg,
                "results": step_results,
            }
            if retried_foreground:
                out["retried_foreground"] = True
            if retry_skipped_reason:
                out["retry_skipped_reason"] = retry_skipped_reason

            if verify_visual_change and diff:
                out["visual_changed"] = diff.get("changed")
                out["diff_bbox"] = diff.get("diff_bbox")
                if diff.get("changed") is False and has_mutating_step:
                    out["warning"] = (
                        "Window pixels did not change after batch execution; the target window may be "
                        "unresponsive, occluded, elevated (UIPI), or a stale tray-restored Electron frame."
                    )

            cancel_token.raise_if_cancelled()
            if effective_observe == "ocr" and after_img is not None:
                wid_save = win.hwnd if win is not None else 0
                saved_path = gui_capture._save_fast_png_to_cache(runtime, wid_save, after_img)
                out["saved_path"] = saved_path
                out["ocr"] = _run_winrt_ocr(saved_path, scale_x=1.0, scale_y=1.0, language=ocr_language)
            elif effective_observe == "snapshot":
                obs = gui_snapshot.observe_window_after_action(
                    runtime=runtime,
                    observe_after="snapshot",
                    win=win,
                    window_id=window_id,
                    use_bg=use_bg,
                    before_img=before_img,
                    observe_delay_ms=0,
                    ocr_language=ocr_language,
                    after_img=after_img,
                    cancel_token=cancel_token,
                    grab_window_pil_fn=_grab_window_pil,
                    grab_fullscreen_pil_fn=_grab_fullscreen_pil,
                    run_winrt_ocr_fn=_run_winrt_ocr,
                    dump_uia_tree_fn=_dump_uia_tree,
                )
                out["observation"] = obs
                if "snapshot" in obs:
                    out["snapshot"] = obs["snapshot"]
            elif effective_observe == "diff" and diff:
                out["observation"] = {
                    "mode": "diff",
                    "visual_changed": diff.get("changed"),
                    "diff_bbox": diff.get("diff_bbox"),
                }

            return out

        try:
            if has_mutating_step or not use_bg:
                with runtime.automation.input_lock.acquire(
                    cancel_token.task_id,
                    batch_label,
                    token=cancel_token,
                    timeout_sec=15.0,
                ):
                    return _execute_batch_body()
            return _execute_batch_body()
        except Exception:
            if input_state.has_held_inputs():
                input_state.release_all(reason=f"batch_abort:{batch_label}")
            raise
