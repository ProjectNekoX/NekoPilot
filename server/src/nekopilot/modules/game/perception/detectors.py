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
from nekopilot.modules.game.addons import ensure_windows_vc_runtime_loaded, is_addon_enabled
from nekopilot.modules.game.perception.models import (
    ColorTargetSpec,
    Detection,
    VisionAnalysisResult,
)


def available_perception_backends(config: Any | None = None) -> dict[str, bool]:
    """Report which local/optional vision backends are installed and enabled in the active environment."""
    vision_ok = False
    try:
        vision_ok = bool(image_utils.resolve_vision_bridge_config().get("configured"))
    except Exception:
        vision_ok = False
    has_numpy = importlib.util.find_spec("numpy") is not None
    return {
        "pillow": True,
        "opencv": is_addon_enabled("opencv", config=config) and importlib.util.find_spec("cv2") is not None and has_numpy,
        "onnxruntime": is_addon_enabled("onnxruntime", config=config)
        and importlib.util.find_spec("onnxruntime") is not None
        and has_numpy,
        "winrt_ocr": True,
        "vision_bridge": vision_ok,
    }


class FrameDiffDetector:
    """Computes fast inter-frame motion ratio and changed bounding box."""

    def __init__(self, *, diff_threshold: int = 18, work_size: tuple[int, int] = (160, 90)) -> None:
        self.diff_threshold = max(1, int(diff_threshold))
        self.work_size = work_size
        self._prev_small: Image.Image | None = None
        self._diff_lut: list[int] = [255 if i >= self.diff_threshold else 0 for i in range(256)]

    def reset(self) -> None:
        self._prev_small = None

    def compute(self, frame_img: Image.Image) -> tuple[float, tuple[int, int, int, int] | None]:
        gray_small = frame_img.convert("L").resize(self.work_size, Image.Resampling.BILINEAR)
        if self._prev_small is None or self._prev_small.size != gray_small.size:
            self._prev_small = gray_small
            return 0.0, None

        diff = ImageChops.difference(self._prev_small, gray_small)
        self._prev_small = gray_small

        w_s, h_s = gray_small.size
        mask = diff.point(self._diff_lut)
        bbox = mask.getbbox()
        if bbox is None:
            return 0.0, None

        changed = int(mask.histogram()[255])
        total = max(1, w_s * h_s)
        ratio = round(changed / float(total), 4)

        min_x, min_y, max_x_excl, max_y_excl = bbox
        sx = frame_img.width / float(w_s)
        sy = frame_img.height / float(h_s)
        bx = int(min_x * sx)
        by = int(min_y * sy)
        bw = max(1, int((max_x_excl - min_x) * sx))
        bh = max(1, int((max_y_excl - min_y) * sy))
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
        full_channels = work.split()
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
                if x1 <= x0 or y1 <= y0:
                    continue
                r_ch, g_ch, b_ch = (ch.crop((x0, y0, x1, y1)) for ch in full_channels)
            else:
                x0, y0 = 0, 0
                r_ch, g_ch, b_ch = full_channels

            lut_r = [255 if abs(i - tr) <= tol else 0 for i in range(256)]
            lut_g = [255 if abs(i - tg) <= tol else 0 for i in range(256)]
            lut_b = [255 if abs(i - tb) <= tol else 0 for i in range(256)]
            mask = ImageChops.darker(
                ImageChops.darker(r_ch.point(lut_r), g_ch.point(lut_g)),
                b_ch.point(lut_b),
            )
            bbox = mask.getbbox()
            if bbox is None:
                continue

            count = int(mask.histogram()[255])
            if count >= min_px_scaled:
                mx0, my0, mx1, my1 = bbox
                min_x = mx0 + x0
                min_y = my0 + y0
                box_w = mx1 - mx0
                box_h = my1 - my0
                inv = 1.0 / scale
                bx = int(round(min_x * inv))
                by = int(round(min_y * inv))
                bw = max(1, int(round(box_w * inv)))
                bh = max(1, int(round(box_h * inv)))
                box_area = max(1, box_w * box_h)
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
    """Template matching via OpenCV TM_CCOEFF_NORMED when installed & enabled, else pure-Pillow coarse-to-fine NCC."""

    def __init__(self) -> None:
        pass

    @staticmethod
    def _use_opencv() -> bool:
        return (
            is_addon_enabled("opencv")
            and importlib.util.find_spec("cv2") is not None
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

        use_cv2 = self._use_opencv()
        if use_cv2:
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
            metadata={"engine": "opencv" if use_cv2 else "pillow_ncc"},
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
            is_addon_enabled("onnxruntime")
            and importlib.util.find_spec("onnxruntime") is not None
            and importlib.util.find_spec("numpy") is not None
        )

    def load(self) -> bool:
        if not self.is_available() or self.model_path is None or not self.model_path.exists():
            return False
        ensure_windows_vc_runtime_loaded()
        import onnxruntime as ort  # type: ignore

        self._session = ort.InferenceSession(str(self.model_path), providers=["CPUExecutionProvider"])
        return True

    def detect(self, frame_img: Image.Image, *, conf_threshold: float = 0.5) -> list[Detection]:
        if self._session is None:
            return []
        # Minimal generic detection interface for future YOLO/SSD ONNX models
        return []


