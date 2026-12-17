"""Composite GamePerceptionPipeline orchestrating local CV, OCR, Tracking, and budgeted Vision (G2)."""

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
from nekopilot.modules.game.perception.models import ColorTargetSpec, Detection, FrameAnalysis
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
        tracker: CentroidTracker | None = None,
    ) -> None:
        self.diff_detector = diff_detector or FrameDiffDetector()
        self.color_detector = color_detector or ColorRegionDetector()
        self.template_matcher = template_matcher or TemplateMatcher()
        self.ocr_detector = ocr_detector or GameOcrDetector()
        self.onnx_detector = onnx_detector
        self.vision_analyzer = vision_analyzer or VisionBridgeAnalyzer(max_calls=3)
        self.tracker = tracker or CentroidTracker()

    def reset(self) -> None:
        self.diff_detector.reset()
        self.tracker.reset()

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
    ) -> FrameAnalysis:
        """Analyze a CapturedFrame across enabled local/OCR/template/color/vision stages.

        Each item in `templates` supports:
          {"label": str, "image": PIL.Image, "threshold": float (default 0.78), "roi": tuple|None}
        """
        t0 = time.monotonic()
        img: Image.Image = frame.image
        ts = frame.timestamp or time.time()
        used: list[str] = ["diff"]
        detections: list[Detection] = []
        ocr_lines: list[dict[str, Any]] = []
        vision_summary = ""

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

        # 6. Optional budgeted Vision Bridge
        if use_vision and self.vision_analyzer.can_call():
            prompt = vision_prompt.strip() or (
                "Summarize the current game screen state (menu/loading/in_game/dialog/paused), "
                "notable HUD elements, and actionable buttons concisely."
            )
            vision_summary = self.vision_analyzer.analyze(img, prompt)
            if vision_summary:
                used.append("vision")

        # 7. Multi-frame tracking
        tracked = self.tracker.update(detections)

        return FrameAnalysis(
            frame_id=frame.frame_id,
            window_id=frame.window_id,
            timestamp=ts,
            width=frame.width,
            height=frame.height,
            motion_ratio=motion_ratio,
            changed_bbox=changed_bbox,
            detections=tracked,
            ocr_lines=ocr_lines,
            vision_summary=vision_summary,
            elapsed_ms=round((time.monotonic() - t0) * 1000.0, 2),
            backends_used=used,
        )
