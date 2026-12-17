"""Unified desktop semantic snapshot (@uN) and post-action observation engine.

Merges Windows UI Automation (UIA) controls with local WinRT OCR text lines into a deduplicated,
reading-order indexed element table (@u1, @u2, ...) cached per window_id so agents can act by
semantic ref instead of guessing pixel coordinates, and optionally observe UI changes in the same
tool round-trip.
"""

from __future__ import annotations

import io
import threading
import time
from typing import Any, Callable, Literal

from nekopilot.modules import gui_capture
from nekopilot.runtime import RuntimeState
from nekopilot.security.gui_guard import WindowInfo
from nekopilot.security.path_guard import SandboxViolationError

_INTERACTIVE_UIA_ROLES: frozenset[str] = frozenset(
    {
        "Button",
        "CheckBox",
        "ComboBox",
        "DataItem",
        "Document",
        "Edit",
        "HeaderItem",
        "Hyperlink",
        "ListItem",
        "MenuItem",
        "RadioButton",
        "Slider",
        "SplitButton",
        "TabItem",
        "TreeItem",
    }
)

_EDITABLE_UIA_ROLES: frozenset[str] = frozenset({"Edit", "Document", "ComboBox"})

_CONTAINER_UIA_ROLES: frozenset[str] = frozenset(
    {"Window", "Pane", "Group", "Custom", "TitleBar", "ToolBar", "ScrollBar", "List", "Tree", "Table", "Tab"}
)

_SNAPSHOT_CACHE_LOCK = threading.Lock()
_SNAPSHOT_CACHE: dict[int, dict[str, Any]] = {}


def clear_gui_snapshot_cache() -> None:
    """Clear all cached semantic UI snapshots (primarily for recovery/tests)."""
    with _SNAPSHOT_CACHE_LOCK:
        _SNAPSHOT_CACHE.clear()


def normalize_gui_ref(ref: str) -> str:
    """Normalize a GUI element ref such as '@u5' or 'u5' to '@u5'."""
    cleaned = (ref or "").strip().lower()
    if not cleaned:
        return ""
    if cleaned.startswith("@"):
        return cleaned
    return "@" + cleaned


def clear_snapshot_cache(window_id: int | None = None) -> None:
    """Clear cached @uN element snapshots (for one window or all windows)."""
    with _SNAPSHOT_CACHE_LOCK:
        if window_id is None:
            _SNAPSHOT_CACHE.clear()
        else:
            _SNAPSHOT_CACHE.pop(int(window_id), None)


def get_cached_snapshot(window_id: int) -> dict[str, Any] | None:
    """Return the most recent cached snapshot record for a window, if any."""
    with _SNAPSHOT_CACHE_LOCK:
        entry = _SNAPSHOT_CACHE.get(int(window_id))
        return dict(entry) if entry is not None else None


