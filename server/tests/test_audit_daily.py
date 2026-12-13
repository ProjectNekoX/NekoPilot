"""Tests for daily-rotated audit log files and Admin API date-based queries."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from local_pc_mcp.admin_api import create_admin_app
from local_pc_mcp.config import (
    AppConfig,
    FilesystemModuleConfig,
    ModulesConfig,
    ServerConfig,
)
from local_pc_mcp.runtime import RuntimeState
from local_pc_mcp.security.audit import AuditLogger


def test_audit_logger_daily_rotation_and_legacy_compat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base_path = tmp_path / "audit.jsonl"
    # Pre-seed a legacy single-file log to confirm backward compatibility
    legacy_ev = {
        "id": "legacy000001",
        "timestamp": "2026-12-01T08:00:00+00:00",
        "client_id": "legacy-client",
        "module": "filesystem",
        "tool": "fs_read_file",
        "args": {},
        "decision": "ALLOW",
        "status": "OK",
        "duration_ms": 1.0,
        "message": "from legacy log",
    }
    base_path.write_text(json.dumps(legacy_ev) + "\n", encoding="utf-8")

    fake_day = {"val": "2026-12-12"}
    monkeypatch.setattr(AuditLogger, "today_str", staticmethod(lambda: fake_day["val"]))

    audit = AuditLogger(base_path)
    audit.record_sync(
        client_id="c1",
        module="filesystem",
        tool="fs_read_file",
        args={"path": "a.txt"},
        decision="ALLOW",
        status="OK",
        duration_ms=2.5,
    )
    day1_file = tmp_path / "audit-2026-12-12.jsonl"
    assert day1_file.exists()
    assert len(audit.recent(limit=50)) == 1

    # Roll over to the next day: new events go to audit-2026-12-13.jsonl and memory buffer resets
    fake_day["val"] = "2026-12-13"
    audit.record_sync(
        client_id="c2",
        module="terminal",
        tool="term_exec",
        args={"command_id": "git_readonly"},
        decision="ALLOW",
        status="OK",
        duration_ms=5.1,
    )
    audit.record_sync(
        client_id="c2",
        module="security",
        tool="http_gate",
        args={},
        decision="DENY",
        status="FORBIDDEN",
        duration_ms=0.2,
    )
    day2_file = tmp_path / "audit-2026-12-13.jsonl"
    assert day2_file.exists()

    # Default recent() returns today's events only
    today_evs = audit.recent(limit=50)
    assert len(today_evs) == 2
    assert [e["tool"] for e in today_evs] == ["term_exec", "http_gate"]

    # Historical date query returns day 1 cleanly
    hist_evs = audit.recent(limit=50, date="2026-12-12")
    assert len(hist_evs) == 1
    assert hist_evs[0]["tool"] == "fs_read_file"

    # Legacy archive query works
    legacy_evs = audit.recent(limit=50, date="legacy")
    assert len(legacy_evs) == 1
    assert legacy_evs[0]["id"] == "legacy000001"

    # Invalid date raises ValueError
    with pytest.raises(ValueError):
        audit.recent(date="../../etc/passwd")

    # list_dates() orders newest daily first, with legacy archive at the end
    dates = audit.list_dates()
    assert [d["date"] for d in dates] == ["2026-12-13", "2026-12-12", "legacy"]
    assert dates[0]["is_today"] is True and dates[0]["count"] == 2
    assert dates[1]["is_today"] is False and dates[1]["count"] == 1
    assert dates[2]["is_legacy"] is True and dates[2]["count"] == 1


@pytest.mark.asyncio
async def test_admin_api_audit_dates_and_date_filter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOCAL_PC_MCP_ADMIN_SECRET", "audit-admin-sec")
    fake_day = {"val": "2026-12-12"}
    monkeypatch.setattr(AuditLogger, "today_str", staticmethod(lambda: fake_day["val"]))

    ws = tmp_path / "sandbox"
    ws.mkdir()
    cfg = AppConfig(
        server=ServerConfig(
            audit_log_path=str(tmp_path / "logs" / "audit.jsonl"),
            cache_dir=str(tmp_path / ".cache"),
        ),
        modules=ModulesConfig(
            filesystem=FilesystemModuleConfig(enabled=True, allowed_roots={"workspace": str(ws)}),
        ),
        base_dir=tmp_path,
    )
    runtime = RuntimeState(cfg)
    runtime.audit.record_sync(
        client_id="c1",
        module="filesystem",
        tool="fs_list_dir",
        args={},
        decision="ALLOW",
        status="OK",
        duration_ms=1.0,
    )
    fake_day["val"] = "2026-12-13"
    runtime.audit.record_sync(
        client_id="c2",
        module="system",
        tool="sys_get_status",
        args={},
        decision="ALLOW",
        status="OK",
        duration_ms=2.0,
    )

    admin_app = create_admin_app(runtime)
    headers = {"X-Admin-Secret": "audit-admin-sec"}
    admin_base = "http" + "://127.0.0.1:18866"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=admin_app),
        base_url=admin_base,
    ) as client:
        r_dates = await client.get("/admin/audit/dates", headers=headers)
        assert r_dates.status_code == 200
        d_body = r_dates.json()
        assert d_body["today"] == "2026-12-13"
        assert [x["date"] for x in d_body["dates"]] == ["2026-12-13", "2026-12-12"]

        r_today = await client.get("/admin/audit/recent?limit=50", headers=headers)
        assert r_today.status_code == 200
        assert [e["tool"] for e in r_today.json()["events"]] == ["sys_get_status"]

        r_prev = await client.get("/admin/audit/recent?date=2026-12-12&limit=50", headers=headers)
        assert r_prev.status_code == 200
        assert [e["tool"] for e in r_prev.json()["events"]] == ["fs_list_dir"]

        r_bad = await client.get("/admin/audit/recent?date=not-a-date", headers=headers)
        assert r_bad.status_code == 400
