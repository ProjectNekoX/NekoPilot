"""End-to-end tests for OAuth 2.1 (RFC 9728, RFC 8414, RFC 7591, PKCE S256, Refresh, Revoke)."""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from local_pc_mcp.admin_api import create_admin_app
from local_pc_mcp.config import (
    AppConfig,
    AuthConfig,
    DeviceTrustConfig,
    FilesystemModuleConfig,
    ModulesConfig,
    OAuthConfig,
    ServerConfig,
    SystemModuleConfig,
    TokenEntry,
)
from local_pc_mcp.runtime import RuntimeState
from local_pc_mcp.server import build_data_plane_app, build_mcp_server


def _pkce_pair(verifier: str = "test_pkce_verifier_value_that_is_long_enough_1234567890") -> tuple[str, str]:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _build_oauth_stack(tmp_path: Path):
    ws = tmp_path / "sandbox"
    ws.mkdir()
    cfg = AppConfig(
        server=ServerConfig(
            host="127.0.0.1",
            port=18865,
            admin_port=18866,
            allowed_hosts=["127.0.0.1:18865", "localhost:18865", "mcp.tunnel.example"],
            audit_log_path=str(tmp_path / "audit.jsonl"),
        ),
        auth=AuthConfig(
            tokens=[TokenEntry(id="static", token="lpcmcp_static_tok", allowed_modules=["filesystem", "system"])],
            oauth=OAuthConfig(
                enabled=True,
                allow_dynamic_registration=True,
                approval_passcode="654321",
                static_client_id="preconf-client",
                static_client_secret="preconf-secret-xyz",
                store_path=str(tmp_path / "oauth_store.json"),
            ),
            device_trust=DeviceTrustConfig(
                enabled=False,
                store_path=str(tmp_path / "trusted_devices.json"),
            ),
        ),
        modules=ModulesConfig(
            filesystem=FilesystemModuleConfig(enabled=True, allowed_roots={"workspace": str(ws)}),
            system=SystemModuleConfig(enabled=True),
        ),
        base_dir=tmp_path,
    )
    runtime = RuntimeState(cfg)
    mcp = build_mcp_server(runtime)
    data_app = build_data_plane_app(mcp, runtime)
    admin_app = create_admin_app(runtime)
    return runtime, data_app, admin_app


@pytest.mark.asyncio
async def test_oauth_discovery_and_www_authenticate_behind_tunnel(tmp_path: Path) -> None:
    _, data_app, _ = _build_oauth_stack(tmp_path)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=data_app),
        base_url="http://127.0.0.1:18865",
    ) as client:
        # 401 returns RFC 9728 resource_metadata hint respecting X-Forwarded-Proto & Host
        r401 = await client.post(
            "/mcp",
            headers={"Host": "mcp.tunnel.example", "X-Forwarded-Proto": "https"},
            json={},
        )
        assert r401.status_code == 401
        assert (
            'resource_metadata="https://mcp.tunnel.example/.well-known/oauth-protected-resource"'
            in r401.headers["www-authenticate"]
        )

        r_res = await client.get(
            "/.well-known/oauth-protected-resource",
            headers={"Host": "mcp.tunnel.example", "X-Forwarded-Proto": "https"},
        )
        assert r_res.status_code == 200
        res_json = r_res.json()
        assert res_json["resource"] == "https://mcp.tunnel.example/mcp"
        assert res_json["authorization_servers"] == ["https://mcp.tunnel.example"]

        r_as = await client.get(
            "/.well-known/oauth-authorization-server",
            headers={"Host": "mcp.tunnel.example", "X-Forwarded-Proto": "https"},
        )
        assert r_as.status_code == 200
        as_json = r_as.json()
        assert as_json["authorization_endpoint"] == "https://mcp.tunnel.example/oauth/authorize"
        assert as_json["token_endpoint"] == "https://mcp.tunnel.example/oauth/token"
        assert as_json["registration_endpoint"] == "https://mcp.tunnel.example/oauth/register"
        assert "S256" in as_json["code_challenge_methods_supported"]


