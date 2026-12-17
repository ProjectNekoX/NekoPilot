"""G4 tests: L1/L2 action planning, cancellable key holds, guaranteed input release, and GUI/Game lock mutual exclusion."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from nekopilot.config import AppConfig, GuiModuleConfig, ModulesConfig, ServerConfig, WindowRuleConfig
from nekopilot.modules.game.control import (
    GameActionSpec,
    GameController,
    GameTaskSpec,
)
from nekopilot.modules.game.perception.models import Detection, FrameAnalysis
from nekopilot.modules.game.state.models import GameStateSnapshot
from nekopilot.runtime import RuntimeState
from nekopilot.security.automation import CancellationToken, TaskCancelledError
from nekopilot.security.gui_guard import WindowInfo


def _make_runtime(tmp_path: Path) -> RuntimeState:
    cfg = AppConfig(
        server=ServerConfig(
            turbo_mode=False,
            audit_log_path=str(tmp_path / "audit.jsonl"),
            cache_dir=str(tmp_path / ".cache"),
        ),
        modules=ModulesConfig(
            gui=GuiModuleConfig(
                enabled=True,
                show_control_indicator=False,
                allowed_windows=[WindowRuleConfig(process_name="testgame.exe", title_regex=".*")],
            )
        ),
        base_dir=tmp_path,
    )
    return RuntimeState(cfg)


def _win() -> WindowInfo:
    return WindowInfo(
        hwnd=5555,
        title="Test Game",
        process_name="testgame.exe",
        pid=3333,
        left=100,
        top=100,
        width=640,
        height=360,
    )


def test_g4_l1_and_l2_action_planning() -> None:
    # L1_UI picks matching menu button
    l1_spec = GameTaskSpec(mode="L1_UI", target_labels=["开始游戏"])
    analysis_menu = FrameAnalysis(
        frame_id=1,
        width=640,
        height=360,
        detections=[
            Detection(label="开始游戏", confidence=0.92, bbox=(260, 200, 120, 40), center=(320, 220), source="ocr")
        ],
    )
    ctrl = GameController(runtime=None)
    act1 = ctrl.plan_next_action(l1_spec, GameStateSnapshot(state="MAIN_MENU"), analysis_menu)
    assert act1.kind == "click_target"
    assert (act1.rel_x, act1.rel_y) == (320, 220)

    # L2_INTERACT steers right when target is to the right of center, then taps interact_key when centered
    l2_spec = GameTaskSpec(mode="L2_INTERACT", target_labels=["chest"], interact_key="f")
    analysis_right = FrameAnalysis(
        frame_id=2,
        width=640,
        height=360,
        detections=[Detection(label="chest", confidence=0.9, bbox=(520, 160, 40, 40), center=(540, 180), source="color")],
    )
    act_move = ctrl.plan_next_action(l2_spec, GameStateSnapshot(state="INTERACTION"), analysis_right)
    assert act_move.kind == "move_direction"
    assert act_move.direction == "right"

    analysis_center = FrameAnalysis(
        frame_id=3,
        width=640,
        height=360,
        detections=[Detection(label="chest", confidence=0.9, bbox=(300, 165, 40, 30), center=(320, 180), source="color")],
    )
    act_interact = ctrl.plan_next_action(l2_spec, GameStateSnapshot(state="INTERACTION"), analysis_center)
    assert act_interact.kind == "key_tap"
    assert act_interact.key == "f"


def test_g4_key_hold_cancellation_releases_inputs_quickly(tmp_path: Path) -> None:
    runtime = _make_runtime(tmp_path)
    events: list[tuple[str, str]] = []
    ctrl = GameController(
        runtime,
        key_down_fn=lambda k: events.append(("down", k)),
        key_up_fn=lambda k: events.append(("up", k)),
    )

    token = CancellationToken(task_id="game-cancel-1", label="hold_test")

    def _cancel_soon() -> None:
        time.sleep(0.12)
        token.cancel("panic stop")

    t = threading.Thread(target=_cancel_soon, daemon=True)
    t.start()

    t0 = time.monotonic()
    with pytest.raises(TaskCancelledError):
        ctrl.execute_action(
            GameActionSpec(kind="move_direction", direction="right", duration_sec=1.4),
            window=_win(),
            task_id="game-cancel-1",
            token=token,
        )
    elapsed = time.monotonic() - t0
    t.join(timeout=1.0)

    # Cancelled well before full 1.4s hold and guaranteed key_up + clean InputStateTracker!
    assert elapsed < 0.6
    assert ("down", "d") in events
    assert ("up", "d") in events
    assert runtime.automation.input_state.has_held_inputs() is False


def test_g4_gui_and_game_tasks_never_fight_over_desktop_input_lock(tmp_path: Path) -> None:
    runtime = _make_runtime(tmp_path)
    overlap_detected = False
    active_holders = 0
    guard_lock = threading.Lock()
    order: list[str] = []

    def _game_click(win: WindowInfo, rx: int, ry: int, tok: CancellationToken) -> dict:
        nonlocal active_holders, overlap_detected
        with guard_lock:
            active_holders += 1
            if active_holders > 1:
                overlap_detected = True
            order.append("game_start")
        time.sleep(0.15)
        with guard_lock:
            order.append("game_end")
            active_holders -= 1
        return {"ok": True}

    ctrl = GameController(runtime, click_fn=_game_click)

    def _gui_worker() -> None:
        nonlocal active_holders, overlap_detected
        tok = CancellationToken(task_id="gui-1", label="gui")
        with runtime.automation.input_lock.acquire("gui-1", "gui_batch", token=tok, timeout_sec=3.0):
            with guard_lock:
                active_holders += 1
                if active_holders > 1:
                    overlap_detected = True
                order.append("gui_start")
            time.sleep(0.18)
            with guard_lock:
                order.append("gui_end")
                active_holders -= 1

    def _game_worker() -> None:
        time.sleep(0.04)  # Start while GUI holds the lock
        tok = CancellationToken(task_id="game-1", label="game")
        ctrl.execute_action(
            GameActionSpec(kind="click_point", rel_x=100, rel_y=100),
            window=_win(),
            task_id="game-1",
            token=tok,
        )

    t1 = threading.Thread(target=_gui_worker)
    t2 = threading.Thread(target=_game_worker)
    t1.start()
    t2.start()
    t1.join(timeout=4.0)
    t2.join(timeout=4.0)

    assert overlap_detected is False
    assert order == ["gui_start", "gui_end", "game_start", "game_end"]
