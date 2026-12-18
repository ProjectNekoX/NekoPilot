"""Extensible GameAdapter interface and evidence-scored GenericGameAdapter (G3 / G3.1)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from nekopilot.modules.game.perception.models import FrameAnalysis
from nekopilot.modules.game.perception.scene import normalize_ocr_text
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
    "派蒙菜单",
    "冒险等阶",
    "世界等级",
    "退出游戏",
)
_MAIN_MENU_KEYWORDS = (
    "start game",
    "new game",
    "press any key",
    "title screen",
    "点击进入",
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

_GAMEPLAY_HUD_KEYS = frozenset(
    {"minimap", "party_bar", "health_bar", "quest_tracker", "skill_bar", "uid_watermark"}
)

_MIN_EVIDENCE_SCORE = 0.50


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
    """Evidence-scored game state classifier fusing Vision semantics, HUD layout, OCR, and visual targets.

    Safety rule (G3.1): pixel motion alone NEVER classifies a frame as IN_GAME; motion only acts as an
    auxiliary confidence modifier when explicit semantic or HUD evidence already indicates IN_GAME.
    """

    name = "generic"

    def infer_state(
        self,
        analysis: FrameAnalysis,
        previous: GameStateSnapshot | None = None,
    ) -> tuple[GameStateKind, float, str, dict[str, Any]]:
        if not analysis.frame_valid:
            return (
                "UNKNOWN",
                0.0,
                f"Skipped state classification due to invalid frame ({analysis.frame_invalid_reason or 'invalid'}).",
                {
                    "frame_valid": False,
                    "frame_kind": "invalid",
                    "frame_invalid_reason": analysis.frame_invalid_reason,
                    "evidence_scores": {},
                    "evidence_reasons": [],
                },
            )

        if analysis.frame_kind == "black_transition":
            prev_active = previous is not None and previous.state in ("IN_GAME", "LOADING", "DIALOG", "INTERACTION")
            if prev_active:
                return (
                    "LOADING",
                    0.62,
                    "Black transition frame detected during active gameplay/loading session.",
                    {
                        "frame_valid": True,
                        "frame_kind": "black_transition",
                        "transition_black": True,
                        "evidence_scores": {"LOADING": 0.62},
                        "evidence_reasons": ["transition:black_screen_during_active_session"],
                    },
                )
            return (
                "UNKNOWN",
                0.20,
                "Black transition frame detected without prior active gameplay session (could be loading fade or blank capture).",
                {
                    "frame_valid": True,
                    "frame_kind": "black_transition",
                    "transition_black": True,
                    "evidence_scores": {},
                    "evidence_reasons": ["transition:black_screen_no_prior_session"],
                },
            )

        scores: dict[GameStateKind, float] = {
            "ERROR": 0.0,
            "LOADING": 0.0,
            "PAUSED": 0.0,
            "MAIN_MENU": 0.0,
            "DIALOG": 0.0,
            "INTERACTION": 0.0,
            "IN_GAME": 0.0,
            "UNKNOWN": 0.0,
        }
        reasons: dict[GameStateKind, list[str]] = {k: [] for k in scores}

        def _add(state: GameStateKind, delta: float, why: str) -> None:
            scores[state] = round(min(0.99, scores[state] + delta), 3)
            reasons[state].append(why)

        # 1. Structured scene / Vision evidence (fresh Vision is authoritative; cached Vision is historical reference only!)
        scene = analysis.scene_elements if isinstance(analysis.scene_elements, dict) else {}
        scene_type = str(scene.get("scene_type") or "unknown").strip().lower()
        vision_is_cached = bool(scene.get("vision_cached", False)) or bool(
            analysis.vision_result is not None and analysis.vision_result.cached
        )
        all_hud_keys = set(scene.get("hud_keys") or (scene.get("hud") or {}).keys())
        # When Vision is only a cached historical reference, rely on current-frame local HUD keys for strong HUD scoring
        if vision_is_cached and "local_hud_keys" in scene:
            effective_hud_keys = set(scene.get("local_hud_keys") or [])
        else:
            effective_hud_keys = all_hud_keys
        gameplay_hud_hits = sorted(_GAMEPLAY_HUD_KEYS.intersection(effective_hud_keys))
        player_present = bool(scene.get("player_present", False)) and not vision_is_cached

        vision_scene_map: dict[str, tuple[GameStateKind, float]] = {
            "error": ("ERROR", 0.92),
            "loading": ("LOADING", 0.88),
            "paused": ("PAUSED", 0.86),
            "main_menu": ("MAIN_MENU", 0.86),
            "dialog": ("DIALOG", 0.84),
            "in_game_combat": ("IN_GAME", 0.82),
            "in_game_exploration": ("IN_GAME", 0.80),
        }
        vision_backed = bool(scene.get("vision_backed", False))
        if scene_type in vision_scene_map:
            st_kind, st_weight = vision_scene_map[scene_type]
            if vision_is_cached:
                # Historical cached reference alone stays strictly below _MIN_EVIDENCE_SCORE (0.50)
                _add(st_kind, min(0.32, st_weight * 0.4), f"vision_cached_ref:{scene_type}")
            elif vision_backed:
                _add(st_kind, st_weight, f"vision_scene:{scene_type}")
            else:
                # Local HUD-promoted scene stays strictly bounded below explicit overlay keywords
                # (DIALOG 0.87, LOADING/MAIN_MENU 0.88, PAUSED 0.89, ERROR 0.92) even with HUD & motion.
                _add(st_kind, min(0.74, st_weight), f"local_scene:{scene_type}")

        if player_present and scores["IN_GAME"] > 0.0:
            _add("IN_GAME", 0.06, "vision:player_present")

        # 2. Structural HUD evidence (minimap, party bar, health bar, quest tracker, skill bar, UID)
        if len(gameplay_hud_hits) >= 3:
            delta_3 = 0.82 if scores["IN_GAME"] == 0.0 else (0.12 if vision_backed else 0.11)
            _add("IN_GAME", delta_3, f"hud_cluster({','.join(gameplay_hud_hits)})")
        elif len(gameplay_hud_hits) == 2:
            delta_2 = 0.68 if scores["IN_GAME"] == 0.0 else (0.08 if vision_backed else 0.04)
            _add("IN_GAME", delta_2, f"hud_pair({','.join(gameplay_hud_hits)})")
        elif len(gameplay_hud_hits) == 1:
            # Single HUD cue is supportive but intentionally below _MIN_EVIDENCE_SCORE alone
            _add("IN_GAME", 0.34 if scores["IN_GAME"] == 0.0 else 0.04, f"hud_single({gameplay_hud_hits[0]})")

        if "interaction_prompt" in effective_hud_keys:
            _add("INTERACTION", 0.78, "hud:interaction_prompt")

        # 3. OCR text evidence (ignore cached, malformed-JSON, or raw-JSON Vision text so keys never match prose rules)
        ocr_texts = [str(ln.get("text") or "").strip() for ln in analysis.ocr_lines if isinstance(ln, dict)]
        # Normalize spaces inserted between CJK characters & adjacent ASCII by WinRT OCR (e.g. "点 击 进 入" -> "点击进入", "按 F" -> "按f")
        ocr_blob = normalize_ocr_text(" | ".join(t for t in ocr_texts if t))
        raw_v = (analysis.vision_summary or "").strip()
        suppress_vision_prose = (
            vision_is_cached
            or bool(scene.get("parse_error"))
            or raw_v.startswith("{")
            or raw_v.startswith("```")
        )
        vision_blob = "" if suppress_vision_prose else normalize_ocr_text(raw_v)
        combined_blob = " | ".join(p for p in (ocr_blob, vision_blob) if p)

        def _match_any(blob: str, keywords: tuple[str, ...]) -> str | None:
            for kw in keywords:
                if kw in blob:
                    return kw
            return None

        if hit := _match_any(combined_blob, _ERROR_KEYWORDS):
            _add("ERROR", 0.92, f"keyword:error('{hit}')")

        if hit := _match_any(combined_blob, _LOADING_KEYWORDS):
            _add("LOADING", 0.88, f"keyword:loading('{hit}')")

        if hit := _match_any(combined_blob, _PAUSED_KEYWORDS):
            if hit in ("继续游戏", "退出游戏") and any(
                mk in combined_blob for mk in ("新的游戏", "开始游戏", "点击进入")
            ):
                _add("MAIN_MENU", 0.88, "keyword:main_menu('开始游戏/新的游戏')")
            else:
                _add("PAUSED", 0.89, f"keyword:paused('{hit}')")

        if scores["PAUSED"] < _MIN_EVIDENCE_SCORE:
            if hit := _match_any(combined_blob, _MAIN_MENU_KEYWORDS):
                _add("MAIN_MENU", 0.88, f"keyword:main_menu('{hit}')")

        if hit := _match_any(ocr_blob, _DIALOG_KEYWORDS):
            _add("DIALOG", 0.87, f"ocr:dialog('{hit}')")

        if hit := _match_any(ocr_blob, _INTERACTION_KEYWORDS):
            _add("INTERACTION", 0.84, f"ocr:interaction('{hit}')")

        # 4. Non-OCR visual target detections (template / color / onnx / vision interactables)
        visual_targets = [
            d
            for d in analysis.detections
            if d.source in ("template", "color", "onnx")
            or (d.source == "vision" and d.metadata.get("category") == "interactable")
        ]
        if visual_targets:
            top = max(visual_targets, key=lambda d: d.confidence)
            _add(
                "INTERACTION",
                round(min(0.92, max(0.68, top.confidence)), 3),
                f"visual_target:{top.label}({top.source})",
            )

        # 5. Auxiliary motion modifier ONLY when IN_GAME already has semantic/HUD evidence (NEVER standalone!)
        if scores["IN_GAME"] >= _MIN_EVIDENCE_SCORE and analysis.motion_ratio >= 0.015:
            if vision_backed:
                _add("IN_GAME", 0.05, f"aux_motion({analysis.motion_ratio:.3f})")
            else:
                # Cap non-Vision IN_GAME at 0.86 so explicit overlays (DIALOG/LOADING/MAIN_MENU/PAUSED/ERROR) always win
                motion_bonus = max(0.0, min(0.05, round(0.86 - scores["IN_GAME"], 3)))
                if motion_bonus > 0.0:
                    _add("IN_GAME", motion_bonus, f"aux_motion({analysis.motion_ratio:.3f})")

        # 6. Select winning state with deterministic overlay priority on ties
        priority_order: tuple[GameStateKind, ...] = (
            "ERROR",
            "LOADING",
            "PAUSED",
            "MAIN_MENU",
            "DIALOG",
            "INTERACTION",
            "IN_GAME",
        )
        best_state: GameStateKind = "UNKNOWN"
        best_score = 0.0
        for cand in priority_order:
            sc = scores[cand]
            # High-priority overlay (ERROR/LOADING/PAUSED/MAIN_MENU) wins ties or near-ties against IN_GAME
            if sc > best_score:
                best_score = sc
                best_state = cand

        evidence_summary = {k: v for k, v in scores.items() if v > 0.0}
        extra: dict[str, Any] = {
            "evidence_scores": evidence_summary,
            "evidence_reasons": reasons.get(best_state, []),
            "hud_keys": gameplay_hud_hits,
            "scene_type": scene_type,
            "motion_ratio": analysis.motion_ratio,
        }

        if best_score < _MIN_EVIDENCE_SCORE:
            return (
                "UNKNOWN",
                round(min(0.45, best_score), 3),
                "Insufficient semantic or HUD evidence to classify game state safely (motion alone is not sufficient).",
                extra,
            )

        why_str = "; ".join(reasons[best_state][:4]) or best_state
        return best_state, round(min(0.99, best_score), 3), f"Classified {best_state} via {why_str}.", extra