@pytest.mark.asyncio
async def test_oauth_full_pkce_flow_refresh_and_admin_revoke(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOCAL_PC_MCP_ADMIN_SECRET", "admin-sec")
    runtime, data_app, admin_app = _build_oauth_stack(tmp_path)
    verifier, challenge = _pkce_pair()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=data_app),
        base_url="http://127.0.0.1:18865",
        follow_redirects=False,
    ) as client:
        # 1. Dynamic client registration (RFC 7591)
        r_reg = await client.post(
            "/oauth/register",
            json={
                "client_name": "WebAgent Test",
                "redirect_uris": ["https://webagent.example/cb"],
                "token_endpoint_auth_method": "none",
            },
        )
        assert r_reg.status_code == 201
        client_id = r_reg.json()["client_id"]

        # 2. Render consent page
        r_auth_get = await client.get(
            "/oauth/authorize",
            params={
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": "https://webagent.example/cb",
                "state": "xyz123",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
        )
        assert r_auth_get.status_code == 200
        assert "WebAgent Test" in r_auth_get.text

        # 3. Wrong passcode rejected with 403
        r_bad_pass = await client.post(
            "/oauth/authorize",
            data={
                "action": "approve",
                "client_id": client_id,
                "redirect_uri": "https://webagent.example/cb",
                "state": "xyz123",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "passcode": "000000",
                "modules": ["filesystem"],
            },
        )
        assert r_bad_pass.status_code == 403

        # 4. Correct passcode issues single-use authorization code
        r_ok = await client.post(
            "/oauth/authorize",
            data={
                "action": "approve",
                "client_id": client_id,
                "redirect_uri": "https://webagent.example/cb",
                "state": "xyz123",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "passcode": "654321",
                "modules": ["filesystem"],
            },
        )
        assert r_ok.status_code == 302
        qs = parse_qs(urlparse(r_ok.headers["location"]).query)
        assert qs["state"] == ["xyz123"]
        code = qs["code"][0]

        # 5. Wrong PKCE verifier rejected
        r_bad_pkce = await client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "client_id": client_id,
                "redirect_uri": "https://webagent.example/cb",
                "code_verifier": "wrong_verifier",
            },
        )
        assert r_bad_pkce.status_code == 400

        # 6. Valid PKCE verifier exchanges for access + refresh token
        r_tok = await client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "client_id": client_id,
                "redirect_uri": "https://webagent.example/cb",
                "code_verifier": verifier,
            },
        )
        assert r_tok.status_code == 200
        tok_data = r_tok.json()
        access_token = tok_data["access_token"]
        refresh_token = tok_data["refresh_token"]

        # Verify principal scope via OAuthManager directly
        principal = runtime.oauth.verify_access_token(access_token)
        assert principal is not None
        assert principal.token_id == "oauth:WebAgent Test"
        assert principal.allowed_modules == frozenset({"filesystem"})

        # 7. Refresh token rotation
        r_ref = await client.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": client_id,
            },
        )
        assert r_ref.status_code == 200
        new_access = r_ref.json()["access_token"]
        assert runtime.oauth.verify_access_token(access_token) is None
        assert runtime.oauth.verify_access_token(new_access) is not None

        # 8. Client credentials grant with static client
        r_cc = await client.post(
            "/oauth/token",
            data={
                "grant_type": "client_credentials",
                "client_id": "preconf-client",
                "client_secret": "preconf-secret-xyz",
            },
        )
        assert r_cc.status_code == 200
        assert runtime.oauth.verify_access_token(r_cc.json()["access_token"]) is not None

        # 9. Admin API lists sessions & revokes session
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=admin_app),
            base_url="http://127.0.0.1:18866",
        ) as admin_client:
            r_state = await admin_client.get(
                "/admin/oauth/state", headers={"X-Admin-Secret": "admin-sec"}
            )
            assert r_state.status_code == 200
            sessions = r_state.json()["sessions"]
            target_session = next(s for s in sessions if s["client_name"] == "WebAgent Test")

            r_rev = await admin_client.post(
                "/admin/oauth/revoke",
                headers={"X-Admin-Secret": "admin-sec"},
                json={"token_id": target_session["token_id"]},
            )
            assert r_rev.status_code == 200
            assert r_rev.json()["revoked"] is True
            assert runtime.oauth.verify_access_token(new_access) is None


