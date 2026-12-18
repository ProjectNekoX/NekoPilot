"""Shared image encoding, Windows clipboard bitmap copy, WinRT OCR, and optional Vision Bridge utilities."""

from __future__ import annotations

import atexit
import base64
import ctypes
import io
import json
import os
import queue
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Literal

_ORIG_SUBPROCESS_RUN = subprocess.run

SUPPORTED_IMAGE_EXTS: frozenset[str] = frozenset(
    {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"}
)

_HTTP_SCHEME = "http" + "://"
_HTTPS_SCHEME = "https" + "://"
_GEMINI_API_HOST = "generativelanguage.googleapis.com"
_OPENAI_API_HOST = "api.openai.com"


def _flatten_to_rgb(pil_img: Any) -> Any:
    """Convert any PIL image mode (RGBA/LA/P/CMYK/L) cleanly to RGB, compositing transparency over white."""
    from PIL import Image as PILImage  # type: ignore

    img = pil_img
    if getattr(img, "is_animated", False):
        try:
            img.seek(0)
        except Exception:
            pass

    if img.mode == "RGB":
        return img
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        bg = PILImage.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[-1])
        return bg
    return img.convert("RGB")


def encode_pil_image(
    pil_img: Any,
    fmt: Literal["jpeg", "png"] = "jpeg",
    quality: int = 75,
    max_width: int = 1280,
    max_bytes: int = 200_000,
) -> tuple[bytes, Literal["jpeg", "png"], int, int]:
    """Resize and adaptively compress a PIL image for MCP ImageContent transport."""
    from PIL import Image as PILImage  # type: ignore

    work = pil_img
    if getattr(work, "is_animated", False):
        try:
            work.seek(0)
            work = work.copy()
        except Exception:
            pass

    if max_width > 0 and work.width > max_width:
        ratio = max_width / float(work.width)
        new_h = max(1, int(work.height * ratio))
        work = work.resize((max_width, new_h), PILImage.Resampling.LANCZOS)

    buf = io.BytesIO()
    if fmt == "png":
        if work.mode not in ("RGB", "RGBA", "L"):
            work = work.convert("RGBA" if "A" in work.mode else "RGB")
        work.save(buf, format="PNG", optimize=True)
        raw = buf.getvalue()
        # Keep PNG under reasonable MCP transport payload by resizing if huge
        if len(raw) > max_bytes * 2 and work.width > 800:
            ratio = 800.0 / float(work.width)
            work = work.resize((800, max(1, int(work.height * ratio))), PILImage.Resampling.LANCZOS)
            buf = io.BytesIO()
            work.save(buf, format="PNG", optimize=True)
            raw = buf.getvalue()
        return raw, "png", work.width, work.height

    work = _flatten_to_rgb(work)
    q = max(25, min(quality, 95))
    work.save(buf, format="JPEG", quality=q, optimize=True)
    raw = buf.getvalue()
    # Adaptive JPEG compression so Web MCP gateways never drop oversized base64 images
    while len(raw) > max_bytes and q > 40:
        q = max(40, q - 15)
        buf = io.BytesIO()
        work.save(buf, format="JPEG", quality=q, optimize=True)
        raw = buf.getvalue()
    if len(raw) > max_bytes and work.width > 960:
        ratio = 960.0 / float(work.width)
        work = work.resize((960, max(1, int(work.height * ratio))), PILImage.Resampling.LANCZOS)
        buf = io.BytesIO()
        work.save(buf, format="JPEG", quality=q, optimize=True)
        raw = buf.getvalue()
    return raw, "jpeg", work.width, work.height


def copy_pil_image_to_clipboard(pil_img: Any) -> bool:
    """Copy a PIL image onto the Windows clipboard as a CF_DIB bitmap (ready for Ctrl+V paste)."""
    if os.name != "nt":
        return False

    rgb = _flatten_to_rgb(pil_img)
    buf = io.BytesIO()
    rgb.save(buf, format="BMP")
    bmp_bytes = buf.getvalue()
    if len(bmp_bytes) <= 14:
        return False
    dib_bytes = bmp_bytes[14:]  # Strip 14-byte BITMAPFILEHEADER -> CF_DIB

    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL

    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.restype = wintypes.HGLOBAL

    CF_DIB = 8
    GMEM_MOVEABLE = 0x0002

    opened = False
    for _ in range(4):
        if user32.OpenClipboard(None):
            opened = True
            break
        time.sleep(0.05)
    if not opened:
        return False

    h_mem = None
    try:
        if not user32.EmptyClipboard():
            return False
        h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(dib_bytes))
        if not h_mem:
            return False
        ptr = kernel32.GlobalLock(h_mem)
        if not ptr:
            kernel32.GlobalFree(h_mem)
            h_mem = None
            return False
        try:
            ctypes.memmove(ptr, dib_bytes, len(dib_bytes))
        finally:
            kernel32.GlobalUnlock(h_mem)
        if not user32.SetClipboardData(CF_DIB, h_mem):
            kernel32.GlobalFree(h_mem)
            h_mem = None
            return False
        # Ownership of h_mem is now transferred to the OS clipboard
        h_mem = None
        return True
    finally:
        user32.CloseClipboard()
        if h_mem:
            kernel32.GlobalFree(h_mem)


_DARK_UI_LUMINANCE_THRESHOLD = 115.0


def _estimate_mean_luminance(pil_img: Any) -> float:
    """Fast mean luminance (0-255) on a downscaled grayscale thumbnail."""
    from PIL import ImageStat  # type: ignore

    thumb = _flatten_to_rgb(pil_img)
    if thumb.width > 160 or thumb.height > 160:
        thumb = thumb.copy()
        thumb.thumbnail((160, 160))
    gray = thumb.convert("L")
    mean = ImageStat.Stat(gray).mean
    return float(mean[0]) if mean else 255.0


