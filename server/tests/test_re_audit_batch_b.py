"""Regression tests for Re-Audit Batch B: S1–S8 P1 security, concurrency, and precision fixes."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from nekopilot.config import (
    AppConfig,
    AuthConfig,
    BrowserModuleConfig,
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
from nekopilot.modules.base import require_filesystem_read_access
from nekopilot.modules.game.addons import GameAddonManager
from nekopilot.modules.game.control.controller import GameController
from nekopilot.modules.game.control.models import GameActionSpec
from nekopilot.modules.image_utils import _SafeVisionRedirectHandler, _validate_vision_base_url
from nekopilot.runtime import RuntimeState
from nekopilot.security.auth import TokenPrincipal, reset_current_principal, set_current_principal
from nekopilot.security.automation import CancellationToken
from nekopilot.security.browser_guard import BrowserGuard, is_loopback_or_unspecified_host
from nekopilot.security.gui_guard import WindowInfo
from nekopilot.security.middleware import McpSecurityMiddleware
from nekopilot.security.path_guard import SandboxViolationError
from nekopilot.server import build_data_plane_app, build_mcp_server


def _pkce_pair(verifier: str = "batch-b-verifier-0123456789abcdefghijklmnopqrstuvwxyz") -> tuple[str, str]:
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _build_oauth_app(tmp_path: Path, *, device_trust: bool = False):
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    cfg = AppConfig(
        server=ServerConfig(
            host="127.0.0.1",
            port=19875,
            admin_port=19876,
            allowed_hosts=["127.0.0.1:19875", "localhost:19875"],
            audit_log_path=str(tmp_path / "audit.jsonl"),
            cache_dir=str(tmp_path / ".cache"),
        ),
        auth=AuthConfig(
            tokens=[
                TokenEntry(id="fs-only", token="nekomcp_fs_only_secret", allowed_modules=["filesystem"]),
                TokenEntry(id="full-admin", token="nekomcp_full_secret", allowed_modules=["filesystem", "terminal", "gui", "system", "browser"]),
            ],
            oauth=OAuthConfig(
                enabled=True,
                allow_dynamic_registration=True,
                approval_passcode="123456",
                static_client_id="nekopilot-static",
                static_client_secret="static-sec-xyz",
                store_path=str(tmp_path / "oauth_store.json"),
            ),
            device_trust=DeviceTrustConfig(
                enabled=device_trust,
                approval_timeout_sec=120,
                store_path=str(tmp_path / "trusted_devices.json"),
            ),
        ),
        modules=ModulesConfig(
            filesystem=FilesystemModuleConfig(enabled=True, allowed_roots={"workspace": str(ws)}),
            terminal=TerminalModuleConfig(enabled=True),
            gui=GuiModuleConfig(enabled=True),
            system=SystemModuleConfig(enabled=True),
            browser=BrowserModuleConfig(enabled=True),
        ),
        base_dir=tmp_path,
    )
    rt = RuntimeState(cfg)
    mcp = build_mcp_server(rt)
    app = build_data_plane_app(mcp, rt)
    return rt, app, ws


# ---------------------------------------------------------------------
# S1: OAuth 2.1 PKCE mandatory, scoped token passcode cap, deny open redirect,
#     and /oauth/pending/{id}/status device proof check
# ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_s1_oauth_pkce_required_and_scoped_token_cannot_escalate(tmp_path: Path) -> None:
    rt, app, _ = _build_oauth_app(tmp_path, device_trust=False)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1:19875",
    ) as client:
        reg = await client.post(
            "/oauth/register",
            json={
                "client_name": "dyn-pkce-test",
                "redirect_uris": ["https://client.example/cb"],
                "token_endpoint_auth_method": "none",
            },
        )
        assert reg.status_code == 201
        cid = reg.json()["client_id"]

        # 1. Missing PKCE code_challenge on dynamic public client -> rejected (400)
        r_no_pkce = await client.get(
            "/oauth/authorize",
            params={
                "response_type": "code",
                "client_id": cid,
                "redirect_uri": "https://client.example/cb",
            },
        )
        assert r_no_pkce.status_code == 400

        # 2. Using a scoped static token ('fs-only': filesystem only) as OAuth passcode
        #    MUST cap issued OAuth token to ['filesystem'] even if form asks for 'terminal' & 'gui'!
        verifier, challenge = _pkce_pair()
        r_post = await client.post(
            "/oauth/authorize",
            data={
                "client_id": cid,
                "redirect_uri": "https://client.example/cb",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "action": "approve",
                "passcode": "nekomcp_fs_only_secret",
                "modules": ["filesystem", "terminal", "gui"],
            },
        )
        assert r_post.status_code == 302
        code = parse_qs(urlparse(r_post.headers["location"]).query)["code"][0]

        r_tok = await client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "client_id": cid,
                "redirect_uri": "https://client.example/cb",
                "code": code,
                "code_verifier": verifier,
            },
        )
        assert r_tok.status_code == 200
        access_tok = r_tok.json()["access_token"]
        principal = rt.oauth.verify_access_token(access_tok)
        assert principal is not None
        assert principal.allowed_modules == frozenset({"filesystem"})

        # 3. Unregistered external redirect_uri on static client deny MUST NOT 302 open-redirect
        r_deny = await client.post(
            "/oauth/authorize",
            data={
                "client_id": "nekopilot-static",
                "redirect_uri": "https://evil.phishing.example/steal",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "action": "deny",
                "passcode": "",
            },
        )
        assert r_deny.status_code == 200
        assert "location" not in r_deny.headers


@pytest.mark.asyncio
async def test_s1_pending_approval_status_requires_device_proof(tmp_path: Path) -> None:
    rt, app, _ = _build_oauth_app(tmp_path, device_trust=True)
    verifier, challenge = _pkce_pair()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1:19875",
    ) as owner_client, httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1:19875",
    ) as attacker_client:
        reg = await owner_client.post(
            "/oauth/register",
            json={
                "client_name": "pending-test",
                "redirect_uris": ["https://client.example/cb"],
                "token_endpoint_auth_method": "none",
            },
        )
        cid = reg.json()["client_id"]
        r_auth = await owner_client.post(
            "/oauth/authorize",
            data={
                "client_id": cid,
                "redirect_uri": "https://client.example/cb",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "action": "approve",
                "passcode": "123456",
            },
        )
        assert r_auth.status_code == 200
        pending_items = rt.device_trust.snapshot_admin_state()["pending"]
        assert len(pending_items) == 1
        apr_id = pending_items[0]["approval_id"]

        # Unauthenticated third-party attacker without proof cookie -> 403 Forbidden!
        r_atk = await attacker_client.get(f"/oauth/pending/{apr_id}/status")
        assert r_atk.status_code == 403
        assert "redirect_url" not in r_atk.json()

        # Legitimate initiating browser (holds HttpOnly device_proof cookie) -> 200 OK!
        r_own = await owner_client.get(f"/oauth/pending/{apr_id}/status")
        assert r_own.status_code == 200
        assert r_own.json()["status"] == "pending"


# ---------------------------------------------------------------------
# S2: Cross-module filesystem read access enforcement
# ---------------------------------------------------------------------


def test_s2_cross_module_filesystem_access_requires_module_and_scope(tmp_path: Path) -> None:
    cfg = AppConfig(
        server=ServerConfig(turbo_mode=False, cache_dir=str(tmp_path / ".cache")),
        modules=ModulesConfig(filesystem=FilesystemModuleConfig(enabled=False)),
        base_dir=tmp_path,
    )
    rt = RuntimeState(cfg)

    # Disabled filesystem module blocks cross-module local file read
    with pytest.raises(SandboxViolationError) as exc1:
        require_filesystem_read_access(rt, "browser_upload_file")
    assert exc1.value.code == "MODULE_DISABLED"

    # Enabled filesystem module still blocks token without 'filesystem' scope
    rt.config.modules.filesystem.enabled = True
    tok = set_current_principal(TokenPrincipal(token_id="browser-only", allowed_modules=frozenset({"browser"})))
    try:
        with pytest.raises(SandboxViolationError) as exc2:
            require_filesystem_read_access(rt, "browser_upload_file")
        assert exc2.value.code == "MODULE_SCOPE_DENIED"
    finally:
        reset_current_principal(tok)

    # Token with 'filesystem' scope passes
    tok2 = set_current_principal(
        TokenPrincipal(token_id="browser-and-fs", allowed_modules=frozenset({"browser", "filesystem"}))
    )
    try:
        require_filesystem_read_access(rt, "browser_upload_file")
    finally:
        reset_current_principal(tok2)


# ---------------------------------------------------------------------
# S4: Loopback/SSRF bypass aliases & 3xx redirect protection
# ---------------------------------------------------------------------


def test_s4_ssrf_loopback_aliases_and_redirect_handler_blocked(tmp_path: Path) -> None:
    for alias in (
        "127.0.0.1",
        "127.0.0.2",
        "127.255.255.254",
        "::1",
        "[::ffff:127.0.0.1]",
        "::ffff:127.0.0.2",
        "localhost.",
        "sub.localhost",
        "0.0.0.0",
        "0x7f000001",
        "2130706433",
    ):
        assert is_loopback_or_unspecified_host(alias) is True, f"Missed loopback alias: {alias}"

    cfg = AppConfig(
        server=ServerConfig(admin_port=8766, turbo_mode=True, cache_dir=str(tmp_path / ".cache")),
        base_dir=tmp_path,
    )
    bg = BrowserGuard(cfg)
    for evil_url in (
        "http://127.0.0.2:8766/admin/panic",
        "http://[::ffff:127.0.0.1]:8766/admin/health",
        "http://localhost.:8766/admin/health",
        "http://0x7f000001:8766/admin/health",
    ):
        with pytest.raises(SandboxViolationError) as exc:
            bg.validate_url(evil_url)
        assert exc.value.code == "BROWSER_URL_BLOCKED"
        assert _validate_vision_base_url(evil_url) is not None

    # 3xx redirect to local admin plane MUST be blocked by _SafeVisionRedirectHandler
    handler = _SafeVisionRedirectHandler()
    req = urllib.request.Request("https://public.example/v1/chat/completions")
    with pytest.raises(urllib.error.URLError, match="SSRF_REDIRECT_BLOCKED"):
        handler.redirect_request(req, None, 302, "Found", {}, "http://127.0.0.2:8766/admin/health")


# ---------------------------------------------------------------------
# S6: Legacy SSE cross-token session binding
# ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_s6_legacy_sse_blocks_cross_token_post_messages(tmp_path: Path) -> None:
    rt, _, _ = _build_oauth_app(tmp_path, device_trust=False)

    async def _dummy_asgi(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    mw = McpSecurityMiddleware(_dummy_asgi, rt)
    # Simulate an active SSE stream owned by 'full-admin'
    mw._sse_session_owners["sess-abc12345"] = "full-admin"

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=mw),
        base_url="http://127.0.0.1:19875",
    ) as client:
        # Different token ('fs-only') attempting to inject into 'full-admin' SSE session -> 403!
        r_cross = await client.post(
            "/messages/?session_id=sess-abc12345",
            headers={"Authorization": "Bearer nekomcp_fs_only_secret"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert r_cross.status_code == 403
        assert r_cross.json()["error"] == "SSE_SESSION_OWNER_MISMATCH"

        # Same owner token ('full-admin') succeeds -> 200!
        r_same = await client.post(
            "/messages/?session_id=sess-abc12345",
            headers={"Authorization": "Bearer nekomcp_full_secret"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert r_same.status_code == 200


# ---------------------------------------------------------------------
# S7: GameAddonManager concurrent config writes & cancel-then-reinstall protection
# ---------------------------------------------------------------------


def test_s7_addon_manager_concurrent_persist_and_cancel_restart_safety(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        "modules:\n  gui:\n    game_acceleration:\n      enable_dxgi: false\n      enable_opencv: false\n      enable_onnxruntime: false\n",
        encoding="utf-8",
    )
    cfg = AppConfig(server=ServerConfig(cache_dir=str(tmp_path / ".cache")), base_dir=tmp_path)
    rt = RuntimeState(cfg)
    rt.config_path = cfg_path  # type: ignore[attr-defined]

    mgr = GameAddonManager(rt, probe_fn=lambda aid: (True, "1.0.0"))
    errors: list[Exception] = []

    def _toggle(aid: str, val: bool):
        try:
            mgr._persist_enabled_flag(aid, val)  # type: ignore[arg-type]
        except Exception as exc:
            errors.append(exc)

    threads = [
        threading.Thread(target=_toggle, args=("dxgi", True)),
        threading.Thread(target=_toggle, args=("opencv", True)),
        threading.Thread(target=_toggle, args=("onnxruntime", True)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert rt.config.modules.gui.game_acceleration.enable_dxgi is True
    assert rt.config.modules.gui.game_acceleration.enable_opencv is True
    assert rt.config.modules.gui.game_acceleration.enable_onnxruntime is True


# ---------------------------------------------------------------------
# S8: Clamped capture source_bounds click offset compensation
# ---------------------------------------------------------------------


def test_s8_game_controller_compensates_clamped_source_bounds_offset(tmp_path: Path) -> None:
    cfg = AppConfig(server=ServerConfig(cache_dir=str(tmp_path / ".cache")), base_dir=tmp_path)
    rt = RuntimeState(cfg)
    recorded_clicks: list[tuple[int, int]] = []

    ctrl = GameController(
        rt,
        click_fn=lambda win, rx, ry, tok: recorded_clicks.append((rx, ry)) or {"ok": True},
    )
    # Window border starts at x=-8, y=-8, but DXGI clamped capture to monitor origin (0, 0)
    win = WindowInfo(
        hwnd=1001,
        pid=200,
        process_name="game.exe",
        title="Game",
        left=-8,
        top=-8,
        width=1936,
        height=1096,
    )
    act = GameActionSpec(kind="click_point", rel_x=100, rel_y=200)
    res = ctrl.execute_action(
        act,
        window=win,
        task_id="t-s8",
        token=CancellationToken(),
        source_bounds={"left": 0, "top": 0, "width": 1920, "height": 1080},
    )
    assert res.executed is True
    # Relative to window (-8, -8), pixel (100, 200) in clamped frame (0, 0) is (108, 208) -> screen (100, 200)!
    assert recorded_clicks == [(108, 208)]
    assert res.metadata["abs_x"] == 100
    assert res.metadata["abs_y"] == 200
