"""G1 tests: FrameCapture backends (Window, MSS, DXGI fallback, Replay) and rolling metrics."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from nekopilot.modules.game.capture import (
    DxgiFrameCapture,
    ReplayFrameCapture,
    WindowFrameCapture,
    available_capture_backends,
    create_frame_capture,
)
from nekopilot.security.gui_guard import WindowInfo


def _win() -> WindowInfo:
    return WindowInfo(
        hwnd=7777,
        title="Test Game Sandbox",
        process_name="testgame.exe",
        pid=1234,
        left=0,
        top=0,
        width=640,
        height=360,
    )


def test_g1_replay_capture_from_directory_and_non_looping_stop(tmp_path: Path) -> None:
    replay_dir = tmp_path / "replay_frames"
    replay_dir.mkdir()
    Image.new("RGB", (320, 180), (20, 20, 20)).save(replay_dir / "001.png")
    Image.new("RGB", (320, 180), (80, 120, 200)).save(replay_dir / "002.png")

    cap = ReplayFrameCapture(replay_dir=replay_dir, loop=False)
    cap.initialize(_win())
    assert cap.total_frames == 2

    f1 = cap.capture()
    f2 = cap.capture()
    assert f1.frame_id == 1
    assert f2.frame_id == 2
    assert f1.width == 320 and f1.height == 180
    assert f1.source_label == "001.png"
    assert f2.source_label == "002.png"

    with pytest.raises(StopIteration):
        cap.capture()

    m = cap.get_metrics()
    assert m.frames_captured == 2
    assert m.dropped_frames == 0
    assert m.backend == "replay"
    cap.release()
    assert cap.get_metrics().initialized is False


def test_g1_window_capture_metrics_and_drop_counting() -> None:
    calls = {"n": 0}

    def _flaky_grab(win: WindowInfo, prefer_background: bool = True) -> tuple[Any, str, bool]:
        calls["n"] += 1
        if calls["n"] == 2:
            return None, "empty", True
        return Image.new("RGB", (win.width, win.height), (40, 40, 40)), "print_window", True

    cap = WindowFrameCapture(prefer_background=True, grab_fn=_flaky_grab)
    cap.initialize(_win())

    f1 = cap.capture()
    assert f1.backend == "window:print_window"
    assert f1.window_id == 7777

    with pytest.raises(RuntimeError):
        cap.capture()

    f2 = cap.capture()
    assert f2.frame_id == 2
    metrics = cap.get_metrics()
    assert metrics.frames_captured == 2
    assert metrics.dropped_frames >= 1
    assert metrics.avg_capture_ms >= 0.0
    cap.release()


def test_g1_dxgi_graceful_fallback_and_factory() -> None:
    avail = available_capture_backends()
    assert avail["window"] is True
    assert avail["replay"] is True

    dxgi = DxgiFrameCapture()
    dxgi.initialize(_win())
    # If dxcam is not installed, backend_name honestly records the fallback backend
    if not avail["dxgi"]:
        assert dxgi.backend_name.startswith("dxgi_fallback:")
    dxgi.release()

    auto_cap = create_frame_capture("auto", prefer_background=True)
    assert isinstance(auto_cap, WindowFrameCapture)
