"""Game Automation Runtime facade integrating G1-G4 with M0 Safety & M2 TaskManager (G5)."""

from __future__ import annotations

import base64
import threading
import time
from pathlib import Path
from typing import Any, Callable, Sequence

from PIL import Image

from nekopilot.modules import image_utils
from nekopilot.modules.agent.models import WorkflowStep, WorkflowTask
from nekopilot.modules.game.capture import (
    CaptureBackendKind,
    CapturedFrame,
    CaptureMetrics,
    FrameCapture,
    available_capture_backends,
    create_frame_capture,
    list_game_windows,
)
from nekopilot.modules.game.control import (
    GameActionResult,
    GameController,
    GameTaskSpec,
)
from nekopilot.modules.game.perception import (
    ColorTargetSpec,
    FrameAnalysis,
    GamePerceptionPipeline,
    available_perception_backends,
)
from nekopilot.modules.game.state import (
    GameAdapter,
    GameStateEngine,
    GameStateSnapshot,
)
from nekopilot.security.automation import CancellationToken, TaskCancelledError
from nekopilot.security.gui_guard import GuiGuard, WindowInfo
from nekopilot.security.path_guard import PathGuard


class _WindowSession:
    """Bounded per-window perception + state cache (never retains unbounded frame histories)."""

    def __init__(
        self,
        *,
        pipeline: GamePerceptionPipeline | None = None,
        state_engine: GameStateEngine | None = None,
    ) -> None:
        self.pipeline = pipeline or GamePerceptionPipeline()
        self.state_engine = state_engine or GameStateEngine()
        self.last_frame_meta: dict[str, Any] = {}
        self.last_metrics: CaptureMetrics = CaptureMetrics()
        self.last_analysis: FrameAnalysis | None = None
        self.updated_at: float = time.time()


