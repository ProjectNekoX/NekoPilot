"""Extensible GameAdapter interface and built-in GenericGameAdapter (G3)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from nekopilot.modules.game.perception.models import FrameAnalysis
from nekopilot.modules.game.state.models import GameStateKind, GameStateSnapshot

_ERROR_KEYWORDS = (
    "connection lost",
    "disconnected",
    "fatal error",
    "crash",
    "failed to connect",
    "连接失败",
    "网络中断",
    "断线",
    "发生错误",
    "崩溃",
)
_LOADING_KEYWORDS = (
    "loading",
    "please wait",
    "connecting",
    "initializing",
    "加载中",
    "正在加载",
    "载入中",
    "请稍候",
)
_PAUSED_KEYWORDS = (
    "paused",
    "resume",
    "return to title",
    "back to menu",
    "已暂停",
    "游戏暂停",
    "继续游戏",
    "返回主菜单",
)
_MAIN_MENU_KEYWORDS = (
    "start game",
    "new game",
    "press any key",
    "title screen",
    "开始游戏",
    "新的游戏",
    "进入游戏",
    "按任意键",
    "主菜单",
)
_DIALOG_KEYWORDS = (
    "skip",
    "next",
    "dialog",
    "confirm",
    "跳过",
    "下一句",
    "继续对话",
    "确定",
)
_INTERACTION_KEYWORDS = (
    "press e",
    "press f",
    "interact",
    "pick up",
    "talk",
    "按e",
    "按f",
    "交互",
    "拾取",
    "交谈",
    "调查",
)


class GameAdapter(ABC):
    """Game-specific state inference adapter interface (extendable per game title)."""

    name: str = "base"

    @abstractmethod
    def infer_state(
        self,
        analysis: FrameAnalysis,
        previous: GameStateSnapshot | None = None,
    ) -> tuple[GameStateKind, float, str, dict[str, Any]]:
        """Return (state, confidence, reason, extra_dict) from the latest FrameAnalysis."""


class GenericGameAdapter(GameAdapter):
    """Built-in general-purpose game state classifier combining OCR cues, visual targets, and motion."""

    name = "generic"

    def infer_state(
        self,
        analysis: FrameAnalysis,
        previous: GameStateSnapshot | None = None,
    ) -> tuple[GameStateKind, float, str, dict[str, Any]]:
        texts = [str(ln.get("text") or "").strip() for ln in analysis.ocr_lines if isinstance(ln, dict)]
        if analysis.vision_summary:
            texts.append(analysis.vision_summary)
        blob = " | ".join(t for t in texts if t).lower()

        def _match_any(keywords: tuple[str, ...]) -> str | None:
            for kw in keywords:
                if kw in blob:
                    return kw
            return None

        if hit := _match_any(_ERROR_KEYWORDS):
            return "ERROR", 0.92, f"Detected error keyword '{hit}'.", {"matched_keyword": hit}

        if hit := _match_any(_LOADING_KEYWORDS):
            return "LOADING", 0.88, f"Detected loading indicator '{hit}'.", {"matched_keyword": hit}

        # Distinguish PAUSED vs MAIN_MENU carefully: explicit pause/resume wins over generic play
        if hit := _match_any(_PAUSED_KEYWORDS):
            if hit == "继续游戏" and ("新的游戏" in blob or "开始游戏" in blob):
                return "MAIN_MENU", 0.88, "Detected main menu options ('开始游戏'/'新的游戏').", {"matched_keyword": "开始游戏"}
            return "PAUSED", 0.86, f"Detected pause menu indicator '{hit}'.", {"matched_keyword": hit}

        if hit := _match_any(_MAIN_MENU_KEYWORDS):
            return "MAIN_MENU", 0.88, f"Detected main menu indicator '{hit}'.", {"matched_keyword": hit}

        if hit := _match_any(_DIALOG_KEYWORDS):
            return "DIALOG", 0.82, f"Detected dialog prompt '{hit}'.", {"matched_keyword": hit}

        # Non-OCR tracked visual targets or explicit interaction prompts -> INTERACTION
        visual_targets = [d for d in analysis.detections if d.source in ("template", "color", "onnx")]
        if hit := _match_any(_INTERACTION_KEYWORDS):
            return (
                "INTERACTION",
                0.85,
                f"Detected interaction prompt '{hit}'.",
                {"matched_keyword": hit, "visual_target_count": len(visual_targets)},
            )

        if visual_targets:
            top = max(visual_targets, key=lambda d: d.confidence)
            return (
                "INTERACTION",
                round(min(0.95, max(0.65, top.confidence)), 3),
                f"Detected interactive visual target '{top.label}' ({top.source}).",
                {"primary_target": top.label, "visual_target_count": len(visual_targets)},
            )

        if analysis.motion_ratio >= 0.015:
            return (
                "IN_GAME",
                0.76,
                f"Active scene motion detected (motion_ratio={analysis.motion_ratio:.3f}).",
                {"motion_ratio": analysis.motion_ratio},
            )

        if previous is not None and previous.state in ("IN_GAME", "INTERACTION"):
            return (
                "IN_GAME",
                0.62,
                "Continuing IN_GAME state (no menu/dialog/error overlay detected).",
                {"carried_from": previous.state},
            )

        return "UNKNOWN", 0.35, "Insufficient cues to classify current game state.", {}
