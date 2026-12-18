"""Structured Game Scene & HUD Perception Analyzer combining local spatial OCR/HUD heuristics and Vision semantics (G2.2)."""

from __future__ import annotations

import json
import re
import time
from typing import Any

from PIL import Image

from nekopilot.modules.game.perception.models import Detection, VisionAnalysisResult

DEFAULT_GAME_SCENE_PROMPT = (
    "Analyze this game frame and reply ONLY with compact JSON:\n"
    '{"scene_state": "main_menu|loading|in_game_exploration|in_game_combat|dialog|paused|error|unknown", '
    '"player_present": true/false, '
    '"hud": {"minimap": bool, "party_bar": bool, "health_bar": bool, "quest_tracker": bool, '
    '"skill_bar": bool, "interaction_prompt": bool, "coop_notice": bool}, '
    '"interactables": [{"label": "...", "region": "center|left|right|top|bottom"}], '
    '"summary": "concise 1-sentence description"}'
)

_FENCED_BLOCK_RE = re.compile(r"```(?:json|JSON)?\s*([\s\S]*?)```")
_LEADING_FENCE_RE = re.compile(r"^\s*```[a-zA-Z0-9_-]*\s*")
_TRAILING_FENCE_RE = re.compile(r"\s*```\s*$")
_JSON_LIKE_KEY_RE = re.compile(
    r'"(?:scene_state|player_present|hud|minimap|party_bar|health_bar|quest_tracker|skill_bar|interaction_prompt|coop_notice|interactables)"\s*:',
    re.IGNORECASE,
)
_NEGATION_PREFIX_RE = re.compile(r"(?:无|没有|未发现|未检测到|不存在|并非|不是|no\s+|without\s+|not\s+|absent\s+|none\s+)$", re.IGNORECASE)
_UID_RE = re.compile(r"\bUID\s*[:：]?\s*\d{6,}\b", re.IGNORECASE)
_HP_RATIO_RE = re.compile(r"\b\d{2,6}\s*/\s*\d{2,6}\b")
_LEVEL_RE = re.compile(r"\bLv\.?\s*\d{1,3}\b", re.IGNORECASE)
_DIST_RE = re.compile(r"\b\d{1,4}\s*(?:m|米)\b", re.IGNORECASE)
_CJK_INTER_SPACE_RE = re.compile(
    r"(?:(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fffA-Za-z0-9])|(?<=[A-Za-z0-9])\s+(?=[\u4e00-\u9fff]))"
)


def normalize_ocr_text(text: str) -> str:
    """Lowercase and collapse spaces inserted by WinRT OCR between CJK characters and adjacent ASCII tokens."""
    cleaned = (text or "").strip().lower()
    if not cleaned:
        return ""
    return _CJK_INTER_SPACE_RE.sub("", cleaned)

# Standard normalized (x1, y1, x2, y2) anchor boxes for 16:9 action-RPG / open-world HUD elements
_HUD_ANCHOR_BOXES: dict[str, tuple[float, float, float, float]] = {
    "minimap": (0.01, 0.02, 0.16, 0.26),
    "quest_tracker": (0.01, 0.24, 0.24, 0.56),
    "player": (0.42, 0.34, 0.58, 0.72),
    "party_bar": (0.82, 0.22, 0.99, 0.66),
    "health_bar": (0.36, 0.87, 0.64, 0.97),
    "skill_bar": (0.76, 0.80, 0.99, 0.98),
    "interaction_prompt": (0.54, 0.42, 0.76, 0.64),
    "coop_notice": (0.30, 0.04, 0.70, 0.16),
}

_VISION_HUD_PATTERNS: dict[str, tuple[str, ...]] = {
    "minimap": ("小地图", "地图", "minimap", "mini-map", "radar"),
    "party_bar": ("队伍", "角色栏", "队员", "party bar", "party", "team roster", "character list"),
    "health_bar": ("生命值", "血条", "角色等级", "血量", "health bar", "hp bar", "hp", "level"),
    "quest_tracker": ("任务提示", "任务追踪", "当前任务", "quest", "objective"),
    "skill_bar": ("技能按键", "技能栏", "元素战技", "元素爆发", "skill", "ability", "cooldown"),
    "interaction_prompt": ("交互提示", "拾取", "按f", "按e", "interact", "pick up", "talk prompt"),
    "coop_notice": ("联机申请", "联机", "co-op", "coop"),
}