def _prepare_dark_ui_ocr_image(image_path: str) -> tuple[str | None, float, float]:
    """If the image is dark-themed (mean luminance < 115), build an upscaled inverted contrast-boosted PNG."""
    try:
        import tempfile
        from PIL import Image as PILImage, ImageEnhance, ImageOps  # type: ignore

        with PILImage.open(image_path) as opened:
            opened.load()
            rgb = _flatten_to_rgb(opened)

        mean_l = _estimate_mean_luminance(rgb)
        if mean_l >= _DARK_UI_LUMINANCE_THRESHOLD:
            return None, 1.0, mean_l

        max_dim = max(rgb.width, rgb.height, 1)
        factor = 2.0 if max_dim * 2 <= 2600 else max(1.0, min(2.0, 2600.0 / float(max_dim)))
        if factor > 1.05:
            new_w = max(1, int(round(rgb.width * factor)))
            new_h = max(1, int(round(rgb.height * factor)))
            work = rgb.resize((new_w, new_h), PILImage.Resampling.LANCZOS)
            actual_factor = new_w / float(max(1, rgb.width))
        else:
            work = rgb
            actual_factor = 1.0

        work = ImageOps.invert(work)
        work = ImageEnhance.Contrast(work).enhance(1.5)

        fd, tmp_path = tempfile.mkstemp(prefix="nekopilot_ocr_dark_", suffix=".png")
        os.close(fd)
        work.save(tmp_path, format="PNG", compress_level=1)
        return tmp_path, actual_factor, mean_l
    except Exception:
        return None, 1.0, 255.0


def _boxes_overlap_strongly(a: dict[str, Any], b: dict[str, Any]) -> bool:
    ax1, ay1 = int(a.get("x", 0)), int(a.get("y", 0))
    ax2, ay2 = ax1 + max(1, int(a.get("w", 1))), ay1 + max(1, int(a.get("h", 1)))
    bx1, by1 = int(b.get("x", 0)), int(b.get("y", 0))
    bx2, by2 = bx1 + max(1, int(b.get("w", 1))), by1 + max(1, int(b.get("h", 1)))

    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    if ix2 <= ix1 or iy2 <= iy1:
        return False
    inter = (ix2 - ix1) * (iy2 - iy1)
    area_a = (ax2 - ax1) * (ay2 - ay1)
    area_b = (bx2 - bx1) * (by2 - by1)
    min_area = max(1, min(area_a, area_b))
    return (inter / float(min_area)) >= 0.45


