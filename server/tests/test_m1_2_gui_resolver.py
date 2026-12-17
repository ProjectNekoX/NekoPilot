"""M1.2 tests: UIElement scoring, disambiguation, AMBIGUOUS/LOW_CONFIDENCE stops, ROI OCR, and budgeted Vision fallback."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image

from nekopilot.config import AppConfig, GuiModuleConfig, ModulesConfig, ServerConfig, WindowRuleConfig
from nekopilot.modules import gui_snapshot, image_utils
from nekopilot.modules.agent.context import AgentTaskContext
from nekopilot.modules.agent.planner.models import TargetSpec
from nekopilot.modules.agent.resolver.models import UIElement
from nekopilot.modules.agent.resolver.resolver import GuiResolver
from nekopilot.modules.agent.resolver.scoring import score_candidates
from nekopilot.runtime import RuntimeState
from nekopilot.security.automation.safety_policy import ExecutionBudget
from nekopilot.security.gui_guard import GuiGuard, WindowInfo


def _make_runtime(tmp_path: Path) -> RuntimeState:
    cfg = AppConfig(
        server=ServerConfig(
            turbo_mode=False,
            audit_log_path=str(tmp_path / "audit.jsonl"),
            cache_dir=str(tmp_path / ".cache"),
        ),
        modules=ModulesConfig(
            gui=GuiModuleConfig(
                enabled=True,
                show_control_indicator=False,
                allowed_windows=[WindowRuleConfig(process_name="demo.exe", title_regex=".*")],
            )
        ),
        base_dir=tmp_path,
    )
    return RuntimeState(cfg)


def _fake_win() -> WindowInfo:
    return WindowInfo(
        hwnd=4242,
        title="Demo Editor",
        process_name="demo.exe",
        pid=9001,
        left=100,
        top=50,
        width=1000,
        height=700,
    )


def test_scoring_prioritizes_exact_uia_and_spatial_disambiguation() -> None:
    elements = [
        UIElement(
            element_id="u1",
            ref="@u1",
            name="保存",
            control_type="Button",
            bounds={"x": 80, "y": 40, "w": 60, "h": 28},
            rel_x=110,
            rel_y=54,
            source="ocr",
            confidence=0.80,
            parent_path="Window/Toolbar",
        ),
        UIElement(
            element_id="u2",
            ref="@u2",
            name="保存",
            control_type="Button",
            automation_id="btnSaveDialog",
            bounds={"x": 700, "y": 560, "w": 80, "h": 32},
            rel_x=740,
            rel_y=576,
            source="uia+ocr",
            confidence=0.95,
            parent_path="Window/FooterDialog",
        ),
        UIElement(
            element_id="u3",
            ref="@u3",
            name="取消",
            control_type="Button",
            bounds={"x": 600, "y": 560, "w": 80, "h": 32},
            rel_x=640,
            rel_y=576,
            source="uia",
            confidence=0.92,
            parent_path="Window/FooterDialog",
        ),
    ]

    # Disambiguate two "保存" buttons via near_text="取消" & parent_hint="FooterDialog"
    target = TargetSpec(text="保存", role="Button", near_text="取消", parent_hint="FooterDialog")
    res = score_candidates(elements, target, window_id=4242, window_title="Demo Editor")
    assert res.status == "RESOLVED"
    assert res.chosen is not None
    assert res.chosen.element_id == "u2"
    assert res.confidence >= 0.75


def test_scoring_stops_on_ambiguous_and_low_confidence_targets() -> None:
    identical = [
        UIElement(
            element_id="btn_a",
            name="确认",
            control_type="Button",
            bounds={"x": 100, "y": 200, "w": 80, "h": 30},
            rel_x=140,
            rel_y=215,
            source="uia",
            confidence=0.9,
        ),
        UIElement(
            element_id="btn_b",
            name="确认",
            control_type="Button",
            bounds={"x": 300, "y": 200, "w": 80, "h": 30},
            rel_x=340,
            rel_y=215,
            source="uia",
            confidence=0.9,
        ),
    ]
    amb_res = score_candidates(identical, TargetSpec(text="确认", role="Button"))
    assert amb_res.status == "AMBIGUOUS"
    assert amb_res.needs_confirmation is True
    assert len(amb_res.candidates) == 2

    # Explicit index disambiguates cleanly
    idx_res = score_candidates(identical, TargetSpec(text="确认", role="Button", index=1))
    assert idx_res.status == "RESOLVED"
    assert idx_res.chosen is not None
    assert idx_res.chosen.element_id == "btn_b"

    # Disabled & offscreen target drops confidence -> LOW_CONFIDENCE
    weak = [
        UIElement(
            element_id="disabled_btn",
            name="导出报表",
            control_type="Button",
            bounds={"x": 10, "y": 10, "w": 50, "h": 20},
            rel_x=35,
            rel_y=20,
            source="ocr",
            confidence=0.6,
            enabled=False,
            offscreen=True,
        )
    ]
    low_res = score_candidates(weak, TargetSpec(text="导出", role="Button", min_confidence=0.65))
    assert low_res.status == "LOW_CONFIDENCE"
    assert low_res.needs_confirmation is True


def test_resolver_tier2_roi_ocr_and_tier3_budgeted_vision_fallback(
    tmp_path: Path, monkeypatch: Any
) -> None:
    runtime = _make_runtime(tmp_path)
    win = _fake_win()
    gui_snapshot.clear_gui_snapshot_cache()

    monkeypatch.setattr(GuiGuard, "verify_window_allowed", lambda self, hwnd: win)
    monkeypatch.setattr(GuiGuard, "list_allowed_windows", lambda self, include_untitled=False: [win])

    calls: list[dict[str, Any]] = []

    def _fake_snapshot(**kwargs: Any) -> dict[str, Any]:
        calls.append({"region": kwargs.get("region"), "ocr_upscale": kwargs.get("ocr_upscale")})
        # Tier 1 misses; Tier 2 ROI upscaled OCR finds the small icon text
        if kwargs.get("region") and float(kwargs.get("ocr_upscale") or 0.0) >= 2.0:
            return {
                "elements": [
                    {
                        "ref": "@u10",
                        "text": "提交审核",
                        "role": "OCRText",
                        "source": "ocr",
                        "bbox": {"x": 760, "y": 600, "w": 90, "h": 28},
                        "rel_x": 805,
                        "rel_y": 614,
                        "confidence": 0.90,
                    }
                ],
                "uia_count": 0,
                "ocr_count": 1,
            }
        return {"elements": [], "uia_count": 0, "ocr_count": 0}

    resolver = GuiResolver(runtime, build_snapshot_fn=_fake_snapshot)
    ctx = AgentTaskContext(task_id="t-roi", goal="click submit", budget=ExecutionBudget(max_vision_calls=1))

    res = resolver.resolve(
        TargetSpec(window_id=win.hwnd, text="提交审核", region="bottom_right", allow_vision_fallback=False),
        context=ctx,
    )
    assert res.status == "RESOLVED"
    assert res.chosen is not None
    assert res.chosen.abs_x == win.left + 805
    assert res.chosen.abs_y == win.top + 614
    assert any(c["ocr_upscale"] and c["ocr_upscale"] >= 2.0 for c in calls)

    # Now test Tier 3 Vision Bridge fallback + budget cap
    vision_calls = {"count": 0}

    def _always_empty_snap(**kwargs: Any) -> dict[str, Any]:
        return {"elements": [], "uia_count": 0, "ocr_count": 0}

    def _fake_grab(w: WindowInfo, prefer_background: bool = True) -> tuple[Any, str, bool]:
        return Image.new("RGB", (w.width, w.height), (240, 240, 240)), "mock", True

    def _fake_vision(img_bytes: bytes, mime: str, prompt: str) -> dict[str, Any]:
        vision_calls["count"] += 1
        return {
            "answer": '{"found": true, "x": 500, "y": 350, "w": 60, "h": 30, "confidence": 0.84, "label": "GearIcon"}'
        }

    monkeypatch.setattr(image_utils, "resolve_vision_bridge_config", lambda: {"api_key": "test-key"})
    vis_resolver = GuiResolver(
        runtime,
        build_snapshot_fn=_always_empty_snap,
        grab_window_fn=_fake_grab,
        vision_analyze_fn=_fake_vision,
    )

    vres1 = vis_resolver.resolve(
        TargetSpec(window_id=win.hwnd, text="GearIcon", allow_vision_fallback=True),
        context=ctx,
    )
    assert vres1.status == "RESOLVED"
    assert vres1.chosen is not None
    assert vres1.chosen.source == "vision"
    assert vision_calls["count"] == 1
    assert ctx.vision_calls == 1

    # Second vision call must be blocked by max_vision_calls=1 budget
    vres2 = vis_resolver.resolve(
        TargetSpec(window_id=win.hwnd, text="AnotherIcon", allow_vision_fallback=True),
        context=ctx,
    )
    assert vres2.status == "NOT_FOUND"
    assert vision_calls["count"] == 1
