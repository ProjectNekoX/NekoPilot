"""Tests for atomic fs_edit_file and unified soft-delete across strict and Turbo modes."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from local_pc_mcp.config import (
    AppConfig,
    FilesystemModuleConfig,
    ModulesConfig,
    ServerConfig,
)
from local_pc_mcp.modules import filesystem as fs_mod
from local_pc_mcp.runtime import RuntimeState
from local_pc_mcp.server import build_mcp_server


def _make_fs_server(tmp_path: Path, *, turbo: bool, soft_delete: bool = True):
    ws = tmp_path / "sandbox"
    ws.mkdir(exist_ok=True)
    cfg = AppConfig(
        server=ServerConfig(
            turbo_mode=turbo,
            audit_log_path=str(tmp_path / "audit.jsonl"),
            cache_dir=str(tmp_path / ".cache"),
        ),
        modules=ModulesConfig(
            filesystem=FilesystemModuleConfig(
                enabled=True,
                allowed_roots={"workspace": str(ws)},
                soft_delete=soft_delete,
            )
        ),
        base_dir=tmp_path,
    )
    runtime = RuntimeState(cfg)
    mcp = build_mcp_server(runtime)
    return runtime, mcp, ws


@pytest.mark.asyncio
async def test_fs_edit_file_atomic_write_and_rollback_on_replace_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, mcp, ws = _make_fs_server(tmp_path, turbo=False)
    target = ws / "app.txt"
    target.write_text("hello world\nsecond line\n", encoding="utf-8")

    # Simulate failure during os.replace: original file must remain untouched and temp file cleaned up
    real_replace = os.replace

    def _boom(src: str, dst: Path) -> None:
        raise OSError("simulated disk error during replace")

    monkeypatch.setattr(fs_mod.os, "replace", _boom)
    with pytest.raises(Exception):
        await mcp.call_tool(
            "fs_edit_file",
            {"path": "workspace/app.txt", "old_text": "hello", "new_text": "bye"},
        )

    assert target.read_text(encoding="utf-8") == "hello world\nsecond line\n"
    leftover_tmps = list(ws.glob(".mcp_tmp_*"))
    assert leftover_tmps == []

    # Restore os.replace and verify normal atomic edit succeeds
    monkeypatch.setattr(fs_mod.os, "replace", real_replace)
    res = await mcp.call_tool(
        "fs_edit_file",
        {"path": "workspace/app.txt", "old_text": "hello", "new_text": "hi"},
    )
    assert "hi world" in target.read_text(encoding="utf-8")
    assert "replacements" in str(res)


@pytest.mark.asyncio
async def test_fs_delete_file_unified_soft_delete_in_turbo_mode(tmp_path: Path) -> None:
    _, mcp, _ = _make_fs_server(tmp_path, turbo=True, soft_delete=True)
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    outside_file = outside_dir / "important.txt"
    outside_file.write_text("keep me recoverable", encoding="utf-8")

    res = await mcp.call_tool("fs_delete_file", {"path": str(outside_file)})
    payload = json.loads(res.content[0].text)
    assert payload["soft_deleted"] is True
    assert not outside_file.exists()

    trash_path = Path(payload["trash_path"])
    assert trash_path.exists()
    assert trash_path.read_text(encoding="utf-8") == "keep me recoverable"

    meta_path = trash_path.parent / f"{trash_path.name}.meta.json"
    assert meta_path.exists()
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert Path(meta["original_path"]).resolve() == outside_file.resolve()


@pytest.mark.asyncio
async def test_fs_delete_file_hard_delete_when_soft_delete_disabled(tmp_path: Path) -> None:
    _, mcp, _ = _make_fs_server(tmp_path, turbo=True, soft_delete=False)
    outside_dir = tmp_path / "outside_hard"
    outside_dir.mkdir()
    outside_file = outside_dir / "temp.txt"
    outside_file.write_text("ephemeral", encoding="utf-8")

    res = await mcp.call_tool("fs_delete_file", {"path": str(outside_file)})
    payload = json.loads(res.content[0].text)
    assert payload["soft_deleted"] is False
    assert not outside_file.exists()
    assert not (tmp_path / ".cache" / "trash").exists()
