"""Safe L1/L2 GameController backed by M0 DesktopInputLock, CancellationToken, and InputStateTracker (G4)."""

from __future__ import annotations

import time
from typing import Any, Callable

from nekopilot.modules import gui_batch
from nekopilot.modules.game.control.models import (
    GameActionResult,
    GameActionSpec,
    GameTaskSpec,
)
from nekopilot.modules.game.perception.models import Detection, FrameAnalysis
from nekopilot.modules.game.state.models import GameStateSnapshot
from nekopilot.modules.gui_indicator import notify_gui_control_activity
from nekopilot.security.automation import CancellationToken, TaskCancelledError
from nekopilot.security.gui_guard import GuiGuard, WindowInfo, require_desktop_unlocked

_DIRECTION_TO_KEY: dict[str, str] = {
    "up": "w",
    "down": "s",
    "left": "a",
    "right": "d",
}

_L1_MENU_LABELS = ("开始游戏", "进入游戏", "继续游戏", "start game", "start", "play", "continue")
_L1_DIALOG_LABELS = ("跳过", "下一句", "下一步", "确定", "skip", "next", "confirm", "ok")


def _default_key_down(key: str) -> None:
    import pyautogui  # type: ignore

    pyautogui.keyDown(key)


def _default_key_up(key: str) -> None:
    import pyautogui  # type: ignore

    pyautogui.keyUp(key)