class GameRuntime:
    """High-level Game Automation 1.0 controller sharing M0 safety locks and M2 TaskManager."""

    def __init__(
        self,
        runtime: Any,
        *,
        adapter: GameAdapter | None = None,
        controller: GameController | None = None,
        pipeline_factory: Callable[[], GamePerceptionPipeline] | None = None,
        capture_factory: Callable[..., FrameCapture] | None = None,
    ) -> None:
        self.runtime = runtime
        self._adapter = adapter
        self.controller = controller or GameController(runtime)
        self._pipeline_factory = pipeline_factory or (lambda: GamePerceptionPipeline())
        self._capture_factory = capture_factory or create_frame_capture
        self._lock = threading.RLock()
        self._sessions: dict[int, _WindowSession] = {}
        self._last_window_id: int = 0

        # Register game_loop action handler on M2 TaskManager
        self.runtime.task_manager.register_action_handler("game_loop", self._handle_game_loop)

    def _get_session(self, window_id: int) -> _WindowSession:
        with self._lock:
            if window_id not in self._sessions:
                # Cap cached window sessions to prevent unbounded memory growth
                if len(self._sessions) >= 16:
                    oldest_wid = min(self._sessions.keys(), key=lambda k: self._sessions[k].updated_at)
                    self._sessions.pop(oldest_wid, None)
                self._sessions[window_id] = _WindowSession(
                    pipeline=self._pipeline_factory(),
                    state_engine=GameStateEngine(adapter=self._adapter),
                )
            sess = self._sessions[window_id]
            sess.updated_at = time.time()
            self._last_window_id = window_id
            return sess

    def _resolve_window(self, window_id: int = 0, window_query: str = "") -> WindowInfo | None:
        guard = GuiGuard(self.runtime.config)
        if window_id > 0:
            return guard.verify_window_allowed(window_id)
        q = (window_query or "").strip().lower()
        if q:
            for w in guard.list_allowed_windows(include_untitled=False):
                if q in w.title.lower() or q in w.process_name.lower():
                    return w
        return None

    def _validate_sandbox_path(self, raw_path: str) -> Path:
        pg = PathGuard(self.runtime.config)
        _, resolved = pg.resolve_and_validate(raw_path)
        return resolved

    def _load_template_specs(self, templates: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
        loaded: list[dict[str, Any]] = []
        for item in templates or []:
            if not isinstance(item, dict):
                continue
            lbl = str(item.get("label") or "").strip()
            if not lbl:
                continue
            img = item.get("image")
            if img is None and item.get("image_path"):
                p = self._validate_sandbox_path(str(item["image_path"]))
                with Image.open(p) as opened:
                    img = opened.convert("RGB")
            if img is not None:
                roi_raw = item.get("roi")
                roi = tuple(int(v) for v in roi_raw) if isinstance(roi_raw, (list, tuple)) and len(roi_raw) == 4 else None
                loaded.append(
                    {
                        "label": lbl,
                        "image": img,
                        "threshold": float(item.get("threshold", 0.78)),
                        "roi": roi,
                    }
                )
        return loaded

    # ------------------------------------------------------------------
    # Public Game Engine API (backed by G5 MCP tools)
    # ------------------------------------------------------------------

    def list_windows(self, *, query: str = "", include_untitled: bool = False) -> dict[str, Any]:
        windows = list_game_windows(self.runtime, query=query, include_untitled=include_untitled)
        return {
            "count": len(windows),
            "windows": windows,
            "capture_backends": available_capture_backends(),
            "perception_backends": available_perception_backends(),
        }

    def capture_frame(
        self,
        *,
        window_id: int = 0,
        window_query: str = "",
        backend: CaptureBackendKind = "auto",
        prefer_background: bool = True,
        replay_dir: str = "",
        replay_frames: Sequence[Any] | None = None,
        include_image_base64: bool = False,
        image_format: str = "jpeg",
        quality: int = 75,
        max_width: int = 1024,
    ) -> dict[str, Any]:
        win: WindowInfo | None = None
        resolved_replay: Path | None = None
        if replay_dir.strip():
            resolved_replay = self._validate_sandbox_path(replay_dir.strip())
        elif replay_frames is None:
            win = self._resolve_window(window_id, window_query)
            if win is None:
                raise FileNotFoundError(
                    f"Target game window was not found or not allowed (window_id={window_id}, query={window_query!r})."
                )

        cap = self._capture_factory(
            backend=backend,
            prefer_background=prefer_background,
            replay_dir=resolved_replay,
            replay_frames=replay_frames,
            loop_replay=True,
        )
        try:
            cap.initialize(win)
            frame: CapturedFrame = cap.capture()
            metrics = cap.get_metrics()
        finally:
            cap.release()

        sess = self._get_session(frame.window_id)
        sess.last_frame_meta = frame.to_metadata_dict()
        sess.last_metrics = metrics

        out: dict[str, Any] = {
            "frame": frame.to_metadata_dict(),
            "metrics": metrics.model_dump(),
        }
        if include_image_base64:
            raw_bytes, fmt, out_w, out_h = image_utils.encode_pil_image(
                frame.image, image_format, quality, max_width, 260_000
            )
            out["image"] = {
                "format": fmt,
                "width": out_w,
                "height": out_h,
                "size_bytes": len(raw_bytes),
                "base64": base64.b64encode(raw_bytes).decode("ascii"),
            }
        return out

    def analyze_frame(
        self,
        *,
        window_id: int = 0,
        window_query: str = "",
        backend: CaptureBackendKind = "auto",
        prefer_background: bool = True,
        include_ocr: bool = True,
        ocr_language: str = "",
        color_targets: list[dict[str, Any]] | None = None,
        templates: list[dict[str, Any]] | None = None,
        use_vision: bool = False,
        vision_prompt: str = "",
        replay_dir: str = "",
        replay_frames: Sequence[Any] | None = None,
    ) -> dict[str, Any]:
        win: WindowInfo | None = None
        resolved_replay: Path | None = None
        if replay_dir.strip():
            resolved_replay = self._validate_sandbox_path(replay_dir.strip())
        elif replay_frames is None:
            win = self._resolve_window(window_id, window_query)
            if win is None:
                raise FileNotFoundError(
                    f"Target game window was not found or not allowed (window_id={window_id}, query={window_query!r})."
                )

        parsed_colors = [ColorTargetSpec.model_validate(c) for c in (color_targets or [])]
        loaded_templates = self._load_template_specs(templates)

        cap = self._capture_factory(
            backend=backend,
            prefer_background=prefer_background,
            replay_dir=resolved_replay,
            replay_frames=replay_frames,
            loop_replay=True,
        )
        try:
            cap.initialize(win)
            frame = cap.capture()
            metrics = cap.get_metrics()
        finally:
            cap.release()

        sess = self._get_session(frame.window_id)
        analysis = sess.pipeline.analyze(
            frame,
            include_ocr=include_ocr,
            ocr_language=ocr_language,
            color_targets=parsed_colors,
            templates=loaded_templates,
            use_vision=use_vision,
            vision_prompt=vision_prompt,
        )
        state = sess.state_engine.update(analysis)
        sess.last_frame_meta = frame.to_metadata_dict()
        sess.last_metrics = metrics
        sess.last_analysis = analysis

        return {
            "frame": frame.to_metadata_dict(),
            "analysis": analysis.model_dump(),
            "state": state.model_dump(),
            "metrics": metrics.model_dump(),
        }

    def get_state(self, *, window_id: int = 0) -> dict[str, Any]:
        with self._lock:
            wid = window_id or self._last_window_id
            sess = self._sessions.get(wid)
            if sess is None:
                return {
                    "window_id": wid,
                    "state": GameStateSnapshot(window_id=wid).model_dump(),
                    "metrics": CaptureMetrics(window_id=wid).model_dump(),
                    "has_observation": False,
                }
            return {
                "window_id": wid,
                "state": sess.state_engine.current.model_dump(),
                "metrics": sess.last_metrics.model_dump(),
                "last_frame": dict(sess.last_frame_meta),
                "has_observation": bool(sess.last_frame_meta),
            }

    def start_task(
        self,
        spec_input: GameTaskSpec | dict[str, Any],
        *,
        wait_for_completion: bool = False,
        wait_timeout_sec: float = 15.0,
    ) -> dict[str, Any]:
        spec = spec_input if isinstance(spec_input, GameTaskSpec) else GameTaskSpec.model_validate(spec_input)
        if spec.replay_dir.strip():
            # Validate replay directory up-front against PathGuard sandbox
            self._validate_sandbox_path(spec.replay_dir.strip())
        elif spec.window_id <= 0 and not spec.window_query.strip():
            raise ValueError("game_start_task requires window_id, window_query, or replay_dir.")

        return self.runtime.task_manager.create_task(
            name=f"Game: {spec.goal[:64]}",
            task_type="GAME_AUTOMATION",
            timeout_sec=spec.max_duration_sec + 5.0,
            auto_start=True,
            wait_for_completion=wait_for_completion,
            wait_timeout_sec=wait_timeout_sec,
            metadata={
                "game_mode": spec.mode,
                "goal": spec.goal,
                "window_id": spec.window_id,
                "window_query": spec.window_query,
                "dry_run": spec.dry_run,
            },
            steps=[
                {
                    "name": f"Game {spec.mode} Loop ({spec.goal[:40]})",
                    "action": "game_loop",
                    "params": {"spec": spec.model_dump()},
                    "max_retries": 0,
                    "timeout_sec": spec.max_duration_sec,
                }
            ],
        )

    def stop_task(self, task_id: str, *, reason: str = "Stopped via game_stop_task") -> dict[str, Any]:
        res = self.runtime.task_manager.cancel_task(task_id, reason=reason)
        # Belt-and-suspenders: ensure no held keys/mouse buttons remain after stopping a game loop
        try:
            self.runtime.automation.input_state.release_all(f"game_stop_task:{task_id}")
        except Exception:
            pass
        return res

    # ------------------------------------------------------------------
    # Internal M2 TaskManager handler for action="game_loop"
    # ------------------------------------------------------------------

    def _handle_game_loop(
        self,
        task: WorkflowTask,
        step: WorkflowStep,
        token: CancellationToken,
    ) -> dict[str, Any]:
        spec = GameTaskSpec.model_validate(step.params.get("spec") or {})
        win: WindowInfo | None = None
        resolved_replay: Path | None = None
        if spec.replay_dir.strip():
            resolved_replay = self._validate_sandbox_path(spec.replay_dir.strip())
        else:
            win = self._resolve_window(spec.window_id, spec.window_query)
            if win is None:
                raise FileNotFoundError(
                    f"Target game window not found or not allowed (window_id={spec.window_id}, query={spec.window_query!r})."
                )

        cap = self._capture_factory(
            backend=spec.capture_backend,
            prefer_background=(spec.capture_backend != "mss"),
            replay_dir=resolved_replay,
            loop_replay=False if resolved_replay is not None else True,
        )
        sess = self._get_session(win.hwnd if win is not None else 0)
        sess.pipeline.reset()
        sess.state_engine.reset()

        store = self.runtime.task_manager.store
        tick_interval = 1.0 / max(0.5, float(spec.target_fps))
        started = time.monotonic()
        deadline = started + float(spec.max_duration_sec)
        ticks_executed = 0
        actions_executed = 0
        action_log: list[dict[str, Any]] = []
        stopped_reason = "max_ticks_reached"

        try:
            cap.initialize(win)
            for tick in range(1, spec.max_ticks + 1):
                token.raise_if_cancelled()
                now = time.monotonic()
                if now >= deadline:
                    stopped_reason = "max_duration_reached"
                    break

                tick_t0 = now
                try:
                    frame = cap.capture()
                except StopIteration:
                    stopped_reason = "replay_completed"
                    break

                ticks_executed += 1
                analysis = sess.pipeline.analyze(
                    frame,
                    include_ocr=spec.include_ocr,
                    ocr_language=spec.ocr_language,
                    color_targets=spec.color_targets,
                )
                state = sess.state_engine.update(analysis)
                sess.last_frame_meta = frame.to_metadata_dict()
                sess.last_metrics = cap.get_metrics()
                sess.last_analysis = analysis

                if state.state in spec.stop_on_states:
                    stopped_reason = f"stop_state:{state.state}"
                    store.append_event(
                        task.task_id,
                        "GAME_STOP_STATE",
                        f"Game loop stopped cleanly on state '{state.state}': {state.reason}",
                        level="WARNING" if state.state == "ERROR" else "INFO",
                        payload={"tick": tick, "state": state.state, "reason": state.reason},
                    )
                    break

                action = self.controller.plan_next_action(spec, state, analysis)
                act_res: GameActionResult = self.controller.execute_action(
                    action,
                    window=win,
                    task_id=task.task_id,
                    token=token,
                    dry_run=spec.dry_run,
                )
                if act_res.executed and act_res.kind not in ("wait", "noop"):
                    actions_executed += 1
                    if len(action_log) < 50:
                        action_log.append(
                            {
                                "tick": tick,
                                "state": state.state,
                                "action": act_res.kind,
                                "detail": act_res.detail,
                                "dry_run": act_res.dry_run,
                            }
                        )

                # Periodically persist live task progress for Desktop UI
                if tick == 1 or tick % 5 == 0 or tick == spec.max_ticks:
                    task.progress = round(min(0.95, tick / float(max(1, spec.max_ticks))), 3)
                    task.touch(
                        f"Game tick {tick}/{spec.max_ticks} | state={state.state} | actions={actions_executed}"
                    )
                    store.save_task(task)

                elapsed_tick = time.monotonic() - tick_t0
                sleep_rem = min(tick_interval - elapsed_tick, deadline - time.monotonic())
                if sleep_rem > 0.005:
                    token.sleep(sleep_rem)

            final_state = sess.state_engine.current
            final_metrics = cap.get_metrics()
            sess.last_metrics = final_metrics
            return {
                "ok": True,
                "ticks_executed": ticks_executed,
                "actions_executed": actions_executed,
                "stopped_reason": stopped_reason,
                "final_state": final_state.model_dump(),
                "metrics": final_metrics.model_dump(),
                "recent_actions": action_log[-20:],
            }
        except TaskCancelledError:
            try:
                self.runtime.automation.input_state.release_all(f"game_loop_cancelled:{task.task_id}")
            except Exception:
                pass
            raise
        finally:
            cap.release()