def _norm_box_to_pixels(norm_box: tuple[float, float, float, float], width: int, height: int) -> tuple[int, int, int, int]:
    x1, y1, x2, y2 = norm_box
    bx = max(0, int(round(x1 * width)))
    by = max(0, int(round(y1 * height)))
    bw = max(8, int(round((x2 - x1) * width)))
    bh = max(8, int(round((y2 - y1) * height)))
    return (bx, by, min(bw, max(1, width - bx)), min(bh, max(1, height - by)))


def _detect_hp_bar_pixels(frame_img: Image.Image) -> bool:
    """Detect bright horizontal green HP bar pixels in the bottom-center HUD band."""
    w, h = frame_img.size
    if w < 320 or h < 180:
        return False
    bx, by, bw, bh = _norm_box_to_pixels(_HUD_ANCHOR_BOXES["health_bar"], w, h)
    crop = frame_img.crop((bx, by, bx + bw, by + bh)).convert("RGB")
    sw = min(120, max(16, crop.width))
    sh = min(24, max(6, crop.height))
    small = crop.resize((sw, sh), Image.Resampling.BILINEAR)
    buf = small.tobytes()
    green_rows = 0
    for y in range(sh):
        row_green = 0
        row_off = y * sw * 3
        for x in range(sw):
            p = row_off + x * 3
            r, g, b = buf[p], buf[p + 1], buf[p + 2]
            # Typical bright green HP bar (Genshin / RPG HUD)
            if g >= 165 and g - r >= 45 and g - b >= 40:
                row_green += 1
        if row_green >= int(sw * 0.22):
            green_rows += 1
    return green_rows >= 1


def _infer_vision_scene_type(text_low: str) -> str:
    if any(k in text_low for k in ("断线", "连接失败", "崩溃", "fatal error", "disconnected", "connection lost")):
        return "error"
    if any(k in text_low for k in ("加载画面", "正在加载", "加载中", "载入画面", "loading screen", "loading")):
        return "loading"
    if any(k in text_low for k in ("暂停菜单", "派蒙菜单", "系统暂停", "已暂停", "pause menu", "paused")):
        return "paused"
    if any(k in text_low for k in ("主菜单", "标题界面", "登录界面", "开始界面", "main menu", "title screen", "login screen")):
        return "main_menu"
    if any(k in text_low for k in ("剧情对话", "对话场景", "对话框", "过场动画", "dialogue", "dialog box", "cutscene")):
        return "dialog"
    if any(k in text_low for k in ("战斗场景", "战斗中", "正在战斗", "怪物", "boss", "combat", "fighting", "in_game_combat")):
        return "in_game_combat"
    if any(
        k in text_low
        for k in (
            "大世界",
            "探索场景",
            "开放世界",
            "实机画面",
            "游玩画面",
            "游戏画面",
            "野外探索",
            "open world",
            "exploration",
            "gameplay",
            "in_game_exploration",
            "in_game",
        )
    ):
        return "in_game_exploration"
    return "unknown"


def _extract_balanced_json_object(text: str) -> str | None:
    """Extract the first balanced {...} JSON object from text while respecting string literals."""
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_str = False
    escaped = False
    for idx in range(start, len(text)):
        ch = text[idx]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : idx + 1]
    return None


def _parse_vision_json(raw_text: str) -> tuple[dict[str, Any] | None, bool]:
    """Strip Markdown fences and parse structured JSON; returns (parsed_dict, looks_like_json).

    When looks_like_json=True and parsed_dict is None (e.g. truncated/malformed JSON), callers MUST NOT
    fall back to keyword scanning so raw JSON field names never generate false HUD evidence.
    """
    cleaned = (raw_text or "").strip()
    if not cleaned:
        return None, False

    candidate_text = cleaned
    fenced = _FENCED_BLOCK_RE.search(cleaned)
    has_fence = bool(fenced) or bool(_LEADING_FENCE_RE.match(cleaned))
    if fenced:
        candidate_text = fenced.group(1).strip()
    elif has_fence:
        # Handle unclosed trailing fence from truncated VLM output
        candidate_text = _TRAILING_FENCE_RE.sub("", _LEADING_FENCE_RE.sub("", cleaned)).strip()

    looks_like_json = (
        candidate_text.startswith("{")
        or bool(_JSON_LIKE_KEY_RE.search(cleaned))
        or ("```json" in cleaned.lower())
    )

    for attempt in (candidate_text, _extract_balanced_json_object(candidate_text)):
        if not attempt:
            continue
        try:
            obj = json.loads(attempt)
            if isinstance(obj, dict):
                return obj, True
        except Exception:
            continue

    return None, looks_like_json


