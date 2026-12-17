"""Candidate scoring, contextual disambiguation, and ambiguity detection for GUI Resolver (M1.2)."""

from __future__ import annotations

import math
import re
from difflib import SequenceMatcher
from typing import Any

from nekopilot.modules.agent.planner.models import TargetSpec
from nekopilot.modules.agent.resolver.models import ResolveCandidate, ResolveResult, UIElement

_NORM_RE = re.compile(r"[\s_\-:：·•()（）\[\]【】\"'“”‘’]+")

_CLICK_PREFERRED_ROLES: frozenset[str] = frozenset(
    {"button", "menuitem", "tabitem", "hyperlink", "listitem", "treeitem", "checkbox", "radiobutton", "splitbutton"}
)
_TYPE_PREFERRED_ROLES: frozenset[str] = frozenset({"edit", "combobox", "document"})


def _norm_text(s: str) -> str:
    return _NORM_RE.sub("", (s or "").strip().lower())


def _distance(a: UIElement, b: UIElement) -> float:
    return math.hypot(a.rel_x - b.rel_x, a.rel_y - b.rel_y)


def _point_in_box(px: int, py: int, box: dict[str, int]) -> bool:
    return (
        box["x"] <= px <= box["x"] + box["w"]
        and box["y"] <= py <= box["y"] + box["h"]
    )


