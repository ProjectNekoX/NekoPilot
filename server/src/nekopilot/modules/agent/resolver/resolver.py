"""Multi-tier GUI Resolver: UIA -> OCR -> ROI OCR -> Vision Bridge + Coordinate Adapter (M1.2)."""

from __future__ import annotations

import json
import re
import time
from typing import Any, Callable

from nekopilot.modules import gui_capture, gui_snapshot, image_utils
from nekopilot.modules.agent.context import AgentTaskContext
from nekopilot.modules.agent.planner.models import TargetSpec
from nekopilot.modules.agent.resolver.models import ResolveCandidate, ResolveResult, UIElement
from nekopilot.modules.agent.resolver.scoring import score_candidates
from nekopilot.security.gui_guard import GuiGuard, WindowInfo

_JSON_BLOCK_RE = re.compile(r"\{[\s\S]*\}")


class GuiResolver:
    """Dynamically resolves semantic TargetSpecs against live desktop windows with scoring & disambiguation."""

    def __init__(
        self,
        runtime: Any,
        *,
        snapshot_ttl_sec: float = 5.0,
        build_snapshot_fn: Callable[..., dict[str, Any]] | None = None,
        vision_analyze_fn: Callable[..., dict[str, Any]] | None = None,
        grab_window_fn: Callable[..., Any] | None = None,
    ) -> None:
        self.runtime = runtime
        self.snapshot_ttl_sec = max(0.5, float(snapshot_ttl_sec))
        self._build_snapshot = build_snapshot_fn or gui_snapshot.build_gui_snapshot
        self._vision_analyze = vision_analyze_fn or image_utils.analyze_image_via_vision_bridge
        self._grab_window = grab_window_fn or gui_capture._grab_window_pil

    def resolve_window(
        self,
        target: TargetSpec | None,
        context: AgentTaskContext | None = None,
    ) -> WindowInfo | None:
        guard = GuiGuard(self.runtime.config)
        wid = (target.window_id if target and target.window_id else 0) or (
            context.active_window_id if context else 0
        )
        target_wq = (target.window_query if target else "").strip()
        context_wq = (
            (context.active_window_title if context else "")
            or (context.active_process_name if context else "")
        ).strip()

        # When a valid HWND is known, verify it directly without rejecting it against
        # a stale context.active_window_title (window titles frequently change during edits/navigation).
        if wid > 0:
            try:
                win = guard.verify_window_allowed(wid)
                if (
                    not target_wq
                    or target_wq.lower() in win.title.lower()
                    or target_wq.lower() in win.process_name.lower()
                ):
                    return win
            except Exception:
                pass

        wq = target_wq or context_wq
        if wq:
            q_low = wq.lower()
            allowed = guard.list_allowed_windows(include_untitled=False)
            for w in allowed:
                if q_low in w.title.lower() or q_low in w.process_name.lower():
                    return w
            return None

        if wid > 0:
            try:
                return guard.verify_window_allowed(wid)
            except Exception:
                return None
        return None

    def _get_or_refresh_elements(
        self,
        win: WindowInfo,
        *,
        force_refresh: bool = False,
        region: str | dict[str, Any] | None = None,
        ocr_upscale: float = 0.0,
        prefer_background: bool = True,
    ) -> tuple[list[UIElement], float, list[str]]:
        if not force_refresh and region is None and ocr_upscale <= 0.0:
            cached = gui_snapshot.get_cached_snapshot(win.hwnd)
            if cached is not None:
                age_sec = time.monotonic() - float(cached.get("captured_at") or 0.0)
                cbounds = cached.get("window_bounds")
                same_size = (
                    isinstance(cbounds, dict)
                    and abs(int(cbounds.get("width") or 0) - win.width) <= max(4, int(win.width * 0.02))
                    and abs(int(cbounds.get("height") or 0) - win.height) <= max(4, int(win.height * 0.02))
                )
                if age_sec <= self.snapshot_ttl_sec and same_size:
                    els = [
                        UIElement.from_snapshot_dict(raw, window_id=win.hwnd)
                        for raw in (cached.get("elements") or [])
                    ]
                    sources = sorted({e.source for e in els}) or ["cache"]
                    return els, round(age_sec * 1000.0, 1), sources

        snap = self._build_snapshot(
            runtime=self.runtime,
            win=win,
            window_id=win.hwnd,
            include_uia=True,
            include_ocr=True,
            max_depth=5,
            max_elements=180,
            region=region,
            ocr_upscale=ocr_upscale,
            prefer_background=prefer_background,
        )
        els = [
            UIElement.from_snapshot_dict(raw, window_id=win.hwnd)
            for raw in (snap.get("elements") or [])
        ]
        sources = sorted({e.source for e in els})
        if snap.get("uia_count"):
            if "uia" not in sources:
                sources.append("uia")
        if snap.get("ocr_count"):
            if "ocr" not in sources:
                sources.append("ocr")
        return els, 0.0, sources

    def _try_vision_fallback(
        self,
        win: WindowInfo,
        target: TargetSpec,
        context: AgentTaskContext | None,
        *,
        prefer_background: bool = True,
    ) -> UIElement | None:
        if not target.allow_vision_fallback:
            return None
        if context is not None and not context.can_call_vision():
            return None
        # Check if vision bridge is configured before grabbing/spending budget
        try:
            vcfg = image_utils.resolve_vision_bridge_config()
            if not (vcfg.get("configured") or vcfg.get("api_key")):
                return None
        except Exception:
            return None

        try:
            pil_img, _, _ = self._grab_window(win, prefer_background=prefer_background)
            if pil_img is None:
                return None
            raw_bytes, fmt, out_w, out_h = image_utils.encode_pil_image(pil_img, "jpeg", 80, 1280, 260_000)
            if context is not None:
                context.consume_vision()
            prompt = (
                f"Locate the UI element matching description: text={target.text!r}, role={target.role!r}, "
                f"near={target.near_text!r}, parent={target.parent_hint!r} in this {out_w}x{out_h} window image. "
                'Reply ONLY with JSON: {"found": true/false, "x": center_x, "y": center_y, '
                '"w": box_w, "h": box_h, "confidence": 0.0-1.0, "label": "..."}'
            )
            vres = self._vision_analyze(raw_bytes, f"image/{fmt}", prompt)
            if isinstance(vres, dict) and vres.get("ok") is False:
                return None
            answer = str(
                (vres.get("analysis") or vres.get("answer") or vres.get("text") or "")
                if isinstance(vres, dict)
                else ""
            )
            m = _JSON_BLOCK_RE.search(answer)
            if not m:
                return None
            parsed = json.loads(m.group(0))
            if not parsed.get("found"):
                return None
            sx = win.width / float(max(1, out_w))
            sy = win.height / float(max(1, out_h))
            rx = int(round(float(parsed["x"]) * sx))
            ry = int(round(float(parsed["y"]) * sy))
            bw = max(8, int(round(float(parsed.get("w") or 32) * sx)))
            bh = max(8, int(round(float(parsed.get("h") or 24) * sy)))
            if rx < 0 or ry < 0 or rx >= win.width or ry >= win.height:
                return None
            conf = max(0.0, min(1.0, float(parsed.get("confidence", 0.7))))
            return UIElement(
                element_id=f"vision:{rx},{ry}",
                name=str(parsed.get("label") or target.text or "vision_target"),
                control_type=target.role or "VisualTarget",
                bounds={"x": max(0, rx - bw // 2), "y": max(0, ry - bh // 2), "w": bw, "h": bh},
                rel_x=rx,
                rel_y=ry,
                source="vision",
                confidence=conf,
                enabled=True,
                visible=True,
                window_id=win.hwnd,
            )
        except Exception:
            return None

    def _attach_absolute_coords(self, win: WindowInfo, res: ResolveResult) -> ResolveResult:
        if res.chosen is None:
            return res
        guard = GuiGuard(self.runtime.config)
        try:
            abs_x, abs_y = guard.clamp_and_convert_coords(win, res.chosen.rel_x, res.chosen.rel_y)
            res.chosen.abs_x = abs_x
            res.chosen.abs_y = abs_y
        except Exception:
            res.status = "LOW_CONFIDENCE"
            res.needs_confirmation = True
            res.reason = f"Resolved coordinates ({res.chosen.rel_x},{res.chosen.rel_y}) failed window bounds guard."
        return res

    def resolve(
        self,
        target: TargetSpec,
        *,
        context: AgentTaskContext | None = None,
        action_kind: str = "click",
        force_refresh: bool = False,
        prefer_background: bool = True,
    ) -> ResolveResult:
        win = self.resolve_window(target, context=context)
        if win is None:
            return ResolveResult(
                status="WINDOW_MISMATCH",
                reason=f"Target window not found or not allowed (window_id={target.window_id}, query={target.window_query!r}).",
            )

        if context is not None:
            context.update_window(win.to_dict())

        region_box = (
            gui_snapshot.parse_snapshot_region(target.region, win.width, win.height)
            if target.region
            else None
        )

        # Tier 1: UIA + WinRT OCR unified snapshot
        elements, age_ms, used_sources = self._get_or_refresh_elements(
            win,
            force_refresh=force_refresh,
            prefer_background=prefer_background,
        )
        res = score_candidates(
            elements,
            target,
            action_kind=action_kind,
            region_box=region_box,
            window_id=win.hwnd,
            window_title=win.title,
            process_name=win.process_name,
            used_sources=used_sources,
            snapshot_age_ms=age_ms,
        )
        if res.status == "RESOLVED":
            return self._attach_absolute_coords(win, res)

        # If cached snapshot failed, refresh live once before escalating
        if age_ms > 0.0 and not force_refresh:
            elements, age_ms, used_sources = self._get_or_refresh_elements(
                win,
                force_refresh=True,
                prefer_background=prefer_background,
            )
            res = score_candidates(
                elements,
                target,
                action_kind=action_kind,
                region_box=region_box,
                window_id=win.hwnd,
                window_title=win.title,
                process_name=win.process_name,
                used_sources=used_sources,
                snapshot_age_ms=age_ms,
            )
            if res.status == "RESOLVED":
                return self._attach_absolute_coords(win, res)

        # Tier 2: ROI upscaled OCR when target.region is specified and Tier 1 missed
        if res.status in ("NOT_FOUND", "LOW_CONFIDENCE") and target.region:
            roi_els, _, roi_sources = self._get_or_refresh_elements(
                win,
                force_refresh=True,
                region=target.region,
                ocr_upscale=2.5,
                prefer_background=prefer_background,
            )
            roi_res = score_candidates(
                roi_els,
                target,
                action_kind=action_kind,
                region_box=region_box,
                window_id=win.hwnd,
                window_title=win.title,
                process_name=win.process_name,
                used_sources=sorted(set([*used_sources, *roi_sources, "roi_ocr"])),
                snapshot_age_ms=0.0,
            )
            if roi_res.status == "RESOLVED":
                return self._attach_absolute_coords(win, roi_res)
            if roi_res.confidence > res.confidence:
                res = roi_res

        # Tier 3: Vision Bridge fallback (strictly bounded by ExecutionBudget)
        if res.status in ("NOT_FOUND", "LOW_CONFIDENCE"):
            vis_el = self._try_vision_fallback(
                win,
                target,
                context,
                prefer_background=prefer_background,
            )
            if vis_el is not None:
                cand = ResolveCandidate(
                    element=vis_el,
                    score=vis_el.confidence,
                    reasons=["vision_bridge_fallback"],
                )
                status = "RESOLVED" if vis_el.confidence >= target.min_confidence else "LOW_CONFIDENCE"
                vis_res = ResolveResult(
                    status=status,  # type: ignore[arg-type]
                    window_id=win.hwnd,
                    window_title=win.title,
                    process_name=win.process_name,
                    chosen=vis_el,
                    confidence=vis_el.confidence,
                    candidates=[cand, *res.candidates[:5]],
                    used_sources=sorted(set([*res.used_sources, "vision"])),
                    snapshot_age_ms=0.0,
                    reason=f"Located via Vision Bridge fallback (confidence={vis_el.confidence:.2f}).",
                    needs_confirmation=(status != "RESOLVED"),
                )
                return self._attach_absolute_coords(win, vis_res)

        return self._attach_absolute_coords(win, res)
