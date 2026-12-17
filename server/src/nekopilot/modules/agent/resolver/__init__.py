"""GUI Resolver package for dynamic UIA/OCR/Vision target localization (M1.2)."""

from nekopilot.modules.agent.resolver.models import (
    ElementSource,
    ResolveCandidate,
    ResolveResult,
    ResolveStatus,
    UIElement,
)
from nekopilot.modules.agent.resolver.resolver import GuiResolver
from nekopilot.modules.agent.resolver.scoring import score_candidates

__all__ = [
    "ElementSource",
    "GuiResolver",
    "ResolveCandidate",
    "ResolveResult",
    "ResolveStatus",
    "UIElement",
    "score_candidates",
]