class GameController:
    """Plans and executes bounded L1 (menu/UI) and L2 (move/interact) game actions safely."""

    def __init__(
        self,
        runtime: Any,
        *,
        key_down_fn: Callable[[str], None] | None = None,
        key_up_fn: Callable[[str], None] | None = None,
        click_fn: Callable[[WindowInfo, int, int, CancellationToken], dict[str, Any]] | None = None,
    ) -> None:
        self.runtime = runtime
        self._key_down = key_down_fn or _default_key_down
        self._key_up = key_up_fn or _default_key_up
        self._click_fn = click_fn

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

    def _find_detection(self, analysis: FrameAnalysis, label_sub: str) -> Detection | None:
        q = (label_sub or "").strip().lower()
        if not q:
            return None
        matches = [d for d in analysis.detections if q in d.label.lower()]
        if not matches:
            return None
        matches.sort(key=lambda d: (-d.confidence, 0 if d.source in ("template", "color", "onnx") else 1))
        return matches[0]

    def plan_next_action(
        self,
        spec: GameTaskSpec,
        state: GameStateSnapshot,
        analysis: FrameAnalysis,
    ) -> GameActionSpec:
        """Select the next safe L1/L2 action from declarative rules, state, and detections."""
        # 1. Explicit caller rules take top priority
        for rule in spec.rules:
            state_ok = not rule.when_state or rule.when_state.strip().upper() == state.state
            if not state_ok:
                continue
            if rule.when_label:
                det = self._find_detection(analysis, rule.when_label)
                if det is None:
                    continue
                act = rule.action.model_copy(deep=True)
                if act.kind == "click_target" and (act.rel_x is None or act.rel_y is None):
                    act.rel_x, act.rel_y = det.center
                    act.target_label = det.label
                return act
            return rule.action.model_copy(deep=True)

        # 2. Match explicit target_labels across modes
        matched_target: Detection | None = None
        for lbl in spec.target_labels:
            det = self._find_detection(analysis, lbl)
            if det is not None:
                matched_target = det
                break

        if spec.mode == "L1_UI":
            if matched_target is not None:
                return GameActionSpec(
                    kind="click_target",
                    target_label=matched_target.label,
                    rel_x=matched_target.center[0],
                    rel_y=matched_target.center[1],
                    reason=f"L1 matched target '{matched_target.label}' ({matched_target.source}).",
                )
            if state.state == "MAIN_MENU":
                for kw in _L1_MENU_LABELS:
                    det = self._find_detection(analysis, kw)
                    if det is not None:
                        return GameActionSpec(
                            kind="click_target",
                            target_label=det.label,
                            rel_x=det.center[0],
                            rel_y=det.center[1],
                            reason=f"L1 main menu click '{det.label}'.",
                        )
            if state.state == "DIALOG":
                for kw in _L1_DIALOG_LABELS:
                    det = self._find_detection(analysis, kw)
                    if det is not None:
                        return GameActionSpec(
                            kind="click_target",
                            target_label=det.label,
                            rel_x=det.center[0],
                            rel_y=det.center[1],
                            reason=f"L1 dialog advance '{det.label}'.",
                        )
            return GameActionSpec(kind="wait", duration_sec=0.1, reason="L1 waiting for actionable UI target.")

        # 3. L2_INTERACT mode: steer toward visual target then interact when centered
        if matched_target is None:
            visual = [d for d in analysis.detections if d.source in ("template", "color", "onnx")]
            if visual:
                matched_target = max(visual, key=lambda d: d.confidence)

        if matched_target is not None and analysis.width > 0 and analysis.height > 0:
            cx, cy = matched_target.center
            mid_x = analysis.width / 2.0
            mid_y = analysis.height / 2.0
            dx = cx - mid_x
            dy = cy - mid_y
            tol_x = max(24.0, analysis.width * 0.12)
            tol_y = max(24.0, analysis.height * 0.12)

            if abs(dx) <= tol_x and abs(dy) <= tol_y:
                return GameActionSpec(
                    kind="key_tap",
                    key=spec.interact_key or "e",
                    target_label=matched_target.label,
                    duration_sec=0.08,
                    reason=f"L2 target '{matched_target.label}' centered; triggering interact key '{spec.interact_key}'.",
                )

            if abs(dx) >= abs(dy):
                direction = "right" if dx > 0 else "left"
            else:
                direction = "down" if dy > 0 else "up"
            return GameActionSpec(
                kind="move_direction",
                direction=direction,  # type: ignore[arg-type]
                target_label=matched_target.label,
                duration_sec=0.18,
                reason=f"L2 steering '{direction}' toward '{matched_target.label}' (dx={int(dx)}, dy={int(dy)}).",
            )

        return GameActionSpec(kind="wait", duration_sec=0.1, reason="L2 scanning for target.")

    def execute_action(
        self,
        action: GameActionSpec,
        *,
        window: WindowInfo | None,
        task_id: str,
        token: CancellationToken,
        dry_run: bool = False,
    ) -> GameActionResult:
        """Execute a single GameActionSpec under M0 DesktopInputLock + InputStateTracker + CancellationToken."""
        t0 = time.monotonic()
        token.raise_if_cancelled()

        if action.kind == "noop":
            return GameActionResult(
                executed=False,
                kind="noop",
                detail=action.reason or "No action needed.",
                elapsed_ms=round((time.monotonic() - t0) * 1000.0, 2),
                dry_run=dry_run,
            )

        if action.kind == "wait":
            dur = max(0.02, min(float(action.duration_sec), 1.5))
            token.sleep(dur)
            return GameActionResult(
                executed=True,
                kind="wait",
                detail=action.reason or f"Waited {dur:.2f}s.",
                elapsed_ms=round((time.monotonic() - t0) * 1000.0, 2),
                dry_run=dry_run,
            )

        if dry_run:
            return GameActionResult(
                executed=True,
                kind=action.kind,
                detail=f"[dry_run] {action.reason or action.kind}",
                elapsed_ms=round((time.monotonic() - t0) * 1000.0, 2),
                dry_run=True,
                metadata={"target_label": action.target_label, "rel_x": action.rel_x, "rel_y": action.rel_y, "key": action.key, "direction": action.direction},
            )

        # Real desktop input requires unlocked desktop + exclusive M0 DesktopInputLock
        if self._click_fn is None and self._key_down is _default_key_down:
            require_desktop_unlocked()

        guard = GuiGuard(self.runtime.config)

        with self.runtime.automation.input_lock.acquire(
            task_id,
            f"game:{action.kind}",
            token=token,
            timeout_sec=5.0,
        ):
            token.raise_if_cancelled()

            if action.kind in ("click_target", "click_point"):
                if window is None:
                    raise RuntimeError("Game click action requires a valid target window.")
                if action.rel_x is None or action.rel_y is None:
                    raise ValueError("Game click action requires rel_x and rel_y coordinates.")
                abs_x, abs_y = guard.clamp_and_convert_coords(window, int(action.rel_x), int(action.rel_y))
                if self._click_fn is not None:
                    click_meta = self._click_fn(window, int(action.rel_x), int(action.rel_y), token)
                else:
                    click_meta = gui_batch.execute_gui_action_batch(
                        runtime=self.runtime,
                        guard=guard,
                        cfg=self.runtime.config.modules.gui,
                        turbo=self.runtime.config.server.turbo_mode,
                        notify_gui=self._notify_gui,
                        window_id=window.hwnd,
                        steps=[{"type": "click", "rel_x": int(action.rel_x), "rel_y": int(action.rel_y)}],
                        verify_visual_change=False,
                        cancellation_token=token,
                    )
                return GameActionResult(
                    executed=True,
                    kind=action.kind,
                    detail=action.reason or f"Clicked ({action.rel_x},{action.rel_y}) -> screen ({abs_x},{abs_y}).",
                    elapsed_ms=round((time.monotonic() - t0) * 1000.0, 2),
                    metadata={"abs_x": abs_x, "abs_y": abs_y, "click_meta": click_meta},
                )

            if action.kind in ("key_tap", "key_hold", "move_direction"):
                raw_key = (
                    _DIRECTION_TO_KEY.get(action.direction, "")
                    if action.kind == "move_direction"
                    else (action.key or "")
                ).strip().lower()
                if not raw_key:
                    raise ValueError(f"Action '{action.kind}' requires a valid key or direction.")
                clean_keys = guard.validate_hotkey([raw_key])
                key = clean_keys[0]
                hold_sec = (
                    0.05
                    if action.kind == "key_tap"
                    else max(0.02, min(float(action.duration_sec), 1.5))
                )
                return self._execute_timed_key_hold(key, hold_sec, token=token, kind=action.kind, reason=action.reason, t0=t0)

        raise ValueError(f"Unsupported game action kind '{action.kind}'.")

    def _execute_timed_key_hold(
        self,
        key: str,
        hold_sec: float,
        *,
        token: CancellationToken,
        kind: str,
        reason: str,
        t0: float,
    ) -> GameActionResult:
        """Press a key, hold in <=50ms cancellable slices, and guarantee key release on exit/cancel/error."""
        input_state = self.runtime.automation.input_state
        released = False
        input_state.mark_key_down(key)
        try:
            self._key_down(key)
            deadline = time.monotonic() + hold_sec
            while True:
                token.raise_if_cancelled()
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                token.sleep(min(0.05, rem))
        except TaskCancelledError:
            # Release immediately on cancel/Panic before re-raising
            try:
                self._key_up(key)
            finally:
                input_state.mark_key_up(key)
                input_state.release_all("game_controller_cancelled", key_up_fn=self._key_up)
            raise
        except Exception:
            try:
                self._key_up(key)
            finally:
                input_state.mark_key_up(key)
                input_state.release_all("game_controller_error", key_up_fn=self._key_up)
            raise
        else:
            try:
                self._key_up(key)
            finally:
                input_state.mark_key_up(key)
                released = True

        return GameActionResult(
            executed=True,
            kind=kind,
            detail=reason or f"Held key '{key}' for {hold_sec:.2f}s.",
            elapsed_ms=round((time.monotonic() - t0) * 1000.0, 2),
            released_inputs=released,
            metadata={"key": key, "hold_sec": round(hold_sec, 3)},
        )