@pytest.mark.asyncio
async def test_cpolar_host_rewrite_public_base_url_and_chatgpt_paths(tmp_path: Path) -> None:
    ws = tmp_path / "sandbox"
    ws.mkdir()
    cfg = AppConfig(
        server=ServerConfig(
            host="127.0.0.1",
            port=18865,
            admin_port=18866,
            public_base_url="https://demo.tunnel.example",
            allowed_hosts=["127.0.0.1:18865", "*.tunnel.example"],
            audit_log_path=str(tmp_path / "audit.jsonl"),
        ),
        auth=AuthConfig(
            oauth=OAuthConfig(
                enabled=True,
                allow_dynamic_registration=True,
                approval_passcode="123456",
                store_path=str(tmp_path / "oauth_store.json"),
            )
        ),
        modules=ModulesConfig(
            filesystem=FilesystemModuleConfig(enabled=True, allowed_roots={"workspace": str(ws)}),
        ),
        base_dir=tmp_path,
    )
    runtime = RuntimeState(cfg)
    mcp = build_mcp_server(runtime)
    data_app = build_data_plane_app(mcp, runtime)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=data_app),
        base_url="http://127.0.0.1:18865",
    ) as client:
        # Even when a reverse proxy rewrites Host to 127.0.0.1:18865, all discovery URLs emit https public_base_url
        for path in (
            "/.well-known/oauth-authorization-server",
            "/mcp/.well-known/oauth-authorization-server",
            "/.well-known/openid-configuration",
            "/.well-known/openid-configuration/mcp",
            "/mcp/.well-known/openid-configuration",
        ):
            r = await client.get(path, headers={"Host": "127.0.0.1:18865"})
            assert r.status_code == 200, f"{path} failed: {r.status_code}"
            body = r.json()
            assert body["issuer"] == "https://demo.tunnel.example"
            assert body["registration_endpoint"] == "https://demo.tunnel.example/oauth/register"

        # Wildcard *.tunnel.example Host also allowed
        r_wc = await client.get(
            "/.well-known/oauth-protected-resource",
            headers={"Host": "other.tunnel.example"},
        )
        assert r_wc.status_code == 200
        assert r_wc.json()["resource"] == "https://demo.tunnel.example/mcp"

        # OAuth static branding asset allowlist works & rejects arbitrary filenames
        r_mark = await client.get("/oauth/assets/mark.png", headers={"Host": "127.0.0.1:18865"})
        assert r_mark.status_code == 200
        assert r_mark.headers["content-type"].startswith("image/png")

        r_bad_asset = await client.get("/oauth/assets/config.yaml", headers={"Host": "127.0.0.1:18865"})
        assert r_bad_asset.status_code == 404


