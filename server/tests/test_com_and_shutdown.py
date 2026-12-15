"""Regression tests for unified COM MTA threading (4.2) and graceful SSE shutdown (4.3)."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import subprocess
import sys
import time

import httpx
import pytest

from nekopilot.admin_api import create_admin_app
from nekopilot.config import AppConfig, ModulesConfig, ServerConfig
from nekopilot.modules import gui_com
from nekopilot.runtime import RuntimeState


def test_com_mta_scope_initializes_and_releases_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, int | None]] = []

    class _FakeOle32:
        def CoInitializeEx(self, reserved, flags):
            calls.append(("init", int(flags)))
            return 0  # S_OK

        def CoUninitialize(self):
            calls.append(("uninit", None))

    monkeypatch.setattr(gui_com, "_get_ole32", lambda: _FakeOle32())
    monkeypatch.setattr(gui_com.os, "name", "nt")

    with gui_com.com_mta_scope() as mode:
        assert mode == gui_com.COINIT_MULTITHREADED
    assert calls == [("init", gui_com.COINIT_MULTITHREADED), ("uninit", None)]


def test_com_mta_scope_reuses_external_sta_without_uninit(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, int | None]] = []

    class _FakeStaOle32:
        def CoInitializeEx(self, reserved, flags):
            calls.append(("init", int(flags)))
            return gui_com._RPC_E_CHANGED_MODE

        def CoUninitialize(self):
            calls.append(("uninit", None))

    monkeypatch.setattr(gui_com, "_get_ole32", lambda: _FakeStaOle32())
    monkeypatch.setattr(gui_com.os, "name", "nt")

    with gui_com.com_mta_scope() as mode:
        assert mode == gui_com.COINIT_APARTMENTTHREADED
    assert calls == [("init", gui_com.COINIT_MULTITHREADED)]


@pytest.mark.skipif(os.name != "nt", reason="Windows COM/UIA check")
def test_gui_com_no_sta_revert_warning_in_fresh_process() -> None:
    """Running gui_tray -> gui_input -> pywinauto UIA across worker threads must emit ZERO STA revert warnings."""
    script = """
import warnings
from concurrent.futures import ThreadPoolExecutor

warnings.simplefilter("error", UserWarning)

from nekopilot.modules.gui_com import com_mta_scope
from nekopilot.modules.gui_tray import list_tray_icons
from nekopilot.modules.gui_input import _uia_input_scope

def worker_tray():
    icons = list_tray_icons(include_taskbar_apps=False)
    return len(icons)

def worker_input():
    with _uia_input_scope() as bundle:
        assert bundle is not None
        return True

def worker_pywinauto():
    with com_mta_scope():
        from pywinauto import Desktop
        assert Desktop is not None
        return True

with ThreadPoolExecutor(max_workers=1) as pool:
    pool.submit(worker_tray).result()
    pool.submit(worker_input).result()
    pool.submit(worker_pywinauto).result()
    pool.submit(worker_tray).result()

print("COM_MTA_ZERO_WARNING_OK")
"""
    proc = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=25,
    )
    assert proc.returncode == 0, f"Unexpected warning/failure:\nstdout={proc.stdout}\nstderr={proc.stderr}"
    assert "COM_MTA_ZERO_WARNING_OK" in proc.stdout
    assert "Revert to STA COM threading mode" not in proc.stderr


@pytest.mark.asyncio
async def test_admin_audit_stream_closes_promptly_on_shutdown_signal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An active /admin/audit/stream SSE client must exit immediately on runtime.notify_shutting_down()."""
    monkeypatch.setenv("NEKOPILOT_ADMIN_SECRET", "test-admin-secret-43")
    cfg = AppConfig(
        server=ServerConfig(
            audit_log_path=str(tmp_path / "audit.jsonl"),
            cache_dir=str(tmp_path / ".cache"),
        ),
        modules=ModulesConfig(),
        base_dir=tmp_path,
    )
    runtime = RuntimeState(cfg)
    admin_app = create_admin_app(runtime)

    async def _trigger_shutdown_soon() -> None:
        await asyncio.sleep(0.15)
        runtime.notify_shutting_down()

    started = time.monotonic()
    chunks: list[str] = []
    trigger_task = asyncio.create_task(_trigger_shutdown_soon())
    try:
        transport = httpx.ASGITransport(app=admin_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            async with client.stream(
                "GET",
                "/admin/audit/stream",
                headers={"X-Admin-Secret": "test-admin-secret-43"},
                timeout=3.0,
            ) as resp:
                assert resp.status_code == 200
                async for line in resp.aiter_lines():
                    if line:
                        chunks.append(line)
    finally:
        await trigger_task

    elapsed = time.monotonic() - started
    assert elapsed < 1.5, f"SSE stream took too long to close on shutdown: {elapsed:.2f}s"
    assert any(line.startswith("event: health") for line in chunks)
    assert runtime.is_shutting_down is True
    assert len(runtime._shutdown_waiters) == 0


def test_oauth_authorize_page_renders_browser_module_card() -> None:
    from nekopilot.security.oauth import ALL_MODULES, _render_consent_html

    assert "browser" in ALL_MODULES
    html_out = _render_consent_html(
        client_id="nekopilot-client",
        client_name="ChatGPT",
        redirect_uri="https://chatgpt.com/connector/oauth/demo",
        state="st123",
        scope="mcp",
        code_challenge="ch123",
        code_challenge_method="S256",
        enabled_modules=["filesystem", "terminal", "gui", "system", "browser"],
        turbo_mode=True,
    )
    assert "浏览器操控" in html_out
    assert "托管 Edge/Chrome 与任意网页自动化" in html_out
    assert "grid-column: 1 / -1" in html_out
    assert ">browser<" not in html_out
    assert '<circle cx="12" cy="12" r="10"/>' in html_out
