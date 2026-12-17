"""MCP tool registration for Game Automation 1.0 (G5: game_* tools)."""

from __future__ import annotations

from typing import Any, Literal

from mcp.server import MCPServer
from mcp.types import ToolAnnotations

from nekopilot.modules.base import guarded_tool
from nekopilot.runtime import RuntimeState


def register_game_module(mcp: MCPServer, runtime: RuntimeState) -> None:
    """Register Game Automation 1.0 MCP tools (gated by modules.gui.enabled & disabled_tools)."""
    cfg = runtime.config.modules.gui
    if not cfg.enabled:
        return

    disabled = set(cfg.disabled_tools)

    def _enabled(name: str) -> bool:
        return name not in disabled

    if _enabled("game_list_windows"):

        @mcp.tool(
            name="game_list_windows",
            description=(
                "List sandbox-allowed desktop/game windows available for Game Automation capture, "
                "along with available capture backends (window/mss/dxgi/replay) and perception backends."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "game_list_windows")
        def game_list_windows(
            query: str = "",
            include_untitled: bool = False,
        ) -> dict[str, Any]:
            return runtime.game_runtime.list_windows(query=query, include_untitled=include_untitled)

    if _enabled("game_capture_frame"):

        @mcp.tool(
            name="game_capture_frame",
            description=(
                "Capture a single game frame via unified FrameCapture (auto/window/mss/dxgi/replay) "
                "and return frame metadata, capture latency, FPS metrics, and optional base64 preview."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "game_capture_frame")
        def game_capture_frame(
            window_id: int = 0,
            window_query: str = "",
            backend: Literal["auto", "window", "mss", "dxgi", "replay"] = "auto",
            prefer_background: bool = True,
            replay_dir: str = "",
            include_image_base64: bool = False,
            image_format: Literal["jpeg", "png", "webp"] = "jpeg",
            quality: int = 75,
            max_width: int = 1024,
        ) -> dict[str, Any]:
            return runtime.game_runtime.capture_frame(
                window_id=window_id,
                window_query=window_query,
                backend=backend,
                prefer_background=prefer_background,
                replay_dir=replay_dir,
                include_image_base64=include_image_base64,
                image_format=image_format,
                quality=quality,
                max_width=max_width,
            )

    if _enabled("game_analyze_frame"):

        @mcp.tool(
            name="game_analyze_frame",
            description=(
                "Capture and analyze a game frame using local CV (frame diff, RGB color targets, "
                "template matching), WinRT OCR, multi-frame CentroidTracker, optional Vision Bridge, "
                "and update the generic game state machine."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=False, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "game_analyze_frame")
        def game_analyze_frame(
            window_id: int = 0,
            window_query: str = "",
            backend: Literal["auto", "window", "mss", "dxgi", "replay"] = "auto",
            prefer_background: bool = True,
            reuse_last_frame: bool = False,
            max_frame_age_sec: float = 5.0,
            include_ocr: bool = True,
            ocr_language: str = "",
            color_targets: list[dict[str, Any]] | None = None,
            templates: list[dict[str, Any]] | None = None,
            use_vision: bool = False,
            vision_prompt: str = "",
            force_vision: bool = False,
            replay_dir: str = "",
        ) -> dict[str, Any]:
            return runtime.game_runtime.analyze_frame(
                window_id=window_id,
                window_query=window_query,
                backend=backend,
                prefer_background=prefer_background,
                reuse_last_frame=reuse_last_frame,
                max_frame_age_sec=max_frame_age_sec,
                include_ocr=include_ocr,
                ocr_language=ocr_language,
                color_targets=color_targets,
                templates=templates,
                use_vision=use_vision,
                vision_prompt=vision_prompt,
                force_vision=force_vision,
                replay_dir=replay_dir,
            )

    if _enabled("game_get_state"):

        @mcp.tool(
            name="game_get_state",
            description=(
                "Inspect the latest inferred GameStateSnapshot (UNKNOWN/MAIN_MENU/LOADING/IN_GAME/"
                "PAUSED/DIALOG/INTERACTION/ERROR), tracked entities, transition history, and capture metrics."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "game_get_state")
        def game_get_state(
            window_id: int = 0,
        ) -> dict[str, Any]:
            return runtime.game_runtime.get_state(window_id=window_id)

    if _enabled("game_start_task"):

        @mcp.tool(
            name="game_start_task",
            description=(
                "Start a bounded, Panic-cancellable GAME_AUTOMATION task (L1_UI menu/dialog or "
                "L2_INTERACT target steering & interaction) backed by M0 DesktopInputLock and M2 TaskManager. "
                "Supports offline replay_dir and dry_run=true for safe rehearsal. Only for authorized/offline/test games."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "game_start_task")
        def game_start_task(
            goal: str = "Game Automation Loop",
            window_id: int = 0,
            window_query: str = "",
            mode: Literal["L1_UI", "L2_INTERACT"] = "L1_UI",
            capture_backend: Literal["auto", "window", "mss", "dxgi", "replay"] = "auto",
            target_fps: float = 5.0,
            max_duration_sec: float = 30.0,
            max_ticks: int = 60,
            include_ocr: bool = True,
            target_labels: list[str] | None = None,
            color_targets: list[dict[str, Any]] | None = None,
            interact_key: str = "e",
            rules: list[dict[str, Any]] | None = None,
            replay_dir: str = "",
            dry_run: bool = False,
            wait_for_completion: bool = False,
            wait_timeout_sec: float = 15.0,
        ) -> dict[str, Any]:
            spec = {
                "goal": goal,
                "window_id": window_id,
                "window_query": window_query,
                "mode": mode,
                "capture_backend": capture_backend,
                "target_fps": target_fps,
                "max_duration_sec": max_duration_sec,
                "max_ticks": max_ticks,
                "include_ocr": include_ocr,
                "target_labels": list(target_labels or []),
                "color_targets": list(color_targets or []),
                "interact_key": interact_key,
                "rules": list(rules or []),
                "replay_dir": replay_dir,
                "dry_run": dry_run,
            }
            return runtime.game_runtime.start_task(
                spec,
                wait_for_completion=wait_for_completion,
                wait_timeout_sec=wait_timeout_sec,
            )

    if _enabled("game_stop_task"):

        @mcp.tool(
            name="game_stop_task",
            description=(
                "Immediately stop a running GAME_AUTOMATION task via M0 CancellationToken "
                "and release any tracked held keyboard keys or mouse buttons."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "gui", "game_stop_task")
        def game_stop_task(
            task_id: str,
            reason: str = "Stopped by game_stop_task",
        ) -> dict[str, Any]:
            return runtime.game_runtime.stop_task(task_id, reason=reason)
