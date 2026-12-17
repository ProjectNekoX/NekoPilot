"""G5 end-to-end tests: All 6 game_* MCP tools, Replay automation loop, Panic/Stop cancellation, and capability exposure."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, ImageDraw

from nekopilot.config import (
    AppConfig,
    FilesystemModuleConfig,
    GuiModuleConfig,
    ModulesConfig,
    ServerConfig,
    WindowRuleConfig,
)
from nekopilot.modules.game.control import GameController
from nekopilot.modules.game.perception import GameOcrDetector, GamePerceptionPipeline
from nekopilot.modules.game.runtime import GameRuntime
from nekopilot.runtime import RuntimeState
from nekopilot.security.gui_guard import GuiGuard, WindowInfo
from nekopilot.server import build_capabilities_payload, build_mcp_server


def _make_env(tmp_path: Path) -> tuple[RuntimeState, Path]:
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
                allowed_windows=[WindowRuleConfig(process_name="testgame.exe", title_regex=".*")],
            ),
        ),
        base_dir=tmp_path,
    )
    return RuntimeState(cfg), ws


def _create_replay_sequence(replay_dir: Path) -> None:
    replay_dir.mkdir(parents=True, exist_ok=True)
    # 3 synthetic frames with a bright green target moving toward center
    positions = [(260, 80), (200, 80), (150, 80)]
    for idx, (tx, ty) in enumerate(positions, start=1):
        img = Image.new("RGB", (320, 180), (20, 25, 35))
        d = ImageDraw.Draw(img)
        d.rectangle([tx, ty, tx + 30, ty + 24], fill=(40, 230, 80))
        img.save(replay_dir / f"frame_{idx:03d}.png")


@pytest.mark.asyncio
async def test_g5_all_six_game_mcp_tools_end_to_end(tmp_path: Path, monkeypatch: Any) -> None:
    runtime, ws = _make_env(tmp_path)
    replay_dir = ws / "game_replay"
    _create_replay_sequence(replay_dir)

    fake_win = WindowInfo(
        hwnd=9090,
        title="Pixel Quest Offline",
        process_name="testgame.exe",
        pid=6006,
        left=0,
        top=0,
        width=320,
        height=180,
    )
    monkeypatch.setattr(GuiGuard, "list_allowed_windows", lambda self, include_untitled=False: [fake_win])
    monkeypatch.setattr(GuiGuard, "verify_window_allowed", lambda self, hwnd: fake_win)

    # Inject deterministic OCR so tests never depend on OS WinRT OCR timing
    runtime._game_runtime = GameRuntime(
        runtime,
        pipeline_factory=lambda: GamePerceptionPipeline(
            ocr_detector=GameOcrDetector(ocr_fn=lambda img, language="": {"lines": []})
        ),
    )

    caps = build_capabilities_payload(runtime)
    assert caps["gui"]["gui_agent_1_0"] is True
    assert caps["gui"]["game_automation"]["enabled"] is True

    mcp = build_mcp_server(runtime)

    # 1. game_list_windows
    lw = json.loads((await mcp.call_tool("game_list_windows", {"query": "Pixel"})).content[0].text)
    assert lw["count"] == 1
    assert lw["windows"][0]["window_id"] == 9090
    assert lw["capture_backends"]["replay"] is True

    # 2. game_capture_frame (replay backend)
    cf = json.loads(
        (
            await mcp.call_tool(
                "game_capture_frame",
                {"backend": "replay", "replay_dir": "workspace/game_replay", "include_image_base64": True},
            )
        ).content[0].text
    )
    assert cf["frame"]["width"] == 320
    assert cf["frame"]["backend"] == "replay"
    assert cf["image"]["size_bytes"] > 0

    # 3. game_analyze_frame (color target detection -> INTERACTION state)
    af = json.loads(
        (
            await mcp.call_tool(
                "game_analyze_frame",
                {
                    "backend": "replay",
                    "replay_dir": "workspace/game_replay",
                    "include_ocr": False,
                    "color_targets": [{"label": "green_orb", "rgb": [40, 230, 80], "tolerance": 25, "min_pixels": 40}],
                },
            )
        ).content[0].text
    )
    assert len(af["analysis"]["detections"]) == 1
    assert af["analysis"]["detections"][0]["label"] == "green_orb"
    assert af["state"]["state"] == "INTERACTION"

    # 4. game_get_state
    gs = json.loads((await mcp.call_tool("game_get_state", {"window_id": 0})).content[0].text)
    assert gs["has_observation"] is True
    assert gs["state"]["state"] == "INTERACTION"

    # 5. game_start_task (L2_INTERACT dry_run across replay frames -> completes & persists in SQLite)
    st = json.loads(
        (
            await mcp.call_tool(
                "game_start_task",
                {
                    "goal": "Steer to green_orb and interact",
                    "mode": "L2_INTERACT",
                    "capture_backend": "replay",
                    "replay_dir": "workspace/game_replay",
                    "target_fps": 20.0,
                    "max_ticks": 10,
                    "include_ocr": False,
                    "target_labels": ["green_orb"],
                    "color_targets": [{"label": "green_orb", "rgb": [40, 230, 80], "tolerance": 25, "min_pixels": 40}],
                    "dry_run": True,
                    "wait_for_completion": True,
                    "wait_timeout_sec": 10.0,
                },
            )
        ).content[0].text
    )
    assert st["task_type"] == "GAME_AUTOMATION"
    assert st["status"] == "COMPLETED"
    loop_res = st["steps"][0]["result"]
    assert loop_res["ticks_executed"] == 3
    assert loop_res["actions_executed"] == 3
    assert loop_res["stopped_reason"] == "replay_completed"
    # Verify steering right on frame 1/2 then tapping interact on centered frame 3
    action_kinds = [a["action"] for a in loop_res["recent_actions"]]
    assert "move_direction" in action_kinds
    assert "key_tap" in action_kinds


@pytest.mark.asyncio
async def test_g5_game_stop_task_cancels_running_loop_and_releases_inputs(tmp_path: Path) -> None:
    runtime, ws = _make_env(tmp_path)
    replay_dir = ws / "long_replay"
    replay_dir.mkdir(parents=True, exist_ok=True)
    # Create 20 frames so loop runs long enough for live cancellation
    for i in range(1, 21):
        img = Image.new("RGB", (160, 90), (20, 20, 20))
        d = ImageDraw.Draw(img)
        d.rectangle([120, 30, 150, 60], fill=(40, 230, 80))
        img.save(replay_dir / f"f_{i:03d}.png")

    released_keys: list[str] = []
    runtime._game_runtime = GameRuntime(
        runtime,
        controller=GameController(
            runtime,
            key_down_fn=lambda k: None,
            key_up_fn=lambda k: released_keys.append(k),
        ),
        pipeline_factory=lambda: GamePerceptionPipeline(
            ocr_detector=GameOcrDetector(ocr_fn=lambda img, language="": {"lines": []})
        ),
    )
    mcp = build_mcp_server(runtime)

    started = json.loads(
        (
            await mcp.call_tool(
                "game_start_task",
                {
                    "goal": "Long running loop to cancel",
                    "mode": "L2_INTERACT",
                    "capture_backend": "replay",
                    "replay_dir": "workspace/long_replay",
                    "target_fps": 2.0,
                    "max_ticks": 20,
                    "max_duration_sec": 30.0,
                    "include_ocr": False,
                    "target_labels": ["green_orb"],
                    "color_targets": [{"label": "green_orb", "rgb": [40, 230, 80], "tolerance": 25, "min_pixels": 20}],
                    "dry_run": False,
                    "wait_for_completion": False,
                },
            )
        ).content[0].text
    )
    tid = started["task_id"]
    time.sleep(0.25)

    stopped = json.loads(
        (
            await mcp.call_tool(
                "game_stop_task",
                {"task_id": tid, "reason": "User emergency stop"},
            )
        ).content[0].text
    )
    assert stopped["status"] == "CANCELLED"
    assert runtime.automation.input_state.has_held_inputs() is False
