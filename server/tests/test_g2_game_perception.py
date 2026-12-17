"""G2 tests: FrameDiff, pure-Pillow TemplateMatcher, ColorRegionDetector, CentroidTracker, and budgeted Vision."""

from __future__ import annotations

from PIL import Image, ImageDraw

from nekopilot.modules.game.capture.models import CapturedFrame
from nekopilot.modules.game.perception import (
    CentroidTracker,
    ColorRegionDetector,
    ColorTargetSpec,
    FrameDiffDetector,
    GameOcrDetector,
    GamePerceptionPipeline,
    OnnxObjectDetector,
    TemplateMatcher,
    VisionBridgeAnalyzer,
)


def _draw_scene(target_x: int, target_y: int) -> tuple[Image.Image, Image.Image]:
    img = Image.new("RGB", (320, 180), (25, 30, 40))
    draw = ImageDraw.Draw(img)
    # Draw a distinctive patterned marker so NCC template matching has strong texture
    draw.rectangle([target_x, target_y, target_x + 36, target_y + 28], fill=(230, 50, 50), outline=(255, 255, 255), width=2)
    draw.line([target_x + 4, target_y + 4, target_x + 32, target_y + 24], fill=(255, 240, 80), width=3)
    draw.line([target_x + 32, target_y + 4, target_x + 4, target_y + 24], fill=(40, 220, 255), width=3)

    tpl = img.crop((target_x, target_y, target_x + 37, target_y + 29))
    return img, tpl


def test_g2_frame_diff_color_and_template_detection() -> None:
    img1, tpl = _draw_scene(60, 50)
    img2, _ = _draw_scene(180, 90)

    diff = FrameDiffDetector()
    r1, b1 = diff.compute(img1)
    assert r1 == 0.0 and b1 is None

    r2, b2 = diff.compute(img2)
    assert r2 > 0.01
    assert b2 is not None

    # Color detector finds the red marker accurately
    cd = ColorRegionDetector()
    cdets = cd.detect(
        img2,
        [ColorTargetSpec(label="red_target", rgb=(230, 50, 50), tolerance=25, min_pixels=40)],
    )
    assert len(cdets) == 1
    assert abs(cdets[0].center[0] - (180 + 18)) <= 6
    assert abs(cdets[0].center[1] - (90 + 14)) <= 6

    # Pure-Pillow NCC (or OpenCV if installed) finds template accurately
    tm = TemplateMatcher()
    tdet = tm.match(img2, tpl, label="marker", threshold=0.75)
    assert tdet is not None
    assert tdet.confidence >= 0.80
    assert abs(tdet.bbox[0] - 180) <= 6
    assert abs(tdet.bbox[1] - 90) <= 6


def test_g2_centroid_tracker_preserves_track_id_across_frames_and_pipeline_budget(monkeypatch) -> None:
    img1, tpl = _draw_scene(100, 70)
    img2, _ = _draw_scene(115, 76)  # Moved slightly -> same track_id!

    ocr_det = GameOcrDetector(
        ocr_fn=lambda img, language="": {
            "lines": [{"text": "Start Game", "bbox": {"x": 120, "y": 140, "w": 80, "h": 20}}]
        }
    )
    vision_calls = {"n": 0}

    def _fake_vision(raw: bytes, mime: str, prompt: str) -> dict:
        vision_calls["n"] += 1
        return {"answer": "Main menu with Start button"}

    from nekopilot.modules import image_utils

    monkeypatch.setattr(image_utils, "resolve_vision_bridge_config", lambda: {"api_key": "k-test"})

    pipeline = GamePerceptionPipeline(
        ocr_detector=ocr_det,
        vision_analyzer=VisionBridgeAnalyzer(max_calls=1, min_interval_sec=0.0, analyze_fn=_fake_vision),
        tracker=CentroidTracker(max_distance_px=80.0, max_missed_frames=2),
    )

    f1 = CapturedFrame(frame_id=1, timestamp=1.0, window_id=10, width=320, height=180, capture_ms=1.0, backend="replay", image=img1)
    f2 = CapturedFrame(frame_id=2, timestamp=2.0, window_id=10, width=320, height=180, capture_ms=1.0, backend="replay", image=img2)

    a1 = pipeline.analyze(f1, include_ocr=True, templates=[{"label": "marker", "image": tpl}], use_vision=True)
    a2 = pipeline.analyze(f2, include_ocr=True, templates=[{"label": "marker", "image": tpl}], use_vision=True)

    m1 = next(d for d in a1.detections if d.label == "marker")
    m2 = next(d for d in a2.detections if d.label == "marker")
    assert m1.track_id == m2.track_id
    assert a1.vision_summary == "Main menu with Start button"
    assert a2.vision_summary == ""  # Vision budget=1 enforced!
    assert vision_calls["n"] == 1

    # Optional ONNX detector degrades cleanly when absent
    onnx = OnnxObjectDetector()
    if not OnnxObjectDetector.is_available():
        assert onnx.load() is False
        assert onnx.detect(img1) == []
