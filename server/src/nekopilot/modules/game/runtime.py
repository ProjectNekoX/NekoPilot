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
    """Bounded per-window session holding monotonic frame numbering, cumulative capture metrics, perception, and state."""

    def __init__(
        self,
        *,
        window_id: int = 0,
        window_identity: tuple[str, int] | None = None,
        pipeline: GamePerceptionPipeline | None = None,
        state_engine: GameStateEngine | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self.window_id = int(window_id)
        self.window_identity = window_identity  # (process_name_lower, pid) for detecting HWND reuse on window recreate
        self.pipeline = pipeline or GamePerceptionPipeline()
        self.state_engine = state_engine or GameStateEngine()
        self.last_frame: CapturedFrame | None = None
        self.last_frame_meta: dict[str, Any] = {}
        self.last_metrics: CaptureMetrics = CaptureMetrics(window_id=self.window_id)
        self.last_analysis: FrameAnalysis | None = None
        self.updated_at: float = time.time()

        # G1 / G2: Session-scoped monotonic frame sequence & cumulative capture metrics
        self._frame_seq: int = 0
        self._frames_captured: int = 0
        self._dropped_frames: int = 0
        self._total_capture_ms: float = 0.0
        self._last_capture_ms: float = 0.0
        self._last_backend: str = ""
        self._backend_switches: int = 0

    @staticmethod
    def _backend_family(backend: str) -> str:
        raw = str(backend or "").strip().lower()
        return raw.split(":", 1)[0] if raw else ""

    def _build_metrics_locked(self) -> CaptureMetrics:
        avg_ms = (self._total_capture_ms / float(self._frames_captured)) if self._frames_captured > 0 else 0.0
        est_fps = (1000.0 / avg_ms) if avg_ms > 0.0 else 0.0
        return CaptureMetrics(
            backend=self._last_backend or "window",
            window_id=self.window_id,
            initialized=self._frames_captured > 0 or self._dropped_frames > 0,
            frames_captured=self._frames_captured,
            dropped_frames=self._dropped_frames,
            last_frame_id=self._frame_seq,
            last_capture_ms=round(self._last_capture_ms, 2),
            avg_capture_ms=round(avg_ms, 2),
            estimated_fps=round(est_fps, 2),
            backend_switches=self._backend_switches,
        )

    def assign_and_record_frame(self, frame: CapturedFrame, *, cap_drops: int = 0) -> CaptureMetrics:
        """Assign unified per-window monotonic frame_id, preserve backend_frame_id, and update session metrics."""
        with self._lock:
            if frame.backend_frame_id <= 0:
                frame.backend_frame_id = int(frame.frame_id or 0)
            self._frame_seq += 1
            frame.frame_id = self._frame_seq

            if self._last_backend and self._backend_family(self._last_backend) != self._backend_family(frame.backend):
                self._backend_switches += 1
            self._last_backend = str(frame.backend or self._last_backend or "window")

            self._frames_captured += 1
            if cap_drops > 0:
                self._dropped_frames += int(cap_drops)
            cap_ms = max(0.0, float(frame.capture_ms or 0.0))
            self._last_capture_ms = cap_ms
            self._total_capture_ms += cap_ms
            self.last_frame = frame
            self.last_frame_meta = frame.to_metadata_dict()
            self.last_metrics = self._build_metrics_locked()
            self.updated_at = time.time()
            return self.last_metrics.model_copy(deep=True)

    def record_drop(self, *, backend: str = "", dropped: int = 1) -> CaptureMetrics:
        """Record dropped/invalid capture attempt into cumulative window session metrics without advancing frame_id."""
        with self._lock:
            if backend:
                if self._last_backend and self._backend_family(self._last_backend) != self._backend_family(backend):
                    self._backend_switches += 1
                self._last_backend = str(backend)
            self._dropped_frames += max(1, int(dropped))
            self.last_metrics = self._build_metrics_locked()
            self.updated_at = time.time()
            return self.last_metrics.model_copy(deep=True)

    def metrics_snapshot(self) -> CaptureMetrics:
        with self._lock:
            return self.last_metrics.model_copy(deep=True)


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

    @staticmethod
    def _window_identity(win: WindowInfo | None) -> tuple[str, int] | None:
        if win is None:
            return None
        proc = str(getattr(win, "process_name", "") or "").strip().lower()
        pid = int(getattr(win, "pid", 0) or 0)
        if not proc and pid <= 0:
            return None
        return (proc, pid)

    def _get_session(self, window_id: int, *, window_info: WindowInfo | None = None) -> _WindowSession:
        with self._lock:
            ident = self._window_identity(window_info)
            existing = self._sessions.get(window_id)
            # T9: If a destroyed window's HWND is reused by a recreated window (different process/PID), reset cleanly!
            if existing is not None and ident is not None:
                if existing.window_identity is None:
                    existing.window_identity = ident
                elif existing.window_identity != ident:
                    self._sessions.pop(window_id, None)
                    existing = None

            if existing is None:
                # Cap cached window sessions to prevent unbounded memory growth
                if len(self._sessions) >= 16:
                    oldest_wid = min(self._sessions.keys(), key=lambda k: self._sessions[k].updated_at)
                    self._sessions.pop(oldest_wid, None)
                existing = _WindowSession(
                    window_id=window_id,
                    window_identity=ident,
                    pipeline=self._pipeline_factory(),
                    state_engine=GameStateEngine(adapter=self._adapter, debounce_frames=2),
                )
                self._sessions[window_id] = existing

            existing.updated_at = time.time()
            self._last_window_id = window_id
            return existing

    def reset_session(self, window_id: int) -> bool:
        """Explicitly clear and remove a window session (e.g. when a game window is closed/recreated)."""
        with self._lock:
            removed = self._sessions.pop(int(window_id), None)
            if removed is not None:
                removed.pipeline.reset(reset_vision_budget=True)
                removed.state_engine.reset()
                if self._last_window_id == int(window_id):
                    self._last_window_id = 0
                return True
            return False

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
            "capture_backends": available_capture_backends(self.runtime.config),
            "perception_backends": available_perception_backends(self.runtime.config),
        }

    @staticmethod
    def _is_invalid_frame_error(exc: Exception) -> bool:
        msg = str(exc)
        return any(
            marker in msg
            for marker in (
                "window_minimized",
                "dwm_offscreen_bounds",
                "window_too_small",
                "frame_too_small",
                "frame_size_mismatch",
                "all_black_frame",
                "empty_image",
                "Clamped MSS capture region too small",
            )
        )

    @staticmethod
    def _build_invalid_frame(
        win: WindowInfo | None,
        *,
        window_id: int,
        backend: str,
        reason: str,
    ) -> CapturedFrame:
        return CapturedFrame(
            frame_id=0,
            timestamp=time.time(),
            window_id=win.hwnd if win is not None else int(window_id or 0),
            width=max(0, int(win.width)) if win is not None else 0,
            height=max(0, int(win.height)) if win is not None else 0,
            capture_ms=0.0,
            backend=str(backend or "auto"),
            image=None,
            source_bounds=(
                {"left": win.left, "top": win.top, "width": win.width, "height": win.height}
                if win is not None
                else {}
            ),
            source_label=win.title if win is not None else "",
            valid=False,
            frame_kind="invalid",
            invalid_reason=reason,
        )

    @staticmethod
    def _capture_status_for(frame: CapturedFrame, analysis: FrameAnalysis | None = None) -> str:
        if not frame.valid or (analysis is not None and not analysis.frame_valid):
            return "INVALID_FRAME"
        if getattr(frame, "frame_kind", "normal") == "black_transition" or (
            analysis is not None and getattr(analysis, "frame_kind", "normal") == "black_transition"
        ):
            return "BLACK_TRANSITION"
        return "OK"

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
            cap_metrics = cap.get_metrics()
        except RuntimeError as exc:
            if not self._is_invalid_frame_error(exc):
                raise
            cap_metrics = cap.get_metrics()
            inv_frame = self._build_invalid_frame(win, window_id=window_id, backend=str(backend), reason=str(exc))
            sess = self._get_session(inv_frame.window_id, window_info=win)
            metrics = sess.record_drop(backend=str(backend), dropped=max(1, cap_metrics.dropped_frames))
            with sess._lock:
                sess.last_frame = inv_frame
                sess.last_frame_meta = inv_frame.to_metadata_dict()
            return {
                "capture_status": "INVALID_FRAME",
                "window_state": win.to_dict() if win is not None else None,
                "frame": inv_frame.to_metadata_dict(),
                "metrics": metrics.model_dump(),
            }
        finally:
            cap.release()

        sess = self._get_session(frame.window_id, window_info=win)
        metrics = sess.assign_and_record_frame(frame, cap_drops=cap_metrics.dropped_frames)

        out: dict[str, Any] = {
            "capture_status": self._capture_status_for(frame),
            "window_state": win.to_dict() if win is not None else None,
            "frame": frame.to_metadata_dict(),
            "metrics": metrics.model_dump(),
        }
        if include_image_base64 and frame.image is not None:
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
        reuse_last_frame: bool = False,
        max_frame_age_sec: float = 5.0,
        include_ocr: bool = True,
        ocr_language: str = "",
        color_targets: list[dict[str, Any]] | None = None,
        templates: list[dict[str, Any]] | None = None,
        use_vision: bool = False,
        vision_prompt: str = "",
        force_vision: bool = False,
        replay_dir: str = "",
        replay_frames: Sequence[Any] | None = None,
    ) -> dict[str, Any]:
        win: WindowInfo | None = None
        resolved_replay: Path | None = None
        reused_frame = False
        frame_reuse_reason = ""
        reused_frame_age_ms = 0.0
        frame: CapturedFrame | None = None
        metrics: CaptureMetrics | None = None

        parsed_colors = [ColorTargetSpec.model_validate(c) for c in (color_targets or [])]
        loaded_templates = self._load_template_specs(templates)

        # G2.3 Capture-Analyze consistency: optionally reuse the exact last CapturedFrame when fresh within TTL
        if reuse_last_frame and not replay_dir.strip() and replay_frames is None:
            target_wid = int(window_id or 0)
            if target_wid <= 0 and window_query.strip():
                win = self._resolve_window(0, window_query)
                if win is not None:
                    target_wid = win.hwnd
            if target_wid <= 0:
                target_wid = self._last_window_id
            with self._lock:
                existing_sess = self._sessions.get(target_wid)
                if existing_sess is None or existing_sess.last_frame is None:
                    frame_reuse_reason = "no_cached_frame"
                else:
                    cached = existing_sess.last_frame
                    age_sec = max(0.0, time.time() - float(cached.timestamp or 0.0))
                    max_age = max(0.0, float(max_frame_age_sec))
                    if not cached.valid:
                        frame_reuse_reason = "cached_frame_invalid"
                    elif age_sec > max_age:
                        frame_reuse_reason = f"cached_frame_expired({age_sec:.2f}s>{max_age:.2f}s)"
                    else:
                        frame = cached
                        metrics = existing_sess.last_metrics
                        reused_frame = True
                        reused_frame_age_ms = round(age_sec * 1000.0, 1)
                        frame_reuse_reason = "reused_fresh_frame"

        if frame is None:
            if replay_dir.strip():
                resolved_replay = self._validate_sandbox_path(replay_dir.strip())
            elif replay_frames is None:
                if win is None:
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
                frame = cap.capture()
                cap_metrics = cap.get_metrics()
            except RuntimeError as exc:
                if not self._is_invalid_frame_error(exc):
                    raise
                cap_metrics = cap.get_metrics()
                frame = self._build_invalid_frame(win, window_id=window_id, backend=str(backend), reason=str(exc))
            finally:
                cap.release()

            sess = self._get_session(frame.window_id, window_info=win)
            if frame.valid:
                metrics = sess.assign_and_record_frame(frame, cap_drops=cap_metrics.dropped_frames)
            else:
                metrics = sess.record_drop(backend=str(backend), dropped=max(1, cap_metrics.dropped_frames))
        else:
            sess = self._get_session(frame.window_id, window_info=win)
            metrics = sess.metrics_snapshot()

        assert frame is not None
        if metrics is None:
            metrics = sess.metrics_snapshot()

        analysis = sess.pipeline.analyze(
            frame,
            include_ocr=include_ocr,
            ocr_language=ocr_language,
            color_targets=parsed_colors,
            templates=loaded_templates,
            use_vision=use_vision,
            vision_prompt=vision_prompt,
            force_vision=force_vision,
        )
        state = sess.state_engine.update(analysis)
        with sess._lock:
            if not reused_frame and (
                sess.last_frame is None or int(frame.frame_id) >= int(sess.last_frame.frame_id)
            ):
                sess.last_frame = frame
                sess.last_frame_meta = frame.to_metadata_dict()
            if sess.last_analysis is None or int(analysis.frame_id) >= int(sess.last_analysis.frame_id):
                sess.last_analysis = analysis

        return {
            "capture_status": self._capture_status_for(frame, analysis),
            "reused_frame": reused_frame,
            "frame_reuse_reason": frame_reuse_reason,
            "reused_frame_age_ms": reused_frame_age_ms,
            "window_state": win.to_dict() if win is not None else None,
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
        sess = self._get_session(win.hwnd if win is not None else 0, window_info=win)
        # Task-scoped perception lifecycle: reset diff/tracker AND Vision budget/cache on each new game task
        sess.pipeline.reset(reset_vision_budget=True)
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
                sess.assign_and_record_frame(frame)
                analysis = sess.pipeline.analyze(
                    frame,
                    include_ocr=spec.include_ocr,
                    ocr_language=spec.ocr_language,
                    color_targets=spec.color_targets,
                )
                state = sess.state_engine.update(analysis)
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
                    source_bounds=frame.source_bounds or None,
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
            final_metrics = sess.metrics_snapshot()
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
