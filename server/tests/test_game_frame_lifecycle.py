"""Comprehensive T1-T10 regression tests for Game Automation frame ID, capture metrics,
duplicate-frame state protection, and Vision source tracking lifecycle (G1-G4)."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from PIL import Image

from nekopilot.config import AppConfig, GuiModuleConfig, ModulesConfig, ServerConfig, WindowRuleConfig
from nekopilot.modules import image_utils
from nekopilot.modules.game.capture.base import FrameCapture
from nekopilot.modules.game.capture.models import CapturedFrame
from nekopilot.modules.game.perception import (
    FrameAnalysis,
    GameOcrDetector,
    GamePerceptionPipeline,
    VisionBridgeAnalyzer,
)
from nekopilot.modules.game.runtime import GameRuntime
from nekopilot.modules.game.state import GameStateEngine
from nekopilot.runtime import RuntimeState
from nekopilot.security.gui_guard import GuiGuard, WindowInfo


class _PerRequestTempCapture(FrameCapture):
    """Simulates a real request-scoped FrameCapture whose internal _frame_seq resets to 0 on every request."""

    def __init__(self, backend: str = "window", capture_ms: float = 15.0) -> None:
        super().__init__()
        self.backend_name = backend
        self._capture_ms = capture_ms

    def initialize(self, target_window: WindowInfo | None = None) -> None:
        self._target_window = target_window
        self._initialized = True

    def capture(self) -> CapturedFrame:
        win = self._target_window
        assert win is not None
        if win.is_minimized or win.left <= -10000:
            self._record_drop()
            raise RuntimeError(f"Cannot capture invalid/minimized window hwnd={win.hwnd}: window_minimized")
        fid = self._next_frame_id()  # Always 1 for a fresh request-scoped capture instance!
        self._record_frame_stats(self._capture_ms)
        return CapturedFrame(
            frame_id=fid,
            timestamp=time.time(),
            window_id=win.hwnd,
            width=win.width,
            height=win.height,
            capture_ms=self._capture_ms,
            backend=self.backend_name,
            image=Image.new("RGB", (max(320, win.width), max(180, win.height)), (40, 55, 70)),
            source_bounds={"left": win.left, "top": win.top, "width": win.width, "height": win.height},
            source_label=win.title,
            valid=True,
        )


def _make_runtime(tmp_path: Path) -> RuntimeState:
    cfg = AppConfig(
        server=ServerConfig(audit_log_path=str(tmp_path / "audit.jsonl"), cache_dir=str(tmp_path / ".cache")),
        modules=ModulesConfig(
            gui=GuiModuleConfig(
                enabled=True,
                allowed_windows=[
                    WindowRuleConfig(process_name="YuanShen.exe"),
                    WindowRuleConfig(process_name="StarRail.exe"),
                ],
            )
        ),
        base_dir=tmp_path,
    )
    return RuntimeState(cfg)


def test_t1_t2_t3_t4_t8_frame_ids_independent_windows_backend_switches_and_cumulative_metrics(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """Verify T1 (same-window monotonic IDs), T2 (cross-request persistence), T3 (independent multi-window sequences),
    T4 (continuity across backend switches), and T8 (cumulative metrics & drops)."""
    rt = _make_runtime(tmp_path)
    win_a = WindowInfo(hwnd=1001, title="原神", process_name="YuanShen.exe", pid=11, left=0, top=0, width=1920, height=1080)
    win_b = WindowInfo(hwnd=2002, title="崩坏：星穹铁道", process_name="StarRail.exe", pid=22, left=0, top=0, width=1280, height=720)
    win_a_min = WindowInfo(
        hwnd=1001, title="原神", process_name="YuanShen.exe", pid=11,
        left=-32000, top=-32000, width=199, height=34, is_minimized=True,
    )
    windows: dict[int, WindowInfo] = {1001: win_a, 2002: win_b}
    monkeypatch.setattr(GuiGuard, "verify_window_allowed", lambda self, hwnd: windows.get(hwnd))

    latencies = iter([10.0, 20.0, 30.0, 40.0, 12.0, 18.0])

    def _cap_factory(backend: str = "auto", **kw: Any) -> FrameCapture:
        b = "window:print_window" if backend in ("auto", "window") else str(backend)
        return _PerRequestTempCapture(backend=b, capture_ms=next(latencies, 15.0))

    gr = GameRuntime(
        rt,
        capture_factory=_cap_factory,
        pipeline_factory=lambda: GamePerceptionPipeline(
            ocr_detector=GameOcrDetector(ocr_fn=lambda img, language="": {"lines": []})
        ),
    )

    # T1 & T2: Same window across repeated capture_frame & analyze_frame requests
    c1 = gr.capture_frame(window_id=1001, backend="window")
    a2 = gr.analyze_frame(window_id=1001, backend="window", include_ocr=False)
    # T4: Switch backend window -> mss -> window: frame_id MUST stay continuous (3, 4) and count backend_switches!
    c3 = gr.capture_frame(window_id=1001, backend="mss")
    a4 = gr.analyze_frame(window_id=1001, backend="window", include_ocr=False)

    assert [c1["frame"]["frame_id"], a2["frame"]["frame_id"], c3["frame"]["frame_id"], a4["frame"]["frame_id"]] == [1, 2, 3, 4]
    # Raw request-scoped backend_frame_id is preserved as 1 on every fresh capture
    assert [c1["frame"]["backend_frame_id"], a2["frame"]["backend_frame_id"], c3["frame"]["backend_frame_id"], a4["frame"]["backend_frame_id"]] == [1, 1, 1, 1]

    # T8: Cumulative metrics match actual captures (10, 20, 30, 40 -> avg 25.0ms) & 2 backend switches
    assert a4["metrics"]["frames_captured"] == 4
    assert a4["metrics"]["last_frame_id"] == 4
    assert a4["metrics"]["avg_capture_ms"] == 25.0
    assert a4["metrics"]["backend_switches"] == 2
    assert a4["metrics"]["dropped_frames"] == 0

    # T3: Interleaved Window B has its own completely independent sequence (1, 2)
    b1 = gr.capture_frame(window_id=2002, backend="mss")
    b2 = gr.analyze_frame(window_id=2002, backend="mss", include_ocr=False)
    assert [b1["frame"]["frame_id"], b2["frame"]["frame_id"]] == [1, 2]
    assert b2["metrics"]["frames_captured"] == 2
    assert b2["metrics"]["last_frame_id"] == 2

    # Window A drops an invalid minimized frame -> dropped_frames increments, frames_captured stays 4, last_frame_id stays 4
    windows[1001] = win_a_min
    inv = gr.analyze_frame(window_id=1001, backend="window", include_ocr=False)
    assert inv["capture_status"] == "INVALID_FRAME"
    assert inv["metrics"]["frames_captured"] == 4
    assert inv["metrics"]["dropped_frames"] == 1
    assert inv["metrics"]["last_frame_id"] == 4


def test_t5_t6_duplicate_frame_does_not_advance_debounce_while_new_frames_do(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """Verify T5 (re-analyzing the same frame_id does NOT advance debounce streak or capture count)
    and T6 (consecutive new frame_ids advance debounce and transition cleanly)."""
    # 1. Direct GameStateEngine unit check
    eng = GameStateEngine(debounce_frames=2)
    assert eng.update(FrameAnalysis(frame_id=1, window_id=99, timestamp=1.0, width=640, height=360, ocr_lines=[{"text": "Start Game", "bbox": [10, 10, 80, 20]}])).state == "MAIN_MENU"

    # First PAUSED frame (frame_id=2) starts debounce (1/2), stays MAIN_MENU
    s_p1 = eng.update(FrameAnalysis(frame_id=2, window_id=99, timestamp=2.0, width=640, height=360, ocr_lines=[{"text": "已暂停", "bbox": [10, 10, 80, 20]}]))
    assert s_p1.state == "MAIN_MENU"

    # Re-analyzing the EXACT SAME frame_id=2 twice MUST be ignored by debounce guard!
    s_dup1 = eng.update(FrameAnalysis(frame_id=2, window_id=99, timestamp=2.1, width=640, height=360, ocr_lines=[{"text": "已暂停", "bbox": [10, 10, 80, 20]}]))
    assert s_dup1.state == "MAIN_MENU"
    assert s_dup1.extra.get("duplicate_frame_skipped") is True
    assert s_dup1.extra.get("duplicate_frame_id") == 2

    s_dup2 = eng.update(FrameAnalysis(frame_id=2, window_id=99, timestamp=2.2, width=640, height=360, ocr_lines=[{"text": "已暂停", "bbox": [10, 10, 80, 20]}]))
    assert s_dup2.state == "MAIN_MENU"
    assert s_dup2.extra.get("duplicate_frame_skipped") is True

    # T6: Genuine new frame_id=3 advances debounce (2/2) -> transitions to PAUSED!
    s_p2 = eng.update(FrameAnalysis(frame_id=3, window_id=99, timestamp=3.0, width=640, height=360, ocr_lines=[{"text": "已暂停", "bbox": [10, 10, 80, 20]}]))
    assert s_p2.state == "PAUSED"
    assert s_p2.extra.get("duplicate_frame_skipped") is None

    # 2. End-to-end through GameRuntime with reuse_last_frame=True (default debounce_frames=2)
    rt = _make_runtime(tmp_path)
    win = WindowInfo(hwnd=3003, title="原神", process_name="YuanShen.exe", pid=33, left=0, top=0, width=1920, height=1080)
    monkeypatch.setattr(GuiGuard, "verify_window_allowed", lambda self, hwnd: win)
    ocr_box = {"lines": [{"text": "开始游戏", "x": 800, "y": 500, "w": 120, "h": 30}]}

    gr = GameRuntime(
        rt,
        capture_factory=lambda backend="auto", **kw: _PerRequestTempCapture(backend="mss"),
        pipeline_factory=lambda: GamePerceptionPipeline(
            ocr_detector=GameOcrDetector(ocr_fn=lambda img, language="": ocr_box)
        ),
    )

    # Frame 1: MAIN_MENU (high-confidence initial transition from UNKNOWN)
    r1 = gr.analyze_frame(window_id=3003, backend="mss", include_ocr=True)
    assert r1["frame"]["frame_id"] == 1
    assert r1["state"]["state"] == "MAIN_MENU"

    # Frame 2: Capture once with PAUSED OCR -> analyze twice with reuse_last_frame=True
    ocr_box["lines"] = [{"text": "已暂停", "x": 800, "y": 300, "w": 100, "h": 30}]
    cap2 = gr.capture_frame(window_id=3003, backend="mss")
    assert cap2["frame"]["frame_id"] == 2
    assert cap2["metrics"]["frames_captured"] == 2

    r2a = gr.analyze_frame(window_id=3003, reuse_last_frame=True, include_ocr=True)
    assert r2a["reused_frame"] is True
    assert r2a["frame"]["frame_id"] == 2
    assert r2a["metrics"]["frames_captured"] == 2
    assert r2a["state"]["state"] == "MAIN_MENU"  # Debounce 1/2

    # Second analysis of SAME frame 2 must NOT commit PAUSED!
    r2b = gr.analyze_frame(window_id=3003, reuse_last_frame=True, include_ocr=True)
    assert r2b["reused_frame"] is True
    assert r2b["frame"]["frame_id"] == 2
    assert r2b["metrics"]["frames_captured"] == 2
    assert r2b["state"]["state"] == "MAIN_MENU"
    assert r2b["state"]["extra"].get("duplicate_frame_skipped") is True

    # Frame 3: Fresh capture commits PAUSED!
    r3 = gr.analyze_frame(window_id=3003, backend="mss", include_ocr=True)
    assert r3["frame"]["frame_id"] == 3
    assert r3["metrics"]["frames_captured"] == 3
    assert r3["state"]["state"] == "PAUSED"


def test_t7_vision_cache_hit_preserves_full_source_tracking_metadata(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """Verify T7: Vision cache hit accurately records window_id, frame_id, backend_frame_id, timestamp, and cache_age_ms."""
    monkeypatch.setattr(
        image_utils,
        "resolve_vision_bridge_config",
        lambda: {"configured": True, "provider": "gemini", "model": "gemini-3.5-flash-lite", "api_key": "k"},
    )
    rt = _make_runtime(tmp_path)
    win = WindowInfo(hwnd=4004, title="原神", process_name="YuanShen.exe", pid=44, left=0, top=0, width=1920, height=1080)
    monkeypatch.setattr(GuiGuard, "verify_window_allowed", lambda self, hwnd: win)

    v_json = '{"scene_state": "in_game_exploration", "player_present": true, "hud": {"minimap": true, "health_bar": true}}'
    gr = GameRuntime(
        rt,
        capture_factory=lambda backend="auto", **kw: _PerRequestTempCapture(backend="mss"),
        pipeline_factory=lambda: GamePerceptionPipeline(
            ocr_detector=GameOcrDetector(ocr_fn=lambda img, language="": {"lines": []}),
            vision_analyzer=VisionBridgeAnalyzer(
                max_calls=5,
                min_interval_sec=5.0,
                cache_ttl_sec=5.0,
                analyze_fn=lambda raw, mime, prompt: {"ok": True, "provider": "gemini", "model": "gemini-3.5-flash-lite", "analysis": v_json},
            ),
        ),
    )

    # Frame 1: fresh capture (no vision), Frame 2: fresh Vision call -> source_frame_id=2
    gr.capture_frame(window_id=4004, backend="mss")
    r2 = gr.analyze_frame(window_id=4004, backend="mss", include_ocr=False, use_vision=True)
    vr2 = r2["analysis"]["vision_result"]
    assert vr2["status"] == "OK"
    assert vr2["source_window_id"] == 4004
    assert vr2["source_frame_id"] == 2
    assert vr2["source_backend_frame_id"] == 1
    assert vr2["source_timestamp"] == r2["frame"]["timestamp"]

    # Frame 3 within cooldown: hits Vision cache and points back to exact source frame 2!
    r3 = gr.analyze_frame(window_id=4004, backend="mss", include_ocr=False, use_vision=True)
    assert r3["frame"]["frame_id"] == 3
    vr3 = r3["analysis"]["vision_result"]
    assert vr3["status"] == "SKIPPED_COOLDOWN"
    assert vr3["cached"] is True
    assert vr3["source_window_id"] == 4004
    assert vr3["source_frame_id"] == 2
    assert vr3["source_backend_frame_id"] == 1
    assert vr3["source_timestamp"] == vr2["source_timestamp"]
    assert vr3["cache_age_ms"] >= 0.0

    ref = r3["analysis"]["scene_elements"]["cached_vision_reference"]
    assert ref["source_window_id"] == 4004
    assert ref["source_frame_id"] == 2
    assert ref["source_backend_frame_id"] == 1
    assert ref["source_timestamp"] == vr2["source_timestamp"]


def test_t9_window_destroy_and_recreate_resets_session_cleanly(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """Verify T9: Explicit reset_session AND HWND reuse by a recreated process (new PID) cleanly reset sequence/metrics/state."""
    rt = _make_runtime(tmp_path)
    win_old = WindowInfo(hwnd=5005, title="原神", process_name="YuanShen.exe", pid=100, left=0, top=0, width=1920, height=1080)
    win_recreated = WindowInfo(hwnd=5005, title="原神", process_name="YuanShen.exe", pid=200, left=0, top=0, width=1920, height=1080)
    current = {"win": win_old}
    monkeypatch.setattr(GuiGuard, "verify_window_allowed", lambda self, hwnd: current["win"])

    gr = GameRuntime(
        rt,
        capture_factory=lambda backend="auto", **kw: _PerRequestTempCapture(backend="window:print_window"),
        pipeline_factory=lambda: GamePerceptionPipeline(
            ocr_detector=GameOcrDetector(ocr_fn=lambda img, language="": {"lines": [{"text": "开始游戏", "x": 800, "y": 500, "w": 120, "h": 30}]})
        ),
    )

    assert gr.capture_frame(window_id=5005)["frame"]["frame_id"] == 1
    a2 = gr.analyze_frame(window_id=5005, include_ocr=True)
    assert a2["frame"]["frame_id"] == 2
    assert a2["metrics"]["frames_captured"] == 2
    assert a2["state"]["state"] == "MAIN_MENU"

    # 1. Recreated window reusing same HWND with new PID automatically resets session cleanly!
    current["win"] = win_recreated
    c_new = gr.capture_frame(window_id=5005)
    assert c_new["frame"]["frame_id"] == 1
    assert c_new["metrics"]["frames_captured"] == 1
    assert gr.get_state(window_id=5005)["state"]["state"] == "UNKNOWN"

    # 2. Explicit reset_session clears cached state cleanly
    assert gr.reset_session(5005) is True
    assert gr.get_state(window_id=5005)["has_observation"] is False
    assert gr.capture_frame(window_id=5005)["frame"]["frame_id"] == 1


def test_t10_concurrent_capture_requests_have_no_race_conditions(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """Verify T10: 20 concurrent capture requests on the same window produce strictly unique IDs 1..20 and exact count."""
    rt = _make_runtime(tmp_path)
    win = WindowInfo(hwnd=6006, title="原神", process_name="YuanShen.exe", pid=66, left=0, top=0, width=1280, height=720)
    monkeypatch.setattr(GuiGuard, "verify_window_allowed", lambda self, hwnd: win)

    gr = GameRuntime(
        rt,
        capture_factory=lambda backend="auto", **kw: _PerRequestTempCapture(backend="mss", capture_ms=8.0),
    )

    n = 20
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: gr.capture_frame(window_id=6006, backend="mss"), range(n)))

    frame_ids = [r["frame"]["frame_id"] for r in results]
    assert sorted(frame_ids) == list(range(1, n + 1))
    st = gr.get_state(window_id=6006)
    assert st["metrics"]["frames_captured"] == n
    assert st["metrics"]["last_frame_id"] == n


def test_p2_out_of_order_concurrent_analysis_stale_frame_guard(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """P2 regression: when concurrent frame analyses finish out of capture order (frame 2 before frame 1),
    stale older frames MUST NOT overwrite newer state, corrupt debounce, or regress last_analysis."""
    import threading

    # 1. Direct GameStateEngine out-of-order guard (frame 5 processed -> late frame 4 rejected -> frame 6 advances)
    eng = GameStateEngine(debounce_frames=1)
    s5 = eng.update(FrameAnalysis(frame_id=5, window_id=77, timestamp=5.0, width=640, height=360, ocr_lines=[{"text": "已暂停", "bbox": [10, 10, 80, 20]}]))
    assert s5.state == "PAUSED"

    s4_late = eng.update(FrameAnalysis(frame_id=4, window_id=77, timestamp=4.0, width=640, height=360, ocr_lines=[{"text": "开始游戏", "bbox": [10, 10, 80, 20]}]))
    assert s4_late.state == "PAUSED"
    assert s4_late.extra.get("stale_frame_skipped") is True
    assert s4_late.extra.get("stale_frame_id") == 4
    assert s4_late.extra.get("latest_processed_frame_id") == 5
    assert eng.current.state == "PAUSED"
    assert eng.current.frame_id == 5

    s6 = eng.update(FrameAnalysis(frame_id=6, window_id=77, timestamp=6.0, width=640, height=360, ocr_lines=[{"text": "正在加载...", "bbox": [10, 10, 80, 20]}]))
    assert s6.state == "LOADING"
    assert s6.frame_id == 6

    # 2. Real concurrent GameRuntime.analyze_frame() where frame 1 finishes AFTER frame 2
    rt = _make_runtime(tmp_path)
    win = WindowInfo(hwnd=7007, title="原神", process_name="YuanShen.exe", pid=77, left=0, top=0, width=1280, height=720)
    monkeypatch.setattr(GuiGuard, "verify_window_allowed", lambda self, hwnd: win)

    frame1_entered = threading.Event()
    frame2_finished = threading.Event()
    ocr_call_idx = {"n": 0}
    ocr_lock = threading.Lock()

    def _out_of_order_ocr(img: Any, language: str = "") -> dict[str, Any]:
        with ocr_lock:
            ocr_call_idx["n"] += 1
            idx = ocr_call_idx["n"]
        if idx == 1:
            # Frame 1 deliberately stalls until Frame 2 finishes analyzing & updating state
            frame1_entered.set()
            frame2_finished.wait(timeout=5.0)
            return {"lines": [{"text": "开始游戏", "x": 500, "y": 300, "w": 120, "h": 28}]}
        return {"lines": [{"text": "已暂停", "x": 500, "y": 300, "w": 100, "h": 28}]}

    gr = GameRuntime(
        rt,
        capture_factory=lambda backend="auto", **kw: _PerRequestTempCapture(backend="mss", capture_ms=5.0),
        pipeline_factory=lambda: GamePerceptionPipeline(
            ocr_detector=GameOcrDetector(ocr_fn=_out_of_order_ocr)
        ),
    )

    out_box: dict[str, Any] = {}

    def _run_f1() -> None:
        out_box["f1"] = gr.analyze_frame(window_id=7007, backend="mss", include_ocr=True)

    def _run_f2() -> None:
        assert frame1_entered.wait(timeout=3.0)
        out_box["f2"] = gr.analyze_frame(window_id=7007, backend="mss", include_ocr=True)
        frame2_finished.set()

    t1 = threading.Thread(target=_run_f1)
    t2 = threading.Thread(target=_run_f2)
    t1.start()
    t2.start()
    t1.join(timeout=6.0)
    t2.join(timeout=6.0)

    r1 = out_box["f1"]
    r2 = out_box["f2"]
    assert r1["frame"]["frame_id"] == 1
    assert r2["frame"]["frame_id"] == 2
    # Frame 2 updated state to PAUSED first; late Frame 1 was blocked as stale!
    assert r2["state"]["state"] == "PAUSED"
    assert r1["state"]["state"] == "PAUSED"
    assert r1["state"]["extra"].get("stale_frame_skipped") is True
    assert r1["state"]["extra"].get("stale_frame_id") == 1
    assert r1["state"]["extra"].get("latest_processed_frame_id") == 2
    assert gr.get_state(window_id=7007)["state"]["state"] == "PAUSED"
    assert gr.get_state(window_id=7007)["state"]["frame_id"] == 2
    assert gr._get_session(7007).last_analysis is not None
    assert gr._get_session(7007).last_analysis.frame_id == 2


def test_p2_stale_invalid_frame_never_overwrites_newer_valid_state() -> None:
    """P2 regression: a delayed older invalid frame (numbered frame_id < latest OR unnumbered earlier timestamp)
    MUST NOT reset a newer valid game state to UNKNOWN or erase the frame watermark."""
    eng = GameStateEngine(debounce_frames=1)

    # Frame 5 establishes a valid IN_GAME state at t=100.0
    s5 = eng.update(
        FrameAnalysis(
            frame_id=5,
            window_id=88,
            timestamp=100.0,
            width=1920,
            height=1080,
            scene_elements={
                "scene_type": "in_game_exploration",
                "player_present": True,
                "hud_keys": ["minimap", "health_bar", "party_bar"],
            },
        )
    )
    assert s5.state == "IN_GAME"

    # 1. Delayed older numbered invalid frame (frame_id=4) MUST be ignored as stale!
    s4_inv = eng.update(
        FrameAnalysis(
            frame_id=4,
            window_id=88,
            timestamp=99.0,
            width=199,
            height=34,
            frame_valid=False,
            frame_kind="invalid",
            frame_invalid_reason="window_minimized",
        )
    )
    assert s4_inv.state == "IN_GAME"
    assert s4_inv.extra.get("stale_frame_skipped") is True
    assert s4_inv.extra.get("stale_invalid_frame") is True
    assert eng.current.state == "IN_GAME"
    assert eng.current.frame_id == 5

    # 1.5 Same frame_id invalid frame (frame_id=5 == latest) MUST also be blocked and NOT overwrite valid state!
    s5_dup_inv = eng.update(
        FrameAnalysis(
            frame_id=5,
            window_id=88,
            timestamp=100.2,
            width=199,
            height=34,
            frame_valid=False,
            frame_kind="invalid",
            frame_invalid_reason="duplicate_invalid_frame",
        )
    )
    assert s5_dup_inv.state == "IN_GAME"
    assert s5_dup_inv.extra.get("duplicate_frame_skipped") is True
    assert s5_dup_inv.extra.get("duplicate_invalid_frame") is True
    assert s5_dup_inv.extra.get("duplicate_frame_id") == 5
    assert eng.current.state == "IN_GAME"
    assert eng.current.frame_id == 5

    # 2. Delayed unnumbered invalid capture with earlier timestamp (frame_id=0, t=99.5 < 100.0) MUST also be ignored!
    s0_inv_old = eng.update(
        FrameAnalysis(
            frame_id=0,
            window_id=88,
            timestamp=99.5,
            width=199,
            height=34,
            frame_valid=False,
            frame_kind="invalid",
            frame_invalid_reason="window_minimized",
        )
    )
    assert s0_inv_old.state == "IN_GAME"
    assert s0_inv_old.extra.get("stale_frame_skipped") is True
    assert s0_inv_old.extra.get("stale_invalid_frame") is True
    assert eng.current.state == "IN_GAME"

    # 3. A genuinely NEWER invalid capture (t=101.0 > 100.0) DOES safely drop state to UNKNOWN while preserving watermark 5!
    s_inv_new = eng.update(
        FrameAnalysis(
            frame_id=0,
            window_id=88,
            timestamp=101.0,
            width=199,
            height=34,
            frame_valid=False,
            frame_kind="invalid",
            frame_invalid_reason="window_minimized",
        )
    )
    assert s_inv_new.state == "UNKNOWN"
    assert s_inv_new.confidence == 0.0

    # Even after UNKNOWN, an ancient frame_id=3 MUST STILL be rejected because watermark 5 was preserved!
    s3_ancient = eng.update(
        FrameAnalysis(
            frame_id=3,
            window_id=88,
            timestamp=98.0,
            width=1920,
            height=1080,
            ocr_lines=[{"text": "开始游戏", "bbox": [10, 10, 80, 20]}],
        )
    )
    assert s3_ancient.state == "UNKNOWN"
    assert s3_ancient.extra.get("stale_frame_skipped") is True
    assert s3_ancient.extra.get("latest_processed_frame_id") == 5


