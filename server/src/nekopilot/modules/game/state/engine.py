"""GameStateEngine with multi-frame confirmation, hysteresis, and safe UNKNOWN decay (G3 / G3.1)."""

from __future__ import annotations

import threading
import time
from collections import deque

from nekopilot.modules.game.perception.models import FrameAnalysis
from nekopilot.modules.game.state.adapter import GameAdapter, GenericGameAdapter
from nekopilot.modules.game.state.models import (
    GameStateKind,
    GameStateSnapshot,
    StateTransition,
)


class GameStateEngine:
    """Maintains debounced game state machine snapshots and transition audit logs."""

    def __init__(
        self,
        adapter: GameAdapter | None = None,
        *,
        debounce_frames: int = 1,
        high_confidence_bypass: float = 0.86,
        max_transitions: int = 30,
    ) -> None:
        self.adapter = adapter or GenericGameAdapter()
        self.debounce_frames = max(1, int(debounce_frames))
        self.high_confidence_bypass = max(0.5, min(1.0, float(high_confidence_bypass)))
        self._lock = threading.RLock()
        self._current: GameStateSnapshot = GameStateSnapshot(adapter_name=self.adapter.name)
        self._transitions: deque[StateTransition] = deque(maxlen=max(5, int(max_transitions)))
        self._pending_state: GameStateKind | None = None
        self._pending_streak: int = 0
        self._last_processed_frame_key: tuple[int, int] | None = None

    def reset(self) -> None:
        with self._lock:
            self._current = GameStateSnapshot(adapter_name=self.adapter.name)
            self._transitions.clear()
            self._pending_state = None
            self._pending_streak = 0
            self._last_processed_frame_key = None

    @property
    def current(self) -> GameStateSnapshot:
        with self._lock:
            return self._current.model_copy(deep=True)

    def update(self, analysis: FrameAnalysis) -> GameStateSnapshot:
        with self._lock:
            prev = self._current
            fid = int(analysis.frame_id)
            wid = int(analysis.window_id)
            ts = analysis.timestamp or time.time()

            # G3 unified duplicate & out-of-order frame guard runs BEFORE invalid-frame handling so:
            # - A duplicate frame (fid == last_fid, whether valid or invalid) NEVER advances debounce or overwrites state.
            # - A delayed older frame (fid < last_fid, or unnumbered invalid frame with earlier timestamp)
            #   NEVER overwrites a newer valid state or erases the processed-frame watermark.
            if self._last_processed_frame_key is not None:
                last_wid, last_fid = self._last_processed_frame_key
                if wid == last_wid:
                    if fid > 0 and fid <= last_fid:
                        skip_snap = prev.model_copy(deep=True)
                        skip_extra = dict(skip_snap.extra)
                        if fid == last_fid:
                            skip_extra["duplicate_frame_skipped"] = True
                            skip_extra["duplicate_frame_id"] = fid
                            if not analysis.frame_valid:
                                skip_extra["duplicate_invalid_frame"] = True
                            elif analysis.scene_elements:
                                skip_extra["scene_elements"] = analysis.scene_elements
                        else:
                            skip_extra["stale_frame_skipped"] = True
                            skip_extra["stale_frame_id"] = fid
                            skip_extra["latest_processed_frame_id"] = last_fid
                            if not analysis.frame_valid:
                                skip_extra["stale_invalid_frame"] = True
                        skip_snap.extra = skip_extra
                        return skip_snap
                    if (
                        not analysis.frame_valid
                        and fid == 0
                        and prev.updated_at > 0.0
                        and analysis.timestamp > 0.0
                        and analysis.timestamp < prev.updated_at
                    ):
                        skip_snap = prev.model_copy(deep=True)
                        skip_extra = dict(skip_snap.extra)
                        skip_extra["stale_frame_skipped"] = True
                        skip_extra["stale_invalid_frame"] = True
                        skip_extra["stale_frame_id"] = 0
                        skip_extra["latest_processed_frame_id"] = last_fid
                        skip_snap.extra = skip_extra
                        return skip_snap

            if not analysis.frame_valid:
                eff_state: GameStateKind = "UNKNOWN"
                if prev.state != "UNKNOWN":
                    self._transitions.append(
                        StateTransition(
                            from_state=prev.state,
                            to_state="UNKNOWN",
                            frame_id=analysis.frame_id,
                            timestamp=ts,
                            reason=f"Invalid capture frame: {analysis.frame_invalid_reason or 'invalid'}",
                        )
                    )
                self._pending_state = None
                self._pending_streak = 0
                # Advance watermark if numbered, NEVER erase watermark backward so older frames stay rejected
                if fid > 0:
                    self._last_processed_frame_key = (wid, fid)
                self._current = GameStateSnapshot(
                    state=eff_state,
                    confidence=0.0,
                    window_id=analysis.window_id,
                    frame_id=analysis.frame_id,
                    updated_at=ts,
                    adapter_name=self.adapter.name,
                    reason=f"Invalid capture frame blocked from state inference ({analysis.frame_invalid_reason or 'invalid'}).",
                    entities=[],
                    ui_hints=[],
                    recent_transitions=list(self._transitions),
                    extra={
                        "frame_valid": False,
                        "frame_invalid_reason": analysis.frame_invalid_reason,
                        "scene_elements": analysis.scene_elements,
                    },
                )
                return self._current.model_copy(deep=True)

            if fid > 0:
                self._last_processed_frame_key = (wid, fid)

            candidate, conf, reason, extra = self.adapter.infer_state(analysis, prev)

            eff_state: GameStateKind = prev.state
            eff_conf = conf
            eff_reason = reason

            # ERROR takes effect immediately for safety; initial UNKNOWN -> high-confidence state also commits immediately.
            # Otherwise require debounce_frames consecutive agreeing frames (hysteresis).
            immediate = (
                candidate == "ERROR"
                or self.debounce_frames <= 1
                or (prev.state == "UNKNOWN" and candidate != "UNKNOWN" and conf >= self.high_confidence_bypass)
            )

            if candidate == prev.state:
                self._pending_state = None
                self._pending_streak = 0
                eff_state = candidate
            elif immediate:
                self._transitions.append(
                    StateTransition(
                        from_state=prev.state,
                        to_state=candidate,
                        frame_id=analysis.frame_id,
                        timestamp=ts,
                        reason=reason,
                    )
                )
                eff_state = candidate
                self._pending_state = None
                self._pending_streak = 0
            else:
                if self._pending_state == candidate:
                    self._pending_streak += 1
                else:
                    self._pending_state = candidate
                    self._pending_streak = 1

                if self._pending_streak >= self.debounce_frames:
                    self._transitions.append(
                        StateTransition(
                            from_state=prev.state,
                            to_state=candidate,
                            frame_id=analysis.frame_id,
                            timestamp=ts,
                            reason=reason,
                        )
                    )
                    eff_state = candidate
                    self._pending_state = None
                    self._pending_streak = 0
                else:
                    eff_state = prev.state
                    eff_conf = prev.confidence
                    eff_reason = (
                        f"Debouncing transition {prev.state}->{candidate} "
                        f"({self._pending_streak}/{self.debounce_frames}): {reason}"
                    )

            entities = [
                {
                    "track_id": d.track_id,
                    "label": d.label,
                    "source": d.source,
                    "confidence": d.confidence,
                    "center": list(d.center),
                    "bbox": list(d.bbox),
                }
                for d in analysis.detections[:30]
            ]
            ui_hints = [str(ln.get("text") or "") for ln in analysis.ocr_lines[:20] if isinstance(ln, dict)]

            merged_extra = dict(extra)
            if analysis.scene_elements:
                merged_extra["scene_elements"] = analysis.scene_elements
            if analysis.vision_result is not None:
                merged_extra["vision_status"] = analysis.vision_result.status

            self._current = GameStateSnapshot(
                state=eff_state,
                confidence=eff_conf,
                window_id=analysis.window_id,
                frame_id=analysis.frame_id,
                updated_at=ts,
                adapter_name=self.adapter.name,
                reason=eff_reason,
                entities=entities,
                ui_hints=ui_hints,
                recent_transitions=list(self._transitions),
                extra=merged_extra,
            )
            return self._current.model_copy(deep=True)
