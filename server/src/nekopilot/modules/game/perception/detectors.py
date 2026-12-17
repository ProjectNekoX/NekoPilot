"""Three-tier Game Visual Perception detectors: Pillow/OpenCV local CV, optional ONNX, and budgeted Vision Bridge (G2)."""

from __future__ import annotations

import importlib.util
import math
import os
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from PIL import Image, ImageChops

from nekopilot.modules import gui_capture, image_utils
from nekopilot.modules.game.perception.models import ColorTargetSpec, Detection


def available_perception_backends() -> dict[str, bool]:
    """Report which local/optional vision backends are available in the active environment."""
    vision_ok = False
    try:
        vision_ok = bool(image_utils.resolve_vision_bridge_config().get("configured"))
    except Exception:
        vision_ok = False
    return {
        "pillow": True,
        "opencv": importlib.util.find_spec("cv2") is not None and importlib.util.find_spec("numpy") is not None,
        "onnxruntime": importlib.util.find_spec("onnxruntime") is not None and importlib.util.find_spec("numpy") is not None,
        "winrt_ocr": True,
        "vision_bridge": vision_ok,
    }


class FrameDiffDetector:
    """Computes fast inter-frame motion ratio and changed bounding box."""

    def __init__(self, *, diff_threshold: int = 18, work_size: tuple[int, int] = (160, 90)) -> None:
        self.diff_threshold = max(1, int(diff_threshold))
        self.work_size = work_size
        self._prev_small: Image.Image | None = None

    def reset(self) -> None:
        self._prev_small = None

    def compute(self, frame_img: Image.Image) -> tuple[float, tuple[int, int, int, int] | None]:
        gray_small = frame_img.convert("L").resize(self.work_size, Image.Resampling.BILINEAR)
        if self._prev_small is None or self._prev_small.size != gray_small.size:
            self._prev_small = gray_small
            return 0.0, None

        diff = ImageChops.difference(self._prev_small, gray_small)
        self._prev_small = gray_small

        raw = diff.tobytes()
        thresh = self.diff_threshold
        w_s, h_s = gray_small.size
        changed = 0
        min_x, min_y = w_s, h_s
        max_x, max_y = -1, -1

        for idx, val in enumerate(raw):
            if val >= thresh:
                changed += 1
                y, x = divmod(idx, w_s)
                if x < min_x:
                    min_x = x
                if x > max_x:
                    max_x = x
                if y < min_y:
                    min_y = y
                if y > max_y:
                    max_y = y

        total = max(1, w_s * h_s)
        ratio = round(changed / float(total), 4)
        if max_x < min_x or max_y < min_y:
            return ratio, None

        sx = frame_img.width / float(w_s)
        sy = frame_img.height / float(h_s)
        bx = int(min_x * sx)
        by = int(min_y * sy)
        bw = max(1, int((max_x - min_x + 1) * sx))
        bh = max(1, int((max_y - min_y + 1) * sy))
        return ratio, (bx, by, bw, bh)