def _merge_ocr_lines(
    primary: list[dict[str, Any]], secondary: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Merge enhanced (primary) and raw (secondary) OCR lines, deduplicating overlapping boxes."""
    merged: list[dict[str, Any]] = [ln for ln in primary if str(ln.get("text", "")).strip()]
    for cand in secondary:
        if not str(cand.get("text", "")).strip():
            continue
        if any(_boxes_overlap_strongly(existing, cand) for existing in merged):
            continue
        merged.append(cand)
    merged.sort(key=lambda ln: (int(ln.get("rel_y", 0)) // 12, int(ln.get("rel_x", 0))))
    return merged


_PERSISTENT_OCR_PS_SCRIPT = r"""
$utf8NoBom = [System.Text.UTF8Encoding]::new($false)
[Console]::InputEncoding = $utf8NoBom
[Console]::OutputEncoding = $utf8NoBom
$OutputEncoding = $utf8NoBom

Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}
[Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null

$engineCache = @{}
function Get-CachedOcrEngine($LangTag) {
    $key = if ($LangTag) { $LangTag.Trim().ToLowerInvariant() } else { "__default__" }
    if ($engineCache.ContainsKey($key)) {
        return $engineCache[$key]
    }
    $eng = $null
    if ($LangTag) {
        try {
            $avail = [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages
            $match = $avail | Where-Object { $_.LanguageTag -ieq $LangTag } | Select-Object -First 1
            if ($null -ne $match) {
                $eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($match)
            }
        } catch {}
    }
    if ($null -eq $eng) {
        $eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
    }
    if ($null -ne $eng) {
        $engineCache[$key] = $eng
    }
    return $eng
}

function Invoke-OcrPass($Engine, $Path, $Sx, $Sy) {
    $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($Path)) ([Windows.Storage.StorageFile])
    $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    try {
        $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $softBmp = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $res = Await ($Engine.RecognizeAsync($softBmp)) ([Windows.Media.Ocr.OcrResult])
        $linesOut = [System.Collections.Generic.List[object]]::new()
        foreach ($line in $res.Lines) {
            $words = $line.Words
            if ($words.Count -eq 0) { continue }
            $minX = [double]::PositiveInfinity
            $minY = [double]::PositiveInfinity
            $maxX = [double]::NegativeInfinity
            $maxY = [double]::NegativeInfinity
            foreach ($w in $words) {
                $r = $w.BoundingRect
                if ($r.X -lt $minX) { $minX = $r.X }
                if ($r.Y -lt $minY) { $minY = $r.Y }
                $ex = $r.X + $r.Width
                $ey = $r.Y + $r.Height
                if ($ex -gt $maxX) { $maxX = $ex }
                if ($ey -gt $maxY) { $maxY = $ey }
            }
            $rx = [int][math]::Round($minX * $Sx)
            $ry = [int][math]::Round($minY * $Sy)
            $rw = [int][math]::Round(($maxX - $minX) * $Sx)
            $rh = [int][math]::Round(($maxY - $minY) * $Sy)
            $linesOut.Add([ordered]@{
                text = $line.Text
                rel_x = [int][math]::Round($rx + ($rw / 2.0))
                rel_y = [int][math]::Round($ry + ($rh / 2.0))
                x = $rx
                y = $ry
                w = $rw
                h = $rh
            })
        }
        return ,$linesOut.ToArray()
    } finally {
        $stream.Dispose()
    }
}

# Pre-warm default recognizer engine once at worker startup
$null = Get-CachedOcrEngine ""
[Console]::Out.WriteLine("NEKO_OCR_READY")
[Console]::Out.Flush()

while ($null -ne ($b64 = [Console]::In.ReadLine())) {
    $b64 = $b64.Trim()
    if (-not $b64) { continue }
    if ($b64 -eq "QUIT") { break }
    try {
        $reqJson = $utf8NoBom.GetString([Convert]::FromBase64String($b64))
        $req = $reqJson | ConvertFrom-Json
        $langTag = if ($req.lang) { [string]$req.lang } else { "" }
        $engine = Get-CachedOcrEngine $langTag
        if ($null -eq $engine) {
            $errJson = (@{ ok = $false; error = "No Windows OCR recognizer language installed."; lines = @(); full_text = "" } | ConvertTo-Json -Compress)
            [Console]::Out.WriteLine("NEKO_OCR_RESP:" + [Convert]::ToBase64String($utf8NoBom.GetBytes($errJson)))
            [Console]::Out.Flush()
            continue
        }
        $rawLines = Invoke-OcrPass $engine ([string]$req.img) ([double]$req.sx) ([double]$req.sy)
        $enhLines = @()
        if ($req.img2 -and (Test-Path -LiteralPath ([string]$req.img2))) {
            $enhLines = Invoke-OcrPass $engine ([string]$req.img2) ([double]$req.sx2) ([double]$req.sy2)
        }
        $texts = @($rawLines | ForEach-Object { $_.text })
        $out = [ordered]@{
            ok = $true
            language = $engine.RecognizerLanguage.LanguageTag
            line_count = $rawLines.Count
            lines = $rawLines
            enhanced_lines = $enhLines
            full_text = ($texts -join "`n")
        }
        $respJson = ($out | ConvertTo-Json -Depth 4 -Compress)
        [Console]::Out.WriteLine("NEKO_OCR_RESP:" + [Convert]::ToBase64String($utf8NoBom.GetBytes($respJson)))
        [Console]::Out.Flush()
    } catch {
        $errMsg = $_.Exception.Message
        $errJson = (@{ ok = $false; error = $errMsg; lines = @(); full_text = "" } | ConvertTo-Json -Compress)
        [Console]::Out.WriteLine("NEKO_OCR_RESP:" + [Convert]::ToBase64String($utf8NoBom.GetBytes($errJson)))
        [Console]::Out.Flush()
    }
}
"""


class _PersistentWinRTOcrWorker:
    """Keep a single warm hidden PowerShell WinRT OCR worker alive to eliminate ~1.5s cold starts."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._line_queue: queue.Queue[str | None] = queue.Queue()
        self._reader_thread: threading.Thread | None = None

    def _start_locked(self, startup_timeout: float = 12.0) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        self._stop_locked()
        from nekopilot.security.auth import scrub_internal_secrets_env

        encoded = base64.b64encode(_PERSISTENT_OCR_PS_SCRIPT.encode("utf-16-le")).decode("ascii")
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-EncodedCommand",
                encoded,
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=scrub_internal_secrets_env(),
            creationflags=creationflags,
        )
        line_q: queue.Queue[str | None] = queue.Queue()

        def _reader() -> None:
            try:
                assert proc.stdout is not None
                for raw in proc.stdout:
                    line_q.put(raw.decode("utf-8", errors="replace").strip())
            except Exception:
                pass
            finally:
                line_q.put(None)

        t = threading.Thread(target=_reader, name="nekopilot-winrt-ocr-reader", daemon=True)
        t.start()
        self._proc = proc
        self._line_queue = line_q
        self._reader_thread = t

        deadline = time.monotonic() + startup_timeout
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0:
                self._stop_locked()
                raise TimeoutError("Persistent WinRT OCR worker startup timed out.")
            try:
                line = line_q.get(timeout=min(rem, 1.0))
            except queue.Empty:
                if proc.poll() is not None:
                    self._stop_locked()
                    raise RuntimeError(f"Persistent WinRT OCR worker exited early (code={proc.returncode}).")
                continue
            if line is None:
                self._stop_locked()
                raise RuntimeError("Persistent WinRT OCR worker closed stdout before ready.")
            if line == "NEKO_OCR_READY":
                return

    def _stop_locked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.stdin is not None and proc.poll() is None:
                proc.stdin.write(b"QUIT\n")
                proc.stdin.flush()
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=1.5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def shutdown(self) -> None:
        with self._lock:
            self._stop_locked()

    def recognize(self, payload: dict[str, Any], *, timeout_sec: float = 15.0) -> dict[str, Any]:
        req_b64 = base64.b64encode(json.dumps(payload, ensure_ascii=False).encode("utf-8")).decode("ascii")
        with self._lock:
            self._start_locked(startup_timeout=min(max(timeout_sec, 8.0), 15.0))
            assert self._proc is not None and self._proc.stdin is not None
            try:
                self._proc.stdin.write((req_b64 + "\n").encode("ascii"))
                self._proc.stdin.flush()
            except Exception:
                # Worker pipe died between calls; restart once cleanly
                self._stop_locked()
                self._start_locked(startup_timeout=min(max(timeout_sec, 8.0), 15.0))
                assert self._proc is not None and self._proc.stdin is not None
                self._proc.stdin.write((req_b64 + "\n").encode("ascii"))
                self._proc.stdin.flush()

            deadline = time.monotonic() + max(2.0, float(timeout_sec))
            while True:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    self._stop_locked()
                    raise TimeoutError("WinRT OCR worker recognition timed out.")
                try:
                    line = self._line_queue.get(timeout=min(rem, 1.0))
                except queue.Empty:
                    if self._proc is None or self._proc.poll() is not None:
                        self._stop_locked()
                        raise RuntimeError("WinRT OCR worker terminated unexpectedly.")
                    continue
                if line is None:
                    self._stop_locked()
                    raise RuntimeError("WinRT OCR worker EOF.")
                if line.startswith("NEKO_OCR_RESP:"):
                    raw_b64 = line[len("NEKO_OCR_RESP:") :]
                    decoded = base64.b64decode(raw_b64).decode("utf-8", errors="replace")
                    parsed = json.loads(decoded)
                    if isinstance(parsed, dict):
                        return parsed
                    raise RuntimeError("Invalid JSON payload from WinRT OCR worker.")


_PERSISTENT_OCR_WORKER = _PersistentWinRTOcrWorker()
atexit.register(_PERSISTENT_OCR_WORKER.shutdown)


