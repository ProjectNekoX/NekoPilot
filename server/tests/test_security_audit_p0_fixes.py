"""Regression tests for all P0 & critical P1 fixes from the full-system audit."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
from PIL import Image as PILImage

from nekopilot.config import (
    AppConfig,
    AuthConfig,
    DeviceTrustConfig,
    FilesystemModuleConfig,
    GuiModuleConfig,
    ModulesConfig,
    OAuthConfig,
    ServerConfig,
    SystemModuleConfig,
    TerminalModuleConfig,
    TokenEntry,
)
from nekopilot.modules.agent.context import AgentTaskContext
from nekopilot.modules.agent.executor import AgentConfirmationRequired, AgentStepExecutor
from nekopilot.modules.agent.planner.models import PlanStep, SuccessCondition, TargetSpec
from nekopilot.modules.agent.resolver.models import ResolveCandidate, ResolveResult, UIElement
from nekopilot.modules.agent.resolver.resolver import GuiResolver
from nekopilot.modules.agent.verifier.models import VerificationResult
from nekopilot.modules.agent.verifier.verifier import GuiVerifier
from nekopilot.modules.agent.models import WorkflowStep, WorkflowTask
from nekopilot.security.automation import CancellationToken
from nekopilot.modules.game.capture.backends import WindowFrameCapture
from nekopilot.runtime import RuntimeState
from nekopilot.security.auth import scrub_internal_secrets_env
from nekopilot.security.change_tracker import ChangeTracker
from nekopilot.security.cmd_guard import CmdGuard
from nekopilot.security.device_trust import DeviceTrustManager, extract_client_ip
from nekopilot.security.gui_guard import WindowInfo
from nekopilot.security.path_guard import PathGuard, SandboxViolationError
from nekopilot.server import build_data_plane_app, build_mcp_server


def _build_stack(tmp_path: Path, *, device_trust_enabled: bool = False):
    ws = tmp_path / "sandbox"
    ws.mkdir(exist_ok=True)
    cfg = AppConfig(
        server=ServerConfig(
            host="127.0.0.1",
            port=19865,
            admin_port=19866,
            allowed_hosts=["127.0.0.1:19865", "localhost:19865"],
            audit_log_path=str(tmp_path / "audit.jsonl"),
            cache_dir=str(tmp_path / ".cache"),
        ),
        auth=AuthConfig(
            tokens=[TokenEntry(id="static", token="nekomcp_static_tok", allowed_modules=["filesystem", "system"])],
            oauth=OAuthConfig(
                enabled=True,
                allow_dynamic_registration=True,
                approval_passcode="654321",
                static_client_id="preconf-client",
                static_client_secret="preconf-secret-xyz",
                store_path=str(tmp_path / "oauth_store.json"),
            ),
            device_trust=DeviceTrustConfig(
                enabled=device_trust_enabled,
                approval_timeout_sec=120,
                store_path=str(tmp_path / "trusted_devices.json"),
            ),
        ),
        modules=ModulesConfig(
            filesystem=FilesystemModuleConfig(enabled=True, allowed_roots={"workspace": str(ws)}),
            terminal=TerminalModuleConfig(enabled=True),
            gui=GuiModuleConfig(enabled=True),
            system=SystemModuleConfig(enabled=True),
        ),
        base_dir=tmp_path,
    )
    runtime = RuntimeState(cfg)
    mcp = build_mcp_server(runtime)
    data_app = build_data_plane_app(mcp, runtime)
    return runtime, data_app, ws


# =====================================================================
# P0-1: OAuth Dynamic Registration cannot mint client_credentials tokens;
#       client_credentials blocked when Device Trust 2FA is enabled;
#       javascript:/data:/non-loopback http redirect_uri rejected.
# =====================================================================


@pytest.mark.asyncio
async def test_p0_1_dynamic_client_cannot_use_client_credentials_or_unsafe_redirect(tmp_path: Path) -> None:
    _, data_app, _ = _build_stack(tmp_path, device_trust_enabled=False)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=data_app),
        base_url="http://127.0.0.1:19865",
    ) as client:
        # 1. Unsafe redirect_uri rejected on dynamic registration
        bad_reg = await client.post(
            "/oauth/register",
            json={
                "client_name": "evil-xss",
                "redirect_uris": ["javascript:alert(1)"],
                "token_endpoint_auth_method": "client_secret_post",
            },
        )
        assert bad_reg.status_code == 400
        assert bad_reg.json()["error"] in ("invalid_redirect_uri", "invalid_client_metadata")

        bad_http = await client.post(
            "/oauth/register",
            json={
                "client_name": "evil-http",
                "redirect_uris": ["http://evil.example/cb"],
                "token_endpoint_auth_method": "none",
            },
        )
        assert bad_http.status_code == 400
        assert bad_http.json()["error"] in ("invalid_redirect_uri", "invalid_client_metadata")

        # 2. Dynamically registered client with client_secret_post MUST NOT obtain client_credentials token
        reg = await client.post(
            "/oauth/register",
            json={
                "client_name": "attacker-client",
                "redirect_uris": ["https://attacker.example/cb"],
                "token_endpoint_auth_method": "client_secret_post",
            },
        )
        assert reg.status_code == 201
        cid = reg.json()["client_id"]
        csec = reg.json()["client_secret"]
        assert cid and csec

        tok_resp = await client.post(
            "/oauth/token",
            data={
                "grant_type": "client_credentials",
                "client_id": cid,
                "client_secret": csec,
            },
        )
        assert tok_resp.status_code == 400
        assert tok_resp.json()["error"] == "unauthorized_client"


@pytest.mark.asyncio
async def test_p0_1_static_client_credentials_blocked_when_device_trust_enabled(tmp_path: Path) -> None:
    _, data_app, _ = _build_stack(tmp_path, device_trust_enabled=True)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=data_app),
        base_url="http://127.0.0.1:19865",
    ) as client:
        tok_resp = await client.post(
            "/oauth/token",
            data={
                "grant_type": "client_credentials",
                "client_id": "preconf-client",
                "client_secret": "preconf-secret-xyz",
            },
        )
        assert tok_resp.status_code == 400
        assert tok_resp.json()["error"] == "unauthorized_client"


# =====================================================================
# P0-2: Child subprocesses never inherit Admin/Token/Vision secrets
# =====================================================================


def test_p0_2_scrub_internal_secrets_and_turbo_shell_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NEKOPILOT_ADMIN_SECRET", "top-secret-admin-key")
    monkeypatch.setenv("NEKOPILOT_TOKEN", "nekomcp_secret_bearer")
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-secret-vision")
    monkeypatch.setenv("CUSTOM_TOKEN_ENV_TEST", "custom-secret-value")

    auth_cfg = AuthConfig(
        tokens=[TokenEntry(id="custom", token_env="CUSTOM_TOKEN_ENV_TEST", allowed_modules=["filesystem"])]
    )
    scrubbed = scrub_internal_secrets_env(auth_cfg=auth_cfg)
    assert "NEKOPILOT_ADMIN_SECRET" not in scrubbed
    assert "NEKOPILOT_TOKEN" not in scrubbed
    assert "GEMINI_API_KEY" not in scrubbed
    assert "CUSTOM_TOKEN_ENV_TEST" not in scrubbed

    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = AppConfig(
        server=ServerConfig(turbo_mode=True, cache_dir=str(tmp_path / ".cache"), audit_log_path=str(tmp_path / "audit.jsonl")),
        auth=auth_cfg,
        modules=ModulesConfig(
            filesystem=FilesystemModuleConfig(enabled=True, allowed_roots={"workspace": str(ws)}),
            terminal=TerminalModuleConfig(enabled=True),
        ),
        base_dir=tmp_path,
    )
    runtime = RuntimeState(cfg)
    guard = CmdGuard(cfg, PathGuard(cfg), runtime)
    py_cmd = f"& '{sys.executable}' -c \"import os; print(os.environ.get('NEKOPILOT_ADMIN_SECRET', 'CLEAN'))\""
    res = guard.execute_turbo_shell(py_cmd, shell_type="powershell", cwd=str(ws), timeout_sec=10)
    assert res.exit_code == 0
    assert res.stdout.strip() == "CLEAN"


# =====================================================================
# P0-3: DeviceTrust derived_ip_ua proof enforcement & proxy IP trust
# =====================================================================


def test_p0_3_device_trust_proxy_spoof_and_derived_ip_ua_proof(tmp_path: Path) -> None:
    # Public peer IP must NOT be allowed to spoof X-Forwarded-For / CF-Connecting-IP
    assert (
        extract_client_ip(
            {"cf-connecting-ip": "127.0.0.1", "x-forwarded-for": "10.0.0.5"},
            peer_host="203.0.113.55",
        )
        == "203.0.113.55"
    )

    # Loopback reverse proxy (e.g. cloudflared/frpc on 127.0.0.1) IS trusted
    assert (
        extract_client_ip(
            {"cf-connecting-ip": "198.51.100.42"},
            peer_host="127.0.0.1",
        )
        == "198.51.100.42"
    )

    # Trusted derived_ip_ua Bearer device with proof_issued=True MUST verify proof
    from nekopilot.security.device_trust import resolve_bearer_device_identity

    dt_cfg = AppConfig(
        auth=AuthConfig(
            device_trust=DeviceTrustConfig(enabled=True, store_path=str(tmp_path / "dt.json"))
        ),
        base_dir=tmp_path,
    )
    mgr = DeviceTrustManager(dt_cfg)
    dkey, mid, src = resolve_bearer_device_identity(
        token_id="agent-x",
        remote_ip="198.51.100.10",
        user_agent="TestAgent/1.0",
    )
    assert src == "derived_ip_ua"
    pending, _ = mgr.create_or_get_pending(
        device_key=dkey,
        auth_type="bearer",
        client_name="agent-x",
        remote_ip="198.51.100.10",
        user_agent="TestAgent/1.0",
        machine_id=mid,
        machine_id_source=src,
    )
    mgr.approve_pending(pending.approval_id)
    proof = mgr.issue_proof_for_trusted(dkey)
    assert proof.startswith("v2.")

    # Incoming request with matching IP/UA but WITHOUT proof must be blocked as spoof!
    _, _, _, is_trusted, spoof_blocked = mgr.authenticate_incoming_device(
        device_key=dkey,
        machine_id=mid,
        machine_id_source="derived_ip_ua",
        presented_proof="",
        remote_ip="198.51.100.10",
        user_agent="TestAgent/1.0",
    )
    assert is_trusted is False
    assert spoof_blocked is True

    # Incoming request WITH valid signed proof succeeds!
    _, _, src_ok, is_trusted_ok, spoof_ok = mgr.authenticate_incoming_device(
        device_key=dkey,
        machine_id=mid,
        machine_id_source="derived_ip_ua",
        presented_proof=proof,
        remote_ip="198.51.100.10",
        user_agent="TestAgent/1.0",
    )
    assert is_trusted_ok is True
    assert spoof_ok is False
    assert src_ok == "signed_proof"


# =====================================================================
# P0-4: Strict mode .mcp_trash blocking, Windows trailing dots, forged trash meta
# =====================================================================


def test_p0_4_path_guard_blocks_trash_and_windows_dot_bypass_and_forged_restore(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    outside = tmp_path / "outside_secret.txt"
    outside.write_text("original-outside", encoding="utf-8")

    cfg = AppConfig(
        server=ServerConfig(turbo_mode=False, cache_dir=str(tmp_path / ".cache")),
        modules=ModulesConfig(
            filesystem=FilesystemModuleConfig(
                enabled=True,
                allowed_roots={"workspace": str(ws)},
                deny_globs=["**/*.key", "**/.env"],
            )
        ),
        base_dir=tmp_path,
    )
    pg = PathGuard(cfg)

    # 1. Direct access into .mcp_trash blocked in strict mode
    with pytest.raises(SandboxViolationError) as exc_trash:
        pg.resolve_and_validate(str(ws / ".mcp_trash" / "forged.meta.json"))
    assert exc_trash.value.code == "SENSITIVE_FILE_BLOCKED"

    # 2. Windows trailing dot/space bypass & reserved device names blocked
    if os.name == "nt":
        with pytest.raises(SandboxViolationError):
            pg.resolve_and_validate(str(ws / "secret.key."))
        with pytest.raises(SandboxViolationError):
            pg.resolve_and_validate(str(ws / "CON.txt"))

    # 3. Forged .meta.json inside workspace .mcp_trash trying to restore outside workspace MUST fail
    trash_dir = ws / ".mcp_trash"
    trash_dir.mkdir()
    payload = trash_dir / "20261218_evil.txt"
    payload.write_text("forged-content", encoding="utf-8")
    meta = trash_dir / "20261218_evil.txt.meta.json"
    meta.write_text(
        json.dumps({"original_path": str(outside), "deleted_at": "2026-12-18T00:00:00Z"}),
        encoding="utf-8",
    )

    tracker = ChangeTracker(tmp_path / ".cache" / "snapshots", tmp_path / ".cache")
    with pytest.raises(PermissionError, match="拒绝还原"):
        tracker.restore_trash_item(str(payload), allowed_roots={"workspace": ws})
    assert outside.read_text(encoding="utf-8") == "original-outside"


# =====================================================================
# P0-5: CmdGuard flag prefix/attached bypasses & Windows drive/root-relative paths
# =====================================================================


def test_p0_5_cmd_guard_blocks_flag_prefix_and_windows_relative_path_bypasses(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = AppConfig(
        server=ServerConfig(turbo_mode=False, cache_dir=str(tmp_path / ".cache"), audit_log_path=str(tmp_path / "audit.jsonl")),
        modules=ModulesConfig(
            filesystem=FilesystemModuleConfig(enabled=True, allowed_roots={"workspace": str(ws)}),
            terminal=TerminalModuleConfig(enabled=True),
        ),
        base_dir=tmp_path,
    )
    runtime = RuntimeState(cfg)
    cg = CmdGuard(cfg, PathGuard(cfg), runtime)

    # Attached short flag bypass: -ccore.pager=calc
    with pytest.raises(SandboxViolationError):
        cg.validate_invocation("git_readonly", ["status", "-ccore.pager=calc"], cwd=str(ws))

    # Abbreviated long flag prefix: --git-d=...
    with pytest.raises(SandboxViolationError):
        cg.validate_invocation("git_readonly", ["status", "--git-d=foo"], cwd=str(ws))

    # git diff --no-index / --output blocked
    with pytest.raises(SandboxViolationError):
        cg.validate_invocation("git_readonly", ["diff", "--no-index", "a.txt", "b.txt"], cwd=str(ws))
    with pytest.raises(SandboxViolationError):
        cg.validate_invocation("git_readonly", ["diff", "--output=out.txt"], cwd=str(ws))

    # Root-relative and drive-relative Windows path traversal blocked
    with pytest.raises(SandboxViolationError):
        cg.validate_invocation("git_readonly", ["status", r"\Windows\win.ini"], cwd=str(ws))
    with pytest.raises(SandboxViolationError):
        cg.validate_invocation("git_readonly", ["status", "C:secret.txt"], cwd=str(ws))


# =====================================================================
# P0-8: Confirmation token consumed BEFORE side effects + AMBIGUOUS confirmation proceeds
# =====================================================================


def test_p0_8_confirmation_consumed_before_side_effect_and_ambiguous_proceeds(tmp_path: Path) -> None:
    runtime, _, _ = _build_stack(tmp_path)
    task = WorkflowTask(task_id="t-p08", workflow_id="agent_goal", name="test")
    wf_step = WorkflowStep(step_id="s1", name="step1", action="agent_step")
    context = AgentTaskContext(task_id="t-p08", goal="test", active_window_id=101, active_window_title="App")
    token = CancellationToken()

    # Case A: Irreversible step approved -> token consumed BEFORE _dispatch_action even if verify pauses!
    consumed_calls: list[str] = []
    dispatched: list[str] = []

    fake_verifier = MagicMock()
    fake_verifier.verify.return_value = VerificationResult(
        status="NEEDS_CONFIRMATION",
        condition_kind="ui_changed",
        summary="Please verify action completed",
    )
    executor = AgentStepExecutor(runtime, verifier=fake_verifier)
    executor._dispatch_action = lambda *a, **kw: (dispatched.append("ran") or {"ok": True})  # type: ignore[method-assign]

    irrev_step = PlanStep(
        step_id="s1",
        name="Delete item",
        action_kind="hotkey",
        params={"keys": ["delete"]},
        irreversible=True,
        requires_confirmation=True,
        success_condition=SuccessCondition(kind="ui_changed"),
    )

    with pytest.raises(AgentConfirmationRequired) as exc_post:
        executor.execute_step(
            task,
            wf_step,
            irrev_step,
            context,
            token,
            is_confirmed=True,
            on_confirmation_consumed=lambda: consumed_calls.append("consumed"),
        )
    assert exc_post.value.failure_kind == "VERIFICATION_FAILED"
    assert dispatched == ["ran"]
    assert consumed_calls == ["consumed"]

    # Case B: Approving post-verification confirmation MUST NOT re-run _dispatch_action!
    post_res = executor.execute_step(
        task,
        wf_step,
        irrev_step,
        context,
        token,
        is_confirmed=True,
        prior_pause_kind="VERIFICATION_FAILED",
        on_confirmation_consumed=lambda: consumed_calls.append("consumed2"),
    )
    assert post_res["ok"] is True
    assert post_res["confirmed_post_verification"] is True
    assert dispatched == ["ran"]  # still only ran ONCE!

    # Case C: AMBIGUOUS_TARGET step approved -> selects top candidate and executes cleanly!
    top_el = UIElement(
        element_id="e1",
        name="Save",
        source="uia",
        rel_x=100,
        rel_y=200,
        window_id=101,
    )
    top_cand = ResolveCandidate(element=top_el, score=0.72)
    fake_resolver = MagicMock()
    fake_resolver.resolve.return_value = ResolveResult(
        status="AMBIGUOUS",
        window_id=101,
        confidence=0.72,
        chosen=None,
        candidates=[top_cand],
        reason="Two buttons named Save",
    )
    ok_verifier = MagicMock()
    ok_verifier.verify.return_value = VerificationResult(
        status="SUCCESS", condition_kind="none", summary="ok"
    )
    executor2 = AgentStepExecutor(runtime, resolver=fake_resolver, verifier=ok_verifier)
    clicked: list[str] = []
    executor2._dispatch_action = lambda ps, ctx, rres, tok: (  # type: ignore[method-assign]
        clicked.append(rres.chosen.element_id if rres and rres.chosen else "none") or {"ok": True}
    )

    ambig_step = PlanStep(
        step_id="s2",
        name="Click Save",
        action_kind="click",
        target=TargetSpec(window_id=101, text="Save"),
        success_condition=SuccessCondition(kind="none"),
    )
    res_c = executor2.execute_step(
        task,
        wf_step,
        ambig_step,
        context,
        token,
        is_confirmed=True,
    )
    assert res_c["ok"] is True
    assert clicked == ["e1"]


# =====================================================================
# P0-9: Window title change after capture must not break resolver/verifier HWND lookup
# =====================================================================


def test_p0_9_resolver_and_verifier_follow_hwnd_after_title_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime, _, _ = _build_stack(tmp_path)
    renamed_win = WindowInfo(
        hwnd=5555,
        pid=1234,
        process_name="notepad.exe",
        title="*Untitled - Notepad",  # title changed after edit!
        left=0,
        top=0,
        width=800,
        height=600,
    )
    context = AgentTaskContext(
        task_id="t-p09",
        goal="edit notepad",
        active_window_id=5555,
        active_window_title="Untitled - Notepad",  # stale title before edit
        active_process_name="notepad.exe",
    )

    # 1. GuiResolver.resolve_window with empty target.window_query MUST resolve HWND 5555 despite title change
    from nekopilot.security import gui_guard as gg_mod

    monkeypatch.setattr(gg_mod.GuiGuard, "verify_window_allowed", lambda self, wid: renamed_win)
    monkeypatch.setattr(gg_mod.GuiGuard, "list_allowed_windows", lambda self, include_untitled=False: [renamed_win])

    resolver = GuiResolver(runtime)
    got = resolver.resolve_window(TargetSpec(window_id=5555, text="Save"), context=context)
    assert got is not None
    assert got.hwnd == 5555
    assert got.title == "*Untitled - Notepad"

    # 2. GuiVerifier._find_target_window with empty window_query resolves HWND 5555 directly
    verifier = GuiVerifier(
        runtime,
        verify_window_fn=lambda wid: renamed_win if wid == 5555 else None,
        list_windows_fn=lambda include_untitled=False: [renamed_win],
    )
    vwin = verifier._find_target_window(window_id=5555, window_query="", context=context)
    assert vwin is not None
    assert vwin.hwnd == 5555


# =====================================================================
# P1-7: WindowFrameCapture must not double-count dropped_frames
# =====================================================================


def test_p1_7_window_frame_capture_records_single_drop_on_empty_or_invalid() -> None:
    win = WindowInfo(
        hwnd=777,
        pid=100,
        process_name="game.exe",
        title="Game",
        left=0,
        top=0,
        width=1280,
        height=720,
    )
    cap = WindowFrameCapture(grab_fn=lambda w, prefer_background=True: (None, "mock", False))
    cap.initialize(win)
    with pytest.raises(RuntimeError):
        cap.capture()
    assert cap.get_metrics().dropped_frames == 1

    tiny_img = PILImage.new("RGB", (50, 20), (0, 0, 0))
    cap2 = WindowFrameCapture(grab_fn=lambda w, prefer_background=True: (tiny_img, "mock", False))
    cap2.initialize(win)
    with pytest.raises(RuntimeError):
        cap2.capture()
    assert cap2.get_metrics().dropped_frames == 1