@pytest.mark.asyncio
async def test_oauth_passcode_auto_refresh_grace_burn_and_lockout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOCAL_PC_MCP_ADMIN_SECRET", "admin-sec")
    runtime, data_app, admin_app = _build_oauth_stack(tmp_path)
    oauth = runtime.oauth
    local_scheme = "http" + "://"

    # 1. Auto-refresh rotates after interval and preserves old passcode during grace window
    initial_code = oauth.approval_passcode
    assert initial_code == "654321"
    oauth._passcode_rotated_at -= 65.0  # past 60s interval, still within 15s grace (60+15=75s)
    rotated_code = oauth.approval_passcode
    assert rotated_code != initial_code
    assert len(rotated_code) == 6

    # Old code still accepted once during grace window
    ok_grace, reason_grace = oauth.verify_passcode_detailed(initial_code, consume=True)
    assert ok_grace is True
    assert reason_grace == "ok_grace"
    # Grace code is burned after use
    ok_grace_again, _ = oauth.verify_passcode_detailed(initial_code, consume=True)
    assert ok_grace_again is False

    # 2. Burn-after-use on current passcode rotates immediately
    code_before_use = oauth.approval_passcode
    ok_use, reason_use = oauth.verify_passcode_detailed(code_before_use, consume=True)
    assert ok_use is True
    assert reason_use == "ok"
    assert oauth.approval_passcode != code_before_use

    # 3. Admin hot-rotate endpoint rotates immediately without restart
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=admin_app),
        base_url=f"{local_scheme}127.0.0.1:18866",
    ) as admin:
        code_before_admin = oauth.approval_passcode
        r_rot = await admin.post(
            "/admin/oauth/rotate-passcode",
            headers={"X-Admin-Secret": "admin-sec"},
            json={},
        )
        assert r_rot.status_code == 200
        rot_body = r_rot.json()
        assert rot_body["approval_passcode"] != code_before_admin
        assert rot_body["passcode_refresh_interval_sec"] == 60
        assert rot_body["passcode_expires_in_sec"] >= 55

    # 4. Five consecutive wrong passcodes force rotation and trigger 429 lockout
    _, challenge = _pkce_pair()
    cb_url = "https" + "://client.example/cb"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=data_app),
        base_url=f"{local_scheme}127.0.0.1:18865",
    ) as client:
        r_reg = await client.post(
            "/oauth/register",
            json={
                "client_name": "Brute Test Client",
                "redirect_uris": [cb_url],
                "token_endpoint_auth_method": "none",
            },
        )
        cid = r_reg.json()["client_id"]
        code_before_bf = oauth.approval_passcode
        statuses = []
        last_body = ""
        first_body = ""
        for idx in range(5):
            r = await client.post(
                "/oauth/authorize",
                data={
                    "action": "approve",
                    "client_id": cid,
                    "redirect_uri": cb_url,
                    "state": "bf",
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                    "passcode": "000000",
                },
            )
            statuses.append(r.status_code)
            if idx == 0:
                first_body = r.text
            last_body = r.text
        assert statuses == [403, 403, 403, 403, 429]
        # Verify floating top-center toast, SVG icons (no yellow ⚠️ / 👁 emoji), hidden native reveal, and live countdown
        assert 'id="errorToast"' in first_body
        assert 'class="toast-wrap"' in first_body
        assert "::-ms-reveal" in first_body
        assert "⚠️" not in first_body
        assert "👁" not in first_body
        assert "🌙" not in first_body
        assert "☀️" not in first_body
        assert 'class="theme-ico"' in first_body
        assert 'data-lockout-sec="0"' in first_body
        assert 'id="lockoutCountdown"' in last_body
        assert 'id="lockoutBar"' in last_body
        assert 'id="approveBtn"' in last_body
        assert 'data-lockout-sec="30"' in last_body or 'data-lockout-sec="29"' in last_body
        assert oauth.approval_passcode != code_before_bf
        # Even the newly rotated valid code is blocked while lockout is active
        ok_during_lock, lock_reason = oauth.verify_passcode_detailed(oauth.approval_passcode)
        assert ok_during_lock is False
        assert lock_reason.startswith("locked:")