def score_candidates(
    elements: list[UIElement],
    target: TargetSpec,
    *,
    action_kind: str = "click",
    region_box: dict[str, int] | None = None,
    min_confidence: float | None = None,
    ambiguity_margin: float = 0.08,
    window_id: int = 0,
    window_title: str = "",
    process_name: str = "",
    used_sources: list[str] | None = None,
    snapshot_age_ms: float = 0.0,
) -> ResolveResult:
    """Rank candidate UIElements against TargetSpec and guard against low-confidence or ambiguous clicks."""
    eff_min = float(min_confidence if min_confidence is not None else target.min_confidence)
    q_text = (target.text or "").strip()
    q_low = q_text.lower()
    q_norm = _norm_text(q_text)
    q_role = (target.role or "").strip().lower()
    q_aid = (target.automation_id or "").strip().lower()
    q_parent = (target.parent_hint or "").strip().lower()
    q_near = (target.near_text or "").strip().lower()
    q_ref = (target.fallback_ref or "").strip().lower()
    if q_ref and not q_ref.startswith("@"):
        q_ref = "@" + q_ref

    # Collect spatial anchor elements if near_text is provided for contextual disambiguation
    near_anchors: list[UIElement] = []
    if q_near:
        for el in elements:
            if q_near in (el.name or "").lower() or q_near in (el.automation_id or "").lower():
                near_anchors.append(el)

    scored: list[ResolveCandidate] = []
    for el in elements:
        score = 0.0
        reasons: list[str] = []
        matched_primary = False

        el_name = (el.name or "").strip()
        el_low = el_name.lower()
        el_norm = _norm_text(el_name)
        el_role = (el.control_type or "").strip().lower()
        el_aid = (el.automation_id or "").strip().lower()
        el_ref = (el.ref or "").strip().lower()

        # 1. Explicit ref match
        if q_ref and el_ref == q_ref:
            score += 0.72
            matched_primary = True
            reasons.append(f"exact_ref:{el_ref}")

        # 2. Automation ID match (highest structural precision)
        if q_aid:
            if el_aid == q_aid:
                score += 0.62
                matched_primary = True
                reasons.append("exact_automation_id")
            elif q_aid in el_aid and el_aid:
                score += 0.34
                matched_primary = True
                reasons.append("substr_automation_id")

        # 3. Semantic text match
        if q_text:
            if el_low == q_low:
                score += 0.58
                matched_primary = True
                reasons.append("exact_text")
            elif q_norm and el_norm == q_norm:
                score += 0.52
                matched_primary = True
                reasons.append("normalized_exact_text")
            elif el_low.startswith(q_low) and el_low:
                score += 0.42
                matched_primary = True
                reasons.append("prefix_text")
            elif q_low in el_low and el_low:
                ratio = len(q_low) / float(max(1, len(el_low)))
                score += 0.30 + min(0.12, ratio * 0.14)
                matched_primary = True
                reasons.append("substr_text")
            elif el_low and len(q_low) >= 2:
                sim = SequenceMatcher(None, q_low, el_low).ratio()
                if sim >= 0.68:
                    score += round(sim * 0.34, 3)
                    matched_primary = True
                    reasons.append(f"fuzzy_text:{sim:.2f}")

        # 4. Control role / type matching (only acts as primary match when no text/aid/ref selector is given)
        role_can_be_primary = not (q_text or q_aid or q_ref)
        if q_role:
            if el_role == q_role:
                if matched_primary:
                    score += 0.22
                    reasons.append(f"exact_role:{el.control_type}")
                elif role_can_be_primary:
                    score += 0.56
                    matched_primary = True
                    reasons.append(f"exact_role:{el.control_type}")
            elif q_role in el_role:
                if matched_primary:
                    score += 0.12
                    reasons.append(f"partial_role:{el.control_type}")
                elif role_can_be_primary:
                    score += 0.32
                    matched_primary = True
                    reasons.append(f"partial_role:{el.control_type}")
            elif matched_primary:
                score -= 0.08
                reasons.append("role_mismatch")
        else:
            if action_kind == "type_text" and el_role in _TYPE_PREFERRED_ROLES:
                score += 0.14
                reasons.append("editable_role_bonus")
            elif action_kind in ("click", "double_click", "right_click") and el_role in _CLICK_PREFERRED_ROLES:
                score += 0.09
                reasons.append("interactive_role_bonus")

        if not matched_primary:
            continue

        # 5. Source reliability weighting (UIA > OCR > Vision)
        if el.source == "uia+ocr":
            score += 0.14
            reasons.append("src:uia+ocr")
        elif el.source == "uia":
            score += 0.11
            reasons.append("src:uia")
        elif el.source == "ocr":
            score += 0.06
            reasons.append("src:ocr")
        elif el.source == "vision":
            score += round(0.05 + el.confidence * 0.15, 3)
            reasons.append(f"src:vision({el.confidence:.2f})")

        # 6. Contextual disambiguation: parent hierarchy, proximity to near_text, and ROI region
        if q_parent:
            if q_parent in (el.parent_path or "").lower():
                score += 0.18
                reasons.append("parent_match")
            else:
                score -= 0.10
                reasons.append("parent_miss")

        if near_anchors:
            other_anchors = [a for a in near_anchors if a is not el]
            if other_anchors:
                best_dist = min(_distance(el, a) for a in other_anchors)
                if best_dist <= 260.0:
                    bonus = round(0.22 * (1.0 - best_dist / 260.0), 3)
                    score += bonus
                    reasons.append(f"near_anchor:{int(best_dist)}px")
                else:
                    score -= 0.06

        if region_box is not None:
            if _point_in_box(el.rel_x, el.rel_y, region_box):
                score += 0.12
                reasons.append("in_region")
            else:
                score -= 0.25
                reasons.append("outside_region")

        # 7. Availability & visibility checks (prevent clicking disabled/offscreen controls)
        if not el.enabled:
            score -= 0.45
            reasons.append("disabled")
        if not el.visible or el.offscreen:
            score -= 0.45
            reasons.append("not_visible_or_offscreen")

        final_score = round(max(0.0, min(1.0, score)), 4)
        scored.append(ResolveCandidate(element=el, score=final_score, reasons=reasons))

    if not scored:
        return ResolveResult(
            status="NOT_FOUND",
            window_id=window_id,
            window_title=window_title,
            process_name=process_name,
            candidates=[],
            used_sources=list(used_sources or []),
            snapshot_age_ms=snapshot_age_ms,
            reason=f"No UI element matched target (text={q_text!r}, role={q_role!r}, automation_id={q_aid!r}).",
        )

    scored.sort(key=lambda c: (-c.score, c.element.rel_y // 14, c.element.rel_x))
    top_candidates = scored[:8]

    # Explicit index disambiguation when caller specifies e.g. index=0 or index=1 among matched controls
    if target.index is not None:
        if 0 <= target.index < len(scored):
            picked = scored[target.index]
            if picked.score < eff_min:
                return ResolveResult(
                    status="LOW_CONFIDENCE",
                    window_id=window_id,
                    window_title=window_title,
                    process_name=process_name,
                    chosen=picked.element,
                    confidence=picked.score,
                    candidates=top_candidates,
                    used_sources=list(used_sources or []),
                    snapshot_age_ms=snapshot_age_ms,
                    reason=f"Indexed candidate #{target.index} confidence {picked.score:.2f} < threshold {eff_min:.2f}.",
                    needs_confirmation=True,
                )
            return ResolveResult(
                status="RESOLVED",
                window_id=window_id,
                window_title=window_title,
                process_name=process_name,
                chosen=picked.element,
                confidence=picked.score,
                candidates=top_candidates,
                used_sources=list(used_sources or []),
                snapshot_age_ms=snapshot_age_ms,
                reason=f"Resolved indexed candidate #{target.index} with confidence {picked.score:.2f}.",
            )
        return ResolveResult(
            status="NOT_FOUND",
            window_id=window_id,
            window_title=window_title,
            process_name=process_name,
            candidates=top_candidates,
            used_sources=list(used_sources or []),
            snapshot_age_ms=snapshot_age_ms,
            reason=f"Requested candidate index={target.index}, but only {len(scored)} matches were found.",
        )

    top1 = scored[0]
    if not top1.element.enabled or not top1.element.visible or top1.element.offscreen:
        return ResolveResult(
            status="LOW_CONFIDENCE",
            window_id=window_id,
            window_title=window_title,
            process_name=process_name,
            chosen=top1.element,
            confidence=top1.score,
            candidates=top_candidates,
            used_sources=list(used_sources or []),
            snapshot_age_ms=snapshot_age_ms,
            reason=f"Best match '{top1.element.name}' is disabled or not visible/offscreen.",
            needs_confirmation=True,
        )

    if top1.score < eff_min:
        return ResolveResult(
            status="LOW_CONFIDENCE",
            window_id=window_id,
            window_title=window_title,
            process_name=process_name,
            chosen=top1.element,
            confidence=top1.score,
            candidates=top_candidates,
            used_sources=list(used_sources or []),
            snapshot_age_ms=snapshot_age_ms,
            reason=f"Top match '{top1.element.name}' confidence {top1.score:.2f} is below minimum {eff_min:.2f}.",
            needs_confirmation=True,
        )

    if len(scored) >= 2:
        top2 = scored[1]
        gap = top1.score - top2.score
        spatial_sep = _distance(top1.element, top2.element)
        if gap < ambiguity_margin and spatial_sep > 24.0:
            return ResolveResult(
                status="AMBIGUOUS",
                window_id=window_id,
                window_title=window_title,
                process_name=process_name,
                chosen=None,
                confidence=top1.score,
                candidates=top_candidates,
                used_sources=list(used_sources or []),
                snapshot_age_ms=snapshot_age_ms,
                reason=(
                    f"Ambiguous target: '{top1.element.name}' ({top1.score:.2f} at {top1.element.rel_x},{top1.element.rel_y}) "
                    f"vs '{top2.element.name}' ({top2.score:.2f} at {top2.element.rel_x},{top2.element.rel_y}). "
                    "Add parent_hint, near_text, region, or index to disambiguate."
                ),
                needs_confirmation=True,
            )

    return ResolveResult(
        status="RESOLVED",
        window_id=window_id,
        window_title=window_title,
        process_name=process_name,
        chosen=top1.element,
        confidence=top1.score,
        candidates=top_candidates,
        used_sources=list(used_sources or []),
        snapshot_age_ms=snapshot_age_ms,
        reason=f"Resolved '{top1.element.name or top1.element.control_type}' via {top1.element.source} ({top1.score:.2f}).",
    )