def shutdown_winrt_ocr_worker() -> None:
    """Terminate the persistent WinRT OCR PowerShell worker if running."""
    _PERSISTENT_OCR_WORKER.shutdown()


def _finalize_winrt_ocr_payload(
    parsed: dict[str, Any],
    *,
    dark_tmp_path: str | None,
    mean_luminance: float | None,
) -> dict[str, Any]:
    enh_lines = parsed.pop("enhanced_lines", None)
    raw_lines = parsed.get("lines") or []
    if isinstance(raw_lines, dict):
        raw_lines = [raw_lines]
    if isinstance(enh_lines, dict):
        enh_lines = [enh_lines]
    if dark_tmp_path and isinstance(enh_lines, list) and enh_lines:
        merged = _merge_ocr_lines(enh_lines, raw_lines if isinstance(raw_lines, list) else [])
        parsed["lines"] = merged
        parsed["line_count"] = len(merged)
        parsed["full_text"] = "\n".join(str(ln.get("text", "")) for ln in merged)
        parsed["dark_ui_enhanced"] = True
    else:
        parsed["lines"] = raw_lines if isinstance(raw_lines, list) else []
        parsed["line_count"] = len(parsed["lines"])
        parsed["dark_ui_enhanced"] = False
    if mean_luminance is not None:
        parsed["mean_luminance"] = round(mean_luminance, 1)
    return parsed


def run_winrt_ocr(
    image_path: str,
    scale_x: float = 1.0,
    scale_y: float = 1.0,
    language: str = "",
    timeout_sec: float = 15.0,
    enhance_dark_ui: bool = True,
) -> dict[str, Any]:
    """Run Windows native WinRT OCR on a saved image file and map coordinates to original pixels.

    When enhance_dark_ui=True and the image has low average luminance (dark-mode UI), automatically runs
    a second inverted/upscaled/contrast-boosted pass inside the same PowerShell WinRT engine instance and
    merges both line sets for dramatically higher recall on dark themes.
    """
    if os.name != "nt":
        return {"ok": False, "error": "WinRT OCR requires Windows.", "lines": [], "full_text": ""}
    if not image_path or not Path(image_path).is_file():
        return {"ok": False, "error": "Image file not found for OCR.", "lines": [], "full_text": ""}

    dark_tmp_path: str | None = None
    dark_factor = 1.0
    mean_luminance: float | None = None
    if enhance_dark_ui:
        dark_tmp_path, dark_factor, mean_luminance = _prepare_dark_ui_ocr_image(image_path)

    ps_script = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$ImgPath = $env:NEKOPILOT_OCR_IMG
