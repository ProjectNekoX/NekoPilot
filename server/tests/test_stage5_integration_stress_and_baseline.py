"""Stage 5 Integration, Concurrency, Panic Latency, Fault Injection, and Long-Run Leak Stability Tests."""

from __future__ import annotations

import gc
import threading
import time
import tracemalloc
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from nekopilot.config import (
    AppConfig,
    FilesystemModuleConfig,
    GuiModuleConfig,
    ModulesConfig,
    ServerConfig,
    WindowRuleConfig,
)
from nekopilot.modules import gui_snapshot
from nekopilot.modules.agent.executor import AgentStepExecutor
from nekopilot.modules.agent.resolver.resolver import GuiResolver
from nekopilot.modules.agent.runtime import AgentRuntime
from nekopilot.modules.agent.verifier.verifier import GuiVerifier
from nekopilot.modules.game.capture import ReplayFrameCapture
from nekopilot.modules.game.control import GameController, GameTaskSpec
from nekopilot.modules.game.perception import (
    ColorTargetSpec,
    GameOcrDetector,
    GamePerceptionPipeline,
)
from nekopilot.modules.game.runtime import GameRuntime
from nekopilot.modules.game.state import GameStateEngine
from nekopilot.runtime import RuntimeState
from nekopilot.security.automation import CancellationToken
from nekopilot.security.gui_guard import GuiGuard, WindowInfo


def _make_runtime(tmp_path: Path) -> tuple[RuntimeState, Path]:
    ws = tmp_path / "sandbox"
    ws.mkdir(parents=True, exist_ok=True)
    cfg = AppConfig(
        server=ServerConfig(
            turbo_mode=False,
            audit_log_path=str(tmp_path / "audit.jsonl"),
            cache_dir=str(tmp_path / ".cache"),
        ),
        modules=ModulesConfig(
            filesystem=FilesystemModuleConfig(enabled=True, allowed_roots={"workspace": str(ws)}),
            gui=GuiModuleConfig(
                enabled=True,
                show_control_indicator=False,
                allowed_windows=[
                    WindowRuleConfig(process_name="notepad.exe", title_regex=".*"),
                    WindowRuleConfig(process_name="testgame.exe", title_regex=".*"),
                ],
            ),
        ),
        base_dir=tmp_path,
    )
    return RuntimeState(cfg), ws


def _make_replay_dir(ws: Path, name: str, count: int = 8) -> Path:
    d = ws / name
    d.mkdir(parents=True, exist_ok=True)
    for i in range(count):
        img = Image.new("RGB", (320, 180), (20, 25, 35))
        draw = ImageDraw.Draw(img)
        tx = 40 + (i * 25) % 220
        draw.rectangle([tx, 70, tx + 32, 98], fill=(40, 230, 80))
        img.save(d / f"frame_{i:03d}.png")
    return d


