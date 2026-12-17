"""Tests for G2.1 (Vision Bridge contract/errors/cooldown), G2.2 (Scene/HUD perception), and G3.1 (Evidence-based Game State)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from nekopilot.config import AppConfig, GuiModuleConfig, ModulesConfig, ServerConfig, WindowRuleConfig
from nekopilot.modules import image_utils
from nekopilot.modules.agent.planner.models import TargetSpec
from nekopilot.modules.agent.resolver.resolver import GuiResolver
from nekopilot.modules.game.capture.models import CapturedFrame
from nekopilot.modules.game.perception import (
    GameOcrDetector,
    GamePerceptionPipeline,
    VisionBridgeAnalyzer,
)
from nekopilot.modules.game.state import GameStateEngine
from nekopilot.runtime import RuntimeState
from nekopilot.security.gui_guard import GuiGuard, WindowInfo


def _frame(fid: int, img: Image.Image | None = None) -> CapturedFrame:
    im = img or Image.new("RGB", (1920, 1080), (30, 40, 50))
    return CapturedFrame(
        frame_id=fid,
        timestamp=float(fid),
        window_id=888,
        width=im.width,
        height=im.height,
        capture_ms=20.0,
        backend="window:print_window",
        image=im,
    )


def test_g2_1_vision_bridge_reads_analysis_field_distinguishes_errors_empty_and_cooldown(
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(
        image_utils,
        "resolve_vision_bridge_config",
        lambda: {
            "configured": True,
            "provider": "gemini",
            "model": "gemini-3.5-flash-lite",
            "api_key": "test-key",
        },
    )

    # 1. Real Gemini Vision Bridge contract: {"ok": True, "analysis": "..."}
    calls = {"n": 0}

    def _gemini_ok(raw: bytes, mime: str, prompt: str) -> dict[str, Any]:
        calls["n"] += 1
        return {
            "ok": True,
            "configured": True,
            "provider": "gemini",
            "model": "gemini-3.5-flash-lite",
            "analysis": (
                "当前处于原神大世界探索场景。画面中央存在玩家角色，左上角存在小地图，"
                "右侧存在队伍角色栏，下方存在角色等级和生命值区域，右下角存在技能按键提示，画面中存在联机申请提示。"
            ),
        }

    pipe = GamePerceptionPipeline(
        ocr_detector=GameOcrDetector(ocr_fn=lambda img, language="": {"lines": []}),
        vision_analyzer=VisionBridgeAnalyzer(max_calls=3, min_interval_sec=5.0, analyze_fn=_gemini_ok),
    )

    a1 = pipe.analyze(_frame(1), include_ocr=False, use_vision=True)
    assert "vision" in a1.backends_used
    assert "scene" in a1.backends_used
    assert a1.vision_result is not None
    assert a1.vision_result.status == "OK"
    assert a1.vision_result.provider == "gemini"
    assert a1.vision_result.model == "gemini-3.5-flash-lite"
    assert a1.vision_result.elapsed_ms >= 0.0
    assert "原神大世界探索场景" in a1.vision_summary
    assert a1.scene_elements["scene_type"] == "in_game_exploration"
    assert a1.scene_elements["player_present"] is True
    for key in ("minimap", "party_bar", "health_bar", "skill_bar", "coop_notice"):
        assert key in a1.scene_elements["hud_keys"]
    # Synthesized visual object detections are present and tracked!
    det_labels = {d.label for d in a1.detections}
    assert "player_character" in det_labels
    assert "hud:minimap" in det_labels
    assert "hud:party_bar" in det_labels
    assert calls["n"] == 1

    # Immediate repeat call within cooldown reuses cached summary as historical reference ONLY:
    # zero live Vision detections, zero live HUD pollution, and NOT strong current-frame IN_GAME evidence!
    a2 = pipe.analyze(_frame(2), include_ocr=False, use_vision=True)
    assert calls["n"] == 1
    assert "vision" not in a2.backends_used
    assert "vision_cached" in a2.backends_used
    assert a2.vision_result is not None
    assert a2.vision_result.status == "SKIPPED_COOLDOWN"
    assert a2.vision_result.ok is False
    assert a2.vision_result.cached is True
    assert a2.vision_result.source_frame_id == 1
    assert "原神大世界探索场景" in a2.vision_summary
    assert [d for d in a2.detections if d.source == "vision"] == []
    assert a2.scene_elements["hud_keys"] == []
    assert a2.scene_elements["player_present"] is False
    assert a2.scene_elements["cached_vision_reference"]["scene_type"] == "in_game_exploration"
    eng_cached = GameStateEngine(debounce_frames=1)
    assert eng_cached.update(a2).state == "UNKNOWN"

    # 2. Failure response (ok=False) -> status=ERROR, never crashes pipeline, "vision" NOT in backends_used
    pipe_err = GamePerceptionPipeline(
        ocr_detector=GameOcrDetector(ocr_fn=lambda img, language="": {"lines": []}),
        vision_analyzer=VisionBridgeAnalyzer(
            max_calls=2,
            min_interval_sec=0.0,
            analyze_fn=lambda raw, mime, prompt: {"ok": False, "provider": "gemini", "error": "HTTP 429 rate limit"},
        ),
    )
    ae = pipe_err.analyze(_frame(3), include_ocr=False, use_vision=True)
    assert "vision" not in ae.backends_used
    assert ae.vision_summary == ""
    assert ae.vision_result is not None
    assert ae.vision_result.status == "ERROR"
    assert "429" in ae.vision_result.error

    # 3. Empty success response -> status=EMPTY (distinct from ERROR)
    pipe_empty = GamePerceptionPipeline(
        ocr_detector=GameOcrDetector(ocr_fn=lambda img, language="": {"lines": []}),
        vision_analyzer=VisionBridgeAnalyzer(
            max_calls=2,
            min_interval_sec=0.0,
            analyze_fn=lambda raw, mime, prompt: {"ok": True, "provider": "gemini", "analysis": "   "},
        ),
    )
    a_emp = pipe_empty.analyze(_frame(4), include_ocr=False, use_vision=True)
    assert "vision" not in a_emp.backends_used
    assert a_emp.vision_result is not None
    assert a_emp.vision_result.status == "EMPTY"


def test_g2_1_gui_resolver_also_supports_analysis_field(tmp_path: Path, monkeypatch: Any) -> None:
    cfg = AppConfig(
        server=ServerConfig(audit_log_path=str(tmp_path / "a.jsonl"), cache_dir=str(tmp_path / ".cache")),
        modules=ModulesConfig(gui=GuiModuleConfig(enabled=True, allowed_windows=[WindowRuleConfig(process_name="demo.exe")])),
        base_dir=tmp_path,
    )
    runtime = RuntimeState(cfg)
    win = WindowInfo(hwnd=55, title="Demo", process_name="demo.exe", pid=1, left=0, top=0, width=800, height=600)
    monkeypatch.setattr(GuiGuard, "verify_window_allowed", lambda self, hwnd: win)
    monkeypatch.setattr(image_utils, "resolve_vision_bridge_config", lambda: {"configured": True, "api_key": ""})

    resolver = GuiResolver(
        runtime,
        build_snapshot_fn=lambda **kw: {"elements": [], "uia_count": 0, "ocr_count": 0},
        grab_window_fn=lambda w, prefer_background=True: (Image.new("RGB", (800, 600), (20, 20, 20)), "mock", True),
        vision_analyze_fn=lambda raw, mime, prompt: {
            "ok": True,
            "analysis": '{"found": true, "x": 400, "y": 300, "w": 50, "h": 30, "confidence": 0.9, "label": "Bag"}',
        },
    )
    res = resolver.resolve(TargetSpec(window_id=55, text="Bag", allow_vision_fallback=True))
    assert res.status == "RESOLVED"
    assert res.chosen is not None
    assert res.chosen.source == "vision"


def test_g2_2_local_hud_detection_and_g3_1_no_motion_only_false_in_game(monkeypatch: Any) -> None:
    # 1. Pure motion (changing pixels) with NO HUD/Vision/OCR evidence MUST stay UNKNOWN!
    img_a = Image.new("RGB", (640, 360), (10, 10, 10))
    img_b = Image.new("RGB", (640, 360), (220, 220, 220))
    pipe = GamePerceptionPipeline(
        ocr_detector=GameOcrDetector(ocr_fn=lambda img, language="": {"lines": []}),
    )
    eng = GameStateEngine(debounce_frames=1)

    eng.update(pipe.analyze(_frame(1, img_a), include_ocr=False))
    a_motion = pipe.analyze(_frame(2, img_b), include_ocr=False)
    assert a_motion.motion_ratio > 0.5
    s_motion = eng.update(a_motion)
    assert s_motion.state == "UNKNOWN"

    # 2. Animated main menu & loading screen MUST NOT be misclassified as IN_GAME despite high motion
    pipe_menu = GamePerceptionPipeline(
        ocr_detector=GameOcrDetector(
            ocr_fn=lambda img, language="": {"lines": [{"text": "开始游戏", "x": 280, "y": 240, "w": 80, "h": 24}]}
        )
    )
    pipe_menu.analyze(_frame(3, img_a), include_ocr=True)
    s_menu = eng.update(pipe_menu.analyze(_frame(4, img_b), include_ocr=True))
    assert s_menu.state == "MAIN_MENU"

    pipe_load = GamePerceptionPipeline(
        ocr_detector=GameOcrDetector(
            ocr_fn=lambda img, language="": {"lines": [{"text": "正在加载...", "x": 280, "y": 300, "w": 90, "h": 20}]}
        )
    )
    pipe_load.analyze(_frame(5, img_a), include_ocr=True)
    s_load = eng.update(pipe_load.analyze(_frame(6, img_b), include_ocr=True))
    assert s_load.state == "LOADING"

    # 3. Local zero-Vision HUD detection (UID + bottom-center green HP bar + quest distance) -> IN_GAME
    hud_img = Image.new("RGB", (1280, 720), (35, 45, 55))
    # Draw bright green HP bar in bottom-center HUD band
    ImageDraw.Draw(hud_img).rectangle([500, 650, 760, 668], fill=(60, 220, 80))

    pipe_hud = GamePerceptionPipeline(
        ocr_detector=GameOcrDetector(
            ocr_fn=lambda img, language="": {
                "lines": [
                    {"text": "UID: 100234567", "x": 1120, "y": 690, "w": 140, "h": 18},
                    {"text": "追踪目标 145m", "x": 30, "y": 240, "w": 140, "h": 20},
                    {"text": "Lv.90", "x": 580, "y": 635, "w": 55, "h": 18},
                ]
            }
        )
    )
    a_hud = pipe_hud.analyze(_frame(10, hud_img), include_ocr=True, use_vision=False)
    assert "uid_watermark" in a_hud.scene_elements["hud_keys"]
    assert "health_bar" in a_hud.scene_elements["hud_keys"]
    assert "quest_tracker" in a_hud.scene_elements["hud_keys"]
    s_hud = eng.update(a_hud)
    assert s_hud.state == "IN_GAME"
    assert s_hud.confidence >= 0.80
    assert "evidence_scores" in s_hud.extra


def test_p1_structured_json_all_false_hud_produces_zero_hud_and_unknown_state(
    monkeypatch: Any,
) -> None:
    """P1 regression: raw JSON keys like 'minimap': false must NEVER trigger natural-language HUD matches."""
    monkeypatch.setattr(
        image_utils,
        "resolve_vision_bridge_config",
        lambda: {"configured": True, "provider": "gemini", "model": "gemini-3.5-flash-lite", "api_key": "k"},
    )
    all_false_json = (
        '{"scene_state": "unknown", "player_present": false, '
        '"hud": {"minimap": false, "party_bar": false, "health_bar": false, '
        '"skill_bar": false, "quest_tracker": false, "interaction_prompt": false, "coop_notice": false}, '
        '"interactables": [], "summary": "blank screen"}'
    )
    pipe = GamePerceptionPipeline(
        ocr_detector=GameOcrDetector(ocr_fn=lambda img, language="": {"lines": []}),
        vision_analyzer=VisionBridgeAnalyzer(
            max_calls=2,
            min_interval_sec=0.0,
            analyze_fn=lambda raw, mime, prompt: {"ok": True, "analysis": all_false_json},
        ),
    )
    a = pipe.analyze(_frame(1), include_ocr=False, use_vision=True)
    assert a.scene_elements["scene_type"] == "unknown"
    assert a.scene_elements["player_present"] is False
    assert a.scene_elements["hud_keys"] == []
    assert a.scene_elements["hud_count"] == 0
    assert [d for d in a.detections if d.label.startswith("hud:") or d.label == "player_character"] == []

    eng = GameStateEngine(debounce_frames=1)
    st = eng.update(a)
    assert st.state == "UNKNOWN"


def test_p1_vision_cache_invalidation_on_scene_change_prompt_change_and_ttl(
    monkeypatch: Any,
) -> None:
    """P1 regression: stale Vision cache must never survive scene changes, different prompts, TTL expiry, or override Pause OCR."""
    import time

    monkeypatch.setattr(
        image_utils,
        "resolve_vision_bridge_config",
        lambda: {"configured": True, "provider": "gemini", "model": "gemini-3.5-flash-lite", "api_key": "k"},
    )
    explore_json = (
        '{"scene_state": "in_game_exploration", "player_present": true, '
        '"hud": {"minimap": true, "party_bar": true, "health_bar": true, "skill_bar": true}, '
        '"summary": "Exploring world"}'
    )

    ocr_text = {"lines": []}
    pipe = GamePerceptionPipeline(
        ocr_detector=GameOcrDetector(ocr_fn=lambda img, language="": ocr_text),
        vision_analyzer=VisionBridgeAnalyzer(
            max_calls=5,
            min_interval_sec=5.0,
            cache_ttl_sec=0.25,
            max_reuse_motion_ratio=0.06,
            analyze_fn=lambda raw, mime, prompt: {"ok": True, "analysis": explore_json},
        ),
    )
    eng = GameStateEngine(debounce_frames=1)

    dark_img = Image.new("RGB", (640, 360), (20, 25, 35))
    bright_img = Image.new("RGB", (640, 360), (230, 230, 230))

    # Frame 1: fresh Vision exploration -> IN_GAME
    a1 = pipe.analyze(_frame(1, dark_img), include_ocr=True, use_vision=True, vision_prompt="prompt_A")
    assert a1.vision_result is not None and a1.vision_result.status == "OK"
    assert eng.update(a1).state == "IN_GAME"

    # Frame 2 (same frame, same prompt, but Pause OCR appears): cached Vision MUST NOT override PAUSED!
    ocr_text["lines"] = [{"text": "已暂停", "x": 280, "y": 160, "w": 80, "h": 24}]
    a2 = pipe.analyze(_frame(2, dark_img), include_ocr=True, use_vision=True, vision_prompt="prompt_A")
    assert a2.vision_result is not None and a2.vision_result.cached is True
    assert eng.update(a2).state == "PAUSED"

    # Frame 3: different prompt within cooldown -> cache invalidated (NOT reused)
    ocr_text["lines"] = []
    a3 = pipe.analyze(_frame(3, dark_img), include_ocr=False, use_vision=True, vision_prompt="prompt_B")
    assert a3.vision_result is not None
    assert a3.vision_result.cached is False
    assert a3.vision_summary == ""
    assert "prompt_changed" in a3.vision_result.error

    # Frame 4: abrupt scene change (high motion_ratio) within cooldown -> cache invalidated
    a4 = pipe.analyze(_frame(4, bright_img), include_ocr=False, use_vision=True, vision_prompt="prompt_A")
    assert a4.motion_ratio > 0.5
    assert a4.vision_result is not None
    assert a4.vision_result.cached is False
    assert a4.vision_summary == ""
    assert "scene_changed" in a4.vision_result.error

    # Frame 5: cache TTL expires (0.25s) while cooldown (5s) is still active -> cache invalidated
    time.sleep(0.28)
    a5 = pipe.analyze(_frame(5, bright_img), include_ocr=False, use_vision=True, vision_prompt="prompt_A")
    assert a5.vision_result is not None
    assert a5.vision_result.cached is False
    assert a5.vision_summary == ""
    assert "cache_expired" in a5.vision_result.error


def test_p2_pipeline_reset_vision_budget_lifecycle(monkeypatch: Any) -> None:
    """P2 regression: verify explicit task-scoped vs session-scoped Vision budget reset on pipeline.reset()."""
    monkeypatch.setattr(
        image_utils,
        "resolve_vision_bridge_config",
        lambda: {"configured": True, "provider": "gemini", "model": "gemini-3.5-flash-lite", "api_key": "k"},
    )
    calls = {"n": 0}

    def _ok(raw: bytes, mime: str, prompt: str) -> dict[str, Any]:
        calls["n"] += 1
        return {"ok": True, "analysis": '{"scene_state": "in_game_exploration", "player_present": true, "hud": {"minimap": true, "health_bar": true}}'}

    pipe = GamePerceptionPipeline(
        ocr_detector=GameOcrDetector(ocr_fn=lambda img, language="": {"lines": []}),
        vision_analyzer=VisionBridgeAnalyzer(max_calls=1, min_interval_sec=0.0, analyze_fn=_ok),
    )

    a1 = pipe.analyze(_frame(1), include_ocr=False, use_vision=True)
    assert a1.vision_result is not None and a1.vision_result.status == "OK"
    assert calls["n"] == 1

    # Budget exhausted -> SKIPPED_BUDGET
    a2 = pipe.analyze(_frame(2), include_ocr=False, use_vision=True)
    assert a2.vision_result is not None and a2.vision_result.status == "SKIPPED_BUDGET"

    # Session-scoped reset (reset_vision_budget=False) preserves budget cap
    pipe.reset(reset_vision_budget=False)
    a3 = pipe.analyze(_frame(3), include_ocr=False, use_vision=True)
    assert a3.vision_result is not None and a3.vision_result.status == "SKIPPED_BUDGET"

    # Default task-scoped reset (reset_vision_budget=True) restores Vision budget & clears stale cache
    pipe.reset()
    assert pipe.vision_analyzer.calls_used == 0
    a4 = pipe.analyze(_frame(4), include_ocr=False, use_vision=True)
    assert a4.vision_result is not None and a4.vision_result.status == "OK"
    assert calls["n"] == 2


def test_p1_fenced_json_and_malformed_json_never_produce_false_hud_or_in_game(
    monkeypatch: Any,
) -> None:
    """P1 regression: Markdown-fenced JSON and broken/truncated JSON must NEVER trigger false HUD/IN_GAME."""
    monkeypatch.setattr(
        image_utils,
        "resolve_vision_bridge_config",
        lambda: {"configured": True, "provider": "gemini", "model": "gemini-3.5-flash-lite", "api_key": "k"},
    )

    fenced_all_false = (
        "```json\n"
        '{\n'
        '  "scene_state": "unknown",\n'
        '  "player_present": false,\n'
        '  "hud": {\n'
        '    "minimap": false,\n'
        '    "party_bar": false,\n'
        '    "health_bar": false,\n'
        '    "quest_tracker": false,\n'
        '    "skill_bar": false,\n'
        '    "interaction_prompt": false,\n'
        '    "coop_notice": false\n'
        '  },\n'
        '  "interactables": [],\n'
        '  "summary": "Window could not be read"\n'
        '}\n'
        "```"
    )
    malformed_truncated_json = (
        "```json\n"
        '{"scene_state": "unknown", "player_present": false, "hud": {"minimap": false, '
        '"party_bar": false, "quest_tracker": false, "skill_bar": false, "interaction_prompt": false, "coop_notice":'
    )

    for payload_name, payload in [("fenced", fenced_all_false), ("malformed", malformed_truncated_json)]:
        pipe = GamePerceptionPipeline(
            ocr_detector=GameOcrDetector(ocr_fn=lambda img, language="": {"lines": []}),
            vision_analyzer=VisionBridgeAnalyzer(
                max_calls=2,
                min_interval_sec=0.0,
                analyze_fn=lambda raw, mime, prompt, _p=payload: {"ok": True, "analysis": _p},
            ),
        )
        a = pipe.analyze(_frame(1), include_ocr=False, use_vision=True)
        assert a.scene_elements["scene_type"] == "unknown", payload_name
        assert a.scene_elements["hud_keys"] == [], payload_name
        assert a.scene_elements["hud_count"] == 0, payload_name
        assert [d for d in a.detections if d.label.startswith("hud:") or d.label == "player_character"] == []
        if payload_name == "malformed":
            assert a.scene_elements.get("parse_error") == "malformed_vision_json"

        eng = GameStateEngine(debounce_frames=1)
        st = eng.update(a)
        assert st.state == "UNKNOWN", payload_name


def test_p1_minimized_dwm_offscreen_black_and_invalid_frames_blocked_before_state(
    monkeypatch: Any,
) -> None:
    """P1 regression: minimized/DWM-offscreen/tiny/black frames fail capture cleanly and never enter Vision or Game State."""
    import pytest
    from nekopilot.modules.game.capture import MssFrameCapture, WindowFrameCapture

    # 1. Minimized window rejected by both WindowFrameCapture and MssFrameCapture
    min_win = WindowInfo(
        hwnd=101, title="YuanShen", process_name="YuanShen.exe", pid=10,
        left=-32000, top=-32000, width=160, height=28, is_minimized=True,
    )
    wcap = WindowFrameCapture(grab_fn=lambda w, prefer_background=True: (Image.new("RGB", (1920, 1080), (50, 50, 50)), "mock", False))
    wcap.initialize(min_win)
    with pytest.raises(RuntimeError, match="window_minimized"):
        wcap.capture()

    mcap = MssFrameCapture(fallback_window_capture=wcap)
    mcap.initialize(min_win)
    with pytest.raises(RuntimeError, match="window_minimized"):
        mcap.capture()

    # 2. DWM offscreen sentinel coordinates rejected even if is_minimized flag is stale False
    dwm_win = WindowInfo(
        hwnd=102, title="YuanShen", process_name="YuanShen.exe", pid=10,
        left=-32000, top=-32000, width=1920, height=1080, is_minimized=False,
    )
    wcap.initialize(dwm_win)
    with pytest.raises(RuntimeError, match="dwm_offscreen_bounds"):
        wcap.capture()

    # 3. Valid-geometry all-black capture classified cleanly as black_transition (NOT capture crash, NEVER IN_GAME)
    ok_win = WindowInfo(
        hwnd=103, title="YuanShen", process_name="YuanShen.exe", pid=10,
        left=0, top=0, width=1920, height=1080, is_minimized=False,
    )
    black_cap = WindowFrameCapture(
        grab_fn=lambda w, prefer_background=True: (Image.new("RGB", (1920, 1080), (0, 0, 0)), "print_window", False)
    )
    black_cap.initialize(ok_win)
    black_frame = black_cap.capture()
    assert black_frame.valid is True
    assert black_frame.frame_kind == "black_transition"

    # 4. Invalid / tiny frame passed to Pipeline MUST NOT call Vision Bridge and MUST force UNKNOWN (conf=0.0)
    vision_called = {"n": 0}
    monkeypatch.setattr(
        image_utils,
        "resolve_vision_bridge_config",
        lambda: {"configured": True, "provider": "gemini", "model": "gemini-3.5-flash-lite", "api_key": "k"},
    )
    pipe = GamePerceptionPipeline(
        ocr_detector=GameOcrDetector(ocr_fn=lambda img, language="": {"lines": [{"text": "开始游戏", "x": 10, "y": 10, "w": 50, "h": 12}]}),
        vision_analyzer=VisionBridgeAnalyzer(
            max_calls=3,
            min_interval_sec=0.0,
            analyze_fn=lambda *a, **kw: (vision_called.__setitem__("n", vision_called["n"] + 1) or {"ok": True, "analysis": "in_game"}),
        ),
    )
    # Black transition frame also skips Vision API; without prior session -> UNKNOWN(0.20), during IN_GAME -> LOADING(0.62)
    a_black = pipe.analyze(black_frame, include_ocr=True, use_vision=True)
    assert a_black.frame_valid is True
    assert a_black.frame_kind == "black_transition"
    assert a_black.backends_used == ["transition_frame_guard"]
    assert vision_called["n"] == 0
    eng_black = GameStateEngine(debounce_frames=1)
    st_black_cold = eng_black.update(a_black)
    assert st_black_cold.state == "UNKNOWN"
    assert st_black_cold.confidence <= 0.25

    # Simulate transitioning from active IN_GAME -> new black fade screen frame -> LOADING (never IN_GAME)
    from nekopilot.modules.game.state.models import GameStateSnapshot
    eng_black._current = GameStateSnapshot(state="IN_GAME", confidence=0.90, window_id=103)
    st_black_active = eng_black.update(a_black.model_copy(update={"frame_id": a_black.frame_id + 1}))
    assert st_black_active.state == "LOADING"
    assert st_black_active.confidence == 0.62
    tiny_frame = CapturedFrame(
        frame_id=9, timestamp=9.0, window_id=103, width=100, height=28,
        capture_ms=1.0, backend="window", image=Image.new("RGB", (100, 28), (20, 20, 20)),
    )
    a_inv = pipe.analyze(tiny_frame, include_ocr=True, use_vision=True)
    assert a_inv.frame_valid is False
    assert "frame_too_small" in a_inv.frame_invalid_reason
    assert a_inv.backends_used == ["invalid_frame_guard"]
    assert vision_called["n"] == 0

    eng = GameStateEngine(debounce_frames=1)
    st_inv = eng.update(a_inv)
    assert st_inv.state == "UNKNOWN"
    assert st_inv.confidence == 0.0


def test_g2_2_explicit_vision_false_hud_never_flipped_to_true_by_local_ocr_heuristics(
    monkeypatch: Any,
) -> None:
    """G2.2 regression (Genshin report): explicit Vision JSON false for quest_tracker/interaction_prompt/coop_notice
    must NEVER be flipped to True by weak local OCR heuristics."""
    monkeypatch.setattr(
        image_utils,
        "resolve_vision_bridge_config",
        lambda: {"configured": True, "provider": "gemini", "model": "gemini-3.5-flash-lite", "api_key": "k"},
    )
    genshin_json = (
        "```json\n"
        '{"scene_state": "in_game_exploration", "player_present": true, '
        '"hud": {"minimap": true, "party_bar": true, "health_bar": true, "skill_bar": true, '
        '"quest_tracker": false, "interaction_prompt": false, "coop_notice": false}, '
        '"interactables": [], "summary": "Genshin open world exploration"}\n'
        "```"
    )
    # Misleading local OCR lines in the left/center regions that would otherwise trigger local heuristics
    noisy_ocr = {
        "lines": [
            {"text": "任务 20m", "x": 40, "y": 320, "w": 120, "h": 22},
            {"text": "打开聊天", "x": 1100, "y": 540, "w": 100, "h": 22},
        ]
    }
    pipe = GamePerceptionPipeline(
        ocr_detector=GameOcrDetector(ocr_fn=lambda img, language="": noisy_ocr),
        vision_analyzer=VisionBridgeAnalyzer(
            max_calls=2,
            min_interval_sec=0.0,
            analyze_fn=lambda raw, mime, prompt: {"ok": True, "analysis": genshin_json},
        ),
    )
    a = pipe.analyze(_frame(1), include_ocr=True, use_vision=True)
    flags = a.scene_elements["hud_flags"]
    assert flags["minimap"] is True
    assert flags["party_bar"] is True
    assert flags["health_bar"] is True
    assert flags["skill_bar"] is True
    assert flags["quest_tracker"] is False
    assert flags["interaction_prompt"] is False
    assert flags["coop_notice"] is False

    det_labels = {d.label for d in a.detections}
    assert "hud:quest_tracker" not in det_labels
    assert "hud:interaction_prompt" not in det_labels
    assert "hud:coop_notice" not in det_labels


def test_g2_3_capture_analyze_frame_reuse_and_invalid_frame_graceful_response(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """G2.3 & G3.2 regression: reuse_last_frame analyzes the exact frame from capture_frame, and minimized/199x34
    windows return structured INVALID_FRAME + UNKNOWN(0.0) with zero Vision API calls."""
    from nekopilot.modules.game.capture.base import FrameCapture
    from nekopilot.modules.game.runtime import GameRuntime

    cfg = AppConfig(
        server=ServerConfig(audit_log_path=str(tmp_path / "a.jsonl"), cache_dir=str(tmp_path / ".cache")),
        modules=ModulesConfig(gui=GuiModuleConfig(enabled=True, allowed_windows=[WindowRuleConfig(process_name="YuanShen.exe")])),
        base_dir=tmp_path,
    )
    rt = RuntimeState(cfg)
    ok_win = WindowInfo(
        hwnd=3343086, title="原神", process_name="YuanShen.exe", pid=100,
        left=0, top=0, width=1920, height=1080, is_minimized=False,
    )
    min_win = WindowInfo(
        hwnd=3343086, title="原神", process_name="YuanShen.exe", pid=100,
        left=-32000, top=-32000, width=199, height=34, is_minimized=True,
    )

    state_win = {"current": ok_win}
    monkeypatch.setattr(GuiGuard, "verify_window_allowed", lambda self, hwnd: state_win["current"])

    capture_calls = {"n": 0}
    vision_calls = {"n": 0}

    class _MockMssCap(FrameCapture):
        backend_name = "mss"

        def initialize(self, target_window: WindowInfo | None = None) -> None:
            self._target_window = target_window
            self._initialized = True

        def capture(self) -> CapturedFrame:
            import time

            capture_calls["n"] += 1
            win = self._target_window
            assert win is not None
            if win.is_minimized or win.left <= -10000:
                raise RuntimeError("Cannot capture invalid/minimized window: window_minimized")
            fid = self._next_frame_id()
            self._record_frame_stats(12.0)
            return CapturedFrame(
                frame_id=fid,
                timestamp=time.time(),
                window_id=win.hwnd,
                width=1920,
                height=1080,
                capture_ms=12.0,
                backend="mss",
                image=Image.new("RGB", (1920, 1080), (40, 50, 60)),
                source_bounds={"left": 0, "top": 0, "width": 1920, "height": 1080},
                source_label=win.title,
                valid=True,
            )

    monkeypatch.setattr(
        image_utils,
        "resolve_vision_bridge_config",
        lambda: {"configured": True, "provider": "gemini", "model": "gemini-3.5-flash-lite", "api_key": "k"},
    )

    gr = GameRuntime(
        rt,
        capture_factory=lambda **kw: _MockMssCap(),
        pipeline_factory=lambda: GamePerceptionPipeline(
            ocr_detector=GameOcrDetector(ocr_fn=lambda img, language="": {"lines": []}),
            vision_analyzer=VisionBridgeAnalyzer(
                max_calls=5,
                min_interval_sec=0.0,
                analyze_fn=lambda *a, **kw: (
                    vision_calls.__setitem__("n", vision_calls["n"] + 1)
                    or {"ok": True, "analysis": '{"scene_state": "in_game_exploration", "player_present": true, "hud": {"minimap": true, "health_bar": true}}'}
                ),
            ),
        ),
    )

    # 1. Capture once via MSS, then analyze with reuse_last_frame=True -> exact same frame, no second capture!
    cap_res = gr.capture_frame(window_id=3343086, backend="mss")
    assert cap_res["capture_status"] == "OK"
    assert cap_res["frame"]["backend"] == "mss"
    assert capture_calls["n"] == 1

    ana_res = gr.analyze_frame(window_id=3343086, reuse_last_frame=True, max_frame_age_sec=5.0, include_ocr=False, use_vision=True)
    assert ana_res["capture_status"] == "OK"
    assert ana_res["reused_frame"] is True
    assert ana_res["frame_reuse_reason"] == "reused_fresh_frame"
    assert ana_res["frame"]["frame_id"] == cap_res["frame"]["frame_id"]
    assert ana_res["frame"]["width"] == cap_res["frame"]["width"]
    assert ana_res["frame"]["height"] == cap_res["frame"]["height"]
    assert ana_res["frame"]["backend"] == "mss"
    assert ana_res["frame"]["timestamp"] == cap_res["frame"]["timestamp"]
    assert capture_calls["n"] == 1
    assert vision_calls["n"] == 1

    # 1.5 When cached frame is older than max_frame_age_sec, reuse MUST be rejected and a fresh capture runs!
    sess = gr._get_session(3343086)
    assert sess.last_frame is not None
    sess.last_frame.timestamp -= 20.0
    ana_expired = gr.analyze_frame(window_id=3343086, reuse_last_frame=True, max_frame_age_sec=5.0, include_ocr=False, use_vision=False)
    assert ana_expired["reused_frame"] is False
    assert "cached_frame_expired" in ana_expired["frame_reuse_reason"]
    assert capture_calls["n"] == 2

    # 2. Now window becomes minimized (199x34 at -32000,-32000) -> graceful INVALID_FRAME + UNKNOWN(0.0), zero Vision calls!
    state_win["current"] = min_win
    cap_inv = gr.capture_frame(window_id=3343086, backend="mss")
    assert cap_inv["capture_status"] == "INVALID_FRAME"
    assert cap_inv["frame"]["valid"] is False
    assert cap_inv["window_state"]["is_minimized"] is True

    ana_inv = gr.analyze_frame(window_id=3343086, backend="mss", use_vision=True)
    assert ana_inv["capture_status"] == "INVALID_FRAME"
    assert ana_inv["frame"]["valid"] is False
    assert ana_inv["analysis"]["frame_valid"] is False
    assert ana_inv["analysis"]["backends_used"] == ["invalid_frame_guard"]
    assert ana_inv["state"]["state"] == "UNKNOWN"
    assert ana_inv["state"]["confidence"] == 0.0
    assert vision_calls["n"] == 1  # Vision Bridge was NOT called for invalid frame!


def test_g3_2_multi_scene_transitions_menu_loading_exploration_paused_dialog() -> None:
    """G3.2 regression: verify clean multi-scene classification across menu, loading, exploration, paused, and dialog."""
    ocr_lines: list[dict[str, Any]] = []
    pipe = GamePerceptionPipeline(
        ocr_detector=GameOcrDetector(ocr_fn=lambda img, language="": {"lines": ocr_lines}),
    )
    eng = GameStateEngine(debounce_frames=1)
    base_img = Image.new("RGB", (1280, 720), (35, 45, 55))

    ocr_lines = [{"text": "开始游戏", "x": 580, "y": 460, "w": 120, "h": 28}]
    assert eng.update(pipe.analyze(_frame(1, base_img), include_ocr=True)).state == "MAIN_MENU"

    ocr_lines = [{"text": "正在加载...", "x": 580, "y": 620, "w": 120, "h": 24}]
    assert eng.update(pipe.analyze(_frame(2, base_img), include_ocr=True)).state == "LOADING"

    hud_img = base_img.copy()
    ImageDraw.Draw(hud_img).rectangle([500, 650, 760, 668], fill=(60, 220, 80))
    ocr_lines = [
        {"text": "UID: 100234567", "x": 1120, "y": 690, "w": 140, "h": 18},
        {"text": "追踪目标 90m", "x": 30, "y": 240, "w": 140, "h": 20},
    ]
    assert eng.update(pipe.analyze(_frame(3, hud_img), include_ocr=True)).state == "IN_GAME"

    ocr_lines = [{"text": "已暂停", "x": 580, "y": 240, "w": 90, "h": 28}, {"text": "返回主菜单", "x": 560, "y": 360, "w": 120, "h": 24}]
    assert eng.update(pipe.analyze(_frame(4, base_img), include_ocr=True)).state == "PAUSED"

    ocr_lines = [{"text": "跳过剧情", "x": 1120, "y": 40, "w": 100, "h": 24}]
    assert eng.update(pipe.analyze(_frame(5, base_img), include_ocr=True)).state == "DIALOG"




