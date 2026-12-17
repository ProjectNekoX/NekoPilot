"""G3 tests: GenericGameAdapter state transitions, debounce/hysteresis, and custom GameAdapter extension."""

from __future__ import annotations

from typing import Any

from nekopilot.modules.game.perception.models import Detection, FrameAnalysis
from nekopilot.modules.game.state import (
    GameAdapter,
    GameStateEngine,
    GameStateKind,
    GameStateSnapshot,
)


def _analysis(
    frame_id: int,
    *,
    texts: list[str] | None = None,
    motion: float = 0.0,
    detections: list[Detection] | None = None,
) -> FrameAnalysis:
    return FrameAnalysis(
        frame_id=frame_id,
        window_id=99,
        timestamp=float(frame_id),
        width=640,
        height=360,
        motion_ratio=motion,
        ocr_lines=[{"text": t, "bbox": [10, 10, 80, 20]} for t in (texts or [])],
        detections=detections or [],
    )


def test_g3_generic_state_machine_full_lifecycle() -> None:
    eng = GameStateEngine(debounce_frames=1)

    s1 = eng.update(_analysis(1, texts=["开始游戏", "设置"]))
    assert s1.state == "MAIN_MENU"

    s2 = eng.update(_analysis(2, texts=["正在加载..."]))
    assert s2.state == "LOADING"

    s3 = eng.update(
        FrameAnalysis(
            frame_id=3,
            window_id=99,
            timestamp=3.0,
            width=640,
            height=360,
            motion_ratio=0.08,
            scene_elements={
                "scene_type": "in_game_exploration",
                "player_present": True,
                "hud_keys": ["minimap", "health_bar", "party_bar"],
            },
        )
    )
    assert s3.state == "IN_GAME"

    s4 = eng.update(_analysis(4, texts=["跳过", "NPC对话"]))
    assert s4.state == "DIALOG"

    s5 = eng.update(
        _analysis(
            5,
            detections=[
                Detection(
                    label="chest",
                    confidence=0.91,
                    bbox=(200, 140, 40, 40),
                    center=(220, 160),
                    source="color",
                )
            ],
        )
    )
    assert s5.state == "INTERACTION"

    s6 = eng.update(_analysis(6, texts=["已暂停", "返回主菜单"]))
    assert s6.state == "PAUSED"

    s7 = eng.update(_analysis(7, texts=["Connection Lost"]))
    assert s7.state == "ERROR"

    assert len(s7.recent_transitions) == 7
    assert [t.to_state for t in s7.recent_transitions] == [
        "MAIN_MENU",
        "LOADING",
        "IN_GAME",
        "DIALOG",
        "INTERACTION",
        "PAUSED",
        "ERROR",
    ]


def test_g3_debounce_prevents_single_frame_flicker_while_error_is_immediate() -> None:
    eng = GameStateEngine(debounce_frames=2)

    assert eng.update(_analysis(1, texts=["Start Game"])).state == "MAIN_MENU"
    # Single noisy frame -> debounced, stays MAIN_MENU
    assert eng.update(_analysis(2, texts=["Paused"])).state == "MAIN_MENU"
    # Second consecutive PAUSED frame -> transitions!
    assert eng.update(_analysis(3, texts=["Paused"])).state == "PAUSED"
    # ERROR bypasses debounce for immediate safety stop
    assert eng.update(_analysis(4, texts=["Fatal Error"])).state == "ERROR"


def test_g3_custom_game_adapter_extension() -> None:
    class _MiniRPGAdapter(GameAdapter):
        name = "mini_rpg"

        def infer_state(
            self, analysis: FrameAnalysis, previous: GameStateSnapshot | None = None
        ) -> tuple[GameStateKind, float, str, dict[str, Any]]:
            if any("battle" in str(ln.get("text", "")).lower() for ln in analysis.ocr_lines):
                return "INTERACTION", 0.99, "MiniRPG combat turn detected", {"combat": True}
            return "IN_GAME", 0.8, "Exploring", {"combat": False}

    eng = GameStateEngine(adapter=_MiniRPGAdapter())
    snap = eng.update(_analysis(1, texts=["BATTLE START"]))
    assert snap.adapter_name == "mini_rpg"
    assert snap.state == "INTERACTION"
    assert snap.extra["combat"] is True
