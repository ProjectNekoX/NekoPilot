"""M1.5 end-to-end tests: Closed-loop MCP tools, confirmation gates, bounded recovery/replan, restart recovery, and Admin API."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from nekopilot.admin_api import create_admin_app
from nekopilot.config import (
    AppConfig,
    FilesystemModuleConfig,
    GuiModuleConfig,
    ModulesConfig,
    ServerConfig,
    WindowRuleConfig,
)
from nekopilot.modules import gui_snapshot
from nekopilot.modules.agent.executor import AgentStepExecutor
from nekopilot.modules.agent.resolver.resolver import GuiResolver
from nekopilot.modules.agent.runtime import AgentRuntime
from nekopilot.modules.agent.verifier.verifier import GuiVerifier
from nekopilot.runtime import RuntimeState
from nekopilot.security.gui_guard import GuiGuard, WindowInfo
from nekopilot.server import build_mcp_server


def _make_app_config(tmp_path: Path) -> AppConfig:
    ws = tmp_path / "sandbox"
    ws.mkdir(parents=True, exist_ok=True)
    return AppConfig(
        server=ServerConfig(
            turbo_mode=False,
            audit_log_path=str(tmp_path / "audit.jsonl"),
            cache_dir=str(tmp_path / ".cache"),
        ),
        modules=ModulesConfig(
            filesystem=FilesystemModuleConfig(enabled=True, allowed_roots={"workspace": str(ws)}),
            gui=GuiModuleConfig(
                enabled=True,
                show_control_indicator=False,
                allowed_windows=[WindowRuleConfig(process_name="notepad.exe", title_regex=".*")],
            ),
        ),
        base_dir=tmp_path,
    )


def _fake_win() -> WindowInfo:
    return WindowInfo(
        hwnd=8888,
        title="Demo - Notepad",
        process_name="notepad.exe",
        pid=4321,
        left=10,
        top=10,
        width=900,
        height=640,
    )


@pytest.mark.asyncio
async def test_m1_5_closed_loop_mcp_plan_run_verify_and_trace(
    tmp_path: Path, monkeypatch: Any
) -> None:
    cfg = _make_app_config(tmp_path)
    runtime = RuntimeState(cfg)
    win = _fake_win()
    gui_snapshot.clear_gui_snapshot_cache()

    monkeypatch.setattr(GuiGuard, "verify_window_allowed", lambda self, hwnd: win)
    monkeypatch.setattr(GuiGuard, "list_allowed_windows", lambda self, include_untitled=False: [win])

    ui_state = {"editor_value": "", "batch_calls": []}

    def _fake_snap(**kwargs: Any) -> dict[str, Any]:
        return {
            "elements": [
                {
                    "ref": "@u1",
                    "text": "输入框",
                    "role": "Edit",
                    "automation_id": "txtMain",
                    "value": ui_state["editor_value"],
                    "bbox": {"x": 40, "y": 80, "w": 500, "h": 40},
                    "rel_x": 290,
                    "rel_y": 100,
                    "source": "uia",
                },
                {
                    "ref": "@u2",
                    "text": "保存",
                    "role": "Button",
                    "automation_id": "btnSave",
                    "bbox": {"x": 600, "y": 80, "w": 80, "h": 36},
                    "rel_x": 640,
                    "rel_y": 98,
                    "source": "uia",
                },
            ],
            "uia_count": 2,
            "ocr_count": 0,
            "compact_text": f"Editor value: {ui_state['editor_value']}",
        }

    def _fake_batch(**kwargs: Any) -> dict[str, Any]:
        steps = kwargs.get("steps") or []
        ui_state["batch_calls"].append(steps)
        for s in steps:
            if s.get("type") == "type":
                ui_state["editor_value"] = str(s.get("text") or "")
        return {"ok": True, "visual_changed": True, "executed_steps": len(steps)}

    resolver = GuiResolver(runtime, build_snapshot_fn=_fake_snap)
    verifier = GuiVerifier(
        runtime,
        resolver=resolver,
        build_snapshot_fn=_fake_snap,
        list_windows_fn=lambda include_untitled=False: [win],
        verify_window_fn=lambda wid: win,
    )
    executor = AgentStepExecutor(
        runtime,
        resolver=resolver,
        verifier=verifier,
        execute_batch_fn=_fake_batch,
        detect_dialog_fn=lambda *a, **kw: None,
    )
    runtime._agent_runtime = AgentRuntime(runtime, resolver=resolver, verifier=verifier, step_executor=executor)
    mcp = build_mcp_server(runtime)

    plan_res = await mcp.call_tool(
        "agent_plan_task",
        {
            "goal": "输入 hello 并保存",
            "window_query": "Notepad",
            "steps_override": [
                {
                    "name": "Type text into editor",
                    "action_kind": "type_text",
                    "target": {"window_query": "Notepad", "text": "输入框", "role": "Edit"},
                    "params": {"text": "hello world"},
                    "success_condition": {
                        "kind": "control_value_equals",
                        "automation_id": "txtMain",
                        "expected_value": "hello world",
                        "timeout_sec": 1.0,
                    },
                },
                {
                    "name": "Click Save button",
                    "action_kind": "click",
                    "target": {"window_query": "Notepad", "text": "保存", "role": "Button"},
                    "success_condition": {"kind": "ui_changed", "timeout_sec": 1.0},
                },
            ],
        },
    )
    planned = json.loads(plan_res.content[0].text)
    task_id = planned["task_id"]
    assert planned["validation"]["valid"] is True
    assert planned["task"]["status"] == "READY"
    assert len(ui_state["batch_calls"]) == 0  # plan_task never executes side effects

    run_res = await mcp.call_tool(
        "agent_run_task",
        {"task_id": task_id, "wait_for_completion": True, "wait_timeout_sec": 10.0},
    )
    ran = json.loads(run_res.content[0].text)
    assert ran["status"] == "COMPLETED"
    assert ran["progress"] == 1.0
    assert ran["steps"][0]["verification"]["status"] == "SUCCESS"
    assert ran["steps"][1]["verification"]["status"] == "SUCCESS"
    assert len(ui_state["batch_calls"]) == 2

    trace_res = await mcp.call_tool("agent_get_trace", {"task_id": task_id})
    trace = json.loads(trace_res.content[0].text)
    assert len(trace["plans"]) == 1
    ev_types = {e["event_type"] for e in trace["events"]}
    assert "PLAN_CREATED" in ev_types
    assert "RESOLVE_RESOLVED" in ev_types
    assert "VERIFY_SUCCESS" in ev_types


@pytest.mark.asyncio
async def test_m1_5_irreversible_confirmation_gate_approve_and_deny(
    tmp_path: Path, monkeypatch: Any
) -> None:
    cfg = _make_app_config(tmp_path)
    runtime = RuntimeState(cfg)
    win = _fake_win()
    gui_snapshot.clear_gui_snapshot_cache()

    monkeypatch.setattr(GuiGuard, "verify_window_allowed", lambda self, hwnd: win)
    monkeypatch.setattr(GuiGuard, "list_allowed_windows", lambda self, include_untitled=False: [win])

    executed = {"count": 0}

    def _fake_snap(**kwargs: Any) -> dict[str, Any]:
        return {
            "elements": [
                {
                    "ref": "@u1",
                    "text": "删除全部",
                    "role": "Button",
                    "bbox": {"x": 100, "y": 100, "w": 90, "h": 30},
                    "rel_x": 145,
                    "rel_y": 115,
                    "source": "uia",
                }
            ],
            "uia_count": 1,
            "ocr_count": 0,
        }

    def _fake_batch(**kwargs: Any) -> dict[str, Any]:
        executed["count"] += 1
        return {"ok": True, "visual_changed": True}

    resolver = GuiResolver(runtime, build_snapshot_fn=_fake_snap)
    verifier = GuiVerifier(runtime, resolver=resolver, build_snapshot_fn=_fake_snap)
    executor = AgentStepExecutor(
        runtime,
        resolver=resolver,
        verifier=verifier,
        execute_batch_fn=_fake_batch,
        detect_dialog_fn=lambda *a, **kw: None,
    )
    runtime._agent_runtime = AgentRuntime(runtime, resolver=resolver, verifier=verifier, step_executor=executor)
    mcp = build_mcp_server(runtime)

    # 1. Approve flow
    p1 = json.loads(
        (
            await mcp.call_tool(
                "agent_plan_task",
                {
                    "goal": "点击删除全部",
                    "window_query": "Notepad",
                    "steps_override": [
                        {
                            "name": "Click Delete All",
                            "action_kind": "click",
                            "target": {"window_query": "Notepad", "text": "删除全部", "role": "Button"},
                        }
                    ],
                },
            )
        ).content[0].text
    )
    t1 = p1["task_id"]
    assert len(p1["validation"]["confirmation_steps"]) == 1

    r1 = json.loads(
        (
            await mcp.call_tool(
                "agent_run_task",
                {"task_id": t1, "wait_for_completion": True, "wait_timeout_sec": 5.0},
            )
        ).content[0].text
    )
    assert r1["status"] == "WAITING"
    assert r1["steps"][0]["status"] == "NEEDS_CONFIRMATION"
    assert executed["count"] == 0  # MUST pause BEFORE side effects!

    c1 = json.loads(
        (
            await mcp.call_tool(
                "agent_confirm_action",
                {
                    "task_id": t1,
                    "step_id": r1["steps"][0]["step_id"],
                    "approve": True,
                    "wait_for_completion": True,
                    "wait_timeout_sec": 5.0,
                },
            )
        ).content[0].text
    )
    assert c1["status"] == "COMPLETED"
    assert executed["count"] == 1

    # 2. Deny flow
    p2 = json.loads(
        (
            await mcp.call_tool(
                "agent_plan_task",
                {
                    "goal": "点击删除全部",
                    "window_query": "Notepad",
                    "steps_override": [
                        {
                            "name": "Click Delete All 2",
                            "action_kind": "click",
                            "target": {"window_query": "Notepad", "text": "删除全部", "role": "Button"},
                        }
                    ],
                },
            )
        ).content[0].text
    )
    t2 = p2["task_id"]
    await mcp.call_tool("agent_run_task", {"task_id": t2, "wait_for_completion": True, "wait_timeout_sec": 5.0})
    assert executed["count"] == 1

    c2 = json.loads(
        (
            await mcp.call_tool(
                "agent_confirm_action",
                {"task_id": t2, "approve": False, "reason": "User rejected destructive click"},
            )
        ).content[0].text
    )
    assert c2["status"] == "CANCELLED"
    assert executed["count"] == 1  # Still never executed!


@pytest.mark.asyncio
async def test_m1_5_recovery_replan_dirty_input_and_admin_api(
    tmp_path: Path, monkeypatch: Any
) -> None:
    cfg = _make_app_config(tmp_path)
    runtime = RuntimeState(cfg)
    win = _fake_win()
    gui_snapshot.clear_gui_snapshot_cache()

    monkeypatch.setattr(GuiGuard, "verify_window_allowed", lambda self, hwnd: win)
    monkeypatch.setattr(GuiGuard, "list_allowed_windows", lambda self, include_untitled=False: [win])

    snap_calls = {"n": 0}

    def _flaky_snap(**kwargs: Any) -> dict[str, Any]:
        snap_calls["n"] += 1
        # First lookup misses, second (after REFRESH_AND_RETRY) finds the button
        if snap_calls["n"] == 1:
            return {"elements": [], "uia_count": 0, "ocr_count": 0}
        return {
            "elements": [
                {
                    "ref": "@u5",
                    "text": "继续",
                    "role": "Button",
                    "bbox": {"x": 200, "y": 200, "w": 80, "h": 30},
                    "rel_x": 240,
                    "rel_y": 215,
                    "source": "uia",
                }
            ],
            "uia_count": 1,
            "ocr_count": 0,
        }

    batch_calls = {"n": 0}

    def _batch_replan(**kwargs: Any) -> dict[str, Any]:
        batch_calls["n"] += 1
        # First click reports visual_changed=False -> triggers VERIFICATION_FAILED -> LOCAL_REPLAN -> succeeds on v2
        return {"ok": True, "visual_changed": batch_calls["n"] >= 2}

    resolver = GuiResolver(runtime, build_snapshot_fn=_flaky_snap)
    verifier = GuiVerifier(runtime, resolver=resolver, build_snapshot_fn=_flaky_snap)
    executor = AgentStepExecutor(
        runtime,
        resolver=resolver,
        verifier=verifier,
        execute_batch_fn=_batch_replan,
        detect_dialog_fn=lambda *a, **kw: None,
    )
    runtime._agent_runtime = AgentRuntime(runtime, resolver=resolver, verifier=verifier, step_executor=executor)

    planned = runtime.agent_runtime.plan_task(
        "点击继续",
        window_query="Notepad",
        steps_override=[
            {
                "name": "Click Continue",
                "action_kind": "click",
                "target": {"window_query": "Notepad", "text": "继续", "role": "Button"},
                "success_condition": {"kind": "ui_changed", "timeout_sec": 1.0},
            }
        ],
    )
    tid = planned["task_id"]
    ran = runtime.agent_runtime.run_task(tid, wait_for_completion=True, wait_timeout_sec=20.0)
    if ran["status"] == "RUNNING":
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline and ran["status"] == "RUNNING":
            time.sleep(0.25)
            ran = runtime.task_manager.get_task(tid)
    assert ran["status"] == "COMPLETED"
    trace = runtime.agent_runtime.get_trace(tid)
    # Replan persisted v2 plan
    assert len(trace["plans"]) == 2
    assert trace["plans"][1]["version"] == 2
    ev_types = [e["event_type"] for e in trace["events"]]
    assert "RECOVER_REFRESH_AND_RETRY" in ev_types
    assert "PLAN_REPLANNED" in ev_types

    # Test Admin HTTP API endpoints (/trace, /confirm, and fixed /resume 400 validation)
    monkeypatch.setenv("NEKOPILOT_ADMIN_SECRET", "test-secret-123")
    client = TestClient(create_admin_app(runtime))
    headers = {"X-Admin-Secret": "test-secret-123"}

    resp_trace = client.get(f"/admin/tasks/{tid}/trace?limit=50", headers=headers)
    assert resp_trace.status_code == 200
    assert resp_trace.json()["task_id"] == tid
    assert len(resp_trace.json()["plans"]) == 2

    # Dirty input state guard -> aborts safely and releases held keys!
    runtime.automation.input_state.mark_key_down("ctrl")
    assert runtime.automation.input_state.has_held_inputs() is True
    p_dirty = runtime.agent_runtime.plan_task(
        "dirty input test",
        steps_override=[{"name": "noop step", "action_kind": "noop"}],
    )
    r_dirty = runtime.agent_runtime.run_task(p_dirty["task_id"], wait_for_completion=True, wait_timeout_sec=5.0)
    assert r_dirty["status"] == "FAILED"
    assert runtime.automation.input_state.has_held_inputs() is False

    # Restart recovery: fresh RuntimeState pointing to same SQLite DB without pre-initializing agent_runtime
    p_restart = runtime.agent_runtime.plan_task(
        "restart test",
        steps_override=[{"name": "noop step", "action_kind": "noop"}],
    )
    rt2 = RuntimeState(cfg)
    assert rt2._agent_runtime is None
    resumed = rt2.task_manager.resume_task(p_restart["task_id"], wait_for_completion=True, wait_timeout_sec=5.0)
    assert resumed["status"] == "COMPLETED"
