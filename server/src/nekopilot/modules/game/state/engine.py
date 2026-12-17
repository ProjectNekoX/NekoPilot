"""GameStateEngine with transition history and configurable debounce/hysteresis (G3)."""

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
        max_transitions: int = 30,
    ) -> None:
        self.adapter = adapter or GenericGameAdapter()
        self.debounce_frames = max(1, int(debounce_frames))
        self._lock = threading.RLock()
        self._current: GameStateSnapshot = GameStateSnapshot(adapter_name=self.adapter.name)
        self._transitions: deque[StateTransition] = deque(maxlen=max(5, int(max_transitions)))
        self._pending_state: GameStateKind | None = None
        self._pending_streak: int = 0

    def reset(self) -> None:
        with self._lock:
            self._current = GameStateSnapshot(adapter_name=self.adapter.name)
            self._transitions.clear()
            self._pending_state = None
            self._pending_streak = 0

    @property
    def current(self) -> GameStateSnapshot:
        with self._lock:
            return self._current.model_copy(deep=True)

    def update(self, analysis: FrameAnalysis) -> GameStateSnapshot:
        with self._lock:
            prev = self._current
            candidate, conf, reason, extra = self.adapter.infer_state(analysis, prev)
            ts = analysis.timestamp or time.time()

            eff_state: GameStateKind = prev.state
            eff_reason = reason

            # ERROR and initial transition from UNKNOWN take effect immediately; others obey debounce_frames
            immediate = candidate == "ERROR" or prev.state == "UNKNOWN" or self.debounce_frames <= 1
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
                    eff_reason = f"Debouncing transition {prev.state}->{candidate} ({self._pending_streak}/{self.debounce_frames})"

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

            self._current = GameStateSnapshot(
                state=eff_state,
                confidence=conf,
                window_id=analysis.window_id,
                frame_id=analysis.frame_id,
                updated_at=ts,
                adapter_name=self.adapter.name,
                reason=eff_reason,
                entities=entities,
                ui_hints=ui_hints,
                recent_transitions=list(self._transitions),
                extra=dict(extra),
            )
            return self._current.model_copy(deep=True)
