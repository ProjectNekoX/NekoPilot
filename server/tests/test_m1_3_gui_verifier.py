"""M1.3 tests: GuiVerifier four-state verification, never faking SUCCESS, sandbox file checks, and cancellation."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from nekopilot.config import (
    AppConfig,
    FilesystemModuleConfig,
    GuiModuleConfig,
    ModulesConfig,
    ServerConfig,
    WindowRuleConfig,
)
from nekopilot.modules.agent.planner.models import SuccessCondition, TargetSpec
from nekopilot.modules.agent.verifier.verifier import GuiVerifier
from nekopilot.runtime import RuntimeState
from nekopilot.security.automation import CancellationToken, TaskCancelledError
from nekopilot.security.gui_guard import WindowInfo


def _make_runtime(tmp_path: Path) -> tuple[RuntimeState, Path]:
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
    return RuntimeState(cfg), ws


def _win(title: str = "Untitled - Notepad") -> WindowInfo:
    return WindowInfo(
        hwnd=1001,
        title=title,
        process_name="notepad.exe",
        pid=2222,
        left=0,
        top=0,
        width=800,
        height=600,
    )


def test_verifier_ui_changed_never_fakes_success_without_evidence(tmp_path: Path) -> None:
    runtime, _ = _make_runtime(tmp_path)
    verifier = GuiVerifier(runtime, verify_window_fn=lambda wid: _win())

    # No visual_changed and no before_image -> UNCERTAIN (never SUCCESS!)
    res_uncertain = verifier.verify(SuccessCondition(kind="ui_changed", timeout_sec=0.3), action_result={})
    assert res_uncertain.status == "UNCERTAIN"

    # Explicit visual_changed=False -> FAILED
    res_fail = verifier.verify(
        SuccessCondition(kind="ui_changed", timeout_sec=0.3),
        action_result={"visual_changed": False},
    )
    assert res_fail.status == "FAILED"
    assert res_fail.should_retry is True

    # Explicit visual_changed=True -> SUCCESS
    res_ok = verifier.verify(
        SuccessCondition(kind="ui_changed", timeout_sec=0.3),
        action_result={"visual_changed": True, "visual_diff": {"changed": True}},
    )
    assert res_ok.status == "SUCCESS"

    # Live screenshot diff using real _compute_visual_diff (which returns key "changed")
    before = Image.new("RGB", (64, 64), (10, 10, 10))
    after_diff = Image.new("RGB", (64, 64), (200, 200, 200))
    live_verifier = GuiVerifier(
        runtime,
        verify_window_fn=lambda wid: _win(),
        grab_window_fn=lambda w, prefer_background=True: (after_diff, "mock", True),
    )
    res_live = live_verifier.verify(
        SuccessCondition(kind="ui_changed", timeout_sec=0.5),
        window_id=1001,
        before_image=before,
    )
    assert res_live.status == "SUCCESS"


def test_verifier_window_title_text_and_control_value(tmp_path: Path) -> None:
    runtime, _ = _make_runtime(tmp_path)
    polls = {"n": 0}

    def _list_windows(include_untitled: bool = False) -> list[WindowInfo]:
        polls["n"] += 1
        if polls["n"] < 2:
            return []
        return [_win("report.txt - Notepad")]

    def _snap(**kwargs: Any) -> dict[str, Any]:
        return {
            "elements": [
                {
                    "ref": "@u1",
                    "text": "Text Editor",
                    "role": "Edit",
                    "automation_id": "editorBox",
                    "value": "Hello NekoPilot",
                    "bbox": {"x": 20, "y": 40, "w": 600, "h": 400},
                    "source": "uia",
                }
            ],
            "compact_text": "Saved successfully",
        }

    verifier = GuiVerifier(
        runtime,
        list_windows_fn=_list_windows,
        verify_window_fn=lambda wid: _win("report.txt - Notepad"),
        build_snapshot_fn=_snap,
    )

    r_win = verifier.verify(
        SuccessCondition(kind="window_present", window_query="notepad", timeout_sec=1.5, poll_interval_sec=0.1)
    )
    assert r_win.status == "SUCCESS"
    assert polls["n"] >= 2

    r_title = verifier.verify(
        SuccessCondition(kind="title_contains", window_query="notepad", expected_text="report.txt", timeout_sec=0.5)
    )
    assert r_title.status == "SUCCESS"

    r_val_ok = verifier.verify(
        SuccessCondition(
            kind="control_value_equals",
            automation_id="editorBox",
            expected_value="Hello NekoPilot",
            timeout_sec=0.5,
        ),
        window_id=1001,
    )
    assert r_val_ok.status == "SUCCESS"

    r_val_bad = verifier.verify(
        SuccessCondition(
            kind="control_value_equals",
            automation_id="editorBox",
            expected_value="Something Else",
            timeout_sec=0.3,
            poll_interval_sec=0.1,
        ),
        window_id=1001,
    )
    assert r_val_bad.status == "FAILED"

    # Empty/broken snapshot must return UNCERTAIN for text_absent (never fake SUCCESS!)
    broken_verifier = GuiVerifier(
        runtime,
        verify_window_fn=lambda wid: _win(),
        build_snapshot_fn=lambda **kw: {"elements": [], "compact_text": ""},
    )
    r_absent = broken_verifier.verify(
        SuccessCondition(kind="text_absent", expected_text="Error", timeout_sec=0.25, poll_interval_sec=0.1),
        window_id=1001,
    )
    assert r_absent.status == "UNCERTAIN"


def test_verifier_file_exists_respects_sandbox_and_cancellation(tmp_path: Path) -> None:
    runtime, ws = _make_runtime(tmp_path)
    verifier = GuiVerifier(runtime)

    target_file = ws / "output.txt"
    started = time.time()
    target_file.write_text("saved content", encoding="utf-8")

    r_ok = verifier.verify(
        SuccessCondition(kind="file_exists", file_path=str(target_file), timeout_sec=0.5),
        started_at=started,
    )
    assert r_ok.status == "SUCCESS"

    # File outside sandbox must be blocked cleanly without retry
    outside = tmp_path / "outside_secret.txt"
    outside.write_text("nope", encoding="utf-8")
    r_blocked = verifier.verify(
        SuccessCondition(kind="file_exists", file_path=str(outside), timeout_sec=0.5),
    )
    assert r_blocked.status == "FAILED"
    assert r_blocked.sandbox_blocked is True
    assert r_blocked.should_retry is False

    # Pre-cancelled token immediately raises TaskCancelledError
    tok = CancellationToken(task_id="t-cancel", label="verify")
    tok.cancel("user panic")
    with pytest.raises(TaskCancelledError):
        verifier.verify(
            SuccessCondition(kind="file_exists", file_path=str(ws / "missing.txt"), timeout_sec=2.0),
            cancellation_token=tok,
        )
