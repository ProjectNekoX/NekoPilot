"""Tests for M1 perception & app launch adapters: ROI upscaled OCR, stale ref guard, and UWP/Store app launch."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image as PILImage

from nekopilot.config import (
    AppConfig,
    AppAliasConfig,
    FilesystemModuleConfig,
    GuiModuleConfig,
    ModulesConfig,
    ServerConfig,
    SystemModuleConfig,
    WindowRuleConfig,
)
from nekopilot.modules import gui as gui_mod
from nekopilot.modules import gui_snapshot as snap_mod
from nekopilot.modules import system as sys_mod
from nekopilot.runtime import RuntimeState
from nekopilot.security import gui_guard as guard_mod
from nekopilot.security.gui_guard import GuiGuard, WindowInfo
from nekopilot.security.path_guard import SandboxViolationError
from nekopilot.server import build_capabilities_payload, build_mcp_server


def _make_server(
    tmp_path: Path,
    *,
    turbo: bool = False,
    allowed_apps: dict[str, AppAliasConfig] | None = None,
) -> tuple[RuntimeState, Any]:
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
                allowed_windows=[WindowRuleConfig(process_name="chatgpt.exe", title_regex=".*")],
            ),
            system=SystemModuleConfig(
                enabled=True,
                allowed_apps=allowed_apps or {},
            ),
        ),
        base_dir=tmp_path,
    )
    runtime = RuntimeState(cfg)
    mcp = build_mcp_server(runtime)
    return runtime, mcp


def test_parse_snapshot_region_presets_custom_and_clamping() -> None:
    box_br = snap_mod.parse_snapshot_region("bottom_right", 1920, 1080)
    assert box_br == {"x": 960, "y": 540, "w": 960, "h": 540}

    box_custom = snap_mod.parse_snapshot_region("1200,900,500,300", 1600, 1000)
    assert box_custom == {"x": 1200, "y": 900, "w": 400, "h": 100}

    box_dict = snap_mod.parse_snapshot_region({"x": -20, "y": 50, "w": 200, "h": 100}, 1000, 800)
    assert box_dict == {"x": 0, "y": 50, "w": 200, "h": 100}

    with pytest.raises(ValueError, match="Invalid region"):
        snap_mod.parse_snapshot_region("invalid_preset", 1000, 800)


def test_build_gui_snapshot_roi_upscales_and_maps_coords_back_to_window(tmp_path: Path) -> None:
    runtime, _ = _make_server(tmp_path)
    win = WindowInfo(
        hwnd=445566,
        title="ChatGPT",
        process_name="ChatGPT.exe",
        pid=2244,
        left=0,
        top=0,
        width=1000,
        height=800,
    )
    snap_mod.clear_snapshot_cache(win.hwnd)

    ocr_calls: list[dict[str, Any]] = []

    def _fake_ocr(saved_path: str, *, scale_x: float = 1.0, scale_y: float = 1.0, language: str = "") -> dict[str, Any]:
        with PILImage.open(saved_path) as im:
            w, h = im.size
        ocr_calls.append({"w": w, "h": h, "scale_x": scale_x, "scale_y": scale_y})
        # Return OCR line in cropped ROI coordinate space (already multiplied by scale_x/scale_y)
        return {
            "ok": True,
            "language": "zh-Hans-CN",
            "lines": [
                {"text": "高", "rel_x": 120, "rel_y": 310, "x": 110, "y": 300, "w": 20, "h": 20},
                {"text": "6 Luna", "rel_x": 60, "rel_y": 310, "x": 40, "y": 300, "w": 40, "h": 20},
            ],
        }

    def _fake_uia(w: WindowInfo, max_depth: int = 5, max_nodes: int = 180) -> dict[str, Any]:
        return {
            "tree": {
                "control_type": "Window",
                "name": "ChatGPT",
                "rel_rect": {"x": 0, "y": 0, "w": 1000, "h": 800, "center_x": 500, "center_y": 400},
                "children": [
                    {
                        "control_type": "Button",
                        "name": "最小化",
                        "rel_rect": {"x": 850, "y": 0, "w": 50, "h": 40, "center_x": 875, "center_y": 20},
                    },
                    {
                        "control_type": "Button",
                        "name": "发送",
                        "rel_rect": {"x": 920, "y": 720, "w": 40, "h": 30, "center_x": 940, "center_y": 735},
                    },
                ],
            }
        }

    base_img = PILImage.new("RGB", (1000, 800), color=(245, 245, 245))
    snap = snap_mod.build_gui_snapshot(
        runtime=runtime,
        win=win,
        window_id=win.hwnd,
        region="bottom_right",
        prefer_background=True,
        pre_captured_img=base_img,
        dump_uia_tree_fn=_fake_uia,
        run_winrt_ocr_fn=_fake_ocr,
    )

    assert snap["region"] == {"x": 500, "y": 400, "w": 500, "h": 400}
    assert len(ocr_calls) == 1
    # 500x400 upscaled by 2.5x => 1250x1000, inverse scale = 0.4
    assert ocr_calls[0]["w"] == 1250
    assert ocr_calls[0]["h"] == 1000
    assert abs(ocr_calls[0]["scale_x"] - 0.4) < 1e-4
    assert snap["ocr_meta"]["upscale"] == 2.5

    # UIA element outside ROI ("最小化" at y=20) should be filtered out; "发送" (940,735) kept
    texts = [el["text"] for el in snap["elements"]]
    assert "最小化" not in texts
    assert "发送" in texts
    assert "高" in texts
    assert "6 Luna" in texts

    # Verify full-window offset mapping (+500, +400)
    high_el = next(el for el in snap["elements"] if el["text"] == "高")
    assert high_el["rel_x"] == 620
    assert high_el["rel_y"] == 710
    assert high_el["bbox"] == {"x": 610, "y": 700, "w": 20, "h": 20}

    # Verify cached ref resolves cleanly for the same window size
    resolved = snap_mod.resolve_gui_ref(win.hwnd, high_el["ref"], current_win=win)
    assert resolved["rel_x"] == 620
    assert resolved["rel_y"] == 710


def test_resolve_gui_ref_remaps_minor_resize_and_blocks_major_resize(tmp_path: Path) -> None:
    runtime, _ = _make_server(tmp_path)
    orig_win = WindowInfo(
        hwnd=778899,
        title="ChatGPT",
        process_name="ChatGPT.exe",
        pid=1234,
        left=0,
        top=0,
        width=1000,
        height=800,
    )
    snap_mod._store_snapshot_cache(
        orig_win.hwnd,
        [{"ref": "@u1", "text": "高", "rel_x": 500, "rel_y": 400}],
        window_bounds={"left": 0, "top": 0, "width": 1000, "height": 800},
    )

    # Minor resize (+8% width, +5% height) => proportional remap
    minor_win = WindowInfo(
        hwnd=778899,
        title="ChatGPT",
        process_name="ChatGPT.exe",
        pid=1234,
        left=0,
        top=0,
        width=1080,
        height=840,
    )
    remapped = snap_mod.resolve_gui_ref(orig_win.hwnd, "@u1", current_win=minor_win)
    assert remapped["coords_remapped"] is True
    assert remapped["rel_x"] == 540
    assert remapped["rel_y"] == 420

    # Major resize (e.g., maximized from 1000x800 to 1920x1080) => STALE_GUI_REF
    major_win = WindowInfo(
        hwnd=778899,
        title="ChatGPT",
        process_name="ChatGPT.exe",
        pid=1234,
        left=0,
        top=0,
        width=1920,
        height=1080,
    )
    with pytest.raises(SandboxViolationError) as exc_info:
        snap_mod.resolve_gui_ref(orig_win.hwnd, "@u1", current_win=major_win)
    assert exc_info.value.code == "STALE_GUI_REF"


@pytest.mark.asyncio
async def test_gui_mouse_action_surfaces_stale_ref_after_window_resize(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, mcp = _make_server(tmp_path)
    caps = build_capabilities_payload(runtime)
    assert caps["gui"]["roi_upscale_ocr"] is True
    assert caps["gui"]["stale_ref_guard"] is True

    wid = 991122
    snap_mod._store_snapshot_cache(
        wid,
        [{"ref": "@u1", "text": "6 Luna", "rel_x": 1300, "rel_y": 918}],
        window_bounds={"left": 128, "top": 28, "width": 1645, "height": 963},
    )
    shrunk_win = WindowInfo(
        hwnd=wid,
        title="ChatGPT",
        process_name="ChatGPT.exe",
        pid=9999,
        left=-34,
        top=63,
        width=1111,
        height=892,
    )
    monkeypatch.setattr(GuiGuard, "verify_window_allowed", lambda self, w, include_untitled=False: shrunk_win)
    monkeypatch.setattr(guard_mod, "get_desktop_lock_status", lambda: {"locked": False, "reason": ""})
    monkeypatch.setattr(gui_mod, "ensure_dpi_aware", lambda: None)

    with pytest.raises(Exception, match="STALE_GUI_REF"):
        await mcp.call_tool(
            "gui_mouse_action",
            {"window_id": wid, "action": "click", "ref": "@u1"},
        )


@pytest.mark.asyncio
async def test_sys_launch_app_resolves_and_launches_uwp_apps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, mcp = _make_server(tmp_path, turbo=True)
    caps = build_capabilities_payload(runtime)
    assert caps["system"]["uwp_app_launch"] is True

    monkeypatch.setattr(
        sys_mod,
        "_discover_start_apps",
        lambda timeout_sec=8.0: [
            {"name": "Codex", "app_id": "OpenAI.Codex_2p2nqsd0c76g0!App"},
            {"name": "Notepad", "app_id": "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"},
        ],
    )
    launched_cmds: list[list[str]] = []

    def _fake_popen(cmd: list[str], **kwargs: Any) -> Any:
        launched_cmds.append(list(cmd))
        return SimpleNamespace(pid=43210)

    monkeypatch.setattr(sys_mod.subprocess, "Popen", _fake_popen)

    res = await mcp.call_tool("sys_launch_app", {"app_alias": "uwp:Codex"})
    data = json.loads(res.content[0].text)
    assert data["launched"] is True
    assert data["launch_method"] == "uwp_apps_folder"
    assert data["resolved_app_name"] == "Codex"
    assert data["resolved_app_id"] == "OpenAI.Codex_2p2nqsd0c76g0!App"
    assert launched_cmds[-1] == ["explorer.exe", "shell:AppsFolder\\OpenAI.Codex_2p2nqsd0c76g0!App"]

    # Direct shell:AppsFolder target works without StartApps discovery
    res2 = await mcp.call_tool(
        "sys_launch_app",
        {"app_alias": "shell:AppsFolder\\OpenAI.Codex_2p2nqsd0c76g0!App"},
    )
    data2 = json.loads(res2.content[0].text)
    assert data2["launched"] is True
    assert data2["resolved_app_id"] == "OpenAI.Codex_2p2nqsd0c76g0!App"

    # Missing UWP app raises clean FILE_NOT_FOUND
    with pytest.raises(Exception, match="FILE_NOT_FOUND"):
        await mcp.call_tool("sys_launch_app", {"app_alias": "uwp:NonExistentAppXYZ"})


@pytest.mark.asyncio
async def test_sys_launch_app_uwp_respects_strict_sandbox_allowlist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, mcp = _make_server(
        tmp_path,
        turbo=False,
        allowed_apps={
            "codex": AppAliasConfig(executable="shell:AppsFolder\\OpenAI.Codex_2p2nqsd0c76g0!App")
        },
    )
    monkeypatch.setattr(
        sys_mod.subprocess,
        "Popen",
        lambda cmd, **kwargs: SimpleNamespace(pid=54321),
    )

    # Allowlisted UWP alias succeeds in strict mode
    res = await mcp.call_tool("sys_launch_app", {"app_alias": "codex"})
    data = json.loads(res.content[0].text)
    assert data["launched"] is True
    assert data["launch_method"] == "uwp_apps_folder"

    # Unlisted uwp:... spec is still blocked in strict mode
    with pytest.raises(Exception, match="APP_NOT_ALLOWED"):
        await mcp.call_tool("sys_launch_app", {"app_alias": "uwp:Codex"})
