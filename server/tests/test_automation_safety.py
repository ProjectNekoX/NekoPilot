"""Tests for M0 automation safety foundation: panic cancellation (<500ms), held input auto-release, and exclusive desktop input lock."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image as PILImage

from nekopilot.config import (
    AppConfig,
    FilesystemModuleConfig,
    GuiModuleConfig,
    ModulesConfig,
    ServerConfig,
    WindowRuleConfig,
)
from nekopilot.modules import gui as gui_mod
from nekopilot.runtime import RuntimeState
from nekopilot.security import gui_guard as guard_mod
from nekopilot.security.automation import (
    AutomationExecutionGuard,
    CancellationToken,
    DesktopInputLock,
    InputStateTracker,
    TaskCancelledError,
)
from nekopilot.security.gui_guard import GuiGuard, WindowInfo
from nekopilot.security.path_guard import SandboxViolationError
from nekopilot.server import build_capabilities_payload, build_mcp_server


def _make_server(tmp_path: Path, *, turbo: bool = False) -> tuple[RuntimeState, Any]:
    ws = tmp_path / "sandbox"
    ws.mkdir(parents=True, exist_ok=True)
    cfg = AppConfig(
        server=ServerConfig(
            turbo_mode=turbo,
            audit_log_path=str(tmp_path / "audit.jsonl"),
            cache_dir=str(tmp_path / ".cache"),
        ),
        modules=ModulesConfig(
            filesystem=FilesystemModuleConfig(enabled=True, allowed_roots={"workspace": str(ws)}),
            gui=GuiModuleConfig(
                enabled=True,
                allow_clipboard=True,
                allow_fullscreen_capture=False,
                show_control_indicator=False,
                default_background_mode=True,
                allowed_windows=[WindowRuleConfig(process_name="notepad.exe", title_regex=".*")],
            ),
        ),
        base_dir=tmp_path,
    )
    runtime = RuntimeState(cfg)
    mcp = build_mcp_server(runtime)
    return runtime, mcp


def _mock_win() -> WindowInfo:
    return WindowInfo(
        hwnd=334455,
        title="SafetyDemo - Notepad",
        process_name="notepad.exe",
        pid=6789,
        left=100,
        top=50,
        width=800,
        height=600,
    )


def test_input_state_tracker_releases_held_keys_and_mouse_in_lifo_order() -> None:
    tracker = InputStateTracker()
    tracker.mark_key_down("ctrl")
    tracker.mark_key_down("shift")
    tracker.mark_mouse_down("left")
    tracker.mark_mouse_down("right")

    snap = tracker.snapshot()
    assert snap["held_keys"] == ["ctrl", "shift"]
    assert snap["held_mouse_buttons"] == ["left", "right"]

    released: list[tuple[str, str]] = []
    report = tracker.release_all(
        reason="panic_test",
        key_up_fn=lambda k: released.append(("key_up", k)),
        mouse_up_fn=lambda b: released.append(("mouse_up", b)),
    )

    assert report["released_mouse_buttons"] == ["right", "left"]
    assert report["released_keys"] == ["shift", "ctrl"]
    assert report["errors"] == []
    assert released == [
        ("mouse_up", "right"),
        ("mouse_up", "left"),
        ("key_up", "shift"),
        ("key_up", "ctrl"),
    ]
    assert tracker.has_held_inputs() is False


def test_desktop_input_lock_blocks_concurrent_waiter_and_wakes_immediately_on_cancel() -> None:
    lock = DesktopInputLock()
    holder_entered = threading.Event()
    release_holder = threading.Event()
    waiter_token = CancellationToken(label="waiter-task")
    waiter_errors: list[Exception] = []

    def _holder() -> None:
        with lock.acquire("holder-1", "holder-batch", timeout_sec=5.0):
            # Verify re-entrancy on same thread does not deadlock
            with lock.acquire("holder-1", "nested-step", timeout_sec=1.0):
                holder_entered.set()
                release_holder.wait(timeout=3.0)

    def _waiter() -> None:
        try:
            with lock.acquire("waiter-1", "waiter-batch", token=waiter_token, timeout_sec=5.0):
                pass
        except Exception as exc:
            waiter_errors.append(exc)

    t_hold = threading.Thread(target=_holder)
    t_hold.start()
    assert holder_entered.wait(timeout=2.0)

    t_wait = threading.Thread(target=_waiter)
    t_wait.start()
    time.sleep(0.05)

    snap = lock.snapshot()
    assert snap["locked"] is True
    assert snap["owner_task_id"] == "holder-1"
    assert snap["waiter_count"] >= 1

    t0 = time.perf_counter()
    waiter_token.cancel("panic abort", is_panic=True)
    t_wait.join(timeout=1.0)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    release_holder.set()
    t_hold.join(timeout=2.0)

    assert not t_wait.is_alive()
    assert elapsed_ms < 250.0
    assert len(waiter_errors) == 1
    assert isinstance(waiter_errors[0], TaskCancelledError)
    assert waiter_errors[0].code == "TASK_CANCELLED"
    assert lock.snapshot()["locked"] is False


def test_desktop_input_lock_timeout_raises_sandbox_violation() -> None:
    lock = DesktopInputLock()
    holder_ready = threading.Event()
    holder_done = threading.Event()

    def _holder() -> None:
        with lock.acquire("holder-2", "long-task", timeout_sec=2.0):
            holder_ready.set()
            holder_done.wait(timeout=2.0)

    t = threading.Thread(target=_holder)
    t.start()
    assert holder_ready.wait(timeout=1.0)
    try:
        with pytest.raises(SandboxViolationError) as exc_info:
            with lock.acquire("waiter-2", "fast-task", timeout_sec=0.12):
                pass
        assert exc_info.value.code == "INPUT_LOCK_TIMEOUT"
    finally:
        holder_done.set()
        t.join(timeout=1.0)


@pytest.mark.asyncio
async def test_panic_aborts_running_gui_action_batch_within_500ms_and_releases_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, mcp = _make_server(tmp_path)
    win = _mock_win()

    caps = build_capabilities_payload(runtime)
    assert caps["gui"]["cancellable_tasks"] is True
    assert caps["gui"]["input_state_tracking"] is True
    assert caps["gui"]["exclusive_input_lock"] is True

    monkeypatch.setattr(guard_mod, "get_desktop_lock_status", lambda: {"locked": False, "reason": ""})
    monkeypatch.setattr(gui_mod, "get_desktop_lock_status", lambda: {"locked": False, "reason": ""})
    monkeypatch.setattr(GuiGuard, "verify_window_allowed", lambda self, wid, include_untitled=False: win)
    monkeypatch.setattr(gui_mod, "_focus_hwnd", lambda hwnd: None)
    monkeypatch.setattr(gui_mod, "ensure_dpi_aware", lambda: None)

    events: list[tuple[Any, ...]] = []
    fake_pg = SimpleNamespace(
        FAILSAFE=False,
        click=lambda x, y: events.append(("click", x, y)),
        mouseDown=lambda x, y, button="left": events.append(("mouse_down", button)),
        mouseUp=lambda *args, **kwargs: events.append(("mouse_up", kwargs.get("button", "left"))),
        keyDown=lambda k: events.append(("key_down", k)),
        keyUp=lambda k: events.append(("key_up", k)),
    )
    monkeypatch.setitem(sys.modules, "pyautogui", fake_pg)
    monkeypatch.setattr(
        gui_mod,
        "_grab_window_pil",
        lambda w, prefer_background=False: (PILImage.new("RGB", (800, 600), color=(20, 20, 20)), "mss", True),
    )

    # Batch presses mouse_down, then sleeps 4000ms, then would click (should NEVER reach click after panic)
    batch_coro = mcp.call_tool(
        "gui_action_batch",
        {
            "window_id": 334455,
            "background": False,
            "step_delay_ms": 0,
            "steps": [
                {"type": "mouse_down", "rel_x": 50, "rel_y": 50},
                {"type": "sleep", "ms": 4000},
                {"type": "click", "rel_x": 120, "rel_y": 120},
            ],
        },
    )
    batch_task = asyncio.create_task(batch_coro)

    # Wait until mouse_down has executed and batch is inside sleep
    for _ in range(100):
        if ("mouse_down", "left") in events:
            break
        await asyncio.sleep(0.01)
    assert ("mouse_down", "left") in events
    assert runtime.automation.input_state.snapshot()["held_mouse_buttons"] == ["left"]
    assert runtime.snapshot_health()["automation"]["active_task_count"] >= 1

    # Trigger panic while batch is sleeping
    t0 = time.perf_counter()
    panic_res = runtime.trigger_panic("Test emergency stop")
    with pytest.raises(Exception, match="TASK_CANCELLED"):
        await batch_task
    abort_ms = (time.perf_counter() - t0) * 1000.0

    assert abort_ms < 500.0, f"Panic abort took too long: {abort_ms:.1f}ms"
    assert panic_res["locked_down"] is True
    assert len(panic_res["cancelled_tasks"]) >= 1
    assert panic_res["released_mouse_buttons"] == ["left"]
    assert ("mouse_up", "left") in events
    assert ("click", 220, 170) not in events
    assert runtime.automation.input_state.has_held_inputs() is False

    # Subsequent calls remain blocked by SERVER_LOCKED until resumed
    with pytest.raises(Exception, match="SERVER_LOCKED"):
        await mcp.call_tool(
            "gui_mouse_action",
            {"window_id": 334455, "action": "click", "rel_x": 20, "rel_y": 20},
        )


@pytest.mark.asyncio
async def test_panic_aborts_gui_wait_for_promptly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, mcp = _make_server(tmp_path)
    monkeypatch.setattr(GuiGuard, "list_allowed_windows", lambda self, include_untitled=False: [])

    wait_task = asyncio.create_task(
        mcp.call_tool(
            "gui_wait_for",
            {
                "target_type": "window",
                "query": "NeverAppearsWindow",
                "timeout_sec": 15.0,
                "poll_interval_sec": 2.0,
            },
        )
    )

    for _ in range(80):
        if runtime.automation.cancellations.list_active():
            break
        await asyncio.sleep(0.01)
    assert len(runtime.automation.cancellations.list_active()) >= 1

    t0 = time.perf_counter()
    panic_res = runtime.trigger_panic("Stop wait_for")
    with pytest.raises(Exception, match="TASK_CANCELLED"):
        await wait_task
    abort_ms = (time.perf_counter() - t0) * 1000.0

    assert abort_ms < 500.0
    assert len(panic_res["cancelled_tasks"]) >= 1
    assert runtime.automation.cancellations.list_active() == []