class ColorRegionDetector:
    """Fast RGB color-cluster detector for HUD indicators, highlighted buttons, and test markers."""

    def detect(
        self,
        frame_img: Image.Image,
        specs: list[ColorTargetSpec],
        *,
        timestamp: float | None = None,
    ) -> list[Detection]:
        if not specs:
            return []
        ts = timestamp if timestamp is not None else time.time()
        rgb_img = frame_img.convert("RGB")
        fw, fh = rgb_img.size

        # Downscale large frames for rapid scan while preserving accurate bbox projection
        scale = 1.0
        if fw > 480:
            scale = 480.0 / float(fw)
        sw = max(1, int(round(fw * scale)))
        sh = max(1, int(round(fh * scale)))
        work = rgb_img.resize((sw, sh), Image.Resampling.BILINEAR) if scale < 1.0 else rgb_img
        buf = work.tobytes()
        out: list[Detection] = []

        for spec in specs:
            tr, tg, tb = spec.rgb
            tol = spec.tolerance
            min_px_scaled = max(2, int(round(spec.min_pixels * (scale * scale))))
            if spec.roi is not None:
                rx, ry, rw, rh = spec.roi
                x0 = max(0, int(rx * scale))
                y0 = max(0, int(ry * scale))
                x1 = min(sw, int((rx + rw) * scale))
                y1 = min(sh, int((ry + rh) * scale))
            else:
                x0, y0, x1, y1 = 0, 0, sw, sh

            count = 0
            min_x, min_y = sw, sh
            max_x, max_y = -1, -1
            for y in range(y0, y1):
                row_off = y * sw * 3
                for x in range(x0, x1):
                    p = row_off + x * 3
                    if (
                        abs(buf[p] - tr) <= tol
                        and abs(buf[p + 1] - tg) <= tol
                        and abs(buf[p + 2] - tb) <= tol
                    ):
                        count += 1
                        if x < min_x:
                            min_x = x
                        if x > max_x:
                            max_x = x
                        if y < min_y:
                            min_y = y
                        if y > max_y:
                            max_y = y

            if count >= min_px_scaled and max_x >= min_x and max_y >= min_y:
                inv = 1.0 / scale
                bx = int(round(min_x * inv))
                by = int(round(min_y * inv))
                bw = max(1, int(round((max_x - min_x + 1) * inv)))
                bh = max(1, int(round((max_y - min_y + 1) * inv)))
                box_area = max(1, (max_x - min_x + 1) * (max_y - min_y + 1))
                fill = min(1.0, count / float(box_area))
                conf = round(min(0.99, 0.60 + 0.38 * fill), 3)
                out.append(
                    Detection(
                        label=spec.label,
                        confidence=conf,
                        bbox=(bx, by, bw, bh),
                        center=(bx + bw // 2, by + bh // 2),
                        source="color",
                        timestamp=ts,
                        metadata={"matched_pixels": count, "fill_ratio": round(fill, 3)},
                    )
                )
        return out


class TemplateMatcher:
    """Template matching via OpenCV TM_CCOEFF_NORMED when installed, else pure-Pillow coarse-to-fine NCC."""

    def __init__(self) -> None:
        self._has_cv2 = (
            importlib.util.find_spec("cv2") is not None
            and importlib.util.find_spec("numpy") is not None
        )

    def match(
        self,
        frame_img: Image.Image,
        template_img: Image.Image,
        *,
        label: str,
        threshold: float = 0.78,
        roi: tuple[int, int, int, int] | None = None,
        timestamp: float | None = None,
    ) -> Detection | None:
        ts = timestamp if timestamp is not None else time.time()
        ox, oy = 0, 0
        search_img = frame_img
        if roi is not None:
            rx, ry, rw, rh = roi
            ox = max(0, min(rx, frame_img.width - 1))
            oy = max(0, min(ry, frame_img.height - 1))
            rx2 = max(ox + 1, min(frame_img.width, ox + rw))
            ry2 = max(oy + 1, min(frame_img.height, oy + rh))
            search_img = frame_img.crop((ox, oy, rx2, ry2))

        if template_img.width > search_img.width or template_img.height > search_img.height:
            return None

        if self._has_cv2:
            res = self._match_cv2(search_img, template_img)
        else:
            res = self._match_pillow_ncc(search_img, template_img)

        if res is None:
            return None
        score, mx, my = res
        if score < threshold:
            return None

        bx = ox + mx
        by = oy + my
        bw = int(template_img.width)
        bh = int(template_img.height)
        return Detection(
            label=label,
            confidence=round(max(0.0, min(1.0, float(score))), 4),
            bbox=(bx, by, bw, bh),
            center=(bx + bw // 2, by + bh // 2),
            source="template",
            timestamp=ts,
            metadata={"engine": "opencv" if self._has_cv2 else "pillow_ncc"},
        )

    def _match_cv2(self, search_img: Image.Image, template_img: Image.Image) -> tuple[float, int, int] | None:
        import cv2  # type: ignore
        import numpy as np  # type: ignore

        s_arr = np.array(search_img.convert("L"), dtype=np.uint8)
        t_arr = np.array(template_img.convert("L"), dtype=np.uint8)
        res = cv2.matchTemplate(s_arr, t_arr, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        return float(max_val), int(max_loc[0]), int(max_loc[1])

    def _match_pillow_ncc(
        self, search_img: Image.Image, template_img: Image.Image
    ) -> tuple[float, int, int] | None:
        """Pure-Pillow integral-image-accelerated exact NCC with full-resolution refinement (no numpy/cv2 required)."""
        sw, sh = search_img.size
        tw, th = template_img.size

        # Build compact coarse pyramid keeping template >= 8px on shortest side
        scale = 1.0
        if max(sw, sh) > 200:
            target_scale = 200.0 / float(max(sw, sh))
            min_tpl_scale = 8.0 / float(max(1, min(tw, th)))
            scale = min(1.0, max(target_scale, min_tpl_scale))

        sw_s = max(4, int(round(sw * scale)))
        sh_s = max(4, int(round(sh * scale)))
        tw_s = max(3, int(round(tw * scale)))
        th_s = max(3, int(round(th * scale)))
        if tw_s > sw_s or th_s > sh_s:
            return None

        resample = Image.Resampling.BOX if scale < 1.0 else Image.Resampling.BILINEAR
        s_gray = search_img.convert("L").resize((sw_s, sh_s), resample)
        t_gray = template_img.convert("L").resize((tw_s, th_s), resample)
        s_buf = s_gray.tobytes()
        t_buf = t_gray.tobytes()
        n = tw_s * th_s
        t_mean = sum(t_buf) / float(n)
        t_centered = [v - t_mean for v in t_buf]
        t_sq = sum(v * v for v in t_centered)
        t_norm = math.sqrt(t_sq)
        is_flat_template = t_norm < 1e-6

        # Build 2D Summed-Area Tables (sat, sat2) in O(sw_s * sh_s) for O(1) patch mean & variance
        stride_sat = sw_s + 1
        sat = [0.0] * ((sh_s + 1) * stride_sat)
        sat2 = [0.0] * ((sh_s + 1) * stride_sat)
        for y in range(sh_s):
            row_in = y * sw_s
            row_cur = (y + 1) * stride_sat
            row_prev = y * stride_sat
            rsum = 0.0
            rsum2 = 0.0
            for x in range(sw_s):
                v = float(s_buf[row_in + x])
                rsum += v
                rsum2 += v * v
                idx_c = row_cur + x + 1
                idx_p = row_prev + x + 1
                sat[idx_c] = sat[idx_p] + rsum
                sat2[idx_c] = sat2[idx_p] + rsum2

        # Pre-slice template rows for faster inner dot product
        t_rows = [t_centered[dy * tw_s : (dy + 1) * tw_s] for dy in range(th_s)]
        max_x = sw_s - tw_s
        max_y = sh_s - th_s
        inv_n = 1.0 / float(n)
        coarse_peaks: list[tuple[float, int, int]] = []

        for y in range(max_y + 1):
            r1 = y * stride_sat
            r2 = (y + th_s) * stride_sat
            for x in range(max_x + 1):
                x2 = x + tw_s
                p_sum = sat[r2 + x2] - sat[r1 + x2] - sat[r2 + x] + sat[r1 + x]
                if is_flat_template:
                    err = 0.0
                    ti = 0
                    for dy in range(th_s):
                        row = (y + dy) * sw_s + x
                        for dx in range(tw_s):
                            err += abs(s_buf[row + dx] - t_buf[ti])
                            ti += 1
                    sc = max(0.0, 1.0 - (err / (n * 255.0)))
                else:
                    p_sum2 = sat2[r2 + x2] - sat2[r1 + x2] - sat2[r2 + x] + sat2[r1 + x]
                    p_var = p_sum2 - (p_sum * p_sum) * inv_n
                    if p_var <= 1e-4:
                        continue
                    # Note: sum((p - p_mean) * t_centered) == sum(p * t_centered) since sum(t_centered) == 0
                    dot = 0.0
                    for dy in range(th_s):
                        row_off = (y + dy) * sw_s + x
                        t_row = t_rows[dy]
                        p_row = s_buf[row_off : row_off + tw_s]
                        for pv, tv in zip(p_row, t_row):
                            dot += pv * tv
                    sc = dot / (math.sqrt(p_var) * t_norm)

                if len(coarse_peaks) < 5:
                    coarse_peaks.append((sc, x, y))
                    coarse_peaks.sort(key=lambda item: item[0], reverse=True)
                elif sc > coarse_peaks[-1][0]:
                    coarse_peaks[-1] = (sc, x, y)
                    coarse_peaks.sort(key=lambda item: item[0], reverse=True)

        if not coarse_peaks:
            return None

        best_score, best_x, best_y = coarse_peaks[0]
        inv = 1.0 / scale
        est_x = int(round(best_x * inv))
        est_y = int(round(best_y * inv))

        # Full-resolution exact refinement around top coarse peaks
        if scale < 0.999 and tw * th <= 25_000 and not is_flat_template:
            full_s = search_img.convert("L").tobytes()
            full_t = template_img.convert("L").tobytes()
            fn = tw * th
            ft_mean = sum(full_t) / float(fn)
            ft_cent = [v - ft_mean for v in full_t]
            ft_norm = math.sqrt(sum(v * v for v in ft_cent))
            if ft_norm >= 1e-6:
                ft_rows = [ft_cent[dy * tw : (dy + 1) * tw] for dy in range(th)]
                fmax_x = sw - tw
                fmax_y = sh - th
                pad = max(3, int(math.ceil(inv * 1.5)))
                refined_best = -1.0
                refined_x = est_x
                refined_y = est_y
                visited: set[tuple[int, int]] = set()
                for _, cx, cy in coarse_peaks[:3]:
                    mx = int(round(cx * inv))
                    my = int(round(cy * inv))
                    rx0 = max(0, mx - pad)
                    rx1 = min(fmax_x, mx + pad)
                    ry0 = max(0, my - pad)
                    ry1 = min(fmax_y, my + pad)
                    for fy in range(ry0, ry1 + 1):
                        for fx in range(rx0, rx1 + 1):
                            if (fx, fy) in visited:
                                continue
                            visited.add((fx, fy))
                            psum = 0.0
                            psum2 = 0.0
                            dot = 0.0
                            for dy in range(th):
                                row_off = (fy + dy) * sw + fx
                                p_row = full_s[row_off : row_off + tw]
                                t_row = ft_rows[dy]
                                for pv, tv in zip(p_row, t_row):
                                    psum += pv
                                    psum2 += pv * pv
                                    dot += pv * tv
                            pvar = psum2 - (psum * psum) / float(fn)
                            if pvar > 1e-4:
                                fsc = dot / (math.sqrt(pvar) * ft_norm)
                                if fsc > refined_best:
                                    refined_best = fsc
                                    refined_x = fx
                                    refined_y = fy
                if refined_best > best_score:
                    return refined_best, refined_x, refined_y

        return best_score, est_x, est_y


class GameOcrDetector:
    """Extracts text lines and bounding boxes from game frames via NekoPilot's local WinRT OCR."""

    def __init__(self, *, ocr_fn: Callable[..., dict[str, Any]] | None = None) -> None:
        self._ocr_fn = ocr_fn

    def _run_default_ocr(self, frame_img: Image.Image, *, language: str = "") -> dict[str, Any]:
        tmp_dir = Path(os.environ.get("TEMP") or tempfile.gettempdir())
        tmp_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = tmp_dir / f"nekopilot_game_ocr_{uuid.uuid4().hex[:10]}.png"
        try:
            frame_img.save(tmp_path, format="PNG", compress_level=1)
            return gui_capture._run_winrt_ocr(str(tmp_path), language=language)
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass

    def detect(
        self,
        frame_img: Image.Image,
        *,
        language: str = "",
        timestamp: float | None = None,
    ) -> tuple[list[dict[str, Any]], list[Detection]]:
        ts = timestamp if timestamp is not None else time.time()
        try:
            if self._ocr_fn is not None:
                ocr_res = self._ocr_fn(frame_img, language=language)
            else:
                ocr_res = self._run_default_ocr(frame_img, language=language)
        except Exception:
            return [], []

        raw_lines = ocr_res.get("lines") if isinstance(ocr_res, dict) else None
        if not isinstance(raw_lines, list):
            return [], []

        lines_out: list[dict[str, Any]] = []
        dets: list[Detection] = []
        for ln in raw_lines:
            if not isinstance(ln, dict):
                continue
            text = str(ln.get("text") or "").strip()
            if not text:
                continue
            bbox_raw = ln.get("bbox")
            if isinstance(bbox_raw, dict):
                bx = int(bbox_raw.get("x") or 0)
                by = int(bbox_raw.get("y") or 0)
                bw = max(1, int(bbox_raw.get("w") or 0))
                bh = max(1, int(bbox_raw.get("h") or 0))
            elif isinstance(bbox_raw, (list, tuple)) and len(bbox_raw) == 4:
                bx, by, bw, bh = int(bbox_raw[0]), int(bbox_raw[1]), max(1, int(bbox_raw[2])), max(1, int(bbox_raw[3]))
            elif "x" in ln and "y" in ln:
                bx = int(ln.get("x") or 0)
                by = int(ln.get("y") or 0)
                bw = max(1, int(ln.get("w") or ln.get("width") or 1))
                bh = max(1, int(ln.get("h") or ln.get("height") or 1))
            elif "left" in ln and "top" in ln:
                bx = int(ln.get("left") or 0)
                by = int(ln.get("top") or 0)
                bw = max(1, int(ln.get("width") or ln.get("w") or 1))
                bh = max(1, int(ln.get("height") or ln.get("h") or 1))
            else:
                bx, by, bw, bh = 0, 0, 1, 1

            lines_out.append({"text": text, "bbox": [bx, by, bw, bh]})
            dets.append(
                Detection(
                    label=text,
                    confidence=float(ln.get("confidence", 0.85)),
                    bbox=(bx, by, bw, bh),
                    center=(bx + bw // 2, by + bh // 2),
                    source="ocr",
                    timestamp=ts,
                )
            )
        return lines_out, dets


class OnnxObjectDetector:
    """Optional Tier-2 local ONNX Runtime detector (activates cleanly when onnxruntime + model are supplied)."""

    def __init__(self, model_path: str | Path | None = None, labels: list[str] | None = None) -> None:
        self.model_path = Path(model_path) if model_path else None
        self.labels = list(labels or [])
        self._session: Any = None

    @staticmethod
    def is_available() -> bool:
        return (
            importlib.util.find_spec("onnxruntime") is not None
            and importlib.util.find_spec("numpy") is not None
        )

    def load(self) -> bool:
        if not self.is_available() or self.model_path is None or not self.model_path.exists():
            return False
        import onnxruntime as ort  # type: ignore

        self._session = ort.InferenceSession(str(self.model_path), providers=["CPUExecutionProvider"])
        return True

    def detect(self, frame_img: Image.Image, *, conf_threshold: float = 0.5) -> list[Detection]:
        if self._session is None:
            return []
        # Minimal generic detection interface for future YOLO/SSD ONNX models
        return []


class VisionBridgeAnalyzer:
    """Budgeted Tier-3 complex scene analyzer delegating to NekoPilot Vision Bridge."""

    def __init__(
        self,
        *,
        max_calls: int = 3,
        analyze_fn: Callable[..., dict[str, Any]] | None = None,
    ) -> None:
        self.max_calls = max(0, int(max_calls))
        self.calls_used = 0
        self._analyze_fn = analyze_fn or image_utils.analyze_image_via_vision_bridge

    def can_call(self) -> bool:
        return self.calls_used < self.max_calls

    def analyze(self, frame_img: Image.Image, prompt: str) -> str:
        if not self.can_call():
            return ""
        try:
            vcfg = image_utils.resolve_vision_bridge_config()
            if not vcfg.get("api_key"):
                return ""
        except Exception:
            return ""
        raw_bytes, fmt, _, _ = image_utils.encode_pil_image(frame_img, "jpeg", 78, 1024, 240_000)
        self.calls_used += 1
        res = self._analyze_fn(raw_bytes, f"image/{fmt}", prompt)
        return str(res.get("answer") or res.get("text") or "").strip()
