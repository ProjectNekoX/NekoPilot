"""Batched GUI micro-action execution engine with pre-validation, visual diff check, and optional end-of-batch OCR."""

from __future__ import annotations

import io
import time
from typing import Any, Callable

from nekopilot.modules import gui_capture, gui_input
from nekopilot.runtime import RuntimeState
from nekopilot.security.gui_guard import (
    GuiGuard,
    WindowInfo,
    ensure_dpi_aware,
    require_desktop_unlocked,
)
from nekopilot.security.path_guard import SandboxViolationError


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
    ocr_language: str = "",
    step_delay_ms: int = 80,
    focus_hwnd_fn: Callable[[int], None] | None = None,
    grab_window_pil_fn: Callable[..., Any] | None = None,
    grab_fullscreen_pil_fn: Callable[..., Any] | None = None,
    run_winrt_ocr_fn: Callable[..., dict[str, Any]] | None = None,
    bg_mouse_action_fn: Callable[..., dict[str, Any]] | None = None,
    bg_keyboard_input_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    _notify_gui = notify_gui
    _focus_hwnd = focus_hwnd_fn or gui_capture._focus_hwnd
    _grab_window_pil = grab_window_pil_fn or gui_capture._grab_window_pil
    _grab_fullscreen_pil = grab_fullscreen_pil_fn or gui_capture._grab_fullscreen_pil
    _run_winrt_ocr = run_winrt_ocr_fn or gui_capture._run_winrt_ocr
    _save_cache_screenshot = gui_capture._save_cache_screenshot
    _compute_visual_diff = gui_capture._compute_visual_diff
    _bg_mouse_action = bg_mouse_action_fn or gui_input._bg_mouse_action
    _bg_keyboard_input = bg_keyboard_input_fn or gui_input._bg_keyboard_input
    _paste_text_foreground = gui_input._paste_text_foreground
    _send_unicode_text_foreground = gui_input._send_unicode_text_foreground

    ensure_dpi_aware()
    if not isinstance(steps, list) or not steps:
        raise ValueError("steps must be a non-empty list of action step dicts.")
    if len(steps) > 15:
        raise ValueError("gui_action_batch accepts at most 15 steps per call.")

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
    requires_fg = window_id == 0
    has_mutating_step = False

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
        elif stype == "focus":
            if window_id == 0:
                raise ValueError("Step 'focus' requires a non-zero window_id.")
            requires_fg = True
            normalized_steps.append({"type": "focus"})
        elif stype in mouse_types:
            if raw_step.get("rel_x") is None or raw_step.get("rel_y") is None:
                raise ValueError(f"Step #{idx + 1} ('{stype}') requires 'rel_x' and 'rel_y'.")
            rx = int(raw_step["rel_x"])
            ry = int(raw_step["rel_y"])
            mods = raw_step.get("modifiers")
            clean_mods = guard.validate_hotkey(list(mods)) if mods else []
            end_rx = int(raw_step["end_rel_x"]) if raw_step.get("end_rel_x") is not None else None
            end_ry = int(raw_step["end_rel_y"]) if raw_step.get("end_rel_y") is not None else None
            if stype == "drag" and (end_rx is None or end_ry is None):
                raise ValueError(f"Step #{idx + 1} ('drag') requires 'end_rel_x' and 'end_rel_y'.")
            if stype not in bg_mouse_types or clean_mods:
                requires_fg = True
            has_mutating_step = True
            normalized_steps.append(
                {
                    "type": stype,
                    "rel_x": rx,
                    "rel_y": ry,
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
            paste = bool(raw_step.get("paste_via_clipboard", False))
            if paste:
                if not (cfg.allow_clipboard or turbo):
                    raise SandboxViolationError(
                        "CLIPBOARD_DISABLED",
                        "Clipboard access is disabled; enable allow_clipboard or Turbo Mode to paste text.",
                    )
                requires_fg = True
            has_mutating_step = True
            normalized_steps.append({"type": "type", "text": txt, "paste_via_clipboard": paste})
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

    # Validate coords against current bounds before executing
    for idx, step in enumerate(normalized_steps):
        if step["type"] in mouse_types:
            if window_id == 0:
                guard.clamp_virtual_screen_coords(step["rel_x"], step["rel_y"])
                if step["type"] == "drag":
                    guard.clamp_virtual_screen_coords(step["end_rel_x"], step["end_rel_y"])
            elif win is not None:
                guard.clamp_and_convert_coords(win, step["rel_x"], step["rel_y"])
                if step["type"] == "drag":
                    guard.clamp_and_convert_coords(win, step["end_rel_x"], step["end_rel_y"])

    # Optional before-frame capture for visual response verification
    before_img: Any = None
    if verify_visual_change and win is not None:
        try:
            before_img, _, _ = _grab_window_pil(win, prefer_background=use_bg)
        except Exception:
            before_img = None

    # Focus once up front for foreground window batch
    if not use_bg and win is not None:
        _focus_hwnd(win.hwnd)
        win = guard.verify_window_allowed(window_id)
        if verify_visual_change and before_img is None:
            try:
                before_img, _, _ = _grab_window_pil(win, prefer_background=False)
            except Exception:
                before_img = None

    pyautogui: Any = None
    if not use_bg:
        import pyautogui as _pyautogui  # type: ignore

        pyautogui = _pyautogui
        pyautogui.FAILSAFE = False if window_id == 0 else (not turbo)

    step_results: list[dict[str, Any]] = []
    for idx, step in enumerate(normalized_steps):
        stype = step["type"]
        if stype == "sleep":
            time.sleep(step["ms"] / 1000.0)
            step_results.append({"step": idx + 1, "type": "sleep", "ms": step["ms"]})
            continue

        if stype == "focus" and win is not None:
            _focus_hwnd(win.hwnd)
            win = guard.verify_window_allowed(window_id)
            step_results.append({"step": idx + 1, "type": "focus", "window_id": win.hwnd})
        elif stype in mouse_types:
            rx, ry = step["rel_x"], step["rel_y"]
            if window_id == 0:
                abs_x, abs_y = guard.clamp_virtual_screen_coords(rx, ry)
                end_abs = (
                    guard.clamp_virtual_screen_coords(step["end_rel_x"], step["end_rel_y"])
                    if stype == "drag"
                    else None
                )
            else:
                assert win is not None
                abs_x, abs_y = guard.clamp_and_convert_coords(win, rx, ry)
                end_abs = (
                    guard.clamp_and_convert_coords(win, step["end_rel_x"], step["end_rel_y"])
                    if stype == "drag"
                    else None
                )

            if use_bg and win is not None:
                res_m = _bg_mouse_action(
                    win, stype, abs_x, abs_y, rx, ry, scroll_delta=step["scroll_delta"]
                )
                step_results.append({"step": idx + 1, "type": stype, **res_m})
            else:
                held: list[str] = []
                try:
                    for mod in step["modifiers"]:
                        pyautogui.keyDown(mod)
                        held.append(mod)
                    if stype == "click":
                        pyautogui.click(abs_x, abs_y)
                    elif stype == "double_click":
                        pyautogui.doubleClick(abs_x, abs_y)
                    elif stype == "right_click":
                        pyautogui.rightClick(abs_x, abs_y)
                    elif stype == "middle_click":
                        pyautogui.middleClick(abs_x, abs_y)
                    elif stype == "move":
                        pyautogui.moveTo(abs_x, abs_y, duration=max(0.0, min(step["duration"], 2.0)))
                    elif stype == "scroll":
                        pyautogui.moveTo(abs_x, abs_y)
                        pyautogui.scroll(step["scroll_delta"])
                    elif stype == "hscroll":
                        pyautogui.moveTo(abs_x, abs_y)
                        pyautogui.hscroll(step["scroll_delta"])
                    elif stype == "drag" and end_abs is not None:
                        pyautogui.moveTo(abs_x, abs_y)
                        pyautogui.dragTo(
                            end_abs[0],
                            end_abs[1],
                            duration=max(0.05, min(step["duration"], 3.0)),
                            button="left",
                        )
                    elif stype == "mouse_down":
                        pyautogui.mouseDown(abs_x, abs_y, button="left")
                    elif stype == "mouse_up":
                        pyautogui.mouseUp(abs_x, abs_y, button="left")
                finally:
                    for mod in reversed(held):
                        try:
                            pyautogui.keyUp(mod)
                        except Exception:
                            pass
                step_results.append(
                    {
                        "step": idx + 1,
                        "type": stype,
                        "rel_x": rx,
                        "rel_y": ry,
                        "abs_x": abs_x,
                        "abs_y": abs_y,
                        "background": False,
                    }
                )
        elif stype == "keys":
            validated = step["keys"]
            if use_bg and win is not None:
                res_k = _bg_keyboard_input(win, keys=validated)
                step_results.append({"step": idx + 1, "type": "keys", **res_k})
            else:
                if len(validated) == 1:
                    pyautogui.press(validated[0])
                else:
                    pyautogui.hotkey(*validated)
                step_results.append(
                    {"step": idx + 1, "type": "keys", "keys_sent": validated, "background": False}
                )
        elif stype == "type":
            txt = step["text"]
            if use_bg and win is not None:
                res_t = _bg_keyboard_input(win, text=txt)
                step_results.append({"step": idx + 1, "type": "type", **res_t})
            elif step["paste_via_clipboard"]:
                _paste_text_foreground(txt, restore_clipboard=True)
                step_results.append(
                    {
                        "step": idx + 1,
                        "type": "type",
                        "chars_typed": len(txt),
                        "method": "clipboard_paste",
                        "background": False,
                    }
                )
            elif all(ord(ch) < 128 for ch in txt):
                pyautogui.write(txt, interval=0.008)
                step_results.append(
                    {
                        "step": idx + 1,
                        "type": "type",
                        "chars_typed": len(txt),
                        "method": "pyautogui_write",
                        "background": False,
                    }
                )
            elif _send_unicode_text_foreground(txt):
                step_results.append(
                    {
                        "step": idx + 1,
                        "type": "type",
                        "chars_typed": len(txt),
                        "method": "win32_sendinput_unicode",
                        "background": False,
                    }
                )
            else:
                _paste_text_foreground(txt, restore_clipboard=True)
                step_results.append(
                    {
                        "step": idx + 1,
                        "type": "type",
                        "chars_typed": len(txt),
                        "method": "clipboard_paste",
                        "background": False,
                    }
                )

        if default_delay_sec > 0 and idx < len(normalized_steps) - 1:
            next_type = normalized_steps[idx + 1]["type"]
            if next_type != "sleep":
                time.sleep(default_delay_sec)

    out: dict[str, Any] = {
        "window_id": win.hwnd if win is not None else 0,
        "steps_executed": len(step_results),
        "background": use_bg,
        "results": step_results,
    }

    after_img: Any = None
    if (verify_visual_change or ocr_after) and (win is not None or window_id == 0):
        if has_mutating_step:
            time.sleep(0.15)
        try:
            if win is not None:
                after_img, _, _ = _grab_window_pil(win, prefer_background=use_bg)
            elif ocr_after:
                after_img, _ = _grab_fullscreen_pil()
        except Exception:
            after_img = None

    if verify_visual_change and before_img is not None and after_img is not None:
        diff = _compute_visual_diff(before_img, after_img)
        out["visual_changed"] = diff.get("changed")
        out["diff_bbox"] = diff.get("diff_bbox")
        if diff.get("changed") is False and has_mutating_step:
            out["warning"] = (
                "Window pixels did not change after batch execution; the target window may be "
                "unresponsive, occluded, elevated (UIPI), or a stale tray-restored Electron frame."
            )

    if ocr_after and after_img is not None:
        buf = io.BytesIO()
        after_img.save(buf, format="PNG")
        wid_save = win.hwnd if win is not None else 0
        saved_path = _save_cache_screenshot(runtime, wid_save, buf.getvalue(), "png")
        out["saved_path"] = saved_path
        out["ocr"] = _run_winrt_ocr(saved_path, scale_x=1.0, scale_y=1.0, language=ocr_language)

    return out