def resolve_gui_ref(
    window_id: int,
    ref: str,
    *,
    current_win: WindowInfo | None = None,
) -> dict[str, Any]:
    """Resolve a semantic '@uN' ref against the latest cached snapshot for window_id.

    When current_win is provided, validates that window dimensions have not changed drastically
    since the snapshot was taken (raising STALE_GUI_REF instead of clicking stale coordinates).
    """
    norm = normalize_gui_ref(ref)
    if not norm:
        raise ValueError("GUI element ref must be non-empty (e.g. '@u5').")
    wid = int(window_id)
    with _SNAPSHOT_CACHE_LOCK:
        entry = _SNAPSHOT_CACHE.get(wid)
        if not entry:
            raise ValueError(
                f"No cached gui_snapshot for window_id={wid}. "
                f"Call gui_snapshot(window_id={wid}) or pass observe_after='snapshot' first."
            )
        ref_map = entry.get("ref_map") or {}
        elem = ref_map.get(norm)
        if not elem:
            avail = list(ref_map.keys())[:10]
            hint = f" Available refs include: {', '.join(avail)}" if avail else ""
            raise ValueError(
                f"Element ref '{norm}' was not found in the latest snapshot for window_id={wid}.{hint} "
                f"Call gui_snapshot(window_id={wid}) to refresh element refs."
            )
        out = dict(elem)
        cached_bounds = entry.get("window_bounds")

    if current_win is not None and isinstance(cached_bounds, dict):
        cw = int(cached_bounds.get("width") or 0)
        ch = int(cached_bounds.get("height") or 0)
        nw = int(current_win.width or 0)
        nh = int(current_win.height or 0)
        if cw > 0 and ch > 0 and nw > 0 and nh > 0:
            dw = abs(nw - cw) / float(cw)
            dh = abs(nh - ch) / float(ch)
            rx = int(out.get("rel_x") or 0)
            ry = int(out.get("rel_y") or 0)
            out_of_new_bounds = rx < 0 or ry < 0 or rx >= nw or ry >= nh
            if out_of_new_bounds or dw > 0.15 or dh > 0.15:
                raise SandboxViolationError(
                    "STALE_GUI_REF",
                    f"Window {wid} resized from {cw}x{ch} to {nw}x{nh} since gui_snapshot; "
                    f"cached ref '{norm}' ({rx},{ry}) is stale.",
                )
            if dw > 0.02 or dh > 0.02:
                out["rel_x"] = max(0, min(nw - 1, int(round(rx * (nw / float(cw))))))
                out["rel_y"] = max(0, min(nh - 1, int(round(ry * (nh / float(ch))))))
                out["coords_remapped"] = True
    return out


def _store_snapshot_cache(
    window_id: int,
    elements: list[dict[str, Any]],
    *,
    window_bounds: dict[str, int] | None = None,
) -> None:
    ref_map = {str(el["ref"]).lower(): dict(el) for el in elements if el.get("ref")}
    with _SNAPSHOT_CACHE_LOCK:
        _SNAPSHOT_CACHE[int(window_id)] = {
            "window_id": int(window_id),
            "captured_at": time.monotonic(),
            "elements": [dict(el) for el in elements],
            "ref_map": ref_map,
            "window_bounds": dict(window_bounds) if isinstance(window_bounds, dict) else None,
        }


_REGION_PRESETS: dict[str, tuple[float, float, float, float]] = {
    "top": (0.0, 0.0, 1.0, 0.35),
    "bottom": (0.0, 0.65, 1.0, 1.0),
    "left": (0.0, 0.0, 0.35, 1.0),
    "right": (0.65, 0.0, 1.0, 1.0),
    "top_left": (0.0, 0.0, 0.5, 0.5),
    "top_right": (0.5, 0.0, 1.0, 0.5),
    "bottom_left": (0.0, 0.5, 0.5, 1.0),
    "bottom_right": (0.5, 0.5, 1.0, 1.0),
    "center": (0.2, 0.2, 0.8, 0.8),
}


