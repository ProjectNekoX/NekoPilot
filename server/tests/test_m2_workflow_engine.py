"""Tests for M2 workflow state machine, SQLite checkpoints, idempotency protection, safe resume, and Panic cancellation."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import pytest

from nekopilot.config import (
    AppConfig,
    FilesystemModuleConfig,
    GuiModuleConfig,
    ModulesConfig,
    ServerConfig,
    WindowRuleConfig,
)
from nekopilot.modules.agent.task_manager import TaskManager
from nekopilot.modules.agent.workflow_store import WorkflowStore
from nekopilot.runtime import RuntimeState
from nekopilot.server import build_capabilities_payload, build_mcp_server


def _make_server(tmp_path: Path) -> tuple[RuntimeState, Any]:
    ws = tmp_path / "sandbox"
    ws.mkdir(parents=True, exist_ok=True)
    cfg = AppConfig(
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
    runtime = RuntimeState(cfg)
    mcp = build_mcp_server(runtime)
    return runtime, mcp


@pytest.mark.asyncio
async def test_m2_workflow_end_to_end_persistence_verification_and_idempotency(tmp_path: Path) -> None:
    runtime, mcp = _make_server(tmp_path)
    caps = build_capabilities_payload(runtime)
    assert caps["gui"]["workflow_engine"] is True

    exec_counts = {"flaky": 0, "send": 0}

    def _flaky_handler(task: Any, step: Any, token: Any) -> dict[str, Any]:
        exec_counts["flaky"] += 1
        if exec_counts["flaky"] == 1:
            return {"ok": False, "message": "not ready yet"}
        return {"ok": True, "message": "ready ok"}

    def _send_handler(task: Any, step: Any, token: Any) -> dict[str, Any]:
        exec_counts["send"] += 1
        return {"sent": True, "payload": step.params.get("text")}

    runtime.task_manager.register_action_handler("flaky_check", _flaky_handler)
    runtime.task_manager.register_action_handler("send_message", _send_handler)

    res = await mcp.call_tool(
        "agent_create_task",
        {
            "name": "Send Notification Workflow",
            "wait_for_completion": True,
            "wait_timeout_sec": 5.0,
            "steps": [
                {
                    "name": "Check UI ready",
                    "action": "flaky_check",
                    "max_retries": 2,
                    "verify": {"expect_text_contains": "ready ok"},
                },
                {
                    "name": "Send once",
                    "action": "send_message",
                    "params": {"text": "hello world"},
                    "idempotency_key": "msg-unique-001",
                    "irreversible": True,
                },
            ],
        },
    )
    data = json.loads(res.content[0].text)
    assert data["status"] == "COMPLETED"
    assert data["progress"] == 1.0
    assert exec_counts["flaky"] == 2
    assert exec_counts["send"] == 1
    assert data["steps"][0]["status"] == "COMPLETED"
    assert data["steps"][1]["status"] == "COMPLETED"

    # Second task using the same idempotency_key must skip execution and reuse cached result
    res2 = await mcp.call_tool(
        "agent_create_task",
        {
            "name": "Duplicate Send Attempt",
            "wait_for_completion": True,
            "steps": [
                {
                    "name": "Send once again",
                    "action": "send_message",
                    "params": {"text": "hello world"},
                    "idempotency_key": "msg-unique-001",
                    "irreversible": True,
                }
            ],
        },
    )
    data2 = json.loads(res2.content[0].text)
    assert data2["status"] == "COMPLETED"
    assert data2["steps"][0]["status"] == "SKIPPED"
    assert data2["steps"][0]["result"]["skipped_idempotent"] is True
    assert exec_counts["send"] == 1  # Never executed twice!

    # Verify persistence across a brand new WorkflowStore / TaskManager instance pointing to the same SQLite DB
    reloaded_store = WorkflowStore(runtime.cache_dir / "workflows.db")
    reloaded_tm = TaskManager(runtime, store=reloaded_store)
    fetched = reloaded_tm.get_task(data["task_id"], include_events=True)
    assert fetched["status"] == "COMPLETED"
    assert len(fetched["events"]) >= 3
    reloaded_store.close()


@pytest.mark.asyncio
async def test_m2_safe_checkpoint_resume_and_irreversible_guard(tmp_path: Path) -> None:
    runtime, mcp = _make_server(tmp_path)
    calls: list[str] = []
    should_fail = {"step2": True}

    def _step1(task: Any, step: Any, token: Any) -> dict[str, Any]:
        calls.append("step1")
        return {"step1_done": True}

    def _step2_irreversible(task: Any, step: Any, token: Any) -> dict[str, Any]:
        calls.append("step2")
        if should_fail["step2"]:
            raise RuntimeError("Simulated tunnel 502 mid-flight")
        return {"deleted": True}

    def _step3(task: Any, step: Any, token: Any) -> dict[str, Any]:
        calls.append("step3")
        return {"done": True}

    runtime.task_manager.register_action_handler("s1", _step1)
    runtime.task_manager.register_action_handler("s2_irrev", _step2_irreversible)
    runtime.task_manager.register_action_handler("s3", _step3)

    res = await mcp.call_tool(
        "agent_create_task",
        {
            "name": "Irreversible Resume Test",
            "wait_for_completion": True,
            "steps": [
                {"name": "Prep", "action": "s1"},
                {"name": "Danger op", "action": "s2_irrev", "irreversible": True},
                {"name": "Cleanup", "action": "s3"},
            ],
        },
    )
    t1 = json.loads(res.content[0].text)
    tid = t1["task_id"]
    assert t1["status"] == "WAITING"
    assert t1["steps"][0]["status"] == "COMPLETED"
    assert t1["steps"][1]["status"] == "NEEDS_CONFIRMATION"
    assert calls == ["step1", "step2"]

    # Attempting resume WITHOUT confirm_irreversible must refuse to replay step2
    should_fail["step2"] = False
    res_blocked = await mcp.call_tool("agent_resume_task", {"task_id": tid, "wait_for_completion": True})
    t_blocked = json.loads(res_blocked.content[0].text)
    assert t_blocked["status"] == "WAITING"
    assert t_blocked["steps"][1]["status"] == "NEEDS_CONFIRMATION"
    assert calls == ["step1", "step2"]

    # Resuming WITH confirm_irreversible=True skips completed step1, replays step2, and finishes step3
    res_ok = await mcp.call_tool(
        "agent_resume_task",
        {"task_id": tid, "confirm_irreversible": True, "wait_for_completion": True},
    )
    t_ok = json.loads(res_ok.content[0].text)
    assert t_ok["status"] == "COMPLETED"
    assert t_ok["progress"] == 1.0
    assert calls == ["step1", "step2", "step2", "step3"]


@pytest.mark.asyncio
async def test_m2_cancel_task_and_panic_abort_within_500ms(tmp_path: Path) -> None:
    runtime, mcp = _make_server(tmp_path)

    # 1. Explicit agent_cancel_task aborts sleeping workflow promptly
    res = await mcp.call_tool(
        "agent_create_task",
        {
            "name": "Long Sleep Task",
            "wait_for_completion": False,
            "steps": [
                {"name": "Long wait", "action": "sleep", "params": {"ms": 10000}},
                {"name": "Never reached", "action": "noop"},
            ],
        },
    )
    created = json.loads(res.content[0].text)
    tid = created["task_id"]

    # Give worker a moment to enter sleep
    for _ in range(50):
        if runtime.automation.cancellations.list_active():
            break
        await asyncio.sleep(0.01)

    t0 = time.perf_counter()
    res_cancel = await mcp.call_tool("agent_cancel_task", {"task_id": tid, "reason": "User cancelled"})
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    cancelled = json.loads(res_cancel.content[0].text)

    assert elapsed_ms < 500.0
    assert cancelled["status"] == "CANCELLED"
    assert cancelled["steps"][0]["status"] == "CANCELLED"
    assert cancelled["steps"][0]["finished_at"] is not None
    assert cancelled["steps"][1]["status"] == "PENDING"

    # 2. Global Panic Lockdown also aborts running workflow immediately
    res2 = await mcp.call_tool(
        "agent_create_task",
        {
            "name": "Panic Abort Task",
            "wait_for_completion": False,
            "steps": [{"name": "Sleep", "action": "sleep", "params": {"ms": 10000}}],
        },
    )
    tid2 = json.loads(res2.content[0].text)["task_id"]
    for _ in range(50):
        if runtime.automation.cancellations.list_active():
            break
        await asyncio.sleep(0.01)

    t1 = time.perf_counter()
    panic_res = runtime.trigger_panic("Panic during workflow")
    # Wait for worker thread to persist CANCELLED
    for _ in range(50):
        st = runtime.task_manager.get_task(tid2)
        if st["status"] == "CANCELLED":
            break
        await asyncio.sleep(0.01)
    panic_ms = (time.perf_counter() - t1) * 1000.0

    assert panic_ms < 500.0
    assert tid2 in panic_res["cancelled_tasks"]
    assert runtime.task_manager.get_task(tid2)["status"] == "CANCELLED"


@pytest.mark.asyncio
async def test_m2_list_workflows_and_run_workflow_template(tmp_path: Path) -> None:
    runtime, mcp = _make_server(tmp_path)

    res_list = await mcp.call_tool("agent_list_workflows", {})
    listed = json.loads(res_list.content[0].text)
    assert listed["count"] >= 1
    assert any(w["workflow_id"] == "wait_and_snapshot" for w in listed["workflows"])

    # Register a custom workflow template and execute via agent_run_workflow
    from nekopilot.modules.agent.models import WorkflowTemplate

    runtime.task_manager.register_workflow_template(
        WorkflowTemplate(
            workflow_id="demo_ping",
            name="Demo Ping",
            description="Simple two-step checkpoint workflow.",
        ),
        lambda params: (
            f"Demo Ping ({params.get('target', 'local')})",
            [
                {"name": "Step A", "action": "checkpoint", "params": {"target": params.get("target", "local")}},
                {"name": "Step B", "action": "noop"},
            ],
        ),
    )

    res_run = await mcp.call_tool(
        "agent_run_workflow",
        {
            "workflow_id": "demo_ping",
            "params": {"target": "codex"},
            "wait_for_completion": True,
        },
    )
    run_data = json.loads(res_run.content[0].text)
    assert run_data["status"] == "COMPLETED"
    assert run_data["progress"] == 1.0
    assert run_data["metadata"]["workflow_id"] == "demo_ping"


def test_m2_admin_api_tasks_list_detail_resume_and_cancel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from starlette.testclient import TestClient

    from nekopilot import admin_api as admin_api_mod

    runtime, _ = _make_server(tmp_path)
    monkeypatch.setattr(admin_api_mod, "verify_admin_secret", lambda s: s == "test-secret")
    app = admin_api_mod.create_admin_app(runtime)
    client = TestClient(app)
    headers = {"x-admin-secret": "test-secret"}

    # Auth guard blocks missing secret
    r_unauth = client.get("/admin/tasks")
    assert r_unauth.status_code == 401

    # Register an irreversible step that fails once, then succeeds on confirmed resume
    state = {"fail_once": True}

    def _danger(task: Any, step: Any, token: Any) -> dict[str, Any]:
        if state["fail_once"]:
            state["fail_once"] = False
            raise RuntimeError("transient network error")
        return {"ok": True, "confirmed": True}

    runtime.task_manager.register_action_handler("danger_op", _danger)
    created = runtime.task_manager.create_task(
        name="Desktop Approval Demo",
        steps=[
            {"name": "Prep", "action": "noop"},
            {"name": "Danger Step", "action": "danger_op", "irreversible": True},
        ],
        wait_for_completion=True,
    )
    tid = created["task_id"]
    assert created["status"] == "WAITING"

    # List endpoint returns task, workflows, and M0 automation snapshot
    r_list = client.get("/admin/tasks", headers=headers)
    assert r_list.status_code == 200
    body_list = r_list.json()
    assert body_list["count"] >= 1
    assert any(t["task_id"] == tid for t in body_list["tasks"])
    assert "automation" in body_list

    # Detail endpoint returns steps and events
    r_detail = client.get(f"/admin/tasks/{tid}", headers=headers)
    assert r_detail.status_code == 200
    detail = r_detail.json()
    assert detail["task_id"] == tid
    assert len(detail["steps"]) == 2
    assert detail["steps"][1]["status"] == "NEEDS_CONFIRMATION"
    assert isinstance(detail.get("events"), list)

    # Confirm & resume via Admin API
    r_resume = client.post(
        f"/admin/tasks/{tid}/resume",
        headers=headers,
        json={"confirm_irreversible": True},
    )
    assert r_resume.status_code == 200
    for _ in range(50):
        d = client.get(f"/admin/tasks/{tid}", headers=headers).json()
        if d["status"] == "COMPLETED":
            break
        time.sleep(0.02)
    assert client.get(f"/admin/tasks/{tid}", headers=headers).json()["status"] == "COMPLETED"

    # Cancel a sleeping task via Admin API
    sleeping = runtime.task_manager.create_task(
        name="Cancelable Sleep",
        steps=[{"name": "Sleep", "action": "sleep", "params": {"ms": 10000}}],
        wait_for_completion=False,
    )
    sid = sleeping["task_id"]
    time.sleep(0.05)
    r_cancel = client.post(
        f"/admin/tasks/{sid}/cancel",
        headers=headers,
        json={"reason": "Stopped by user in Desktop"},
    )
    assert r_cancel.status_code == 200
    assert r_cancel.json()["status"] == "CANCELLED"


@pytest.mark.asyncio
async def test_m2_step_timeout_is_enforced_and_not_retried(tmp_path: Path) -> None:
    runtime, _ = _make_server(tmp_path)
    calls = {"count": 0}

    def _slow_handler(task: Any, step: Any, token: Any) -> dict[str, Any]:
        calls["count"] += 1
        token.sleep(1.2)
        return {"ok": True}

    runtime.task_manager.register_action_handler("slow_step", _slow_handler)
    result = runtime.task_manager.create_task(
        name="Step timeout enforcement",
        timeout_sec=5,
        steps=[{
            "name": "Bounded wait",
            "action": "slow_step",
            "timeout_sec": 0.5,
            "max_retries": 3,
        }],
        wait_for_completion=True,
        wait_timeout_sec=3,
    )

    assert result["status"] == "FAILED"
    assert result["steps"][0]["status"] == "FAILED"
    assert result["steps"][0]["finished_at"] is not None
    assert "deadline" in result["steps"][0]["error"].lower()
    assert calls["count"] == 1
    events = runtime.task_manager.get_task(result["task_id"], include_events=True)["events"]
    assert any(e["event_type"] == "STEP_TIMEOUT" for e in events)


def test_child_cancellation_token_inherits_parent_cancel() -> None:
    from nekopilot.security.automation import CancellationToken, TaskCancelledError

    parent = CancellationToken(task_id="parent-test", label="parent")
    child = CancellationToken(task_id="parent-test", label="child", timeout_sec=5, parent_token=parent)
    parent.cancel("cancel parent")
    with pytest.raises(TaskCancelledError):
        child.raise_if_cancelled()


def test_m2_resume_renews_original_bounded_deadline(tmp_path: Path) -> None:
    runtime, _ = _make_server(tmp_path)
    created = runtime.task_manager.create_task(
        name="Resume deadline budget",
        timeout_sec=10,
        steps=[{"name": "Wait", "action": "sleep", "params": {"ms": 10}}],
        auto_start=False,
    )
    task_id = created["task_id"]
    before = runtime.task_manager.store.get_task(task_id)
    assert before is not None and before.deadline_at is not None
    before.deadline_at = time.time() - 1
    runtime.task_manager.store.save_task(before)

    resumed = runtime.task_manager.resume_task(
        task_id,
        wait_for_completion=True,
        wait_timeout_sec=3,
    )
    assert resumed["status"] == "COMPLETED"
    after = runtime.task_manager.store.get_task(task_id)
    assert after is not None
    assert after.deadline_at is not None and after.deadline_at > time.time()
    assert after.deadline_duration_sec == 10

def test_m2_workflow_store_migrates_legacy_deadline_schema(tmp_path: Path) -> None:
    import sqlite3

    from nekopilot.modules.agent.models import WorkflowTask

    db_path = tmp_path / "legacy-workflows.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """CREATE TABLE tasks (
            task_id TEXT PRIMARY KEY, name TEXT NOT NULL, task_type TEXT NOT NULL,
            status TEXT NOT NULL, progress REAL NOT NULL DEFAULT 0.0,
            message TEXT NOT NULL DEFAULT '', current_step_index INTEGER NOT NULL DEFAULT 0,
            steps_json TEXT NOT NULL, metadata_json TEXT NOT NULL DEFAULT '{}',
            error TEXT NOT NULL DEFAULT '', deadline_at REAL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        )"""
    )
    conn.commit()
    conn.close()

    store = WorkflowStore(db_path)
    task = WorkflowTask(
        name="Migrated task",
        deadline_at=time.time() + 30,
        deadline_duration_sec=30,
    )
    store.save_task(task)
    loaded = store.get_task(task.task_id)
    assert loaded is not None
    assert loaded.deadline_duration_sec == 30
    store.close()


def test_m2_gui_batch_receives_parent_token_and_indicator_callback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from nekopilot.modules import gui_batch
    from nekopilot.modules.agent.models import WorkflowStep, WorkflowTask
    from nekopilot.security.automation import CancellationToken

    runtime, _ = _make_server(tmp_path)
    token = CancellationToken(task_id="workflow-gui-batch-test", label="workflow")
    captured: dict[str, Any] = {}

    def _fake_execute(**kwargs: Any) -> dict[str, Any]:
        captured.update(kwargs)
        return {"ok": True}

    monkeypatch.setattr(gui_batch, "execute_gui_action_batch", _fake_execute)
    task = WorkflowTask(name="GUI batch parent test")
    step = WorkflowStep(
        name="Batch",
        action="gui_batch",
        params={"window_id": 0, "steps": [{"type": "sleep", "ms": 1}]},
    )

    result = runtime.task_manager._handle_gui_batch(task, step, token)
    assert result == {"ok": True}
    assert captured["cancellation_token"] is token
    assert callable(captured["notify_gui"])
