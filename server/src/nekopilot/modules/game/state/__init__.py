"""Game Automation G3 State Engine package."""

from nekopilot.modules.game.state.adapter import GameAdapter, GenericGameAdapter
from nekopilot.modules.game.state.engine import GameStateEngine
from nekopilot.modules.game.state.models import (
    GameStateKind,
    GameStateSnapshot,
    StateTransition,
)

__all__ = [
    "GameAdapter",
    "GameStateEngine",
    "GameStateKind",
    "GameStateSnapshot",
    "GenericGameAdapter",
    "StateTransition",
]