def test_stage5_concurrent_gui_agent_and_game_tasks_isolation_and_sqlite_safety(
    tmp_path: Path, monkeypatch: Any
) -> None:
    runtime, ws = _make_runtime(tmp_path)
    _make_replay_dir(ws, "concurrent_replay", count=6)
    gui_snapshot.clear_gui_snapshot_cache()

    win_gui = WindowInfo(hwnd=1111, title="Notes - Notepad", process_name="notepad.exe", pid=101, left=0, top=0, width=800, height=600)
    win_game = WindowInfo(hwnd=2222, title="Offline Test Game", process_name="testgame.exe", pid=202, left=0, top=0, width=320, height=180)
    monkeypatch.setattr(GuiGuard, "list_allowed_windows", lambda self, include_untitled=False: [win_gui, win_game])
    monkeypatch.setattr(GuiGuard, "verify_window_allowed", lambda self, hwnd: win_gui if hwnd == 1111 else win_game)

    overlap_lock = threading.Lock()
    active_input_ops = 0
    overlaps = 0
    op_log: list[str] = []

    def _enter_op(tag: str) -> None:
        nonlocal active_input_ops, overlaps
        with overlap_lock:
            active_input_ops += 1
            if active_input_ops > 1:
                overlaps += 1
            op_log.append(f"{tag}:start")

    def _exit_op(tag: str) -> None:
        nonlocal active_input_ops
        with overlap_lock:
            op_log.append(f"{tag}:end")
            active_input_ops -= 1

    # GUI batch acquires the same M0 DesktopInputLock just like real gui_batch.execute_gui_action_batch
    def _mock_gui_batch(**kwargs: Any) -> dict[str, Any]:
        tok = kwargs.get("cancellation_token")
        with runtime.automation.input_lock.acquire("gui-task", "gui_batch", token=tok, timeout_sec=5.0):
            _enter_op("gui")
            time.sleep(0.05)
            _exit_op("gui")
        return {"ok": True, "visual_changed": True}

    def _mock_snap(**kwargs: Any) -> dict[str, Any]:
        return {
            "elements": [
                {
                    "ref": "@u1",
                    "text": "保存",
                    "role": "Button",
                    "bbox": {"x": 100, "y": 100, "w": 80, "h": 30},
                    "rel_x": 140,
                    "rel_y": 115,
                    "source": "uia",
                }
            ],
            "uia_count": 1,
            "ocr_count": 0,
        }

    def _mock_game_key_down(k: str) -> None:
        _enter_op(f"game_key:{k}")

    def _mock_game_key_up(k: str) -> None:
        _exit_op(f"game_key:{k}")

    resolver = GuiResolver(runtime, build_snapshot_fn=_mock_snap)
    verifier = GuiVerifier(runtime, resolver=resolver, build_snapshot_fn=_mock_snap)
    executor = AgentStepExecutor(
        runtime,
        resolver=resolver,
        verifier=verifier,
        execute_batch_fn=_mock_gui_batch,
        detect_dialog_fn=lambda *a, **kw: None,
    )
    runtime._agent_runtime = AgentRuntime(runtime, resolver=resolver, verifier=verifier, step_executor=executor)
    runtime._game_runtime = GameRuntime(
        runtime,
        controller=GameController(runtime, key_down_fn=_mock_game_key_down, key_up_fn=_mock_game_key_up),
        pipeline_factory=lambda: GamePerceptionPipeline(
            ocr_detector=GameOcrDetector(ocr_fn=lambda img, language="": {"lines": []})
        ),
    )

    # Plan 2 GUI Agent tasks + 1 Game Automation task and run all 3 concurrently
    gui_tasks = []
    for i in range(2):
        p = runtime.agent_runtime.plan_task(
            f"Concurrent GUI click #{i + 1}",
            window_query="Notepad",
            steps_override=[
                {
                    "name": f"Click Save #{i + 1}",
                    "action_kind": "click",
                    "target": {"window_id": 1111, "window_query": "Notepad", "text": "保存", "role": "Button"},
                    "success_condition": {"kind": "ui_changed", "timeout_sec": 1.0},
                }
            ],
        )
        gui_tasks.append(p["task_id"])

    game_task = runtime.game_runtime.start_task(
        GameTaskSpec(
            goal="Concurrent Game L2",
            mode="L2_INTERACT",
            capture_backend="replay",
            replay_dir="workspace/concurrent_replay",
            target_fps=15.0,
            max_ticks=6,
            include_ocr=False,
            target_labels=["green_orb"],
            color_targets=[ColorTargetSpec(label="green_orb", rgb=(40, 230, 80), tolerance=25, min_pixels=30)],
            dry_run=False,
        ),
        wait_for_completion=False,
    )
    for gid in gui_tasks:
        runtime.agent_runtime.run_task(gid, wait_for_completion=False)

    # Wait for all 3 tasks to finish
    all_ids = [*gui_tasks, game_task["task_id"]]
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        statuses = [runtime.task_manager.get_task(tid)["status"] for tid in all_ids]
        if all(s in ("COMPLETED", "FAILED", "CANCELLED") for s in statuses):
            break
        time.sleep(0.05)

    final_statuses = {tid: runtime.task_manager.get_task(tid)["status"] for tid in all_ids}
    assert all(s == "COMPLETED" for s in final_statuses.values()), final_statuses
    assert overlaps == 0, f"Detected overlapping desktop input operations: {op_log}"
    assert runtime.automation.input_state.has_held_inputs() is False


def test_stage5_global_panic_stops_gui_and_game_tasks_within_500ms_and_releases_inputs(
    tmp_path: Path,
) -> None:
    runtime, ws = _make_runtime(tmp_path)
    _make_replay_dir(ws, "panic_replay", count=25)

    released_keys: list[str] = []
    runtime._game_runtime = GameRuntime(
        runtime,
        controller=GameController(
            runtime,
            key_down_fn=lambda k: None,
            key_up_fn=lambda k: released_keys.append(k),
        ),
        pipeline_factory=lambda: GamePerceptionPipeline(
            ocr_detector=GameOcrDetector(ocr_fn=lambda img, language="": {"lines": []})
        ),
    )

    gui_t = runtime.task_manager.create_task(
        name="Long GUI Sleep Task",
        task_type="GUI_WORKFLOW",
        steps=[{"name": "Sleep 10s", "action": "sleep", "params": {"seconds": 10.0}}],
        auto_start=True,
        wait_for_completion=False,
    )
    game_t = runtime.game_runtime.start_task(
        GameTaskSpec(
            goal="Long Game Hold Task",
            mode="L2_INTERACT",
            capture_backend="replay",
            replay_dir="workspace/panic_replay",
            target_fps=2.0,
            max_ticks=25,
            max_duration_sec=30.0,
            include_ocr=False,
            target_labels=["green_orb"],
            color_targets=[ColorTargetSpec(label="green_orb", rgb=(40, 230, 80), tolerance=25, min_pixels=30)],
            dry_run=False,
        ),
        wait_for_completion=False,
    )
    time.sleep(0.25)

    t_panic = time.monotonic()
    panic_res = runtime.trigger_panic("Stage 5 emergency panic benchmark")
    assert panic_res["locked_down"] is True

    # Measure how fast both active tasks transition to CANCELLED
    deadline = t_panic + 2.0
    while time.monotonic() < deadline:
        s_gui = runtime.task_manager.get_task(gui_t["task_id"])["status"]
        s_game = runtime.task_manager.get_task(game_t["task_id"])["status"]
        if s_gui == "CANCELLED" and s_game == "CANCELLED":
            break
        time.sleep(0.01)

    cancel_latency_ms = (time.monotonic() - t_panic) * 1000.0
    assert runtime.task_manager.get_task(gui_t["task_id"])["status"] == "CANCELLED"
    assert runtime.task_manager.get_task(game_t["task_id"])["status"] == "CANCELLED"
    assert cancel_latency_ms < 500.0, f"Panic cancel latency {cancel_latency_ms:.1f}ms exceeded 500ms target"
    assert runtime.automation.input_state.has_held_inputs() is False


