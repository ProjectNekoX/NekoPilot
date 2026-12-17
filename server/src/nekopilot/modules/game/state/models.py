"""Data models for Game Automation G3 State Engine."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

GameStateKind = Literal[
    "UNKNOWN",
    "MAIN_MENU",
    "LOADING",
    "IN_GAME",
    "PAUSED",
    "DIALOG",
    "INTERACTION",
    "ERROR",
]


class StateTransition(BaseModel):
    """Single observed transition in the game state machine."""

    from_state: GameStateKind
    to_state: GameStateKind
    frame_id: int
    timestamp: float
    reason: str = ""


class GameStateSnapshot(BaseModel):
    """Current structured game state estimate produced by GameStateEngine."""

    state: GameStateKind = "UNKNOWN"
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    window_id: int = 0
    frame_id: int = 0
    updated_at: float = 0.0
    adapter_name: str = "generic"
    reason: str = ""
    entities: list[dict[str, Any]] = Field(default_factory=list)
    ui_hints: list[str] = Field(default_factory=list)
    recent_transitions: list[StateTransition] = Field(default_factory=list)
    extra: dict[str, Any] = Field(default_factory=dict)
