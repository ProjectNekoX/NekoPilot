"""Data models for Game Automation G4 Controller and Task Specifications."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from nekopilot.modules.game.capture.models import CaptureBackendKind
from nekopilot.modules.game.perception.models import ColorTargetSpec
from nekopilot.modules.game.state.models import GameStateKind

GameActionKind = Literal[
    "click_target",
    "click_point",
    "key_tap",
    "key_hold",
    "move_direction",
    "wait",
    "noop",
]

GameAutomationMode = Literal["L1_UI", "L2_INTERACT"]

MoveDirection = Literal["up", "down", "left", "right", ""]


class GameActionSpec(BaseModel):
    """Single bounded L1/L2 game control action."""

    kind: GameActionKind = "noop"
    target_label: str = ""
    rel_x: int | None = None
    rel_y: int | None = None
    key: str = ""
    direction: MoveDirection = ""
    duration_sec: float = Field(default=0.12, ge=0.02, le=1.5)
    reason: str = ""


class GameActionRule(BaseModel):
    """Declarative state/detection -> action rule for deterministic L1/L2 control."""

    when_state: str = ""
    when_label: str = ""
    action: GameActionSpec


class GameTaskSpec(BaseModel):
    """Validated specification for a bounded GAME_AUTOMATION control loop task."""

    goal: str = Field(default="Game Automation Loop", min_length=1)
    window_id: int = 0
    window_query: str = ""
    mode: GameAutomationMode = "L1_UI"
    capture_backend: CaptureBackendKind = "auto"
    target_fps: float = Field(default=5.0, ge=0.5, le=30.0)
    max_duration_sec: float = Field(default=30.0, ge=1.0, le=300.0)
    max_ticks: int = Field(default=60, ge=1, le=1000)
    include_ocr: bool = True
    ocr_language: str = ""
    target_labels: list[str] = Field(default_factory=list)
    color_targets: list[ColorTargetSpec] = Field(default_factory=list)
    interact_key: str = "e"
    stop_on_states: list[GameStateKind] = Field(default_factory=lambda: ["ERROR"])
    rules: list[GameActionRule] = Field(default_factory=list)
    replay_dir: str = ""
    dry_run: bool = False


class GameActionResult(BaseModel):
    """Structured outcome of executing a single GameActionSpec."""

    executed: bool
    kind: str
    detail: str = ""
    elapsed_ms: float = 0.0
    dry_run: bool = False
    released_inputs: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)
