"""Game Automation G2 Perception & Tracking package."""

from nekopilot.modules.game.perception.detectors import (
    ColorRegionDetector,
    FrameDiffDetector,
    GameOcrDetector,
    OnnxObjectDetector,
    TemplateMatcher,
    VisionBridgeAnalyzer,
    available_perception_backends,
)
from nekopilot.modules.game.perception.models import (
    ColorTargetSpec,
    Detection,
    DetectionSource,
    FrameAnalysis,
    TemplateTargetSpec,
)
from nekopilot.modules.game.perception.pipeline import GamePerceptionPipeline
from nekopilot.modules.game.perception.tracker import CentroidTracker

__all__ = [
    "CentroidTracker",
    "ColorRegionDetector",
    "ColorTargetSpec",
    "Detection",
    "DetectionSource",
    "FrameAnalysis",
    "FrameDiffDetector",
    "GameOcrDetector",
    "GamePerceptionPipeline",
    "OnnxObjectDetector",
    "TemplateMatcher",
    "TemplateTargetSpec",
    "VisionBridgeAnalyzer",
    "available_perception_backends",
]
