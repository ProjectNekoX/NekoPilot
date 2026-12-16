"""End-to-end tests for Device Trust 2FA local confirmation & trusted devices list."""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from nekopilot.admin_api import create_admin_app
from nekopilot.config import (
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
from nekopilot.runtime import RuntimeState
from nekopilot.server import build_data_plane_app, build_mcp_server


def _pkce_pair(
    verifier: str = "device_trust_pkce_verifier_value_1234567890_abcdef",
) -> tuple[str, str]:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _build_stack(tmp_path: Path):
    ws = tmp_path / "sandbox"
    ws.mkdir()
    store_file = tmp_path / "trusted_devices.json"
    cfg = AppConfig(
        server=ServerConfig(
            host="127.0.0.1",
            port=18965,
            admin_port=18966,
            allowed_hosts=["127.0.0.1:18965", "localhost:18965"],
            audit_log_path=str(tmp_path / "audit.jsonl"),
        ),
        auth=AuthConfig(
            tokens=[
                TokenEntry(
                    id="static-agent",
                    token="nekomcp_device_trust_tok_999",
                    allowed_modules=["filesystem", "system"],
                )
            ],
            oauth=OAuthConfig(
                enabled=True,
                allow_dynamic_registration=True,
                approval_passcode="888666",
                store_path=str(tmp_path / "oauth_store.json"),
            ),
            device_trust=DeviceTrustConfig(
                enabled=True,
                approval_timeout_sec=120,
                store_path=str(store_file),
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
    return runtime, data_app, admin_app, store_file


@pytest.mark.asyncio
async def test_oauth_new_device_requires_local_approval_then_auto_trusts_and_revokes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NEKOPILOT_ADMIN_SECRET", "dt-admin-sec")
    runtime, data_app, admin_app, store_file = _build_stack(tmp_path)
    verifier, challenge = _pkce_pair()
    ua_headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/130.0.0.0 Safari/537.36",
        "X-Forwarded-For": "203.0.113.42",
    }

    async with (
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=data_app),
            base_url="http://127.0.0.1:18965",
            follow_redirects=False,
        ) as client,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=admin_app),
            base_url="http://127.0.0.1:18966",
        ) as admin,
    ):
        # 1. Dynamic client registration
        r_reg = await client.post(
            "/oauth/register",
            json={
                "client_name": "ChatGPT Web",
                "redirect_uris": ["https://chatgpt.com/connector_platform_oauth_redirect"],
                "token_endpoint_auth_method": "none",
            },
        )
        assert r_reg.status_code == 201
        client_id = r_reg.json()["client_id"]

        # 2. First connection passes web passcode -> enters pending waiting HTML (not 302!)
        r_auth = await client.post(
            "/oauth/authorize",
            headers=ua_headers,
            data={
                "action": "approve",
                "client_id": client_id,
                "redirect_uri": "https://chatgpt.com/connector_platform_oauth_redirect",
                "state": "st_001",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "passcode": "888666",
                "modules": ["filesystem"],
            },
        )
        assert r_auth.status_code == 200
        assert "等待本机客户端二次确认" in r_auth.text

        # 3. Admin API sees the pending approval request
        r_state = await admin.get("/admin/devices/state", headers={"X-Admin-Secret": "dt-admin-sec"})
        assert r_state.status_code == 200
        state = r_state.json()
        assert len(state["pending"]) == 1
        assert len(state["trusted"]) == 0
        pending = state["pending"][0]
        approval_id = pending["approval_id"]
        device_key = pending["device_key"]
        assert pending["remote_ip"] == "203.0.113.42"
        assert pending["auth_type"] == "oauth"

        # 4. Browser polls pending status -> still pending
        r_poll1 = await client.get(f"/oauth/pending/{approval_id}/status")
        assert r_poll1.status_code == 200
        assert r_poll1.json()["status"] == "pending"
        assert r_poll1.json()["redirect_url"] == ""

        # 5. Desktop user clicks Approve -> device added to trusted store & auth code minted
        r_approve = await admin.post(
            "/admin/devices/approve",
            headers={"X-Admin-Secret": "dt-admin-sec"},
            json={"approval_id": approval_id},
        )
        assert r_approve.status_code == 200
        assert r_approve.json()["approved"] is True
        assert len(r_approve.json()["state"]["trusted"]) == 1
        assert store_file.exists()
        persisted = json.loads(store_file.read_text(encoding="utf-8"))
        assert persisted["trusted_devices"][0]["device_key"] == device_key

        # 6. Browser polls pending status -> receives approved + redirect_url with auth code
        r_poll2 = await client.get(f"/oauth/pending/{approval_id}/status")
        assert r_poll2.status_code == 200
        poll2 = r_poll2.json()
        assert poll2["status"] == "approved"
        qs = parse_qs(urlparse(poll2["redirect_url"]).query)
        assert qs["state"] == ["st_001"]
        code = qs["code"][0]

        # 7. Exchange code for access + refresh token
        r_tok = await client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "client_id": client_id,
                "redirect_uri": "https://chatgpt.com/connector_platform_oauth_redirect",
                "code_verifier": verifier,
            },
        )
        assert r_tok.status_code == 200
        access_token = r_tok.json()["access_token"]
        refresh_token = r_tok.json()["refresh_token"]
        assert (
            runtime.oauth.verify_access_token(access_token, device_trust=runtime.device_trust)
            is not None
        )

        # 8. Second OAuth connection from the SAME trusted device bypasses 2FA & returns 302 directly!
        r_auth2 = await client.post(
            "/oauth/authorize",
            headers=ua_headers,
            data={
                "action": "approve",
                "client_id": client_id,
                "redirect_uri": "https://chatgpt.com/connector_platform_oauth_redirect",
                "state": "st_002",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "passcode": runtime.oauth.approval_passcode,
                "modules": ["filesystem"],
            },
        )
        assert r_auth2.status_code == 302
        qs2 = parse_qs(urlparse(r_auth2.headers["location"]).query)
        assert qs2["state"] == ["st_002"]
        assert "code" in qs2

        # 9. Removing device from trusted list immediately invalidates access & refresh tokens
        r_rm = await admin.post(
            "/admin/devices/remove",
            headers={"X-Admin-Secret": "dt-admin-sec"},
            json={"device_key": device_key},
        )
        assert r_rm.status_code == 200
        assert r_rm.json()["removed"] is True
        assert (
            runtime.oauth.verify_access_token(access_token, device_trust=runtime.device_trust)
            is None
        )
        r_ref = await client.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": client_id,
            },
        )
        assert r_ref.status_code == 400


