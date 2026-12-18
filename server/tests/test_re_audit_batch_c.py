"""Regression tests for Re-Audit Batch C: OAuth atomic store, trusted proxy host, Admin Host/Origin, and browser cleanup."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from nekopilot.admin_api import create_admin_app
from nekopilot.config import AppConfig, AuthConfig, OAuthConfig, ServerConfig
from nekopilot.modules.browser import _ACTIVE_BROWSER_MANAGERS, shutdown_managed_browsers
from nekopilot.runtime import RuntimeState
from nekopilot.security.oauth import OAuthManager, get_public_base_url


def test_c1_oauth_store_atomic_write_and_untrusted_forwarded_host_ignored(tmp_path: Path) -> None:
    store_path = tmp_path / "oauth_store.json"
    cfg = AppConfig(
        server=ServerConfig(cache_dir=str(tmp_path / ".cache")),
        auth=AuthConfig(
            oauth=OAuthConfig(
                enabled=True,
                allow_dynamic_registration=True,
                store_path=str(store_path),
            )
        ),
        base_dir=tmp_path,
    )
    mgr = OAuthManager(cfg)
    cli = mgr.register_dynamic_client(
        {
            "client_name": "atomic-store-test",
            "redirect_uris": ["https://client.example/cb"],
            "token_endpoint_auth_method": "none",
        }
    )
    assert cli.client_id
    assert store_path.exists()
    assert not store_path.with_suffix(".json.tmp").exists()

    # Untrusted direct public peer MUST NOT spoof X-Forwarded-Host
    untrusted_req = SimpleNamespace(
        client=SimpleNamespace(host="203.0.113.99"),
        headers={
            "x-forwarded-host": "evil.spoofed.example",
            "x-forwarded-proto": "https",
            "host": "127.0.0.1:8765",
        },
        url=SimpleNamespace(scheme="http", netloc="127.0.0.1:8765"),
    )
    assert get_public_base_url(untrusted_req, cfg) == "http://127.0.0.1:8765"

    # Trusted loopback proxy peer (127.0.0.1) IS allowed to forward X-Forwarded-Host
    trusted_req = SimpleNamespace(
        client=SimpleNamespace(host="127.0.0.1"),
        headers={
            "x-forwarded-host": "mcp.tunnel.example",
            "x-forwarded-proto": "https",
            "host": "127.0.0.1:8765",
        },
        url=SimpleNamespace(scheme="http", netloc="127.0.0.1:8765"),
    )
    assert get_public_base_url(trusted_req, cfg) == "https://mcp.tunnel.example"


@pytest.mark.asyncio
async def test_c2_admin_plane_rejects_non_loopback_host_and_origin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NEKOPILOT_ADMIN_SECRET", "batch-c-admin-sec")
    cfg = AppConfig(
        server=ServerConfig(
            cache_dir=str(tmp_path / ".cache"),
            audit_log_path=str(tmp_path / "audit.jsonl"),
        ),
        base_dir=tmp_path,
    )
    rt = RuntimeState(cfg)
    admin_app = create_admin_app(rt)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=admin_app),
        base_url="http://127.0.0.1:8766",
    ) as client:
        # Legitimate loopback request succeeds
        r_ok = await client.get(
            "/admin/health",
            headers={"X-Admin-Secret": "batch-c-admin-sec", "Host": "127.0.0.1:8766"},
        )
        assert r_ok.status_code == 200

        # Wails desktop origin succeeds
        r_wails = await client.get(
            "/admin/health",
            headers={
                "X-Admin-Secret": "batch-c-admin-sec",
                "Host": "127.0.0.1:8766",
                "Origin": "wails://wails.localhost",
            },
        )
        assert r_wails.status_code == 200

        # DNS-rebinding external Host blocked (403)
        r_host = await client.get(
            "/admin/health",
            headers={"X-Admin-Secret": "batch-c-admin-sec", "Host": "evil.rebind.example:8766"},
        )
        assert r_host.status_code == 403
        assert r_host.json()["error"] == "ADMIN_HOST_FORBIDDEN"

        # External browser Origin blocked (403)
        r_orig = await client.get(
            "/admin/health",
            headers={
                "X-Admin-Secret": "batch-c-admin-sec",
                "Host": "127.0.0.1:8766",
                "Origin": "https://attacker.example",
            },
        )
        assert r_orig.status_code == 403
        assert r_orig.json()["error"] == "ADMIN_ORIGIN_FORBIDDEN"


@pytest.mark.asyncio
async def test_c3_shutdown_managed_browsers_closes_all_registered() -> None:
    closed = {"count": 0}

    class _FakeBrowserMgr:
        async def close(self) -> None:
            closed["count"] += 1

    fake = _FakeBrowserMgr()
    _ACTIVE_BROWSER_MANAGERS.add(fake)  # type: ignore[arg-type]
    await shutdown_managed_browsers()
    assert closed["count"] == 1
    assert fake not in _ACTIVE_BROWSER_MANAGERS
