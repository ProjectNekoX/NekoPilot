"""Tests for crash- and hang-isolated PrintWindow/DXGI capture worker and in-flight tool observability."""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path
from typing import Any

from PIL import Image

from nekopilot.config import AppConfig, ModulesConfig, ServerConfig
from nekopilot.modules.base import guarded_tool
from nekopilot.modules.game.capture import backends as cap_backends
from nekopilot.modules.game.capture.backends import DxgiFrameCapture, WindowFrameCapture
from nekopilot.modules.game.capture.safe_capture import (
    IsolatedCaptureWorker,
    clear_capture_cooldowns,
    is_print_window_cooled_down,
    safe_dxgi_grab,
    safe_print_window_capture,
)
from nekopilot.runtime import RuntimeState
from nekopilot.security.gui_guard import WindowInfo


def test_isolated_capture_worker_real_ping_and_clean_shutdown() -> None:
    worker = IsolatedCaptureWorker()
    try:
        resp, err = worker.request({"op": "ping"}, timeout_sec=5.0)
        assert err == ""
        assert resp is not None
        assert resp["ok"] is True
        assert int(resp["pid"]) > 0
    finally:
        worker.shutdown()
    assert worker._proc is None


def test_isolated_capture_worker_kills_hung_subprocess_and_sets_cooldown(monkeypatch: Any) -> None:
    clear_capture_cooldowns()
    monkeypatch.setattr(
        "nekopilot.modules.game.capture.safe_capture.is_window_responsive",
        lambda hwnd, timeout_ms=250: True,
    )
    hanging_worker = IsolatedCaptureWorker(
        worker_cmd=[sys.executable, "-u", "-c", "import sys, time; sys.stdin.readline(); time.sleep(20)"]
    )
    try:
        t0 = time.monotonic()
        img = safe_print_window_capture(999001, 640, 360, timeout_sec=0.5, worker=hanging_worker)
        elapsed = time.monotonic() - t0
        assert img is None
        assert elapsed < 3.5
        assert hanging_worker._proc is None
        assert is_print_window_cooled_down(999001) is True

        # Subsequent call during cooldown skips immediately without spawning a hung worker
        t1 = time.monotonic()
        img2 = safe_print_window_capture(999001, 640, 360, timeout_sec=0.5, worker=hanging_worker)
        assert img2 is None
        assert (time.monotonic() - t1) < 0.2
    finally:
        hanging_worker.shutdown()
        clear_capture_cooldowns()


def test_isolated_capture_worker_handles_native_crash_without_killing_host() -> None:
    crashing_worker = IsolatedCaptureWorker(
        worker_cmd=[sys.executable, "-u", "-c", "import os, sys; sys.stdin.readline(); os._exit(3)"]
    )
    try:
        img, err = safe_dxgi_grab(region=(0, 0, 640, 360), timeout_sec=3.0, worker=crashing_worker)
        assert img is None
        assert "worker_crashed" in err
        assert crashing_worker._proc is None
    finally:
        crashing_worker.shutdown()


def test_dxgi_frame_capture_graceful_fallback_on_timeout_or_no_new_frame(monkeypatch: Any) -> None:
    win = WindowInfo(
        hwnd=4242, title="ZenlessZoneZero", process_name="ZenlessZoneZero.exe", pid=99,
        left=0, top=0, width=1280, height=720, is_minimized=False,
    )
    monkeypatch.setattr(cap_backends, "get_virtual_screen_bounds", lambda: (0, 0, 1920, 1080))
    monkeypatch.setattr(cap_backends, "available_capture_backends", lambda config=None: {"window": True, "mss": False, "dxgi": True, "replay": True})

    fallback_img = Image.new("RGB", (1280, 720), (30, 80, 120))
    monkeypatch.setattr(
        WindowFrameCapture,
        "capture",
        lambda self: cap_backends.CapturedFrame(
            frame_id=1, timestamp=time.time(), window_id=win.hwnd, width=1280, height=720,
            capture_ms=10.0, backend="window:mock", image=fallback_img, valid=True,
        ),
    )

    # 1. Timeout -> graceful fallback without raising
    cap_to = DxgiFrameCapture(timeout_sec=0.5, dxgi_grab_fn=lambda region, timeout_sec: (None, "capture_timeout(0.5s)"))
    cap_to.initialize(win)
    f_to = cap_to.capture()
    assert f_to.valid is True
    assert f_to.backend.startswith("dxgi_fallback:")
    cap_to.release()

    # 2. no_new_frame -> graceful fallback without raising
    cap_none = DxgiFrameCapture(timeout_sec=0.5, dxgi_grab_fn=lambda region, timeout_sec: (None, "no_new_frame"))
    cap_none.initialize(win)
    f_none = cap_none.capture()
    assert f_none.valid is True
    assert f_none.backend.startswith("dxgi_fallback:")
    cap_none.release()

    # 3. Happy path -> returns native dxgi frame
    dxgi_img = Image.new("RGB", (1280, 720), (50, 120, 80))
    cap_ok = DxgiFrameCapture(timeout_sec=0.5, dxgi_grab_fn=lambda region, timeout_sec: (dxgi_img, ""))
    cap_ok.initialize(win)
    f_ok = cap_ok.capture()
    assert f_ok.valid is True
    assert f_ok.backend == "dxgi"
    assert f_ok.width == 1280
    cap_ok.release()