@pytest.mark.asyncio
async def test_oauth_new_device_denied_locally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NEKOPILOT_ADMIN_SECRET", "dt-admin-sec")
    _, data_app, admin_app, _ = _build_stack(tmp_path)
    _, challenge = _pkce_pair()

    async with (
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=data_app),
            base_url="http://127.0.0.1:18965",
            follow_redirects=False,
        ) as client,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=admin_app),
            base_url="http://127.0.0.1:18966",
        ) as admin,
    ):
        r_reg = await client.post(
            "/oauth/register",
            json={
                "client_name": "Untrusted App",
                "redirect_uris": ["https://untrusted.example/cb"],
                "token_endpoint_auth_method": "none",
            },
        )
        client_id = r_reg.json()["client_id"]

        r_auth = await client.post(
            "/oauth/authorize",
            headers={"User-Agent": "Firefox/131.0 (Linux)"},
            data={
                "action": "approve",
                "client_id": client_id,
                "redirect_uri": "https://untrusted.example/cb",
                "state": "deny_st",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "passcode": "888666",
            },
        )
        assert r_auth.status_code == 200

        state = (
            await admin.get("/admin/devices/state", headers={"X-Admin-Secret": "dt-admin-sec"})
        ).json()
        approval_id = state["pending"][0]["approval_id"]

        r_deny = await admin.post(
            "/admin/devices/deny",
            headers={"X-Admin-Secret": "dt-admin-sec"},
            json={"approval_id": approval_id},
        )
        assert r_deny.status_code == 200
        assert r_deny.json()["denied"] is True
        assert len(r_deny.json()["state"]["trusted"]) == 0

        r_poll = await client.get(f"/oauth/pending/{approval_id}/status")
        assert r_poll.status_code == 200
        poll = r_poll.json()
        assert poll["status"] == "denied"
        assert "error=access_denied" in poll["redirect_url"]