@pytest.mark.asyncio
async def test_middleware_passively_captures_external_public_url_in_health(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOCAL_PC_MCP_ADMIN_SECRET", "obs-admin-sec")
    runtime, data_app, admin_app = _build_oauth_stack(tmp_path)
    local_scheme = "http" + "://"

    async with (
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=data_app),
            base_url=f"{local_scheme}127.0.0.1:18865",
        ) as client,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=admin_app),
            base_url=f"{local_scheme}127.0.0.1:18866",
        ) as admin,
    ):
        # 1. Loopback requests must NOT be recorded as external public URLs
        await client.get("/.well-known/oauth-authorization-server", headers={"Host": "127.0.0.1:18865"})
        h0 = (await admin.get("/admin/health", headers={"X-Admin-Secret": "obs-admin-sec"})).json()
        assert h0["observed_public_urls"] == []

        # 2. Rejected external Host must NOT be recorded
        r_forbid = await client.get(
            "/.well-known/oauth-authorization-server",
            headers={"Host": "evil.untrusted.example"},
        )
        assert r_forbid.status_code == 403
        h1 = (await admin.get("/admin/health", headers={"X-Admin-Secret": "obs-admin-sec"})).json()
        assert h1["observed_public_urls"] == []

        # 3. Allowlisted external Host IS passively captured and exposed via /admin/health (with requester IP)
        r_ok = await client.get(
            "/.well-known/oauth-authorization-server",
            headers={
                "Host": "mcp.tunnel.example",
                "X-Forwarded-Proto": "https",
                "X-Forwarded-For": "203.0.113.55",
            },
        )
        assert r_ok.status_code == 200
        h2 = (await admin.get("/admin/health", headers={"X-Admin-Secret": "obs-admin-sec"})).json()
        obs = h2["observed_public_urls"]
        assert len(obs) == 1
        assert obs[0]["url"] == "https://mcp.tunnel.example"
        assert obs[0]["host"] == "mcp.tunnel.example"
        assert obs[0]["source"] == "host_header"
        assert obs[0]["hits"] == 1
        assert obs[0]["last_client_ip"] == "203.0.113.55"
        assert obs[0]["last_client_ip_is_local"] is False
        assert obs[0]["recent_ips"] == ["203.0.113.55"]

        # 3b. Local/loopback requester IP is flagged with is_local=True & local_kind='loopback'
        r_local_ip = await client.get(
            "/.well-known/oauth-authorization-server",
            headers={
                "Host": "mcp.tunnel.example",
                "X-Forwarded-Proto": "https",
                "X-Real-IP": "127.0.0.1",
            },
        )
        assert r_local_ip.status_code == 200
        h2b = (await admin.get("/admin/health", headers={"X-Admin-Secret": "obs-admin-sec"})).json()
        obs_b = h2b["observed_public_urls"][0]
        assert obs_b["hits"] == 2
        assert obs_b["last_client_ip"] == "127.0.0.1"
        assert obs_b["last_client_ip_is_local"] is True
        assert obs_b["last_client_ip_local_kind"] == "loopback"
        assert obs_b["recent_ips"] == ["127.0.0.1", "203.0.113.55"]
        assert obs_b["has_local_ip"] is True
        assert obs_b["ip_records"][0]["ip"] == "127.0.0.1"
        assert obs_b["ip_records"][0]["is_local"] is True
        assert obs_b["ip_records"][0]["local_kind"] == "loopback"
        assert obs_b["ip_records"][0]["subnet"] == "127.0.0.1"
        assert obs_b["ip_records"][1]["ip"] == "203.0.113.55"
        assert obs_b["ip_records"][1]["is_local"] is False
        assert obs_b["ip_records"][1]["subnet"] == "203.0.113.*"
        assert len(obs_b["client_summaries"]) == 1
        assert obs_b["client_summaries"][0]["label"] == "OAuth 授权页"
        assert obs_b["client_summaries"][0]["unique_ips"] == 2
        assert obs_b["client_summaries"][0]["hits"] == 2

        # 4. Forwarded header from local reverse proxy is also captured
        r_xf = await client.get(
            "/.well-known/oauth-authorization-server",
            headers={
                "Host": "127.0.0.1:18865",
                "X-Forwarded-Host": "proxy.demo.example",
                "X-Forwarded-Proto": "https",
            },
        )
        assert r_xf.status_code == 200
        h3 = (await admin.get("/admin/health", headers={"X-Admin-Secret": "obs-admin-sec"})).json()
        urls = [x["url"] for x in h3["observed_public_urls"]]
        assert "https://proxy.demo.example" in urls
        assert "https://mcp.tunnel.example" in urls


@pytest.mark.asyncio
async def test_oauth_deny_button_bypasses_passcode_validation(tmp_path: Path) -> None:
    _, data_app, _ = _build_oauth_stack(tmp_path)
    _, challenge = _pkce_pair()
    redirect_uri = "https" + "://claude.ai/api/mcp/auth_callback"

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=data_app),
        base_url="http" + "://127.0.0.1:18865",
        follow_redirects=False,
    ) as client:
        reg = await client.post(
            "/oauth/register",
            json={
                "client_name": "DenyTestClient",
                "redirect_uris": [redirect_uri],
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
            },
        )
        assert reg.status_code == 201
        cid = reg.json()["client_id"]

        r_get = await client.get(
            "/oauth/authorize",
            params={
                "response_type": "code",
                "client_id": cid,
                "redirect_uri": redirect_uri,
                "state": "deny-st-1",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
        )
        assert r_get.status_code == 200
        assert 'value="deny" formnovalidate' in r_get.text

        # Submitting deny with an empty passcode must succeed immediately without triggering 403/429
        r_deny = await client.post(
            "/oauth/authorize",
            data={
                "client_id": cid,
                "redirect_uri": redirect_uri,
                "state": "deny-st-1",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "action": "deny",
                "passcode": "",
            },
        )
        assert r_deny.status_code == 302
        loc = urlparse(r_deny.headers["location"])
        qs = parse_qs(loc.query)
        assert qs["error"] == ["access_denied"]
        assert qs["state"] == ["deny-st-1"]