def _has_affirmative_keyword(text_low: str, pattern: str) -> bool:
    """Return True if pattern appears in free-form prose without an immediate negation prefix."""
    start = 0
    while True:
        idx = text_low.find(pattern, start)
        if idx < 0:
            return False
        prefix = text_low[max(0, idx - 12) : idx]
        if not _NEGATION_PREFIX_RE.search(prefix):
            return True
        start = idx + len(pattern)


class GameSceneAnalyzer:
    """Combines local spatial HUD heuristics and Vision Bridge semantics into structured scene elements & detections."""

    def analyze_vision_output(
        self,
        vision_result: VisionAnalysisResult | None,
        *,
        width: int,
        height: int,
        timestamp: float | None = None,
    ) -> tuple[dict[str, Any], list[Detection]]:
        if vision_result is None or not vision_result.text:
            return {}, []

        ts = timestamp if timestamp is not None else time.time()
        text = vision_result.text.strip()
        text_low = text.lower()
        hud: dict[str, dict[str, Any]] = {}
        detections: list[Detection] = []
        interactables: list[dict[str, Any]] = []
        scene_type = "unknown"
        player_present = False
        parse_error = ""

        # 1. Strip Markdown code fences & parse structured JSON first
        parsed_json, looks_like_json = _parse_vision_json(text)
        explicit_false_hud: list[str] = []

        if parsed_json is not None:
            # Structured JSON contract is authoritative: NEVER fall back to keyword-scanning raw JSON keys!
            raw_st = str(parsed_json.get("scene_state") or "").strip().lower()
            if raw_st in (
                "main_menu",
                "loading",
                "in_game_exploration",
                "in_game_combat",
                "dialog",
                "paused",
                "error",
                "unknown",
            ):
                scene_type = raw_st
            player_present = parsed_json.get("player_present") is True
            raw_hud = parsed_json.get("hud")
            if isinstance(raw_hud, dict):
                for key in _VISION_HUD_PATTERNS:
                    val = raw_hud.get(key)
                    if val is True:
                        bbox = _norm_box_to_pixels(_HUD_ANCHOR_BOXES[key], width, height)
                        hud[key] = {
                            "present": True,
                            "source": "vision",
                            "confidence": 0.90,
                            "bbox": list(bbox),
                            "bbox_kind": "estimated_anchor",
                        }
                    elif val is False:
                        explicit_false_hud.append(key)
            raw_inter = parsed_json.get("interactables")
            if isinstance(raw_inter, list):
                for item in raw_inter[:8]:
                    if isinstance(item, dict) and str(item.get("label") or "").strip():
                        interactables.append(
                            {
                                "label": str(item["label"]).strip(),
                                "region": str(item.get("region") or "center").strip().lower(),
                            }
                        )
        elif looks_like_json:
            # Malformed or truncated JSON: NEVER keyword-scan raw JSON field names -> safe UNKNOWN!
            parse_error = "malformed_vision_json"
            return (
                {
                    "scene_type": "unknown",
                    "combat_active": False,
                    "player_present": False,
                    "hud": {},
                    "interactables": [],
                    "vision_backed": False,
                    "vision_cached": bool(vision_result.cached),
                    "vision_cache_age_ms": float(vision_result.cache_age_ms),
                    "vision_source_window_id": int(vision_result.source_window_id),
                    "vision_source_frame_id": int(vision_result.source_frame_id),
                    "vision_source_backend_frame_id": int(vision_result.source_backend_frame_id),
                    "vision_source_timestamp": float(vision_result.source_timestamp),
                    "parse_error": parse_error,
                },
                [],
            )
        else:
            # 2. Negation-aware natural-language extraction ONLY for genuine non-JSON prose
            scene_type = _infer_vision_scene_type(text_low)
            if any(
                _has_affirmative_keyword(text_low, k)
                for k in ("玩家角色", "主角", "角色位于", "画面中央存在", "player character", "character in the center")
            ):
                player_present = True

            for key, patterns in _VISION_HUD_PATTERNS.items():
                for pat in patterns:
                    if _has_affirmative_keyword(text_low, pat):
                        bbox = _norm_box_to_pixels(_HUD_ANCHOR_BOXES[key], width, height)
                        hud[key] = {
                            "present": True,
                            "source": "vision",
                            "confidence": 0.86,
                            "bbox": list(bbox),
                            "bbox_kind": "estimated_anchor",
                            "cue": pat,
                        }
                        break

        # If Vision detected >= 2 core gameplay HUD components + player without menu/loading/error, infer exploration
        core_hud_hits = len([k for k in ("minimap", "party_bar", "health_bar", "skill_bar", "quest_tracker") if k in hud])
        if scene_type == "unknown" and (core_hud_hits >= 2 or (player_present and core_hud_hits >= 1)):
            scene_type = "in_game_exploration"

        # 3. Synthesize tracked visual detections ONLY for fresh current-frame Vision results.
        # Cached historical Vision MUST NOT emit live detections that pollute CentroidTracker!
        if not bool(vision_result.cached):
            if player_present and width > 0 and height > 0:
                pb = _norm_box_to_pixels(_HUD_ANCHOR_BOXES["player"], width, height)
                detections.append(
                    Detection(
                        label="player_character",
                        confidence=0.88,
                        bbox=pb,
                        center=(pb[0] + pb[2] // 2, pb[1] + pb[3] // 2),
                        source="vision",
                        timestamp=ts,
                        metadata={"category": "player", "bbox_kind": "estimated_anchor"},
                    )
                )

            for key, info in hud.items():
                bx, by, bw, bh = info["bbox"]
                detections.append(
                    Detection(
                        label=f"hud:{key}",
                        confidence=float(info["confidence"]),
                        bbox=(bx, by, bw, bh),
                        center=(bx + bw // 2, by + bh // 2),
                        source="vision",
                        timestamp=ts,
                        metadata={"category": "hud", "hud_key": key, "bbox_kind": "estimated_anchor"},
                    )
                )

            for inter in interactables:
                reg = inter.get("region", "center")
                anchor_map = {
                    "left": (0.10, 0.35, 0.40, 0.65),
                    "right": (0.60, 0.35, 0.90, 0.65),
                    "top": (0.35, 0.10, 0.65, 0.35),
                    "bottom": (0.35, 0.65, 0.65, 0.90),
                    "center": (0.38, 0.35, 0.62, 0.65),
                }
                ib = _norm_box_to_pixels(anchor_map.get(reg, anchor_map["center"]), width, height)
                detections.append(
                    Detection(
                        label=inter["label"],
                        confidence=0.82,
                        bbox=ib,
                        center=(ib[0] + ib[2] // 2, ib[1] + ib[3] // 2),
                        source="vision",
                        timestamp=ts,
                        metadata={"category": "interactable", "region": reg},
                    )
                )

        scene_dict = {
            "scene_type": scene_type,
            "combat_active": scene_type == "in_game_combat",
            "player_present": player_present,
            "hud": hud,
            "explicit_false_hud": sorted(explicit_false_hud),
            "structured_json": parsed_json is not None,
            "interactables": interactables,
            "vision_backed": not bool(vision_result.cached),
            "vision_cached": bool(vision_result.cached),
            "vision_cache_age_ms": float(vision_result.cache_age_ms),
            "vision_source_window_id": int(vision_result.source_window_id),
            "vision_source_frame_id": int(vision_result.source_frame_id),
            "vision_source_backend_frame_id": int(vision_result.source_backend_frame_id),
            "vision_source_timestamp": float(vision_result.source_timestamp),
        }
        return scene_dict, detections

    def analyze_local_hud(
        self,
        frame_img: Image.Image,
        ocr_lines: list[dict[str, Any]],
        *,
        timestamp: float | None = None,
    ) -> tuple[dict[str, Any], list[Detection]]:
        """Extract local HUD evidence from OCR spatial layout and bottom-center HP bar color heuristics."""
        ts = timestamp if timestamp is not None else time.time()
        w, h = frame_img.size
        if w <= 0 or h <= 0:
            return {}, []

        hud: dict[str, dict[str, Any]] = {}
        detections: list[Detection] = []
        party_hits: list[str] = []

        for ln in ocr_lines:
            if not isinstance(ln, dict):
                continue
            txt = str(ln.get("text") or "").strip()
            if not txt:
                continue
            bbox = ln.get("bbox")
            if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
                bx, by, bw, bh = int(bbox[0]), int(bbox[1]), max(1, int(bbox[2])), max(1, int(bbox[3]))
            else:
                bx, by, bw, bh = 0, 0, 1, 1
            nx = (bx + bw / 2.0) / float(w)
            ny = (by + bh / 2.0) / float(h)

            norm_txt = normalize_ocr_text(txt)

            if _UID_RE.search(txt):
                hud["uid_watermark"] = {"present": True, "source": "ocr", "confidence": 0.95, "bbox": [bx, by, bw, bh], "text": txt}

            if 0.28 <= nx <= 0.72 and ny >= 0.80 and (_HP_RATIO_RE.search(txt) or _LEVEL_RE.search(txt)):
                hud["health_bar"] = {"present": True, "source": "ocr", "confidence": 0.88, "bbox": [bx, by, bw, bh], "text": txt}

            if nx <= 0.28 and 0.18 <= ny <= 0.62 and (_DIST_RE.search(txt) or any(k in norm_txt for k in ("追踪", "任务", "目标"))):
                hud["quest_tracker"] = {"present": True, "source": "ocr", "confidence": 0.82, "bbox": [bx, by, bw, bh], "text": txt}

            if nx >= 0.76 and 0.18 <= ny <= 0.72 and 1 <= len(txt) <= 12:
                party_hits.append(txt)

            if nx >= 0.72 and ny >= 0.76 and txt.strip().upper() in {"E", "Q", "R", "T", "SHIFT"}:
                hud["skill_bar"] = {"present": True, "source": "ocr", "confidence": 0.78, "bbox": [bx, by, bw, bh], "text": txt}

            if 0.48 <= nx <= 0.80 and 0.34 <= ny <= 0.72 and any(
                k in norm_txt for k in ("按f", "按e", "拾取", "调查", "交互", "对话", "打开", "press f", "press e", "interact")
            ):
                hud["interaction_prompt"] = {"present": True, "source": "ocr", "confidence": 0.86, "bbox": [bx, by, bw, bh], "text": txt}

        if len(party_hits) >= 2 and "party_bar" not in hud:
            pb = _norm_box_to_pixels(_HUD_ANCHOR_BOXES["party_bar"], w, h)
            hud["party_bar"] = {"present": True, "source": "ocr", "confidence": 0.78, "bbox": list(pb), "slots": party_hits[:4]}

        if "health_bar" not in hud and _detect_hp_bar_pixels(frame_img):
            hb = _norm_box_to_pixels(_HUD_ANCHOR_BOXES["health_bar"], w, h)
            hud["health_bar"] = {"present": True, "source": "hud", "confidence": 0.76, "bbox": list(hb), "cue": "green_hp_bar"}

        for key, info in hud.items():
            bx, by, bw, bh = info["bbox"]
            detections.append(
                Detection(
                    label=f"hud:{key}",
                    confidence=float(info["confidence"]),
                    bbox=(bx, by, bw, bh),
                    center=(bx + bw // 2, by + bh // 2),
                    source="hud",
                    timestamp=ts,
                    metadata={"category": "hud", "hud_key": key},
                )
            )

        return {"hud": hud, "vision_backed": False}, detections

    def merge(
        self,
        local_scene: dict[str, Any],
        local_dets: list[Detection],
        vision_scene: dict[str, Any],
        vision_dets: list[Detection],
    ) -> tuple[dict[str, Any], list[Detection]]:
        is_fresh_vision = bool(vision_scene.get("vision_backed", False))
        is_cached_vision = bool(vision_scene.get("vision_cached", False)) and not is_fresh_vision

        merged_hud = dict(local_scene.get("hud") or {})
        if is_fresh_vision:
            merged_hud.update(vision_scene.get("hud") or {})

        # G2.2 strict boolean consistency: when fresh structured Vision JSON explicitly asserts a HUD
        # element is False, weak local OCR/HUD heuristics MUST NOT flip it back to True.
        explicit_false_set = (
            set(vision_scene.get("explicit_false_hud") or [])
            if is_fresh_vision and vision_scene.get("structured_json")
            else set()
        )
        for fk in explicit_false_set:
            merged_hud.pop(fk, None)

        scene_type = str(vision_scene.get("scene_type") or "unknown") if is_fresh_vision else "unknown"
        # Only promote local HUD -> in_game_exploration when not explicitly overridden by fresh Vision
        if scene_type == "unknown":
            gameplay_hud_keys = {"minimap", "party_bar", "health_bar", "quest_tracker", "skill_bar", "uid_watermark"}
            local_hud_keys = set((local_scene.get("hud") or {}).keys()) - explicit_false_set
            effective_hud_for_promotion = set(merged_hud.keys()) if is_fresh_vision else local_hud_keys
            if len(gameplay_hud_keys.intersection(effective_hud_for_promotion)) >= 2:
                scene_type = "in_game_exploration"

        cached_ref: dict[str, Any] | None = None
        if is_cached_vision:
            cached_ref = {
                "scene_type": str(vision_scene.get("scene_type") or "unknown"),
                "combat_active": bool(vision_scene.get("combat_active", False)),
                "player_present": bool(vision_scene.get("player_present", False)),
                "hud_keys": sorted((vision_scene.get("hud") or {}).keys()),
                "source_window_id": int(vision_scene.get("vision_source_window_id", 0)),
                "source_frame_id": int(vision_scene.get("vision_source_frame_id", 0)),
                "source_backend_frame_id": int(vision_scene.get("vision_source_backend_frame_id", 0)),
                "source_timestamp": float(vision_scene.get("vision_source_timestamp", 0.0)),
                "cache_age_ms": float(vision_scene.get("vision_cache_age_ms", 0.0)),
            }

        hud_flags = {k: (k in merged_hud) for k in sorted(_VISION_HUD_PATTERNS)}
        merged: dict[str, Any] = {
            "scene_type": scene_type,
            "combat_active": bool(vision_scene.get("combat_active", False)) if is_fresh_vision else False,
            "player_present": bool(vision_scene.get("player_present", False)) if is_fresh_vision else False,
            "hud": merged_hud,
            "hud_flags": hud_flags,
            "hud_keys": sorted(merged_hud.keys()),
            "explicit_false_hud": sorted(explicit_false_set),
            "local_hud_keys": sorted((local_scene.get("hud") or {}).keys()),
            "hud_count": len(merged_hud),
            "interactables": list(vision_scene.get("interactables") or []) if is_fresh_vision else [],
            "vision_backed": is_fresh_vision,
            "vision_cached": is_cached_vision,
            "vision_cache_age_ms": float(vision_scene.get("vision_cache_age_ms", 0.0)),
            "vision_source_window_id": int(vision_scene.get("vision_source_window_id", 0)),
            "vision_source_frame_id": int(vision_scene.get("vision_source_frame_id", 0)),
            "vision_source_backend_frame_id": int(vision_scene.get("vision_source_backend_frame_id", 0)),
            "vision_source_timestamp": float(vision_scene.get("vision_source_timestamp", 0.0)),
            "parse_error": str(vision_scene.get("parse_error") or ""),
        }
        if cached_ref is not None:
            merged["cached_vision_reference"] = cached_ref

        # Only include live detections from fresh Vision + local current frame (never cached Vision detections)
        active_vision_dets = list(vision_dets) if is_fresh_vision else []
        seen_hud = {d.metadata.get("hud_key") for d in active_vision_dets if d.metadata.get("hud_key")}
        blocked_hud = seen_hud | explicit_false_set
        combined_dets = list(active_vision_dets)
        for d in local_dets:
            if d.metadata.get("hud_key") not in blocked_hud:
                combined_dets.append(d)

        return merged, combined_dets