@pytest.mark.asyncio
async def test_bearer_token_new_device_blocked_until_locally_approved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NEKOPILOT_ADMIN_SECRET", "dt-admin-sec")
    _, data_app, admin_app, _ = _build_stack(tmp_path)
    headers = {
        "Authorization": "Bearer nekomcp_device_trust_tok_999",
        "User-Agent": "curl/8.5.0",
        "X-Forwarded-For": "198.51.100.77",
    }

    async with (
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=data_app),
            base_url="http://127.0.0.1:18965",
        ) as client,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=admin_app),
            base_url="http://127.0.0.1:18966",
        ) as admin,
    ):
        # 1. First request from new Bearer device returns 403 DEVICE_PENDING_APPROVAL
        r1 = await client.post("/mcp", headers=headers, json={})
        assert r1.status_code == 403
        body1 = r1.json()
        assert body1["error"] == "DEVICE_PENDING_APPROVAL"
        approval_id = body1["approval_id"]
        device_key = body1["device_key"]

        # 2. Retry before approval deduplicates to the exact same approval_id
        r2 = await client.post("/mcp", headers=headers, json={})
        assert r2.status_code == 403
        assert r2.json()["approval_id"] == approval_id

        # 3. Approve locally via Admin API
        r_app = await admin.post(
            "/admin/devices/approve",
            headers={"X-Admin-Secret": "dt-admin-sec"},
            json={"approval_id": approval_id},
        )
        assert r_app.status_code == 200
        assert r_app.json()["approved"] is True

        # 4. Subsequent request passes middleware auth & device_trust (reaches downstream router -> 404 on unknown route)
        r3 = await client.get("/protected-check", headers=headers)
        assert r3.status_code == 404

        # 5. Revoke trusted device -> blocked with 403 again
        r_rm = await admin.post(
            "/admin/devices/remove",
            headers={"X-Admin-Secret": "dt-admin-sec"},
            json={"device_key": device_key},
        )
        assert r_rm.status_code == 200
        r4 = await client.get("/protected-check", headers=headers)
        assert r4.status_code == 403
        assert r4.json()["error"] == "DEVICE_PENDING_APPROVAL"


@pytest.mark.asyncio
async def test_machine_code_unifies_oauth_clients_and_survives_ip_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NEKOPILOT_ADMIN_SECRET", "dt-admin-sec")
    runtime, data_app, admin_app, _ = _build_stack(tmp_path)
    verifier, challenge = _pkce_pair()
    local_scheme = "http" + "://"
    # Legacy MCH- format normalizes cleanly to dev_<12hex>
    legacy_input = "MCH-AA11-BB22-CC33"
    canonical_device_id = "dev_aa11bb22cc33"

    async with (
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=data_app),
            base_url=f"{local_scheme}127.0.0.1:18965",
            follow_redirects=False,
        ) as client,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=admin_app),
            base_url=f"{local_scheme}127.0.0.1:18966",
        ) as admin,
    ):
        # Register two distinct OAuth apps (Google & ChatGPT)
        r_g = await client.post(
            "/oauth/register",
            json={
                "client_name": "Google",
                "redirect_uris": ["https://oauth-redirect.googleusercontent.com/r"],
                "token_endpoint_auth_method": "none",
            },
        )
        r_c = await client.post(
            "/oauth/register",
            json={
                "client_name": "ChatGPT",
                "redirect_uris": ["https://chatgpt.com/connector_platform_oauth_redirect"],
                "token_endpoint_auth_method": "none",
            },
        )
        g_id = r_g.json()["client_id"]
        c_id = r_c.json()["client_id"]

        # 1. Google connects from IP 1 with legacy_input -> normalized to canonical_device_id
        r1 = await client.post(
            "/oauth/authorize",
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0) Edg/130.0",
                "X-Forwarded-For": "203.0.113.10",
            },
            data={
                "action": "approve",
                "client_id": g_id,
                "redirect_uri": "https://oauth-redirect.googleusercontent.com/r",
                "state": "s1",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "passcode": "888666",
                "machine_id": legacy_input,
                "modules": ["filesystem"],
            },
        )
        assert r1.status_code == 200
        assert canonical_device_id in r1.text

        st1 = (await admin.get("/admin/devices/state", headers={"X-Admin-Secret": "dt-admin-sec"})).json()
        assert st1["pending"][0]["machine_id"] == canonical_device_id
        apr_id = st1["pending"][0]["approval_id"]

        # Approve on desktop
        r_app = await admin.post(
            "/admin/devices/approve",
            headers={"X-Admin-Secret": "dt-admin-sec"},
            json={"approval_id": apr_id},
        )
        assert r_app.status_code == 200
        trusted = r_app.json()["state"]["trusted"]
        assert len(trusted) == 1
        assert trusted[0]["machine_id"] == canonical_device_id
        assert trusted[0]["clients"] == ["Google"]
        device_key = trusted[0]["device_key"]

        # Rename trusted device alias
        r_ren = await admin.post(
            "/admin/devices/rename",
            headers={"X-Admin-Secret": "dt-admin-sec"},
            json={"device_key": device_key, "alias": "主力机-Edge"},
        )
        assert r_ren.status_code == 200
        assert r_ren.json()["alias"] == "主力机-Edge"
        assert r_ren.json()["state"]["trusted"][0]["alias"] == "主力机-Edge"

        # 2. ChatGPT connects from the SAME device_id on a DIFFERENT IP -> auto-trusted (302 directly!)
        r2 = await client.post(
            "/oauth/authorize",
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0) Edg/130.0",
                "X-Forwarded-For": "198.51.100.99",
            },
            data={
                "action": "approve",
                "client_id": c_id,
                "redirect_uri": "https://chatgpt.com/connector_platform_oauth_redirect",
                "state": "s2",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "passcode": runtime.oauth.approval_passcode,
                "machine_id": canonical_device_id,
                "modules": ["filesystem"],
            },
        )
        assert r2.status_code == 302
        qs = parse_qs(urlparse(r2.headers["location"]).query)
        r_tok = await client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": qs["code"][0],
                "client_id": c_id,
                "redirect_uri": "https://chatgpt.com/connector_platform_oauth_redirect",
                "code_verifier": verifier,
            },
        )
        assert r_tok.status_code == 200

        # OAuth admin state exposes device identity & alias on active sessions
        oauth_st = (await admin.get("/admin/oauth/state", headers={"X-Admin-Secret": "dt-admin-sec"})).json()
        assert len(oauth_st["sessions"]) == 1
        sess = oauth_st["sessions"][0]
        assert sess["device_key"] == device_key
        assert sess["device_id"] == canonical_device_id
        assert sess["device_alias"] == "主力机-Edge"
        assert sess["device_label"] == "主力机-Edge"

        st2 = (await admin.get("/admin/devices/state", headers={"X-Admin-Secret": "dt-admin-sec"})).json()
        assert len(st2["trusted"]) == 1
        assert st2["trusted"][0]["machine_id"] == canonical_device_id
        assert set(st2["trusted"][0]["clients"]) == {"Google", "ChatGPT"}
        assert st2["trusted"][0]["remote_ip"] == "198.51.100.99"

        # 3. Bearer Token with same X-Device-Id header on yet another IP is also immediately trusted
        #    (authenticated via HttpOnly nekopilot_device_proof cookie acquired during OAuth approval)
        r_bearer = await client.get(
            "/protected-check",
            headers={
                "Authorization": "Bearer nekomcp_device_trust_tok_999",
                "X-Device-Id": canonical_device_id,
                "X-Forwarded-For": "192.0.2.88",
            },
        )
        assert r_bearer.status_code == 404