async def test_in_flight_tool_tracking_exposed_in_health_snapshot(tmp_path: Path) -> None:
    cfg = AppConfig(
        server=ServerConfig(audit_log_path=str(tmp_path / "a.jsonl"), cache_dir=str(tmp_path / ".cache")),
        modules=ModulesConfig(),
        base_dir=tmp_path,
    )
    rt = RuntimeState(cfg)
    entered = asyncio.Event()
    release = asyncio.Event()

    @guarded_tool(rt, "gui", "demo_slow_capture")
    async def demo_slow_capture() -> dict[str, Any]:
        entered.set()
        await release.wait()
        return {"ok": True}

    task = asyncio.create_task(demo_slow_capture())
    await asyncio.wait_for(entered.wait(), timeout=2.0)

    health = rt.snapshot_health()
    active = health["active_tool_calls"]
    assert len(active) == 1
    assert active[0]["module"] == "gui"
    assert active[0]["tool"] == "demo_slow_capture"
    assert active[0]["elapsed_ms"] >= 0.0

    release.set()
    res = await task
    assert res == {"ok": True}
    assert rt.snapshot_health()["active_tool_calls"] == []


def test_dxgi_holder_reuses_unchanged_frame_and_slices_region(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import types
    import numpy as np
    from nekopilot.modules.game.capture.worker_main import _DxgiHolder

    full = np.zeros((100, 200, 3), dtype=np.uint8)
    full[10:60, 20:120] = (12, 180, 90)
    calls = {"n": 0}

    class _FakeCam:
        width = 200
        height = 100

        def grab(self):
            calls["n"] += 1
            return full if calls["n"] == 1 else None

        def release(self):
            pass

    fake_dxcam = types.SimpleNamespace(create=lambda output_color="RGB": _FakeCam())
    monkeypatch.setitem(sys.modules, "dxcam", fake_dxcam)

    holder = _DxgiHolder()
    out1 = tmp_path / "f1.bmp"
    r1 = holder.grab({"out_path": str(out1), "region": [20, 10, 120, 60]})
    assert r1["ok"] is True
    assert r1["reused_unchanged"] is False
    assert (r1["width"], r1["height"]) == (100, 50)
    assert out1.exists()

    # Second grab returns None from DXGI (static desktop) -> must reuse cached frame without fallback
    out2 = tmp_path / "f2.bmp"
    r2 = holder.grab({"out_path": str(out2), "region": [20, 10, 120, 60]})
    assert r2["ok"] is True
    assert r2["reused_unchanged"] is True
    assert (r2["width"], r2["height"]) == (100, 50)
    assert out2.exists()
    holder.release()


def test_worker_default_cmd_uses_direct_script_path() -> None:
    worker = IsolatedCaptureWorker()
    cmd = worker._default_cmd()
    assert len(cmd) == 3
    assert cmd[1] == "-u"
    assert cmd[2].endswith("worker_main.py")
    assert Path(cmd[2]).is_file()


def test_dxgi_holder_shared_memory_zero_copy_rgb(monkeypatch: Any) -> None:
    import types
    from multiprocessing.shared_memory import SharedMemory
    import numpy as np
    from nekopilot.modules.game.capture.worker_main import _DxgiHolder, _ShmWriter

    full = np.zeros((80, 120, 3), dtype=np.uint8)
    full[10:50, 20:80] = (44, 155, 222)

    class _FakeCam:
        width = 120
        height = 80

        def grab(self):
            return full

        def release(self):
            pass

    monkeypatch.setitem(sys.modules, "dxcam", types.SimpleNamespace(create=lambda output_color="RGB": _FakeCam()))

    shm = SharedMemory(create=True, size=1024 * 1024)
    writer = _ShmWriter()
    holder = _DxgiHolder()
    try:
        resp = holder.grab(
            {"shm_name": shm.name, "shm_size": shm.size, "region": [20, 10, 80, 50]},
            shm_writer=writer,
        )
        assert resp["ok"] is True
        assert resp["transport"] == "shm"
        assert resp["mode"] == "RGB"
        assert (resp["width"], resp["height"]) == (60, 40)
        raw = bytes(shm.buf[: resp["nbytes"]])
        img = Image.frombytes("RGB", (60, 40), raw)
        assert img.getpixel((10, 10)) == (44, 155, 222)
    finally:
        holder.release()
        writer.close()
        shm.close()
        shm.unlink()


def test_adapter_normalizes_spaced_cjk_ocr_and_distinguishes_local_scene() -> None:
    from nekopilot.modules.game.perception.models import FrameAnalysis
    from nekopilot.modules.game.state.adapter import GenericGameAdapter

    adapter = GenericGameAdapter()

    # 1. Spaced WinRT OCR Chinese text ("点 击 进 入") should match MAIN_MENU
    fa_menu = FrameAnalysis(
        frame_id=1,
        timestamp=1.0,
        window_id=10,
        width=1920,
        height=1080,
        ocr_lines=[{"text": "点 击 进 入"}, {"text": "CADPA"}, {"text": "适 龄 提 示"}],
    )
    st_menu, conf_menu, reason_menu, _ = adapter.infer_state(fa_menu)
    assert st_menu == "MAIN_MENU"
    assert conf_menu >= 0.80
    assert "点击进入" in reason_menu

    # 2. Local scene without Vision should report local_scene: instead of vision_scene:
    fa_local = FrameAnalysis(
        frame_id=2,
        timestamp=2.0,
        window_id=10,
        width=1920,
        height=1080,
        scene_elements={
            "scene_type": "in_game_exploration",
            "vision_backed": False,
            "vision_cached": False,
            "hud_keys": ["health_bar", "party_bar", "uid_watermark"],
            "local_hud_keys": ["health_bar", "party_bar", "uid_watermark"],
        },
    )
    st_local, conf_local, reason_local, _ = adapter.infer_state(fa_local)
    assert st_local == "IN_GAME"
    assert conf_local >= 0.85
    assert "local_scene:in_game_exploration" in reason_local
    assert "vision_scene:" not in reason_local