def test_stage5_long_run_memory_and_session_bounds_stability(tmp_path: Path) -> None:
    runtime, _ = _make_runtime(tmp_path)
    frames = []
    for i in range(6):
        img = Image.new("RGB", (320, 180), (15, 20, 30))
        d = ImageDraw.Draw(img)
        tx = 30 + i * 40
        d.rectangle([tx, 60, tx + 32, 88], fill=(220, 60, 60))
        frames.append(img)

    cap = ReplayFrameCapture(frames=frames, loop=True)
    cap.initialize(None)
    pipeline = GamePerceptionPipeline(
        ocr_detector=GameOcrDetector(ocr_fn=lambda img, language="": {"lines": []})
    )
    engine = GameStateEngine(debounce_frames=1, max_transitions=30)
    color_specs = [ColorTargetSpec(label="red_box", rgb=(220, 60, 60), tolerance=25, min_pixels=30)]

    # Warm up 15 frames
    for _ in range(15):
        f = cap.capture()
        a = pipeline.analyze(f, include_ocr=False, color_targets=color_specs)
        engine.update(a)

    gc.collect()
    tracemalloc.start()
    snap_before = tracemalloc.take_snapshot()

    # Run 120 continuous perception + state ticks
    for _ in range(120):
        f = cap.capture()
        a = pipeline.analyze(f, include_ocr=False, color_targets=color_specs)
        engine.update(a)

    gc.collect()
    snap_after = tracemalloc.take_snapshot()
    tracemalloc.stop()
    cap.release()

    # Verify bounded memory delta (< 3 MB across 120 full ticks) & bounded collections
    current_diff_bytes = sum(stat.size_diff for stat in snap_after.compare_to(snap_before, "lineno") if stat.size_diff > 0)
    assert current_diff_bytes < 3 * 1024 * 1024, f"Unexpected memory growth: {current_diff_bytes} bytes"
    assert len(engine.current.recent_transitions) <= 30
    assert cap.get_metrics().initialized is False

    # Verify GameRuntime window session LRU cap (<= 16 sessions even after 25 distinct window IDs)
    for wid in range(1, 26):
        runtime.game_runtime._get_session(wid)
    assert len(runtime.game_runtime._sessions) <= 16


def test_stage5_fault_injection_releases_handles_and_exits_cleanly(tmp_path: Path) -> None:
    runtime, _ = _make_runtime(tmp_path)
    released_flags = {"capture_released": False}

    class _ExplodingCapture:
        backend_name = "exploding"

        def initialize(self, target_window: Any = None) -> None:
            pass

        def capture(self) -> Any:
            raise RuntimeError("Simulated GPU device reset (DXGI_ERROR_DEVICE_REMOVED)")

        def get_metrics(self) -> Any:
            from nekopilot.modules.game.capture.models import CaptureMetrics

            return CaptureMetrics(backend="exploding", dropped_frames=1)

        def release(self) -> None:
            released_flags["capture_released"] = True

    runtime._game_runtime = GameRuntime(
        runtime,
        capture_factory=lambda **kw: _ExplodingCapture(),
    )
    win = WindowInfo(hwnd=3333, title="Crash Game", process_name="testgame.exe", pid=999, left=0, top=0, width=640, height=360)
    runtime._game_runtime._resolve_window = lambda wid=0, wq="": win  # type: ignore[method-assign]

    res = runtime.game_runtime.start_task(
        GameTaskSpec(goal="Fault injection test", window_id=3333, max_ticks=5),
        wait_for_completion=True,
        wait_timeout_sec=5.0,
    )
    assert res["status"] == "FAILED"
    assert "DXGI_ERROR_DEVICE_REMOVED" in (res.get("error") or "")
    assert released_flags["capture_released"] is True
    assert runtime.automation.input_state.has_held_inputs() is False
