"""MCP tool registration for M2 Agent Workflow TaskManager (agent_* tools)."""

from __future__ import annotations

from typing import Any, Literal

from mcp.server import MCPServer
from mcp.types import ToolAnnotations

from nekopilot.modules.base import guarded_tool
from nekopilot.runtime import RuntimeState


def register_agent_module(mcp: MCPServer, runtime: RuntimeState) -> None:
    """Register M2 deterministic workflow tools when GUI automation is enabled."""
    cfg = runtime.config.modules.gui
    if not cfg.enabled:
        return

    disabled = set(cfg.disabled_tools)

    def _enabled(name: str) -> bool:
        return name not in disabled

    if _enabled("agent_create_task"):

        @mcp.tool(
            name="agent_create_task",
            description=(
                "Create a checkpointed multi-step automation task backed by SQLite with idempotency-key protection, "
                "per-step verification, and Panic-safe cancellation. Each step dict supports: 'action' "
                "('gui_batch' | 'gui_wait_for' | 'gui_snapshot' | 'sleep' | 'noop' | 'checkpoint'), 'params', "
                "'name', 'idempotency_key', 'irreversible' (prevents blind replay on resume), 'max_retries', and 'verify'. "
                "Set wait_for_completion=true for short workflows or leave false to poll via agent_get_task."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "agent_create_task")
        def agent_create_task(
            name: str,
            steps: list[dict[str, Any]],
            task_type: Literal["GUI_WORKFLOW", "GAME_AUTOMATION", "BROWSER_AUTOMATION"] = "GUI_WORKFLOW",
            timeout_sec: float | None = None,
            auto_start: bool = True,
            wait_for_completion: bool = False,
            wait_timeout_sec: float = 15.0,
            metadata: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            return runtime.task_manager.create_task(
                name=name,
                steps=steps,
                task_type=task_type,
                metadata=metadata,
                timeout_sec=timeout_sec,
                auto_start=auto_start,
                wait_for_completion=wait_for_completion,
                wait_timeout_sec=wait_timeout_sec,
            )

    if _enabled("agent_get_task"):

        @mcp.tool(
            name="agent_get_task",
            description=(
                "Inspect the persisted status, progress, step results, and optional event log of an automation task by task_id."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "agent_get_task")
        def agent_get_task(
            task_id: str,
            include_events: bool = False,
        ) -> dict[str, Any]:
            return runtime.task_manager.get_task(task_id, include_events=include_events)

    if _enabled("agent_cancel_task"):

        @mcp.tool(
            name="agent_cancel_task",
            description=(
                "Immediately cancel a running or waiting automation task via M0 CancellationToken and persist CANCELLED status."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "agent_cancel_task")
        def agent_cancel_task(
            task_id: str,
            reason: str = "Cancelled by request",
        ) -> dict[str, Any]:
            return runtime.task_manager.cancel_task(task_id, reason=reason)

    if _enabled("agent_resume_task"):

        @mcp.tool(
            name="agent_resume_task",
            description=(
                "Resume an interrupted, failed, or waiting automation task from its last safe SQLite checkpoint. "
                "Already-completed steps and idempotency keys are skipped; irreversible steps require confirm_irreversible=true."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "agent_resume_task")
        def agent_resume_task(
            task_id: str,
            confirm_irreversible: bool = False,
            wait_for_completion: bool = False,
            wait_timeout_sec: float = 15.0,
        ) -> dict[str, Any]:
            return runtime.task_manager.resume_task(
                task_id,
                confirm_irreversible=confirm_irreversible,
                wait_for_completion=wait_for_completion,
                wait_timeout_sec=wait_timeout_sec,
            )

    if _enabled("agent_list_workflows"):

        @mcp.tool(
            name="agent_list_workflows",
            description="List available reusable workflow templates and recent persisted automation tasks.",
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "agent_list_workflows")
        def agent_list_workflows(
            include_recent_tasks: bool = True,
            task_limit: int = 20,
        ) -> dict[str, Any]:
            res = runtime.task_manager.list_workflows()
            if include_recent_tasks:
                res["recent_tasks"] = runtime.task_manager.list_tasks(limit=task_limit)["tasks"]
            return res

    if _enabled("agent_run_workflow"):

        @mcp.tool(
            name="agent_run_workflow",
            description="Instantiate and execute a named reusable workflow template by workflow_id with parameters.",
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "agent_run_workflow")
        def agent_run_workflow(
            workflow_id: str,
            params: dict[str, Any] | None = None,
            wait_for_completion: bool = False,
            wait_timeout_sec: float = 15.0,
        ) -> dict[str, Any]:
            return runtime.task_manager.run_workflow(
                workflow_id,
                params=params,
                wait_for_completion=wait_for_completion,
                wait_timeout_sec=wait_timeout_sec,
            )