def parse_snapshot_region(
    region: str | dict[str, Any] | None,
    img_width: int,
    img_height: int,
) -> dict[str, int] | None:
    """Parse a region preset ('bottom', 'bottom_right', ...) or pixel box ('x,y,w,h' / dict) into clamped pixel coords."""
    if not region:
        return None
    w_max = max(1, int(img_width))
    h_max = max(1, int(img_height))

    if isinstance(region, str):
        cleaned = region.strip().lower()
        if not cleaned:
            return None
        if cleaned in _REGION_PRESETS:
            fx1, fy1, fx2, fy2 = _REGION_PRESETS[cleaned]
            x = int(round(fx1 * w_max))
            y = int(round(fy1 * h_max))
            w = max(8, int(round((fx2 - fx1) * w_max)))
            h = max(8, int(round((fy2 - fy1) * h_max)))
        else:
            parts = [p.strip() for p in cleaned.split(",")]
            if len(parts) != 4:
                raise ValueError(
                    f"Invalid region '{region}'. Use a preset ({', '.join(sorted(_REGION_PRESETS))}) "
                    "or 'x,y,w,h' pixel coordinates."
                )
            try:
                x, y, w, h = (int(float(p)) for p in parts)
            except ValueError as exc:
                raise ValueError(f"Invalid numeric region '{region}': {exc}") from exc
    elif isinstance(region, dict):
        try:
            x = int(region["x"])
            y = int(region["y"])
            w = int(region["w"])
            h = int(region["h"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("Region dict must contain integer keys 'x', 'y', 'w', 'h'.") from exc
    else:
        raise ValueError("region must be a preset string, 'x,y,w,h' string, or {'x','y','w','h'} dict.")

    x = max(0, min(x, w_max - 1))
    y = max(0, min(y, h_max - 1))
    w = max(8, min(w, w_max - x))
    h = max(8, min(h, h_max - y))
    return {"x": x, "y": y, "w": w, "h": h}


def _prepare_roi_image_for_ocr(pil_img: Any, roi_box: dict[str, int], upscale: float = 2.5) -> tuple[Any, float]:
    """Crop a window PIL image to roi_box and upscale + gently sharpen so tiny UI text is legible to WinRT OCR."""
    from PIL import Image as PILImage  # type: ignore
    from PIL import ImageEnhance, ImageFilter  # type: ignore

    x, y, w, h = roi_box["x"], roi_box["y"], roi_box["w"], roi_box["h"]
    crop = pil_img.crop((x, y, x + w, y + h))
    eff_scale = max(1.0, min(float(upscale), 4.0))
    # Cap output dimension so WinRT OCR stays fast (<2800px)
    max_dim = max(crop.width, crop.height)
    if max_dim > 0 and max_dim * eff_scale > 2800:
        eff_scale = max(1.0, 2800.0 / float(max_dim))

    if eff_scale > 1.05:
        new_w = max(1, int(round(crop.width * eff_scale)))
        new_h = max(1, int(round(crop.height * eff_scale)))
        resample = getattr(getattr(PILImage, "Resampling", PILImage), "LANCZOS", PILImage.BICUBIC)
        crop = crop.resize((new_w, new_h), resample=resample)
        try:
            crop = ImageEnhance.Contrast(crop).enhance(1.18)
            crop = crop.filter(ImageFilter.UnsharpMask(radius=1.0, percent=120, threshold=2))
        except Exception:
            pass
    return crop, eff_scale


def _rect_overlap_ratio(a: dict[str, int], b: dict[str, int]) -> float:
    ax1, ay1 = int(a["x"]), int(a["y"])
    ax2, ay2 = ax1 + max(1, int(a["w"])), ay1 + max(1, int(a["h"]))
    bx1, by1 = int(b["x"]), int(b["y"])
    bx2, by2 = bx1 + max(1, int(b["w"])), by1 + max(1, int(b["h"]))
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    if ix2 <= ix1 or iy2 <= iy1:
        return 0.0
    inter = (ix2 - ix1) * (iy2 - iy1)
    min_area = max(1, min((ax2 - ax1) * (ay2 - ay1), (bx2 - bx1) * (by2 - by1)))
    return inter / float(min_area)


def _point_in_rect(px: int, py: int, r: dict[str, int], pad: int = 2) -> bool:
    return (
        int(r["x"]) - pad <= px <= int(r["x"]) + int(r["w"]) + pad
        and int(r["y"]) - pad <= py <= int(r["y"]) + int(r["h"]) + pad
    )


def _flatten_uia_tree(
    tree: dict[str, Any] | None,
    win_width: int,
    win_height: int,
) -> list[dict[str, Any]]:
    """Flatten a serialized UIA tree into actionable/labeled UI elements with relative coordinates."""
    if not isinstance(tree, dict):
        return []
    out: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, int, int]] = set()
    win_area = max(1, int(win_width) * int(win_height))

    def _walk(node: dict[str, Any], depth: int) -> None:
        role = str(node.get("control_type") or "").strip() or "Control"
        name = " ".join(str(node.get("name") or "").split()).strip()
        auto_id = str(node.get("automation_id") or "").strip()
        rect = node.get("rel_rect")

        if isinstance(rect, dict):
            w = int(rect.get("w") or 0)
            h = int(rect.get("h") or 0)
            cx = int(rect.get("center_x") or 0)
            cy = int(rect.get("center_y") or 0)
            rx = int(rect.get("x") or 0)
            ry = int(rect.get("y") or 0)

            in_bounds = (
                w >= 4
                and h >= 4
                and (win_width <= 0 or (0 <= cx <= win_width))
                and (win_height <= 0 or (0 <= cy <= win_height))
            )
            area_ratio = (w * h) / float(win_area)
            is_interactive = role in _INTERACTIVE_UIA_ROLES
            is_editable = role in _EDITABLE_UIA_ROLES
            is_large_container = role in _CONTAINER_UIA_ROLES and area_ratio > 0.65 and not is_editable

            keep = False
            if in_bounds and not is_large_container:
                if is_interactive:
                    keep = True
                elif (name or auto_id) and role not in {"Window", "TitleBar", "ScrollBar"} and area_ratio <= 0.5:
                    keep = True

            if keep:
                dedup_key = (role.lower(), name.lower(), cx // 6, cy // 6)
                if dedup_key not in seen_keys:
                    seen_keys.add(dedup_key)
                    item: dict[str, Any] = {
                        "source": "uia",
                        "role": role,
                        "text": name[:120],
                        "rel_x": cx,
                        "rel_y": cy,
                        "bbox": {"x": rx, "y": ry, "w": w, "h": h},
                        "clickable": is_interactive or bool(name),
                        "editable": is_editable,
                        "enabled": bool(node.get("enabled", True)),
                        "visible": bool(node.get("visible", True)) and not bool(node.get("offscreen", False)),
                        "offscreen": bool(node.get("offscreen", False)),
                    }
                    if auto_id:
                        item["automation_id"] = auto_id[:80]
                    if node.get("parent_path"):
                        item["parent_path"] = str(node["parent_path"])[:200]
                    if "value" in node and node["value"] is not None:
                        item["value"] = str(node["value"])[:500]
                    out.append(item)

        for child in node.get("children") or []:
            if isinstance(child, dict):
                _walk(child, depth + 1)

    _walk(tree, 0)
    return out


def merge_uia_and_ocr_elements(
    uia_elements: list[dict[str, Any]],
    ocr_lines: list[dict[str, Any]],
    *,
    max_elements: int = 150,
    query: str = "",
) -> tuple[list[dict[str, Any]], bool]:
    """Merge UIA controls and WinRT OCR text lines into a deduplicated, reading-order '@uN' list."""
    merged: list[dict[str, Any]] = [dict(el) for el in uia_elements]

    for ln in ocr_lines:
        txt = " ".join(str(ln.get("text") or "").split()).strip()
        if not txt:
            continue
        cx = int(ln.get("rel_x") or 0)
        cy = int(ln.get("rel_y") or 0)
        bx = int(ln.get("x") if ln.get("x") is not None else max(0, cx - 10))
        by = int(ln.get("y") if ln.get("y") is not None else max(0, cy - 6))
        bw = max(4, int(ln.get("w") or 20))
        bh = max(4, int(ln.get("h") or 12))
        ocr_box = {"x": bx, "y": by, "w": bw, "h": bh}
        txt_low = txt.lower()

        matched_existing = False
        for existing in merged:
            ex_box = existing.get("bbox")
            if not isinstance(ex_box, dict):
                continue
            overlap = _rect_overlap_ratio(ocr_box, ex_box)
            center_inside = _point_in_rect(cx, cy, ex_box)
            ex_txt = str(existing.get("text") or "").strip()
            ex_low = ex_txt.lower()

            if overlap >= 0.45 or (center_inside and ex_box["w"] <= max(bw * 3, 240) and ex_box["h"] <= max(bh * 3, 60)):
                if not ex_txt:
                    existing["text"] = txt[:120]
                    existing["source"] = "uia+ocr"
                    matched_existing = True
                    break
                if txt_low == ex_low or txt_low in ex_low or ex_low in txt_low or overlap >= 0.6:
                    matched_existing = True
                    break

        if not matched_existing:
            merged.append(
                {
                    "source": "ocr",
                    "role": "Text",
                    "text": txt[:120],
                    "rel_x": cx,
                    "rel_y": cy,
                    "bbox": ocr_box,
                    "clickable": True,
                    "editable": False,
                }
            )

    # Sort in natural reading order (top-to-bottom bands of 14px, then left-to-right)
    merged.sort(
        key=lambda el: (
            int(el.get("rel_y", 0)) // 14,
            int(el.get("rel_x", 0)),
            0 if el.get("source") != "ocr" else 1,
        )
    )

    q_low = (query or "").strip().lower()
    if q_low:
        merged = [
            el
            for el in merged
            if q_low in str(el.get("text") or "").lower()
            or q_low in str(el.get("role") or "").lower()
            or q_low in str(el.get("automation_id") or "").lower()
        ]

    cap = max(1, min(int(max_elements), 300))
    truncated = len(merged) > cap
    sliced = merged[:cap]

    numbered: list[dict[str, Any]] = []
    for idx, item in enumerate(sliced, start=1):
        rec = dict(item)
        rec["ref"] = f"@u{idx}"
        numbered.append(rec)
    return numbered, truncated


def format_compact_snapshot(elements: list[dict[str, Any]], max_chars: int = 8000) -> str:
    """Format '@uN' elements into a token-efficient text table for cloud LLMs."""
    lines: list[str] = []
    total = 0
    for el in elements:
        ref = el.get("ref", "")
        role = el.get("role", "Control")
        txt = str(el.get("text") or "").replace("\n", " ").strip()
        aid = str(el.get("automation_id") or "").strip()
        rx = el.get("rel_x", 0)
        ry = el.get("rel_y", 0)
        flags: list[str] = []
        if el.get("editable"):
            flags.append("editable")
        if el.get("source") == "ocr":
            flags.append("ocr")
        elif aid and aid.lower() != txt.lower():
            flags.append(f"id={aid[:32]}")
        label = f'"{txt}"' if txt else (f'id="{aid[:32]}"' if aid else '""')
        flag_str = f" [{','.join(flags)}]" if flags else ""
        line = f"[{ref}] {role} {label} ({rx},{ry}){flag_str}"
        if total + len(line) + 1 > max_chars:
            lines.append(f"... ({len(elements) - len(lines)} more elements truncated)")
            break
        lines.append(line)
        total += len(line) + 1
    return "\n".join(lines)


def build_gui_snapshot(
    *,
    runtime: RuntimeState,
    win: WindowInfo | None,
    window_id: int,
    include_uia: bool = True,
    include_ocr: bool = True,
    max_depth: int = 5,
    max_elements: int = 150,
    query: str = "",
    region: str | dict[str, Any] | None = None,
    ocr_upscale: float = 0.0,
    ocr_language: str = "",
    prefer_background: bool = True,
    pre_captured_img: Any = None,
    dump_uia_tree_fn: Callable[..., dict[str, Any]] | None = None,
    grab_window_pil_fn: Callable[..., Any] | None = None,
    grab_fullscreen_pil_fn: Callable[..., Any] | None = None,
    run_winrt_ocr_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Capture and cache a unified '@uN' semantic snapshot for a desktop window (or fullscreen).

    Optionally pass region ('bottom', 'bottom_right', ..., or 'x,y,w,h') to focus on a sub-area
    with automatic 2.5x upscaling + sharpening for small Electron/WebView UI controls, while still
    returning full-window relative coordinates so @uN refs click accurately.
    """
    started = time.monotonic()
    _dump_uia = dump_uia_tree_fn or gui_capture._dump_uia_tree
    _grab_win = grab_window_pil_fn or gui_capture._grab_window_pil
    _grab_fs = grab_fullscreen_pil_fn or gui_capture._grab_fullscreen_pil
    _run_ocr = run_winrt_ocr_fn or gui_capture._run_winrt_ocr

    wid = int(win.hwnd if win is not None else window_id)
    uia_elements: list[dict[str, Any]] = []
    uia_error = ""
    if include_uia and win is not None:
        try:
            tree_res = _dump_uia(win, max_depth=max(1, min(int(max_depth), 6)), max_nodes=180)
            uia_elements = _flatten_uia_tree(tree_res.get("tree"), win.width, win.height)
        except Exception as exc:
            uia_error = f"{type(exc).__name__}: {exc}"

    ocr_lines: list[dict[str, Any]] = []
    ocr_meta: dict[str, Any] = {}
    capture_method = ""
    saved_path = ""
    roi_box: dict[str, int] | None = None
    roi_scale_used: float = 1.0

    if region and win is not None and not include_ocr:
        roi_box = parse_snapshot_region(region, win.width, win.height)

    if include_ocr:
        pil_img = pre_captured_img
        if pil_img is None:
            if win is not None:
                pil_img, capture_method, _ = _grab_win(win, prefer_background=prefer_background)
            else:
                pil_img, capture_method = _grab_fs()
        if pil_img is not None:
            if region:
                roi_box = parse_snapshot_region(region, pil_img.width, pil_img.height)
            ocr_img = pil_img
            eff_upscale = float(ocr_upscale or 0.0)
            if roi_box is not None:
                target_scale = eff_upscale if eff_upscale > 0.0 else 2.5
                ocr_img, roi_scale_used = _prepare_roi_image_for_ocr(pil_img, roi_box, upscale=target_scale)
            elif eff_upscale > 1.05:
                full_box = {"x": 0, "y": 0, "w": pil_img.width, "h": pil_img.height}
                ocr_img, roi_scale_used = _prepare_roi_image_for_ocr(pil_img, full_box, upscale=eff_upscale)

            saved_path = gui_capture._save_fast_png_to_cache(runtime, wid, ocr_img)
            if saved_path:
                inv_scale = 1.0 / float(max(1.0, roi_scale_used))
                ocr_res = _run_ocr(saved_path, scale_x=inv_scale, scale_y=inv_scale, language=ocr_language)
                ocr_meta = {
                    "ok": bool(ocr_res.get("ok")),
                    "language": ocr_res.get("language", ""),
                    "dark_ui_enhanced": bool(ocr_res.get("dark_ui_enhanced", False)),
                }
                if roi_scale_used > 1.05:
                    ocr_meta["upscale"] = round(roi_scale_used, 2)
                if ocr_res.get("error"):
                    ocr_meta["error"] = ocr_res["error"]
                raw_lines = ocr_res.get("lines") or []
                if isinstance(raw_lines, list):
                    if roi_box is not None:
                        ox, oy = roi_box["x"], roi_box["y"]
                        mapped: list[dict[str, Any]] = []
                        for ln in raw_lines:
                            item = dict(ln)
                            item["rel_x"] = int(item.get("rel_x") or 0) + ox
                            item["rel_y"] = int(item.get("rel_y") or 0) + oy
                            if item.get("x") is not None:
                                item["x"] = int(item["x"]) + ox
                            if item.get("y") is not None:
                                item["y"] = int(item["y"]) + oy
                            mapped.append(item)
                        ocr_lines = mapped
                    else:
                        ocr_lines = raw_lines

    if roi_box is not None and uia_elements:
        uia_elements = [
            el
            for el in uia_elements
            if _point_in_rect(int(el.get("rel_x") or 0), int(el.get("rel_y") or 0), roi_box, pad=4)
        ]

    elements, truncated = merge_uia_and_ocr_elements(
        uia_elements,
        ocr_lines,
        max_elements=max_elements,
        query=query,
    )
    win_bounds_dict = (
        {
            "left": win.left,
            "top": win.top,
            "width": win.width,
            "height": win.height,
        }
        if win is not None
        else None
    )
    _store_snapshot_cache(wid, elements, window_bounds=win_bounds_dict)

    compact_text = format_compact_snapshot(elements)
    elapsed_ms = round((time.monotonic() - started) * 1000.0, 1)
    quality_score = round(
        min(
            1.0,
            (0.45 if uia_elements else 0.0)
            + (0.40 if ocr_lines else 0.0)
            + min(0.15, len(elements) / 100.0),
        ),
        3,
    )

    res: dict[str, Any] = {
        "window_id": wid,
        "title": win.title if win is not None else "Primary Monitor Fullscreen",
        "process_name": win.process_name if win is not None else "",
        "element_count": len(elements),
        "uia_count": len(uia_elements),
        "ocr_count": len(ocr_lines),
        "truncated": truncated,
        "elapsed_ms": elapsed_ms,
        "quality": {
            "score": quality_score,
            "has_uia": bool(uia_elements),
            "has_ocr": bool(ocr_lines),
            "captured_at": time.time(),
            "fresh_ttl_sec": 5.0,
        },
        "compact_text": compact_text,
        "elements": elements,
    }
    if win_bounds_dict is not None:
        res["window_bounds"] = win_bounds_dict
    if roi_box is not None:
        res["region"] = roi_box
    if capture_method:
        res["capture_method"] = capture_method
    if saved_path:
        res["saved_path"] = saved_path
    if ocr_meta:
        res["ocr_meta"] = ocr_meta
    if uia_error:
        res["uia_error"] = uia_error
    if query:
        res["query"] = query
    return res


def find_target_by_text(
    *,
    runtime: RuntimeState,
    win: WindowInfo | None,
    window_id: int,
    query: str,
    prefer_background: bool = True,
    ocr_language: str = "",
    dump_uia_tree_fn: Callable[..., dict[str, Any]] | None = None,
    grab_window_pil_fn: Callable[..., Any] | None = None,
    grab_fullscreen_pil_fn: Callable[..., Any] | None = None,
    run_winrt_ocr_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Locate a clickable target matching query text (checks UIA first for speed, then WinRT OCR)."""
    q_low = (query or "").strip().lower()
    if not q_low:
        return None
    _dump_uia = dump_uia_tree_fn or gui_capture._dump_uia_tree
    _grab_win = grab_window_pil_fn or gui_capture._grab_window_pil
    _grab_fs = grab_fullscreen_pil_fn or gui_capture._grab_fullscreen_pil
    _run_ocr = run_winrt_ocr_fn or gui_capture._run_winrt_ocr

    if win is not None:
        try:
            tree_res = _dump_uia(win, max_depth=5, max_nodes=160)
            uia_elems = _flatten_uia_tree(tree_res.get("tree"), win.width, win.height)
            # Prefer exact match first, then substring match
            exact = [
                el
                for el in uia_elems
                if str(el.get("text") or "").strip().lower() == q_low
                or str(el.get("automation_id") or "").strip().lower() == q_low
            ]
            if exact:
                return exact[0]
            sub = [
                el
                for el in uia_elems
                if q_low in str(el.get("text") or "").lower()
                or q_low in str(el.get("automation_id") or "").lower()
            ]
            if sub:
                return sub[0]
        except Exception:
            pass

    pil_img: Any = None
    if win is not None:
        pil_img, _, _ = _grab_win(win, prefer_background=prefer_background)
    else:
        pil_img, _ = _grab_fs()

    if pil_img is None:
        return None
    wid = int(win.hwnd if win is not None else window_id)
    saved_path = gui_capture._save_fast_png_to_cache(runtime, wid, pil_img)
    if not saved_path:
        return None
    ocr_res = _run_ocr(saved_path, scale_x=1.0, scale_y=1.0, language=ocr_language)
    lines = ocr_res.get("lines") or []
    exact_ln = [ln for ln in lines if str(ln.get("text") or "").strip().lower() == q_low]
    chosen = exact_ln[0] if exact_ln else next(
        (ln for ln in lines if q_low in str(ln.get("text") or "").lower()), None
    )
    if not chosen:
        return None
    return {
        "source": "ocr",
        "role": "Text",
        "text": str(chosen.get("text") or ""),
        "rel_x": int(chosen.get("rel_x") or 0),
        "rel_y": int(chosen.get("rel_y") or 0),
        "bbox": {
            "x": int(chosen.get("x") or 0),
            "y": int(chosen.get("y") or 0),
            "w": int(chosen.get("w") or 0),
            "h": int(chosen.get("h") or 0),
        },
    }


def observe_window_after_action(
    *,
    runtime: RuntimeState,
    observe_after: Literal["none", "diff", "ocr", "snapshot"],
    win: WindowInfo | None,
    window_id: int,
    use_bg: bool,
    before_img: Any = None,
    observe_delay_ms: int = 150,
    ocr_language: str = "",
    after_img: Any = None,
    cancel_token: Any = None,
    grab_window_pil_fn: Callable[..., Any] | None = None,
    grab_fullscreen_pil_fn: Callable[..., Any] | None = None,
    run_winrt_ocr_fn: Callable[..., dict[str, Any]] | None = None,
    dump_uia_tree_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Capture a post-action observation ('diff' | 'ocr' | 'snapshot') in the same tool round-trip."""
    mode = (observe_after or "none").strip().lower()
    if mode == "none":
        return {}
    if cancel_token is not None:
        cancel_token.raise_if_cancelled()

    _grab_win = grab_window_pil_fn or gui_capture._grab_window_pil
    _grab_fs = grab_fullscreen_pil_fn or gui_capture._grab_fullscreen_pil
    _run_ocr = run_winrt_ocr_fn or gui_capture._run_winrt_ocr

    if after_img is None:
        delay_sec = max(0.0, min(float(observe_delay_ms), 2000.0)) / 1000.0
        if delay_sec > 0:
            if cancel_token is not None:
                cancel_token.sleep(delay_sec)
            else:
                time.sleep(delay_sec)
        if cancel_token is not None:
            cancel_token.raise_if_cancelled()
        try:
            if win is not None:
                after_img, _, _ = _grab_win(win, prefer_background=use_bg)
            else:
                after_img, _ = _grab_fs()
        except Exception:
            after_img = None

    obs: dict[str, Any] = {"mode": mode}
    if before_img is not None and after_img is not None:
        diff = gui_capture._compute_visual_diff(before_img, after_img)
        obs["visual_changed"] = diff.get("changed")
        obs["diff_bbox"] = diff.get("diff_bbox")

    wid = int(win.hwnd if win is not None else window_id)
    if mode == "ocr" and after_img is not None:
        saved_path = gui_capture._save_fast_png_to_cache(runtime, wid, after_img)
        obs["saved_path"] = saved_path
        obs["ocr"] = _run_ocr(saved_path, scale_x=1.0, scale_y=1.0, language=ocr_language)
    elif mode == "snapshot":
        snap = build_gui_snapshot(
            runtime=runtime,
            win=win,
            window_id=wid,
            include_uia=win is not None,
            include_ocr=True,
            max_depth=5,
            max_elements=120,
            ocr_language=ocr_language,
            prefer_background=use_bg,
            pre_captured_img=after_img,
            dump_uia_tree_fn=dump_uia_tree_fn,
            grab_window_pil_fn=grab_window_pil_fn,
            grab_fullscreen_pil_fn=grab_fullscreen_pil_fn,
            run_winrt_ocr_fn=run_winrt_ocr_fn,
        )
        obs["snapshot"] = snap
    return obs
