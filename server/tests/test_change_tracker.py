"""Tests for file change tracking, unified diff generation, one-click rollback, and trash restore."""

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
from local_pc_mcp.server import build_mcp_server


def _build_change_stack(tmp_path: Path):
    ws = tmp_path / "sandbox"
    ws.mkdir(exist_ok=True)
    cfg = AppConfig(
        server=ServerConfig(
            turbo_mode=False,
            audit_log_path=str(tmp_path / "audit.jsonl"),
            cache_dir=str(tmp_path / ".cache"),
        ),
        modules=ModulesConfig(
            filesystem=FilesystemModuleConfig(
                enabled=True,
                allowed_roots={"workspace": str(ws)},
                soft_delete=True,
            )
        ),
        base_dir=tmp_path,
    )
    runtime = RuntimeState(cfg)
    mcp = build_mcp_server(runtime)
    admin_app = create_admin_app(runtime)
    return runtime, mcp, admin_app, ws


@pytest.mark.asyncio
async def test_file_changes_diff_rollback_and_trash_restore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOCAL_PC_MCP_ADMIN_SECRET", "chg-admin-sec")
    runtime, mcp, admin_app, ws = _build_change_stack(tmp_path)
    headers = {"X-Admin-Secret": "chg-admin-sec"}
    base_url = "http" + "://127.0.0.1:18866"

    # 1. Create file -> Edit file -> Move file -> Soft-delete file
    await mcp.call_tool(
        "fs_write_file",
        {"path": "workspace/demo.txt", "content": "alpha\nbeta\ngamma\n", "overwrite": True},
    )
    await mcp.call_tool(
        "fs_edit_file",
        {"path": "workspace/demo.txt", "old_text": "beta", "new_text": "BETA_UPDATED\nextra"},
    )
    assert (ws / "demo.txt").read_text(encoding="utf-8") == "alpha\nBETA_UPDATED\nextra\ngamma\n"

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=admin_app),
        base_url=base_url,
    ) as admin:
        # 2. Recent changes list newest-first
        r_list = await admin.get("/admin/changes/recent", headers=headers)
        assert r_list.status_code == 200
        changes = r_list.json()["changes"]
        assert len(changes) == 2
        edit_rec, create_rec = changes[0], changes[1]
        assert edit_rec["tool"] == "fs_edit_file"
        assert edit_rec["action"] == "modify"
        assert edit_rec["lines_added"] == 2
        assert edit_rec["lines_removed"] == 1
        assert create_rec["tool"] == "fs_write_file"
        assert create_rec["action"] == "create"

        # 3. Inspect structured Diff for the edit record & verify review / unreview flow
        assert edit_rec["reviewed"] is False
        assert create_rec["reviewed"] is False

        r_rev = await admin.post(
            "/admin/changes/review",
            headers=headers,
            json={"id": create_rec["id"], "reviewed": True},
        )
        assert r_rev.status_code == 200
        assert r_rev.json()["reviewed"] is True
        assert r_rev.json()["record"]["reviewed"] is True
        assert r_rev.json()["record"]["reviewed_at"]

        r_unrev = await admin.post(
            "/admin/changes/review",
            headers=headers,
            json={"id": create_rec["id"], "reviewed": False},
        )
        assert r_unrev.status_code == 200
        assert r_unrev.json()["reviewed"] is False
        assert r_unrev.json()["record"]["reviewed_at"] == ""

        r_rev_all = await admin.post(
            "/admin/changes/review-all",
            headers=headers,
            json={},
        )
        assert r_rev_all.status_code == 200
        assert r_rev_all.json()["reviewed_count"] == 2

        r_diff = await admin.get(f"/admin/changes/diff?id={edit_rec['id']}", headers=headers)
        assert r_diff.status_code == 200
        diff_body = r_diff.json()
        assert diff_body["reviewed"] is True
        line_types = [l["type"] for l in diff_body["lines"]]
        assert "del" in line_types
        assert "add" in line_types
        assert any(l["type"] == "del" and l["text"] == "beta" for l in diff_body["lines"])
        assert any(l["type"] == "add" and l["text"] == "BETA_UPDATED" for l in diff_body["lines"])

        # 4. Rollback edit restores original content cleanly
        r_rb = await admin.post(
            "/admin/changes/rollback",
            headers=headers,
            json={"id": edit_rec["id"]},
        )
        assert r_rb.status_code == 200
        assert r_rb.json()["rolled_back"] is True
        assert (ws / "demo.txt").read_text(encoding="utf-8") == "alpha\nbeta\ngamma\n"

        # Rolled-back change cannot be marked reviewed (409)
        r_rev_rb = await admin.post(
            "/admin/changes/review",
            headers=headers,
            json={"id": edit_rec["id"], "reviewed": True},
        )
        assert r_rev_rb.status_code == 409

        # Duplicate rollback rejected with 409
        r_rb_dup = await admin.post(
            "/admin/changes/rollback",
            headers=headers,
            json={"id": edit_rec["id"]},
        )
        assert r_rb_dup.status_code == 409

        # 5. Soft delete -> appears in trash list -> restore from trash brings it back
        await mcp.call_tool("fs_delete_file", {"path": "workspace/demo.txt"})
        assert not (ws / "demo.txt").exists()

        r_trash = await admin.get("/admin/trash/list", headers=headers)
        assert r_trash.status_code == 200
        trash_items = r_trash.json()["items"]
        assert len(trash_items) == 1
        item = trash_items[0]
        assert item["can_restore"] is True
        assert Path(item["original_path"]).resolve() == (ws / "demo.txt").resolve()

        r_restore = await admin.post(
            "/admin/trash/restore",
            headers=headers,
            json={"trash_path": item["trash_path"]},
        )
        assert r_restore.status_code == 200
        assert r_restore.json()["restored"] is True
        assert (ws / "demo.txt").read_text(encoding="utf-8") == "alpha\nbeta\ngamma\n"

        # 6. Path traversal outside trash is blocked (403)
        r_bad = await admin.post(
            "/admin/trash/restore",
            headers=headers,
            json={"trash_path": str(ws / "demo.txt")},
        )
        assert r_bad.status_code == 403

        r_bad_del = await admin.post(
            "/admin/trash/delete",
            headers=headers,
            json={"trash_path": str(ws / "demo.txt")},
        )
        assert r_bad_del.status_code == 403

        # 7. Permanent single-item delete and empty-trash endpoints
        await mcp.call_tool(
            "fs_write_file",
            {"path": "workspace/sub/a.txt", "content": "hello world", "overwrite": True},
        )
        await mcp.call_tool(
            "fs_write_file",
            {"path": "workspace/b.txt", "content": "1234567890", "overwrite": True},
        )
        await mcp.call_tool("fs_delete_file", {"path": "workspace/sub"})
        await mcp.call_tool("fs_delete_file", {"path": "workspace/b.txt"})

        r_trash2 = await admin.get("/admin/trash/list", headers=headers)
        assert r_trash2.status_code == 200
        items2 = r_trash2.json()["items"]
        assert len(items2) == 2
        # Directory trash entry reports accurate recursive size
        dir_item = next(i for i in items2 if i["is_dir"])
        file_item = next(i for i in items2 if not i["is_dir"])
        assert dir_item["size_bytes"] >= len("hello world")

        r_del_one = await admin.post(
            "/admin/trash/delete",
            headers=headers,
            json={"trash_path": file_item["trash_path"]},
        )
        assert r_del_one.status_code == 200
        assert r_del_one.json()["deleted"] is True
        assert r_del_one.json()["freed_bytes"] >= len("1234567890")
        assert not Path(file_item["trash_path"]).exists()

        r_empty = await admin.post("/admin/trash/empty", headers=headers)
        assert r_empty.status_code == 200
        empty_body = r_empty.json()
        assert empty_body["emptied"] is True
        assert empty_body["removed_items"] == 1
        assert empty_body["freed_bytes"] >= len("hello world")
        assert empty_body["skipped_items"] == 0

        r_trash_after = await admin.get("/admin/trash/list", headers=headers)
        assert r_trash_after.status_code == 200
        assert r_trash_after.json()["items"] == []