class VisionBridgeAnalyzer:
    """Budgeted Tier-3 complex scene analyzer delegating to NekoPilot Vision Bridge (G2.1)."""

    def __init__(
        self,
        *,
        max_calls: int = 5,
        min_interval_sec: float = 1.5,
        cache_ttl_sec: float = 3.0,
        max_reuse_motion_ratio: float = 0.06,
        analyze_fn: Callable[..., dict[str, Any]] | None = None,
    ) -> None:
        self.max_calls = max(0, int(max_calls))
        self.min_interval_sec = max(0.0, float(min_interval_sec))
        self.cache_ttl_sec = max(0.0, float(cache_ttl_sec))
        self.max_reuse_motion_ratio = max(0.0, float(max_reuse_motion_ratio))
        self.calls_used = 0
        self._analyze_fn = analyze_fn or image_utils.analyze_image_via_vision_bridge
        self._last_call_mono: float = 0.0
        self._last_ok_result: VisionAnalysisResult | None = None
        self._last_ok_prompt: str = ""
        self._last_ok_mono: float = 0.0
        self._last_ok_window_id: int = 0
        self._last_ok_frame_id: int = 0
        self._last_ok_backend_frame_id: int = 0
        self._last_ok_timestamp: float = 0.0

    def can_call(self) -> bool:
        return self.calls_used < self.max_calls

    def reset_budget(self) -> None:
        self.calls_used = 0
        self._last_call_mono = 0.0
        self._last_ok_result = None
        self._last_ok_prompt = ""
        self._last_ok_mono = 0.0
        self._last_ok_window_id = 0
        self._last_ok_frame_id = 0
        self._last_ok_backend_frame_id = 0
        self._last_ok_timestamp = 0.0

    @staticmethod
    def _extract_vision_text(res: Any) -> str:
        """Read normalized text from Vision Bridge response supporting 'analysis', 'answer', and 'text'."""
        if not isinstance(res, dict):
            return str(res or "").strip()
        for key in ("analysis", "answer", "text"):
            val = res.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        return ""

    def analyze_detailed(
        self,
        frame_img: Image.Image,
        prompt: str,
        *,
        force: bool = False,
        window_id: int = 0,
        frame_id: int = 0,
        backend_frame_id: int = 0,
        frame_timestamp: float = 0.0,
        motion_ratio: float = 0.0,
    ) -> VisionAnalysisResult:
        """Invoke Vision Bridge with unified contract, error handling, timing, and scene-aware cooldown cache."""
        now_mono = time.monotonic()
        norm_prompt = (prompt or "").strip()

        # Check Vision Bridge configuration (supports API-key providers AND local key-less Ollama VLM)
        try:
            vcfg = image_utils.resolve_vision_bridge_config()
            is_configured = bool(vcfg.get("configured") or vcfg.get("api_key"))
            provider = str(vcfg.get("provider") or "")
            model = str(vcfg.get("model") or "")
        except Exception as exc:
            return VisionAnalysisResult(
                status="ERROR",
                ok=False,
                error=f"Failed to resolve Vision Bridge config: {exc}",
            )

        if not is_configured:
            return VisionAnalysisResult(
                status="UNCONFIGURED",
                ok=False,
                provider=provider,
                model=model,
                error="Vision Bridge is not configured.",
            )

        # Cooldown guard prevents rapid consecutive frames from redundantly calling the VLM.
        # Historical cache is ONLY reused as a reference when prompt matches, TTL is valid, and scene did not shift.
        if (
            not force
            and self.min_interval_sec > 0.0
            and self._last_call_mono > 0.0
            and (now_mono - self._last_call_mono) < self.min_interval_sec
        ):
            cache_age_sec = (now_mono - self._last_ok_mono) if self._last_ok_mono > 0.0 else float("inf")
            same_window = (int(window_id) == self._last_ok_window_id) or (
                int(window_id) == 0 and self._last_ok_window_id == 0
            )
            can_reuse_cache = (
                self._last_ok_result is not None
                and same_window
                and self._last_ok_prompt == norm_prompt
                and cache_age_sec <= self.cache_ttl_sec
                and float(motion_ratio) <= self.max_reuse_motion_ratio
            )
            if can_reuse_cache and self._last_ok_result is not None:
                return self._last_ok_result.model_copy(
                    update={
                        "status": "SKIPPED_COOLDOWN",
                        "ok": False,
                        "cached": True,
                        "cache_age_ms": round(cache_age_sec * 1000.0, 1),
                        "source_window_id": self._last_ok_window_id,
                        "source_frame_id": self._last_ok_frame_id,
                        "source_backend_frame_id": self._last_ok_backend_frame_id,
                        "source_timestamp": self._last_ok_timestamp,
                        "elapsed_ms": 0.0,
                    }
                )
            invalidation_reasons: list[str] = []
            if self._last_ok_result is None:
                invalidation_reasons.append("no_prior_result")
            else:
                if not same_window:
                    invalidation_reasons.append("window_changed")
                if self._last_ok_prompt != norm_prompt:
                    invalidation_reasons.append("prompt_changed")
                if cache_age_sec > self.cache_ttl_sec:
                    invalidation_reasons.append("cache_expired")
                if float(motion_ratio) > self.max_reuse_motion_ratio:
                    invalidation_reasons.append(f"scene_changed(motion={motion_ratio:.3f})")
            return VisionAnalysisResult(
                status="SKIPPED_COOLDOWN",
                ok=False,
                text="",
                cached=False,
                provider=provider,
                model=model,
                error=(
                    f"Vision cooldown active ({self.min_interval_sec:.1f}s); "
                    f"stale cache not reused ({', '.join(invalidation_reasons) or 'invalidated'})."
                ),
            )

        if not self.can_call():
            return VisionAnalysisResult(
                status="SKIPPED_BUDGET",
                ok=False,
                provider=provider,
                model=model,
                error=f"Vision call budget exhausted ({self.calls_used}/{self.max_calls}).",
            )

        t0 = time.monotonic()
        try:
            raw_bytes, fmt, _, _ = image_utils.encode_pil_image(frame_img, "jpeg", 78, 1280, 260_000)
            self.calls_used += 1
            self._last_call_mono = time.monotonic()
            res = self._analyze_fn(raw_bytes, f"image/{fmt}", norm_prompt)
        except Exception as exc:
            return VisionAnalysisResult(
                status="ERROR",
                ok=False,
                provider=provider,
                model=model,
                error=f"{type(exc).__name__}: {exc}",
                elapsed_ms=round((time.monotonic() - t0) * 1000.0, 2),
            )

        elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
        if not isinstance(res, dict):
            return VisionAnalysisResult(
                status="ERROR",
                ok=False,
                provider=provider,
                model=model,
                error=f"Unexpected Vision Bridge response type: {type(res).__name__}",
                elapsed_ms=elapsed_ms,
            )

        resp_provider = str(res.get("provider") or provider)
        resp_model = str(res.get("model") or model)

        if res.get("ok") is False:
            return VisionAnalysisResult(
                status="ERROR",
                ok=False,
                provider=resp_provider,
                model=resp_model,
                error=str(res.get("error") or "Vision Bridge returned ok=False."),
                elapsed_ms=elapsed_ms,
            )

        text = self._extract_vision_text(res)
        if not text:
            return VisionAnalysisResult(
                status="EMPTY",
                ok=False,
                provider=resp_provider,
                model=resp_model,
                error="Vision Bridge succeeded but returned empty analysis text.",
                elapsed_ms=elapsed_ms,
            )

        src_ts = float(frame_timestamp) if frame_timestamp else time.time()
        result = VisionAnalysisResult(
            status="OK",
            ok=True,
            text=text,
            provider=resp_provider,
            model=resp_model,
            elapsed_ms=elapsed_ms,
            cached=False,
            cache_age_ms=0.0,
            source_window_id=int(window_id),
            source_frame_id=int(frame_id),
            source_backend_frame_id=int(backend_frame_id),
            source_timestamp=round(src_ts, 4),
        )
        self._last_ok_result = result
        self._last_ok_prompt = norm_prompt
        self._last_ok_mono = time.monotonic()
        self._last_ok_window_id = int(window_id)
        self._last_ok_frame_id = int(frame_id)
        self._last_ok_backend_frame_id = int(backend_frame_id)
        self._last_ok_timestamp = round(src_ts, 4)
        return result

    def analyze(self, frame_img: Image.Image, prompt: str, *, force: bool = False) -> str:
        """Backward-compatible helper returning fresh analysis text (or empty string on failure/skip)."""
        res = self.analyze_detailed(frame_img, prompt, force=force)
        return res.text if res.ok else ""
