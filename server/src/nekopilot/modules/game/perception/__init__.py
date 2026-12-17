"""Game Automation G2/G2.1/G2.2 Perception, Scene Analysis, & Tracking package."""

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
    VisionAnalysisResult,
    VisionCallStatus,
)
from nekopilot.modules.game.perception.pipeline import GamePerceptionPipeline
from nekopilot.modules.game.perception.scene import (
    DEFAULT_GAME_SCENE_PROMPT,
    GameSceneAnalyzer,
)
from nekopilot.modules.game.perception.tracker import CentroidTracker

__all__ = [
    "CentroidTracker",
    "ColorRegionDetector",
    "ColorTargetSpec",
    "DEFAULT_GAME_SCENE_PROMPT",
    "Detection",
    "DetectionSource",
    "FrameAnalysis",
    "FrameDiffDetector",
    "GameOcrDetector",
    "GamePerceptionPipeline",
    "GameSceneAnalyzer",
    "OnnxObjectDetector",
    "TemplateMatcher",
    "TemplateTargetSpec",
    "VisionAnalysisResult",
    "VisionBridgeAnalyzer",
    "VisionCallStatus",
    "available_perception_backends",
]