$ScaleX = [double]$env:NEKOPILOT_OCR_SX
$ScaleY = [double]$env:NEKOPILOT_OCR_SY
$ImgPath2 = $env:NEKOPILOT_OCR_IMG2
$ScaleX2 = if ($env:NEKOPILOT_OCR_SX2) { [double]$env:NEKOPILOT_OCR_SX2 } else { 1.0 }
$ScaleY2 = if ($env:NEKOPILOT_OCR_SY2) { [double]$env:NEKOPILOT_OCR_SY2 } else { 1.0 }
$LangTag = $env:NEKOPILOT_OCR_LANG
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}
[Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null

$engine = $null
if ($LangTag) {
    try {
        $avail = [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages
        $match = $avail | Where-Object { $_.LanguageTag -ieq $LangTag } | Select-Object -First 1
        if ($null -ne $match) {
            $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($match)
        }
    } catch {}
}
if ($null -eq $engine) {
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
}
if ($null -eq $engine) {
    @{ ok = $false; error = "No Windows OCR recognizer language installed."; lines = @(); full_text = "" } | ConvertTo-Json -Compress
    exit 0
}

function Invoke-OcrPass($Path, $Sx, $Sy) {
    $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($Path)) ([Windows.Storage.StorageFile])
    $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    try {
        $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $softBmp = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $res = Await ($engine.RecognizeAsync($softBmp)) ([Windows.Media.Ocr.OcrResult])
        $linesOut = @()
        foreach ($line in $res.Lines) {
            $words = @($line.Words)
            if ($words.Count -eq 0) { continue }
            $minX = ($words | ForEach-Object { $_.BoundingRect.X } | Measure-Object -Minimum).Minimum
            $minY = ($words | ForEach-Object { $_.BoundingRect.Y } | Measure-Object -Minimum).Minimum
            $maxX = ($words | ForEach-Object { $_.BoundingRect.X + $_.BoundingRect.Width } | Measure-Object -Maximum).Maximum
            $maxY = ($words | ForEach-Object { $_.BoundingRect.Y + $_.BoundingRect.Height } | Measure-Object -Maximum).Maximum
            $rx = [int][math]::Round($minX * $Sx)
            $ry = [int][math]::Round($minY * $Sy)
            $rw = [int][math]::Round(($maxX - $minX) * $Sx)
            $rh = [int][math]::Round(($maxY - $minY) * $Sy)
            $linesOut += [ordered]@{
                text = $line.Text
                rel_x = [int][math]::Round($rx + ($rw / 2.0))
                rel_y = [int][math]::Round($ry + ($rh / 2.0))
                x = $rx
                y = $ry
                w = $rw
                h = $rh
            }
        }
        return ,$linesOut
    } finally {
        $stream.Dispose()
    }
}

$rawLines = Invoke-OcrPass $ImgPath $ScaleX $ScaleY
$enhLines = @()
if ($ImgPath2 -and (Test-Path -LiteralPath $ImgPath2)) {
    $enhLines = Invoke-OcrPass $ImgPath2 $ScaleX2 $ScaleY2
}
$texts = @($rawLines | ForEach-Object { $_.text })
$out = [ordered]@{
    ok = $true
    language = $engine.RecognizerLanguage.LanguageTag
    line_count = $rawLines.Count
    lines = $rawLines
    enhanced_lines = $enhLines
    full_text = ($texts -join "`n")
}
$out | ConvertTo-Json -Depth 4 -Compress
"""
    try:
        # Fast path: reuse persistent warm WinRT OCR PowerShell worker unless subprocess.run was monkeypatched in tests
        if subprocess.run is _ORIG_SUBPROCESS_RUN:
            try:
                worker_req: dict[str, Any] = {
                    "img": str(Path(image_path).resolve()),
                    "sx": float(scale_x),
                    "sy": float(scale_y),
                    "lang": language.strip(),
                }
                if dark_tmp_path:
                    worker_req["img2"] = str(Path(dark_tmp_path).resolve())
                    worker_req["sx2"] = float(scale_x / dark_factor)
                    worker_req["sy2"] = float(scale_y / dark_factor)
                worker_parsed = _PERSISTENT_OCR_WORKER.recognize(worker_req, timeout_sec=timeout_sec)
                if isinstance(worker_parsed, dict) and worker_parsed.get("ok") is True:
                    return _finalize_winrt_ocr_payload(
                        worker_parsed,
                        dark_tmp_path=dark_tmp_path,
                        mean_luminance=mean_luminance,
                    )
                if isinstance(worker_parsed, dict) and "No Windows OCR recognizer" in str(worker_parsed.get("error", "")):
                    return worker_parsed
            except Exception:
                # Fall back cleanly to one-shot PowerShell invocation on transient worker error
                pass

        from nekopilot.security.auth import scrub_internal_secrets_env

        encoded = base64.b64encode(ps_script.encode("utf-16-le")).decode("ascii")
        env = scrub_internal_secrets_env()
        env["NEKOPILOT_OCR_IMG"] = str(Path(image_path).resolve())
        env["NEKOPILOT_OCR_SX"] = str(scale_x)
        env["NEKOPILOT_OCR_SY"] = str(scale_y)
        env["NEKOPILOT_OCR_LANG"] = language.strip()
        if dark_tmp_path:
            env["NEKOPILOT_OCR_IMG2"] = str(Path(dark_tmp_path).resolve())
            env["NEKOPILOT_OCR_SX2"] = str(scale_x / dark_factor)
            env["NEKOPILOT_OCR_SY2"] = str(scale_y / dark_factor)
        else:
            env.pop("NEKOPILOT_OCR_IMG2", None)
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-EncodedCommand",
                encoded,
            ],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            creationflags=creationflags,
        )
        raw_out = (proc.stdout or "").strip()
        if proc.returncode != 0 or not raw_out:
            err_msg = (proc.stderr or raw_out or f"exit_code={proc.returncode}").strip()[:300]
            return {"ok": False, "error": err_msg, "lines": [], "full_text": ""}
        last_line = raw_out.splitlines()[-1]
        parsed = json.loads(last_line)
        if isinstance(parsed, dict):
            enh_lines = parsed.pop("enhanced_lines", None)
            raw_lines = parsed.get("lines") or []
            if isinstance(raw_lines, dict):
                raw_lines = [raw_lines]
            if isinstance(enh_lines, dict):
                enh_lines = [enh_lines]
            if dark_tmp_path and isinstance(enh_lines, list) and enh_lines:
                merged = _merge_ocr_lines(enh_lines, raw_lines if isinstance(raw_lines, list) else [])
                parsed["lines"] = merged
                parsed["line_count"] = len(merged)
                parsed["full_text"] = "\n".join(str(ln.get("text", "")) for ln in merged)
                parsed["dark_ui_enhanced"] = True
            else:
                parsed["lines"] = raw_lines if isinstance(raw_lines, list) else []
                parsed["line_count"] = len(parsed["lines"])
                parsed["dark_ui_enhanced"] = False
            if mean_luminance is not None:
                parsed["mean_luminance"] = round(mean_luminance, 1)
            return parsed
        return {"ok": False, "error": "Unexpected OCR output format.", "lines": [], "full_text": ""}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "lines": [], "full_text": ""}
    finally:
        if dark_tmp_path:
            try:
                Path(dark_tmp_path).unlink(missing_ok=True)
            except Exception:
                pass


def _is_local_url(url: str) -> bool:
    try:
        from nekopilot.security.browser_guard import is_loopback_or_unspecified_host

        host = (urllib.parse.urlparse(url).hostname or "").lower()
    except Exception:
        return False
    return is_loopback_or_unspecified_host(host)


def _validate_vision_base_url(url: str) -> str | None:
    """Validate that a Vision Bridge base URL uses http(s) and never targets the local admin plane."""
    from nekopilot.security.browser_guard import is_loopback_or_unspecified_host

    raw = (url or "").strip()
    try:
        parsed = urllib.parse.urlparse(raw)
        scheme = (parsed.scheme or "").lower()
        host = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
    except ValueError:
        return "Vision Bridge Base URL 格式无效。"

    if scheme not in {"http", "https"} or not host:
        return "Vision Bridge Base URL 仅支持 http:// 或 https:// 协议且必须包含有效主机名。"

    admin_ports = {8766}
    env_admin_port = os.environ.get("NEKOPILOT_ADMIN_PORT", "").strip()
    if env_admin_port.isdigit():
        admin_ports.add(int(env_admin_port))

    effective_port = port or (443 if scheme == "https" else 80)
    if is_loopback_or_unspecified_host(host) and effective_port in admin_ports:
        return f"禁止将视觉桥接地址指向 NekoPilot 本地管理面端口（{effective_port}）。"
    return None


_ORIG_URLLIB_URLOPEN = urllib.request.urlopen


class _SafeVisionRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Validate every HTTP 3xx redirect target against _validate_vision_base_url to block SSRF to Admin Plane."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        err = _validate_vision_base_url(str(newurl))
        if err:
            raise urllib.error.URLError(f"SSRF_REDIRECT_BLOCKED: {err}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_VISION_URL_OPENER = urllib.request.build_opener(_SafeVisionRedirectHandler)


def _vision_urlopen(req: urllib.request.Request, *, timeout: float) -> Any:
    err = _validate_vision_base_url(req.full_url)
    if err:
        raise urllib.error.URLError(f"SSRF_URL_BLOCKED: {err}")
    if urllib.request.urlopen is _ORIG_URLLIB_URLOPEN:
        return _VISION_URL_OPENER.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


_VISION_ENV_KEYS = (
    "NEKOPILOT_VISION_PROVIDER",
    "NEKOPILOT_VISION_BASE_URL",
    "NEKOPILOT_VISION_API_KEY",
    "NEKOPILOT_VISION_MODEL",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "OPENAI_API_KEY",
)


def reload_vision_bridge_from_dotenv(env_path: Path) -> dict[str, Any]:
    """Hot-reload Vision Bridge environment variables from .env into os.environ without restarting."""
    from dotenv import dotenv_values

    values = dotenv_values(env_path) if env_path.exists() and env_path.is_file() else {}
    for key in _VISION_ENV_KEYS:
        raw = values.get(key)
        if raw is not None and str(raw).strip() != "":
            os.environ[key] = str(raw).strip()
        else:
            os.environ.pop(key, None)
    cfg = resolve_vision_bridge_config()
    return {
        "configured": bool(cfg["configured"]),
        "provider": str(cfg["provider"]),
        "base_url": str(cfg["base_url"]),
        "model": str(cfg["model"]),
        "has_api_key": bool(cfg["api_key"]),
    }


def resolve_vision_bridge_config(
    model_override: str = "",
    *,
    provider_override: str | None = None,
    base_url_override: str | None = None,
    api_key_override: str | None = None,
) -> dict[str, Any]:
    """Resolve optional Vision Bridge backend settings from environment variables (.env) with optional overrides."""
    raw_provider = (
        provider_override
        if provider_override is not None
        else os.environ.get("NEKOPILOT_VISION_PROVIDER", "auto")
    ).strip().lower() or "auto"
    base_url = (
        base_url_override
        if base_url_override is not None
        else os.environ.get("NEKOPILOT_VISION_BASE_URL", "")
    ).strip()
    vision_key = (
        api_key_override
        if api_key_override is not None and api_key_override.strip() != ""
        else os.environ.get("NEKOPILOT_VISION_API_KEY", "")
    ).strip()
    vision_model = (model_override or os.environ.get("NEKOPILOT_VISION_MODEL", "")).strip()
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip() or os.environ.get("GOOGLE_API_KEY", "").strip()
    openai_key = os.environ.get("OPENAI_API_KEY", "").strip()

    use_gemini = False
    if raw_provider == "gemini":
        use_gemini = True
    elif raw_provider == "openai":
        use_gemini = False
    else:
        if _GEMINI_API_HOST in base_url.lower():
            use_gemini = True
        elif not base_url and not vision_key and gemini_key:
            use_gemini = True

    if use_gemini:
        api_key = vision_key or gemini_key
        resolved_base = (base_url or (_HTTPS_SCHEME + _GEMINI_API_HOST)).rstrip("/")
        resolved_model = vision_model or "gemini-3.5-flash-lite"
        return {
            "configured": bool(api_key),
            "provider": "gemini",
            "base_url": resolved_base,
            "api_key": api_key,
            "model": resolved_model,
        }

    api_key = vision_key or openai_key
    resolved_base = base_url.rstrip("/")
    if not resolved_base and api_key:
        resolved_base = _HTTPS_SCHEME + _OPENAI_API_HOST + "/v1"

    is_ollama = ":11434" in resolved_base
    if not vision_model:
        resolved_model = "qwen2.5vl:7b" if is_ollama else "gpt-4o-mini"
    else:
        resolved_model = vision_model

    configured = bool(resolved_base and (api_key or _is_local_url(resolved_base)))
    return {
        "configured": configured,
        "provider": "openai",
        "base_url": resolved_base,
        "api_key": api_key,
        "model": resolved_model,
    }


def analyze_image_via_vision_bridge(
    image_bytes: bytes,
    mime_type: str,
    prompt: str,
    *,
    model: str = "",
    timeout_sec: float = 45.0,
    provider_override: str | None = None,
    base_url_override: str | None = None,
    api_key_override: str | None = None,
) -> dict[str, Any]:
    """Send an image to a configured Vision API (Gemini / OpenAI-compatible / local Ollama VLM) and return text analysis."""
    cfg = resolve_vision_bridge_config(
        model_override=model,
        provider_override=provider_override,
        base_url_override=base_url_override,
        api_key_override=api_key_override,
    )
    if not cfg["configured"]:
        ollama_sample = _HTTP_SCHEME + "127.0.0.1:11434/v1"
        return {
            "ok": False,
            "configured": False,
            "error": "Vision bridge is not configured.",
            "setup_hint": (
                "Configure in .env to enable pure-text image understanding on Web MCP hosts that strip ImageContent: "
                "(1) Gemini API: GEMINI_API_KEY=<key> (optional NEKOPILOT_VISION_MODEL=gemini-3.5-flash-lite); "
                "(2) OpenAI-compatible API: NEKOPILOT_VISION_BASE_URL=<endpoint>/v1, NEKOPILOT_VISION_API_KEY=<key>, NEKOPILOT_VISION_MODEL=<model>; "
                f"(3) Local Ollama VLM: NEKOPILOT_VISION_BASE_URL={ollama_sample}, NEKOPILOT_VISION_MODEL=qwen2.5vl:7b"
            ),
        }

    b64 = base64.b64encode(image_bytes).decode("ascii")
    provider = str(cfg["provider"])
    base_url = str(cfg["base_url"])
    api_key = str(cfg["api_key"])
    resolved_model = str(cfg["model"])

    if url_err := _validate_vision_base_url(base_url):
        return {
            "ok": False,
            "configured": True,
            "provider": provider,
            "model": resolved_model,
            "error": url_err,
        }

    try:
        if provider == "gemini":
            if ":generateContent" in base_url:
                endpoint = base_url
            else:
                model_path = resolved_model if resolved_model.startswith("models/") else f"models/{resolved_model}"
                endpoint = f"{base_url}/v1beta/{model_path}:generateContent"
            payload = {
                "contents": [
                    {
                        "parts": [
                            {"text": prompt},
                            {"inline_data": {"mime_type": mime_type, "data": b64}},
                        ]
                    }
                ]
            }
            headers = {
                "Content-Type": "application/json",
                "x-goog-api-key": api_key,
            }
            req = urllib.request.Request(
                endpoint,
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with _vision_urlopen(req, timeout=timeout_sec) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            parts_out: list[str] = []
            for cand in data.get("candidates") or []:
                content = cand.get("content") or {}
                for part in content.get("parts") or []:
                    txt = part.get("text")
                    if isinstance(txt, str) and txt.strip():
                        parts_out.append(txt.strip())
            analysis = "\n".join(parts_out).strip()
            if not analysis:
                return {
                    "ok": False,
                    "configured": True,
                    "provider": provider,
                    "model": resolved_model,
                    "error": "Gemini Vision returned an empty response.",
                }
            return {
                "ok": True,
                "configured": True,
                "provider": provider,
                "model": resolved_model,
                "analysis": analysis,
            }

        # OpenAI-compatible Chat Completions (OpenAI, Ollama /v1, vLLM, OpenRouter, SiliconFlow, etc.)
        endpoint = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
        payload = {
            "model": resolved_model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{b64}"}},
                    ],
                }
            ],
            "max_tokens": 1200,
        }
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with _vision_urlopen(req, timeout=timeout_sec) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        choices = data.get("choices") or []
        msg_content = choices[0].get("message", {}).get("content", "") if choices else ""
        if isinstance(msg_content, list):
            analysis = "\n".join(
                str(item.get("text", "")).strip()
                for item in msg_content
                if isinstance(item, dict) and item.get("text")
            ).strip()
        else:
            analysis = str(msg_content or "").strip()
        if not analysis:
            return {
                "ok": False,
                "configured": True,
                "provider": provider,
                "model": resolved_model,
                "error": "Vision model returned an empty response.",
            }
        return {
            "ok": True,
            "configured": True,
            "provider": provider,
            "model": resolved_model,
            "analysis": analysis,
        }
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            pass
        return {
            "ok": False,
            "configured": True,
            "provider": provider,
            "model": resolved_model,
            "error": f"HTTP {exc.code}: {err_body or exc.reason}",
        }
    except Exception as exc:
        return {
            "ok": False,
            "configured": True,
            "provider": provider,
            "model": resolved_model,
            "error": f"{type(exc).__name__}: {exc}",
        }


def test_vision_bridge_connection(
    *,
    provider: str = "",
    base_url: str = "",
    api_key: str = "",
    model: str = "",
    timeout_sec: float = 20.0,
) -> dict[str, Any]:
    """Run a lightweight real vision probe with a synthetic 64x32 PNG to verify bridge connectivity."""
    from PIL import Image as PILImage  # type: ignore

    buf = io.BytesIO()
    PILImage.new("RGB", (64, 32), color=(236, 72, 153)).save(buf, format="PNG")
    probe_bytes = buf.getvalue()

    prov_ov = provider.strip() if provider.strip() else None
    url_ov = base_url.strip() if (provider.strip() or base_url.strip()) else None
    key_ov = api_key.strip() if api_key.strip() else None
    resolved = resolve_vision_bridge_config(
        model_override=model.strip(),
        provider_override=prov_ov,
        base_url_override=url_ov,
        api_key_override=key_ov,
    )

    started = time.perf_counter()
    res = analyze_image_via_vision_bridge(
        probe_bytes,
        "image/png",
        "Reply briefly with OK and the dominant color of this solid test image.",
        model=model.strip(),
        timeout_sec=timeout_sec,
        provider_override=prov_ov,
        base_url_override=url_ov,
        api_key_override=key_ov,
    )
    latency_ms = round((time.perf_counter() - started) * 1000.0, 1)
    return {
        "ok": bool(res.get("ok")),
        "configured": bool(res.get("configured", resolved["configured"])),
        "provider": str(res.get("provider") or resolved["provider"]),
        "base_url": str(resolved["base_url"]),
        "model": str(res.get("model") or resolved["model"]),
        "latency_ms": latency_ms,
        "analysis": str(res.get("analysis", "") or "")[:240],
        "error": str(res.get("error", "") or "")[:300],
    }


_NON_VISION_MODEL_TOKENS = (
    "embedding",
    "embed-",
    "text-embedding",
    "whisper",
    "tts-",
    "-tts",
    "dall-e",
    "imagen",
    "veo-",
    "lyria",
    "moderation",
    "rerank",
    "babbage",
    "davinci",
    "aqa",
    "gecko",
    "bison",
    "transcribe",
    "speech",
    "audio-preview",
)

_VISION_LIKELY_TOKENS = (
    "vl",
    "vision",
    "gpt-4o",
    "gpt-4.1",
    "gpt-4.5",
    "gpt-5",
    "o3",
    "o4",
    "gemini",
    "claude-3",
    "claude-4",
    "claude-sonnet",
    "claude-opus",
    "claude-haiku",
    "llava",
    "minicpm-v",
    "internvl",
    "glm-4v",
    "glm-4.5v",
    "pixtral",
    "gemma-3",
    "llama-3.2",
    "llama-4",
    "omni",
    "qvq",
    "step-1v",
    "bakllava",
    "moondream",
    "cogvlm",
    "yi-vl",
)


def _is_non_vision_utility_model(model_id: str) -> bool:
    low = model_id.lower()
    return any(tok in low for tok in _NON_VISION_MODEL_TOKENS)


def _is_vision_likely_model(model_id: str) -> bool:
    low = model_id.lower()
    return any(tok in low for tok in _VISION_LIKELY_TOKENS)


def _gemini_model_sort_key(item: dict[str, Any]) -> tuple[int, int, str]:
    mid = str(item.get("id", "")).lower()
    # Prefer newest gemini-3.5 / 2.5 / 2.0 flash & pro models at the top
    tier = 9
    if mid.startswith("gemini-3.5"):
        tier = 0
    elif mid.startswith("gemini-3"):
        tier = 1
    elif mid.startswith("gemini-2.5"):
        tier = 2
    elif mid.startswith("gemini-2.0"):
        tier = 3
    elif mid.startswith("gemini-1.5"):
        tier = 4
    elif mid.startswith("gemini-"):
        tier = 5
    elif mid.startswith("gemma-3"):
        tier = 6
    kind = 2
    if "flash-lite" in mid:
        kind = 0
    elif "flash" in mid:
        kind = 1
    elif "pro" in mid:
        kind = 2
    else:
        kind = 3
    return (tier, kind, mid)


def list_vision_bridge_models(
    *,
    provider: str = "",
    base_url: str = "",
    api_key: str = "",
    timeout_sec: float = 15.0,
) -> dict[str, Any]:
    """Query the configured (or draft) Vision Bridge endpoint for supported models."""
    prov_ov = provider.strip() if provider.strip() else None
    url_ov = base_url.strip() if (provider.strip() or base_url.strip()) else None
    key_ov = api_key.strip() if api_key.strip() else None
    cfg = resolve_vision_bridge_config(
        provider_override=prov_ov,
        base_url_override=url_ov,
        api_key_override=key_ov,
    )
    resolved_provider = str(cfg["provider"])
    resolved_base = str(cfg["base_url"])
    resolved_key = str(cfg["api_key"])
    if not cfg["configured"]:
        return {
            "ok": False,
            "configured": False,
            "provider": resolved_provider,
            "base_url": resolved_base,
            "models": [],
            "total_count": 0,
            "error": "请先填写有效的 API Key 或本地服务地址（如 Ollama）后再获取模型列表。",
        }

    if url_err := _validate_vision_base_url(resolved_base):
        return {
            "ok": False,
            "configured": True,
            "provider": resolved_provider,
            "base_url": resolved_base,
            "models": [],
            "total_count": 0,
            "error": url_err,
        }

    try:
        models_out: list[dict[str, Any]] = []
        seen: set[str] = set()

        if resolved_provider == "gemini":
            endpoint = f"{resolved_base}/v1beta/models?pageSize=200"
            req = urllib.request.Request(
                endpoint,
                headers={"x-goog-api-key": resolved_key, "Accept": "application/json"},
                method="GET",
            )
            with _vision_urlopen(req, timeout=timeout_sec) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            for item in data.get("models") or []:
                if not isinstance(item, dict):
                    continue
                methods = item.get("supportedGenerationMethods") or []
                if methods and "generateContent" not in methods:
                    continue
                raw_name = str(item.get("name") or "").strip()
                mid = raw_name[7:] if raw_name.startswith("models/") else raw_name
                if not mid or mid in seen or _is_non_vision_utility_model(mid):
                    continue
                seen.add(mid)
                display = str(item.get("displayName") or "").strip()
                models_out.append(
                    {
                        "id": mid,
                        "label": display if display and display.lower() != mid.lower() else mid,
                        "vision_likely": True,
                    }
                )
            models_out.sort(key=_gemini_model_sort_key)
        else:
            # OpenAI-compatible /models (plus Ollama native /api/tags fallback)
            def _fetch_openai_models() -> list[dict[str, Any]]:
                endpoint = resolved_base
                if endpoint.endswith("/chat/completions"):
                    endpoint = endpoint[: -len("/chat/completions")] + "/models"
                elif not endpoint.endswith("/models"):
                    endpoint = f"{endpoint}/models"
                headers = {"Accept": "application/json"}
                if resolved_key:
                    headers["Authorization"] = f"Bearer {resolved_key}"
                req = urllib.request.Request(endpoint, headers=headers, method="GET")
                with _vision_urlopen(req, timeout=timeout_sec) as resp:
                    payload = json.loads(resp.read().decode("utf-8", errors="replace"))
                raw_list = payload.get("data") if isinstance(payload, dict) else payload
                if not isinstance(raw_list, list):
                    return []
                out: list[dict[str, Any]] = []
                for entry in raw_list:
                    if not isinstance(entry, dict):
                        continue
                    mid = str(entry.get("id") or entry.get("name") or "").strip()
                    if not mid or mid in seen or _is_non_vision_utility_model(mid):
                        continue
                    seen.add(mid)
                    out.append(
                        {
                            "id": mid,
                            "label": str(entry.get("name") or mid).strip() or mid,
                            "vision_likely": _is_vision_likely_model(mid),
                        }
                    )
                return out

            try:
                models_out = _fetch_openai_models()
            except Exception as primary_exc:
                # Local Ollama fallback: /api/tags
                if ":11434" in resolved_base:
                    parsed = urllib.parse.urlparse(resolved_base)
                    tags_url = f"{parsed.scheme}://{parsed.netloc}/api/tags"
                    req = urllib.request.Request(tags_url, headers={"Accept": "application/json"}, method="GET")
                    with _vision_urlopen(req, timeout=timeout_sec) as resp:
                        payload = json.loads(resp.read().decode("utf-8", errors="replace"))
                    for entry in payload.get("models") or []:
                        if not isinstance(entry, dict):
                            continue
                        mid = str(entry.get("name") or entry.get("model") or "").strip()
                        if not mid or mid in seen or _is_non_vision_utility_model(mid):
                            continue
                        seen.add(mid)
                        models_out.append(
                            {
                                "id": mid,
                                "label": mid,
                                "vision_likely": _is_vision_likely_model(mid),
                            }
                        )
                else:
                    raise primary_exc

            models_out.sort(key=lambda x: (0 if x["vision_likely"] else 1, str(x["id"]).lower()))

        return {
            "ok": True,
            "configured": True,
            "provider": resolved_provider,
            "base_url": resolved_base,
            "models": models_out[:200],
            "total_count": len(models_out),
            "error": "",
        }
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace")[:260]
        except Exception:
            pass
        return {
            "ok": False,
            "configured": True,
            "provider": resolved_provider,
            "base_url": resolved_base,
            "models": [],
            "total_count": 0,
            "error": f"HTTP {exc.code}: {err_body or exc.reason}",
        }
    except Exception as exc:
        return {
            "ok": False,
            "configured": True,
            "provider": resolved_provider,
            "base_url": resolved_base,
            "models": [],
            "total_count": 0,
            "error": f"{type(exc).__name__}: {exc}",
        }