@pytest.mark.asyncio
async def test_device_proof_blocks_spoofed_plaintext_id_and_enforces_signed_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NEKOPILOT_ADMIN_SECRET", "dt-admin-sec")
    _, data_app, admin_app, _ = _build_stack(tmp_path)
    device_id = "dev_a1b2c3d4e5f6"
    local_scheme = "http" + "://"

    async with (
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=data_app),
            base_url=f"{local_scheme}127.0.0.1:18965",
        ) as legit_client,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=data_app),
            base_url=f"{local_scheme}127.0.0.1:18965",
        ) as attacker_client,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=admin_app),
            base_url=f"{local_scheme}127.0.0.1:18966",
        ) as admin,
    ):
        # 1. Legitimate device connects -> receives 403 + pending server-signed device_proof
        r1 = await legit_client.post(
            "/mcp",
            headers={
                "Authorization": "Bearer nekomcp_device_trust_tok_999",
                "X-Device-Id": device_id,
                "X-Forwarded-For": "203.0.113.10",
                "User-Agent": "LegitClient/1.0",
            },
            json={},
        )
        assert r1.status_code == 403
        body1 = r1.json()
        assert body1["error"] == "DEVICE_PENDING_APPROVAL"
        approval_id = body1["approval_id"]
        device_key = body1["device_key"]
        signed_proof = body1["device_proof"]
        assert signed_proof.startswith(f"v2.{device_key}.{device_id}.")
        assert len(signed_proof.split(".")) == 5
        assert r1.headers.get("X-Device-Proof") == signed_proof

        # Approve legitimate device on desktop
        r_app = await admin.post(
            "/admin/devices/approve",
            headers={"X-Admin-Secret": "dt-admin-sec"},
            json={"approval_id": approval_id},
        )
        assert r_app.status_code == 200
        assert "credential_nonce" not in json.dumps(r_app.json())

        # 2. Legitimate device with valid X-Device-Proof succeeds even from a brand-new IP & without cookies
        attacker_client.cookies.clear()
        r_ok = await attacker_client.get(
            "/protected-check",
            headers={
                "Authorization": "Bearer nekomcp_device_trust_tok_999",
                "X-Device-Proof": signed_proof,
                "X-Forwarded-For": "198.51.100.200",
                "User-Agent": "LegitClient/1.0",
            },
        )
        assert r_ok.status_code == 404

        # 2b. Near-expiry proof triggers automatic sliding renewal via X-Device-Proof + HttpOnly Set-Cookie
        import nekopilot.security.device_trust as dt_mod

        real_time = dt_mod.time.time
        base_now = real_time()
        # Advance clock past 60% of default 30-day TTL (still valid, but triggers sliding refresh)
        monkeypatch.setattr(dt_mod.time, "time", lambda: base_now + 1_600_000)
        attacker_client.cookies.clear()
        r_renew = await attacker_client.get(
            "/protected-check",
            headers={
                "Authorization": "Bearer nekomcp_device_trust_tok_999",
                "X-Device-Proof": signed_proof,
                "X-Forwarded-For": "198.51.100.200",
                "User-Agent": "LegitClient/1.0",
            },
        )
        assert r_renew.status_code == 404
        renewed_proof = r_renew.headers.get("X-Device-Proof", "")
        assert renewed_proof.startswith(f"v2.{device_key}.{device_id}.")
        assert renewed_proof != signed_proof
        assert "nekopilot_device_proof=" in r_renew.headers.get("set-cookie", "")

        # 2c. Expired proof (past 30-day TTL) MUST be rejected!
        monkeypatch.setattr(dt_mod.time, "time", lambda: base_now + 2_700_000)
        attacker_client.cookies.clear()
        r_expired = await attacker_client.get(
            "/protected-check",
            headers={
                "Authorization": "Bearer nekomcp_device_trust_tok_999",
                "X-Device-Proof": signed_proof,
                "X-Forwarded-For": "198.51.100.200",
                "User-Agent": "LegitClient/1.0",
            },
        )
        assert r_expired.status_code == 403
        assert r_expired.json()["proof_required"] is True

        # Restore clock for remaining assertions
        monkeypatch.setattr(dt_mod.time, "time", real_time)

        # 3. Attacker who only knows plaintext X-Device-Id (without signed proof) MUST be blocked!
        attacker_client.cookies.clear()
        r_spoof = await attacker_client.get(
            "/protected-check",
            headers={
                "Authorization": "Bearer nekomcp_device_trust_tok_999",
                "X-Device-Id": device_id,
                "X-Forwarded-For": "192.0.2.99",
                "User-Agent": "EvilClient/1.0",
            },
        )
        assert r_spoof.status_code == 403
        spoof_body = r_spoof.json()
        assert spoof_body["error"] == "DEVICE_PENDING_APPROVAL"
        assert spoof_body["proof_required"] is True
        assert spoof_body["device_key"].startswith("dev_unv_")
        assert spoof_body["device_key"] != device_key

        # 4. Attacker presenting a tampered X-Device-Proof MUST also be blocked!
        attacker_client.cookies.clear()
        tampered = signed_proof[:-4] + ("0000" if not signed_proof.endswith("0000") else "ffff")
        r_tamper = await attacker_client.get(
            "/protected-check",
            headers={
                "Authorization": "Bearer nekomcp_device_trust_tok_999",
                "X-Device-Id": device_id,
                "X-Device-Proof": tampered,
                "X-Forwarded-For": "192.0.2.99",
                "User-Agent": "EvilClient/1.0",
            },
        )
        assert r_tamper.status_code == 403
        assert r_tamper.json()["proof_required"] is True

        # 5. Revoking the trusted device immediately invalidates the previously valid X-Device-Proof
        r_rm = await admin.post(
            "/admin/devices/remove",
            headers={"X-Admin-Secret": "dt-admin-sec"},
            json={"device_key": device_key},
        )
        assert r_rm.status_code == 200
        attacker_client.cookies.clear()
        r_after_revoke = await attacker_client.get(
            "/protected-check",
            headers={
                "Authorization": "Bearer nekomcp_device_trust_tok_999",
                "X-Device-Proof": signed_proof,
                "X-Forwarded-For": "203.0.113.10",
                "User-Agent": "LegitClient/1.0",
            },
        )
        assert r_after_revoke.status_code == 403
