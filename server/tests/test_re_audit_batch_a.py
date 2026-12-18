"""Regression tests for Re-Audit Batch A: closing residual P0 gaps and N1–N8 regressions."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PIL import Image as PILImage

from nekopilot.config import (
    AppConfig,
    AuthConfig,
    CommandRuleConfig,
    FilesystemModuleConfig,
    GuiModuleConfig,
    ModulesConfig,
    OAuthConfig,
    ServerConfig,
    SystemModuleConfig,
    TerminalModuleConfig,
    TokenEntry,
    AppAliasConfig,
)
from nekopilot.modules.agent.context import AgentTaskContext
from nekopilot.modules.agent.executor import AgentConfirmationRequired, AgentStepExecutor
from nekopilot.modules.agent.models import WorkflowStep, WorkflowTask
from nekopilot.modules.agent.planner.models import PlanStep, SuccessCondition, TargetSpec
from nekopilot.modules.agent.verifier.models import VerificationResult
from nekopilot.modules.game.capture.worker_main import _DxgiHolder
from nekopilot.modules.game.control.controller import GameController
from nekopilot.modules.game.perception.models import Detection, FrameAnalysis, VisionAnalysisResult
from nekopilot.modules.game.perception.scene import GameSceneAnalyzer, normalize_ocr_text
from nekopilot.modules.game.state.adapter import GenericGameAdapter
from nekopilot.runtime import RuntimeState
from nekopilot.security.auth import register_active_auth_config, scrub_internal_secrets_env
from nekopilot.security.automation import CancellationToken
from nekopilot.security.change_tracker import ChangeTracker
from nekopilot.security.cmd_guard import CmdGuard
from nekopilot.security.device_trust import _is_trusted_proxy_peer, extract_client_ip
from nekopilot.security.path_guard import PathGuard, SandboxViolationError


# ---------------------------------------------------------------------
# P0-2: GOOGLE_API_KEY, active AuthConfig registration, _default_launch_app
# ---------------------------------------------------------------------


def test_p0_2_scrub_google_api_key_and_registered_auth_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOOGLE_API_KEY", "g-secret-123")
    monkeypatch.setenv("CUSTOM_MCP_TOK_ENV", "custom-tok-999")
    monkeypatch.setenv("NEKOPILOT_ADMIN_SECRET", "adm-secret-000")

    auth_cfg = AuthConfig(
        tokens=[TokenEntry(id="custom", token_env="CUSTOM_MCP_TOK_ENV", allowed_modules=["filesystem"])],
        oauth=OAuthConfig(enabled=False),
    )
    register_active_auth_config(auth_cfg)
    try:
        scrubbed = scrub_internal_secrets_env()
        assert "GOOGLE_API_KEY" not in scrubbed
        assert "CUSTOM_MCP_TOK_ENV" not in scrubbed
        assert "NEKOPILOT_ADMIN_SECRET" not in scrubbed
    finally:
        register_active_auth_config(None)


def test_p0_2_agent_default_launch_app_scrubs_env_and_tracks_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NEKOPILOT_ADMIN_SECRET", "top-secret-admin")
    monkeypatch.setenv("GOOGLE_API_KEY", "top-secret-google")

    cfg = AppConfig(
        server=ServerConfig(cache_dir=str(tmp_path / ".cache"), audit_log_path=str(tmp_path / "audit.jsonl")),
        modules=ModulesConfig(
            system=SystemModuleConfig(
                enabled=True,
                allowed_apps={
                    "py": AppAliasConfig(executable=sys.executable, allow_args=True),
                },
            )
        ),
        base_dir=tmp_path,
    )
    rt = RuntimeState(cfg)
    captured: dict[str, object] = {}

    class _FakeProc:
        pid = 424242

    def _fake_popen(argv, **kwargs):
        captured["argv"] = argv
        captured["env"] = kwargs.get("env")
        return _FakeProc()

    monkeypatch.setattr("nekopilot.modules.agent.executor.subprocess.Popen", _fake_popen)
    tracked: list[tuple[int, str, str]] = []
    monkeypatch.setattr(rt, "track_managed_process", lambda pid, alias, exe: tracked.append((pid, alias, exe)))

    executor = AgentStepExecutor(rt)
    res = executor._default_launch_app("py", ["-c", "pass"], False)
    assert res["ok"] is True
    assert res["pid"] == 424242
    assert isinstance(captured["env"], dict)
    assert "NEKOPILOT_ADMIN_SECRET" not in captured["env"]
    assert "GOOGLE_API_KEY" not in captured["env"]
    assert tracked == [(424242, "py", sys.executable)]


# ---------------------------------------------------------------------
# P0-4: CONIN$/CONOUT$ & restore_trash_item PathGuard enforcement
# ---------------------------------------------------------------------


def test_p0_4_conin_conout_and_trash_restore_enforces_path_guard(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    cfg = AppConfig(
        server=ServerConfig(turbo_mode=False, cache_dir=str(tmp_path / ".cache")),
        modules=ModulesConfig(
            filesystem=FilesystemModuleConfig(
                enabled=True,
                allowed_roots={"workspace": str(ws)},
                deny_globs=["**/.env", "**/.git/config", "**/*.key"],
            )
        ),
        base_dir=tmp_path,
    )
    pg = PathGuard(cfg)

    if os.name == "nt":
        for dev in ("CONIN$", "CONOUT$"):
            with pytest.raises(SandboxViolationError) as exc:
                pg.resolve_and_validate(str(ws / dev))
            assert exc.value.code == "UNC_OR_DEVICE_PATH_BLOCKED"

    tracker = ChangeTracker(tmp_path / ".cache" / "snapshots", tmp_path / ".cache")
    trash_dir = ws / ".mcp_trash"
    trash_dir.mkdir(parents=True, exist_ok=True)
    forged_item = trash_dir / "20261218T000000Z_payload.txt"
    forged_item.write_text("SECRET=1", encoding="utf-8")
    forged_meta = trash_dir / f"{forged_item.name}.meta.json"

    # Attempt to restore into denied .env inside workspace -> must be blocked by PathGuard
    forged_meta.write_text(f'{{"original_path": "{(ws / ".env").as_posix()}"}}', encoding="utf-8")
    with pytest.raises(PermissionError):
        tracker.restore_trash_item(str(forged_item), {"workspace": ws}, path_guard=pg)

    # Attempt to restore over workspace root itself -> blocked (allow_root=False)
    forged_meta.write_text(f'{{"original_path": "{ws.as_posix()}"}}', encoding="utf-8")
    with pytest.raises(PermissionError):
        tracker.restore_trash_item(str(forged_item), {"workspace": ws}, path_guard=pg)


# ---------------------------------------------------------------------
# P0-5: CmdGuard relative deny_globs, short/long flag bypasses, git branch readonly
# ---------------------------------------------------------------------


def test_p0_5_cmd_guard_blocks_relative_secrets_short_prefix_attached_paths_and_git_branch_mutations(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "readme.md").write_text("hi", encoding="utf-8")

    cfg = AppConfig(
        server=ServerConfig(turbo_mode=False, cache_dir=str(tmp_path / ".cache"), audit_log_path=str(tmp_path / "a.jsonl")),
        modules=ModulesConfig(
            filesystem=FilesystemModuleConfig(
                enabled=True,
                allowed_roots={"workspace": str(ws)},
                deny_globs=["**/.env", "**/.git/config", "**/*.key"],
            ),
            terminal=TerminalModuleConfig(
                enabled=True,
                commands={
                    "git_readonly": CommandRuleConfig(
                        executable="git",
                        allowed_subcommands=["status", "diff", "log", "branch"],
                        denied_flags=[
                            "-c",
                            "--exec-path",
                            "--git-dir",
                            "--work-tree",
                            "--no-index",
                            "--output",
                            "--ext-diff",
                            "--textconv",
                            "--delete",
                            "--move",
                            "--copy",
                            "--force",
                            "--edit-description",
                        ],
                    )
                },
            ),
        ),
        base_dir=tmp_path,
    )
    rt = RuntimeState(cfg)
    cg = CmdGuard(cfg, PathGuard(cfg), rt)

    # 1. Relative sensitive paths blocked
    for secret_arg in (".env", ".git/config", "secret.key", ".mcp_trash/foo", "HEAD:.env"):
        with pytest.raises(SandboxViolationError):
            cg.validate_invocation("git_readonly", ["diff", secret_arg], str(ws))

    # 2. 3–4 char long-flag abbreviations for --output blocked
    for abbrev in ("--o=out.txt", "--ou=out.txt", "--out=out.txt"):
        with pytest.raises(SandboxViolationError) as exc:
            cg.validate_invocation("git_readonly", ["diff", abbrev], str(ws))
        assert exc.value.code == "FLAG_BLOCKED"

    # 3. Attached short flag + root/UNC/drive-relative path blocked
    for bad_attached in (r"-o\Windows\win.ini", r"-o\\server\share\x", "-fC:secret"):
        with pytest.raises(SandboxViolationError):
            cg.validate_invocation("git_readonly", ["diff", bad_attached], str(ws))

    # 4. Mutating git branch flags and bare positional creation blocked
    for mutating in (
        ["branch", "-d", "dev"],
        ["branch", "-D", "dev"],
        ["branch", "-m", "old", "new"],
        ["branch", "-f", "dev"],
        ["branch", "--edit-description"],
        ["branch", "new-evil-branch"],
    ):
        with pytest.raises(SandboxViolationError) as exc:
            cg.validate_invocation("git_readonly", mutating, str(ws))
        assert exc.value.code == "FLAG_BLOCKED"

    # 5. Legitimate read-only git commands still pass
    cg.validate_invocation("git_readonly", ["status", "-u"], str(ws))
    cg.validate_invocation("git_readonly", ["diff", "-U3", "readme.md"], str(ws))
    cg.validate_invocation("git_readonly", ["log", "--oneline", "-n", "5"], str(ws))
    cg.validate_invocation("git_readonly", ["branch", "-a"], str(ws))
    cg.validate_invocation("git_readonly", ["branch", "--list", "dev*"], str(ws))


# ---------------------------------------------------------------------
# P0-8: Post-action UNCERTAIN / UNEXPECTED_DIALOG non-replay & confirm_action step_id check
# ---------------------------------------------------------------------


def test_p0_8_post_action_uncertain_confirmation_never_replays_side_effect(tmp_path: Path) -> None:
    cfg = AppConfig(
        server=ServerConfig(cache_dir=str(tmp_path / ".cache"), audit_log_path=str(tmp_path / "a.jsonl")),
        base_dir=tmp_path,
    )
    rt = RuntimeState(cfg)
    calls = {"dispatch": 0}

    def _fake_launch(alias, args, elevate):
        calls["dispatch"] += 1
        return {"ok": True, "pid": 999}

    fake_verifier = MagicMock()
    fake_verifier.verify.return_value = VerificationResult(
        status="UNCERTAIN",
        matched_conditions=[],
        failed_conditions=["window_exists"],
        summary="Could not confirm post-launch state.",
    )

    executor = AgentStepExecutor(
        rt,
        verifier=fake_verifier,
        launch_app_fn=_fake_launch,
        detect_dialog_fn=lambda *a, **kw: None,
    )
    step = PlanStep(
        step_id="step-irrev",
        name="Launch critical app",
        action_kind="app_launch",
        params={"app_alias": "notepad"},
        irreversible=True,
        requires_confirmation=True,
        risk_level="HIGH",
        success_conditions=[SuccessCondition(kind="window_present", window_query="Notepad")],
    )
    wf_step = WorkflowStep(step_id="step-irrev", name="Launch critical app", action="agent_step")
    task = WorkflowTask(task_id="task-p08", name="p08", task_type="GUI_WORKFLOW", steps=[wf_step])
    ctx = AgentTaskContext(task_id="task-p08", goal="test")
    tok = CancellationToken()

    # First confirmed execution dispatches once, then pauses post-action because verification is UNCERTAIN
    with pytest.raises(AgentConfirmationRequired) as pause_exc:
        executor.execute_step(task, wf_step, step, ctx, tok, is_confirmed=True)
    assert calls["dispatch"] == 1
    assert pause_exc.value.post_action is True

    # Approving that POST_ACTION pause MUST NOT replay _fake_launch!
    prior_tag = f"POST_ACTION:{pause_exc.value.failure_kind}"
    res = executor.execute_step(
        task, wf_step, step, ctx, tok, is_confirmed=True, prior_pause_kind=prior_tag
    )
    assert res["ok"] is True
    assert res["confirmed_post_verification"] is True
    assert calls["dispatch"] == 1


def test_p0_8_confirm_action_rejects_mismatched_step_id(tmp_path: Path) -> None:
    cfg = AppConfig(
        server=ServerConfig(cache_dir=str(tmp_path / ".cache"), audit_log_path=str(tmp_path / "a.jsonl")),
        base_dir=tmp_path,
    )
    rt = RuntimeState(cfg)
    s1 = WorkflowStep(step_id="step-1", name="First", action="agent_step", status="NEEDS_CONFIRMATION")
    s2 = WorkflowStep(step_id="step-2", name="Second", action="agent_step", status="PENDING")
    task = WorkflowTask(task_id="t-mismatch", name="mismatch", task_type="GUI_WORKFLOW", steps=[s1, s2])
    task.status = "WAITING"
    task.current_step_index = 0
    rt.task_manager.store.save_task(task)

    with pytest.raises(ValueError, match="not the step currently awaiting confirmation"):
        rt.agent_runtime.confirm_action("t-mismatch", step_id="step-2", approve=True)


# ---------------------------------------------------------------------
# N3: DXGI bounded cache TTL & consecutive reuse expiry
# ---------------------------------------------------------------------


def test_n3_dxgi_holder_expires_stale_cache_after_max_reuses_and_ttl(monkeypatch: pytest.MonkeyPatch) -> None:
    np = pytest.importorskip("numpy")
    fake_frame = np.zeros((64, 64, 3), dtype=np.uint8)

    class _FakeCam:
        width = 64
        height = 64

        def __init__(self) -> None:
            self.calls = 0

        def grab(self):
            self.calls += 1
            return fake_frame if self.calls == 1 else None

        def release(self) -> None:
            pass

    cam = _FakeCam()
    fake_dxcam = SimpleNamespace(create=lambda output_color="RGB": cam)
    monkeypatch.setitem(sys.modules, "dxcam", fake_dxcam)
    monkeypatch.setattr("nekopilot.modules.game.capture.worker_main.os.name", "nt")

    holder = _DxgiHolder()
    holder._MAX_CONSECUTIVE_REUSES = 2
    holder._CACHE_TTL_SEC = 5.0

    # Dummy SHM writer returning None so we use temp BMP path
    out_file = Path(os.environ.get("TEMP", ".")) / f"test_n3_dxgi_{os.getpid()}.bmp"
    try:
        r1 = holder.grab({"out_path": str(out_file)})
        assert r1["ok"] is True and r1["reused_unchanged"] is False

        r2 = holder.grab({"out_path": str(out_file)})
        assert r2["ok"] is True and r2["reused_unchanged"] is True

        r3 = holder.grab({"out_path": str(out_file)})
        assert r3["ok"] is True and r3["reused_unchanged"] is True

        # 3rd consecutive reuse exceeds _MAX_CONSECUTIVE_REUSES=2 -> must expire and report stale!
        r4 = holder.grab({"out_path": str(out_file)})
        assert r4["ok"] is False and r4["reason"] == "dxgi_cache_stale"

        # Test fresh=True bypasses reuse cache immediately
        cam.calls = 0
        r5 = holder.grab({"out_path": str(out_file)})
        assert r5["ok"] is True
        r6 = holder.grab({"out_path": str(out_file), "fresh": True})
        assert r6["ok"] is False and r6["reason"] == "dxgi_cache_stale"
    finally:
        out_file.unlink(missing_ok=True)


# ---------------------------------------------------------------------
# N4 & N5: local_scene double-scoring fix + unified CJK/ASCII OCR normalization
# ---------------------------------------------------------------------


def test_n4_local_hud_exploration_does_not_override_paused_or_main_menu_or_error() -> None:
    adapter = GenericGameAdapter()
    scene = GameSceneAnalyzer()
    # Local HUD has 2 gameplay cues (health_bar + uid_watermark) -> scene.merge promotes local scene_type
    local_scene = {
        "hud": {
            "health_bar": {"present": True, "source": "ocr", "confidence": 0.88, "bbox": [700, 950, 200, 30]},
            "uid_watermark": {"present": True, "source": "ocr", "confidence": 0.95, "bbox": [1650, 1040, 200, 30]},
        },
        "vision_backed": False,
    }
    merged_scene, _ = scene.merge(local_scene, [], {"scene_type": "unknown", "vision_backed": False}, [])
    assert merged_scene["scene_type"] == "in_game_exploration"

    # 1. PAUSED (Genshin Paimon menu OCR with spaces) MUST beat local HUD + motion!
    fa_paused = FrameAnalysis(
        frame_id=10,
        timestamp=time.time(),
        width=1920,
        height=1080,
        motion_ratio=0.05,
        ocr_lines=[{"text": "冒 险 等 阶 60"}, {"text": "世 界 等 级 8"}],
        scene_elements=merged_scene,
    )
    st_paused, conf_paused, _, _ = adapter.infer_state(fa_paused)
    assert st_paused == "PAUSED"
    assert conf_paused >= 0.85

    # 2. Cached Vision PAUSED ref (0.32) MUST NOT suppress real MAIN_MENU OCR!
    cached_paused_scene = dict(merged_scene)
    cached_paused_scene["scene_type"] = "paused"
    cached_paused_scene["vision_cached"] = True
    cached_paused_scene["local_hud_keys"] = []
    fa_menu = FrameAnalysis(
        frame_id=11,
        timestamp=time.time(),
        width=1920,
        height=1080,
        ocr_lines=[{"text": "点 击 进 入"}],
        scene_elements=cached_paused_scene,
        vision_result=VisionAnalysisResult(status="OK", cached=True, summary="paused"),
    )
    st_menu, _, _, _ = adapter.infer_state(fa_menu)
    assert st_menu == "MAIN_MENU"

    # 3. Non-empty OCR must NOT hide valid fresh vision_blob keywords
    fa_vis = FrameAnalysis(
        frame_id=12,
        timestamp=time.time(),
        width=1920,
        height=1080,
        ocr_lines=[{"text": "UID: 100012345"}],
        vision_summary="The game is currently paused on the settings overlay.",
        scene_elements={"scene_type": "unknown", "vision_backed": False, "hud": {}},
    )
    st_vis, _, _, _ = adapter.infer_state(fa_vis)
    assert st_vis == "PAUSED"


def test_n5_normalize_ocr_text_and_controller_cjk_matching(tmp_path: Path) -> None:
    assert normalize_ocr_text("开 始 游 戏") == "开始游戏"
    assert normalize_ocr_text("按 F 拾 取") == "按f拾取"
    assert normalize_ocr_text("Press F to interact") == "press f to interact"

    cfg = AppConfig(server=ServerConfig(cache_dir=str(tmp_path / ".cache")), base_dir=tmp_path)
    ctrl = GameController(RuntimeState(cfg))
    analysis = FrameAnalysis(
        frame_id=1,
        timestamp=time.time(),
        width=1920,
        height=1080,
        detections=[
            Detection(
                label="一 键 领 取",
                confidence=0.92,
                bbox=(100, 900, 180, 40),
                center=(190, 920),
                source="ocr",
            )
        ],
    )
    det = ctrl._find_detection(analysis, "一键领取")
    assert det is not None
    assert det.center == (190, 920)


# ---------------------------------------------------------------------
# N7: Empty peer_host must fail closed in _is_trusted_proxy_peer
# ---------------------------------------------------------------------


def test_n7_empty_peer_host_fails_closed() -> None:
    assert _is_trusted_proxy_peer("") is False
    assert _is_trusted_proxy_peer("   ") is False
    assert _is_trusted_proxy_peer("127.0.0.1") is True
    assert _is_trusted_proxy_peer("::1") is True
    assert (
        extract_client_ip(
            {"cf-connecting-ip": "127.0.0.1", "x-forwarded-for": "127.0.0.1"},
            peer_host="",
        )
        == "unknown"
    )
