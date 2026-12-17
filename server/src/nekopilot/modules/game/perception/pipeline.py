"""Composite GamePerceptionPipeline orchestrating local CV, OCR, Scene/HUD, Tracking, and budgeted Vision (G2/G2.1/G2.2)."""

from __future__ import annotations

import time
from typing import Any

from PIL import Image

from nekopilot.modules.game.capture.models import CapturedFrame
from nekopilot.modules.game.perception.detectors import (
    ColorRegionDetector,
    FrameDiffDetector,
    GameOcrDetector,
    OnnxObjectDetector,
    TemplateMatcher,
    VisionBridgeAnalyzer,
)
from nekopilot.modules.game.perception.models import (
    ColorTargetSpec,
    Detection,
    FrameAnalysis,
    VisionAnalysisResult,
)
from nekopilot.modules.game.perception.scene import (
    DEFAULT_GAME_SCENE_PROMPT,
    GameSceneAnalyzer,
)
from nekopilot.modules.game.perception.tracker import CentroidTracker


class GamePerceptionPipeline:
    """Runs configured visual detectors on a CapturedFrame and updates multi-frame object tracks."""

    def __init__(
        self,
        *,
        diff_detector: FrameDiffDetector | None = None,
        color_detector: ColorRegionDetector | None = None,
        template_matcher: TemplateMatcher | None = None,
        ocr_detector: GameOcrDetector | None = None,
        onnx_detector: OnnxObjectDetector | None = None,
        vision_analyzer: VisionBridgeAnalyzer | None = None,
        scene_analyzer: GameSceneAnalyzer | None = None,
        tracker: CentroidTracker | None = None,
    ) -> None:
        self.diff_detector = diff_detector or FrameDiffDetector()
        self.color_detector = color_detector or ColorRegionDetector()
        self.template_matcher = template_matcher or TemplateMatcher()
        self.ocr_detector = ocr_detector or GameOcrDetector()
        self.onnx_detector = onnx_detector
        self.vision_analyzer = vision_analyzer or VisionBridgeAnalyzer(max_calls=5, min_interval_sec=1.5)
        self.scene_analyzer = scene_analyzer or GameSceneAnalyzer()
        self.tracker = tracker or CentroidTracker()

    def reset(self, *, reset_vision_budget: bool = True) -> None:
        """Reset per-task perception state (frame diff, tracker, and by default task-scoped Vision budget/cache)."""
        self.diff_detector.reset()
        self.tracker.reset()
        if reset_vision_budget:
            self.vision_analyzer.reset_budget()

    def analyze(
        self,
        frame: CapturedFrame,
        *,
        include_ocr: bool = True,
        ocr_language: str = "",
        color_targets: list[ColorTargetSpec] | None = None,
        templates: list[dict[str, Any]] | None = None,
        use_vision: bool = False,
        vision_prompt: str = "",
        force_vision: bool = False,
    ) -> FrameAnalysis:
        """Analyze a CapturedFrame across enabled local/OCR/template/color/scene/vision stages."""
        t0 = time.monotonic()
        img: Image.Image | None = frame.image
        ts = frame.timestamp or time.time()

        # 0. Frame validity guard: never feed minimized/tiny/invalid frames into Vision, OCR, or Game State!
        invalid_reason = ""
        if not frame.valid or getattr(frame, "frame_kind", "normal") == "invalid":
            invalid_reason = frame.invalid_reason or "frame_marked_invalid"
        elif img is None:
            invalid_reason = "empty_image"
        elif int(frame.width or 0) < 160 or int(frame.height or 0) < 90:
            invalid_reason = f"frame_too_small({frame.width}x{frame.height})"

        if invalid_reason:
            return FrameAnalysis(
                frame_id=frame.frame_id,
                backend_frame_id=int(getattr(frame, "backend_frame_id", 0) or 0),
                window_id=frame.window_id,
                timestamp=ts,
                width=int(frame.width or 0),
                height=int(frame.height or 0),
                frame_valid=False,
                frame_kind="invalid",
                frame_invalid_reason=invalid_reason,
                motion_ratio=0.0,
                changed_bbox=None,
                detections=[],
                ocr_lines=[],
                vision_summary="",
                vision_result=None,
                scene_elements={
                    "scene_type": "unknown",
                    "frame_valid": False,
                    "frame_kind": "invalid",
                    "invalid_reason": invalid_reason,
                    "hud": {},
                    "hud_keys": [],
                    "hud_count": 0,
                },
                elapsed_ms=round((time.monotonic() - t0) * 1000.0, 2),
                backends_used=["invalid_frame_guard"],
            )

        assert img is not None
        # 0.5 Transition frame guard: legitimate full-black loading/scene-fade frames (valid geometry)
        # do NOT crash capture or spend Vision quota, and are cleanly classified as transition frames.
        is_black_transition = getattr(frame, "frame_kind", "normal") == "black_transition"
        if not is_black_transition:
            try:
                extrema = img.convert("RGB").getextrema()
                if all(hi <= 4 for _, hi in extrema):
                    is_black_transition = True
            except Exception:
                pass
        if is_black_transition:
            return FrameAnalysis(
                frame_id=frame.frame_id,
                backend_frame_id=int(getattr(frame, "backend_frame_id", 0) or 0),
                window_id=frame.window_id,
                timestamp=ts,
                width=int(frame.width or img.width),
                height=int(frame.height or img.height),
                frame_valid=True,
                frame_kind="black_transition",
                frame_invalid_reason="",
                motion_ratio=0.0,
                changed_bbox=None,
                detections=[],
                ocr_lines=[],
                vision_summary="",
                vision_result=None,
                scene_elements={
                    "scene_type": "loading",
                    "frame_valid": True,
                    "frame_kind": "black_transition",
                    "transition_black": True,
                    "hud": {},
                    "hud_keys": [],
                    "hud_count": 0,
                },
                elapsed_ms=round((time.monotonic() - t0) * 1000.0, 2),
                backends_used=["transition_frame_guard"],
            )
        used: list[str] = ["diff"]
        detections: list[Detection] = []
        ocr_lines: list[dict[str, Any]] = []
        vision_summary = ""
        vision_result: VisionAnalysisResult | None = None

        # 1. Inter-frame diff
        motion_ratio, changed_bbox = self.diff_detector.compute(img)

        # 2. Color region targets
        if color_targets:
            used.append("color")
            detections.extend(self.color_detector.detect(img, color_targets, timestamp=ts))

        # 3. Template matching targets
        if templates:
            used.append("template")
            for tpl in templates:
                tpl_img = tpl.get("image")
                lbl = str(tpl.get("label") or "template").strip()
                if tpl_img is None or not lbl:
                    continue
                det = self.template_matcher.match(
                    img,
                    tpl_img,
                    label=lbl,
                    threshold=float(tpl.get("threshold", 0.78)),
                    roi=tpl.get("roi"),
                    timestamp=ts,
                )
                if det is not None:
                    detections.append(det)

        # 4. Local WinRT OCR
        if include_ocr:
            used.append("ocr")
            ocr_lines, ocr_dets = self.ocr_detector.detect(img, language=ocr_language, timestamp=ts)
            detections.extend(ocr_dets)

        # 5. Optional ONNX detector
        if self.onnx_detector is not None:
            onnx_dets = self.onnx_detector.detect(img)
            if onnx_dets:
                used.append("onnx")
                detections.extend(onnx_dets)

        # 6. Budgeted & error-safe Vision Bridge (G2.1)
        if use_vision:
            prompt = vision_prompt.strip() or DEFAULT_GAME_SCENE_PROMPT
            vision_result = self.vision_analyzer.analyze_detailed(
                img,
                prompt,
                force=force_vision,
                window_id=frame.window_id,
                frame_id=frame.frame_id,
                backend_frame_id=int(getattr(frame, "backend_frame_id", 0) or 0),
                frame_timestamp=ts,
                motion_ratio=motion_ratio,
            )
            if vision_result.text:
                vision_summary = vision_result.text
            if vision_result.ok:
                used.append("vision")
            elif vision_result.cached and vision_result.text:
                used.append("vision_cached")

        # 7. Structured Scene & HUD Perception (G2.2)
        local_scene, local_scene_dets = self.scene_analyzer.analyze_local_hud(
            img, ocr_lines, timestamp=ts
        )
        vision_scene, vision_scene_dets = self.scene_analyzer.analyze_vision_output(
            vision_result, width=frame.width, height=frame.height, timestamp=ts
        )
        scene_elements, scene_dets = self.scene_analyzer.merge(
            local_scene, local_scene_dets, vision_scene, vision_scene_dets
        )
        if vision_result is not None and vision_scene:
            vision_result = vision_result.model_copy(update={"structured": vision_scene})
        if scene_dets or scene_elements.get("hud_count"):
            used.append("scene")
            detections.extend(scene_dets)

        # 8. Multi-frame tracking across visual + HUD + OCR detections
        tracked = self.tracker.update(detections)

        return FrameAnalysis(
            frame_id=frame.frame_id,
            backend_frame_id=int(getattr(frame, "backend_frame_id", 0) or 0),
            window_id=frame.window_id,
            timestamp=ts,
            width=frame.width,
            height=frame.height,
            motion_ratio=motion_ratio,
            changed_bbox=changed_bbox,
            detections=tracked,
            ocr_lines=ocr_lines,
            vision_summary=vision_summary,
            vision_result=vision_result,
            scene_elements=scene_elements,
            elapsed_ms=round((time.monotonic() - t0) * 1000.0, 2),
            backends_used=used,
        )
