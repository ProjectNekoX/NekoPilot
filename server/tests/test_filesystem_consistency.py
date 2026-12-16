"""Tests for atomic fs_edit_file and unified soft-delete across strict and Turbo modes."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from nekopilot.config import (
    AppConfig,
    FilesystemModuleConfig,
    ModulesConfig,
    ServerConfig,
)
from nekopilot.modules import filesystem as fs_mod
from nekopilot.runtime import RuntimeState
from nekopilot.server import build_mcp_server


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


@pytest.mark.asyncio
async def test_fs_write_file_exclusive_creation_prevents_overwrite_false_race(
    tmp_path: Path,
) -> None:
    _, mcp, ws = _make_fs_server(tmp_path, turbo=False)
    res = await mcp.call_tool(
        "fs_write_file",
        {"path": "workspace/unique.txt", "content": "first", "overwrite": False},
    )
    assert "bytes_written" in str(res)
    assert (ws / "unique.txt").read_text(encoding="utf-8") == "first"

    with pytest.raises(Exception) as exc:
        await mcp.call_tool(
            "fs_write_file",
            {"path": "workspace/unique.txt", "content": "second", "overwrite": False},
        )
    assert "already exists" in str(exc.value)
    assert (ws / "unique.txt").read_text(encoding="utf-8") == "first"


@pytest.mark.asyncio
async def test_fs_read_file_verifies_opened_handle_stays_in_sandbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, mcp, ws = _make_fs_server(tmp_path, turbo=False)
    target = ws / "note.txt"
    target.write_text("safe content", encoding="utf-8")
    outside = tmp_path / "escaped.txt"
    outside.write_text("secret", encoding="utf-8")

    # Simulate TOCTOU symlink/mount swap where the opened OS handle resolves outside sandbox
    monkeypatch.setattr(fs_mod, "_final_path_from_fd", lambda fd, fallback: outside)
    with pytest.raises(Exception) as exc:
        await mcp.call_tool("fs_read_file", {"path": "workspace/note.txt"})
    assert "PATH_OUTSIDE_SANDBOX" in str(exc.value)


@pytest.mark.asyncio
async def test_fs_edit_file_aborts_on_external_concurrent_modification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, mcp, ws = _make_fs_server(tmp_path, turbo=False)
    target = ws / "race.txt"
    target.write_text("alpha\nbeta\n", encoding="utf-8")

    real_read = fs_mod._safe_read_bytes_from_handle

    def _tamper_after_read(path: Path, guard, max_bytes: int, *, display_path: str = ""):
        raw, st = real_read(path, guard, max_bytes, display_path=display_path)
        # Simulate another process modifying the file between read and atomic replace
        path.write_text("external update\nalpha\nbeta\n", encoding="utf-8")
        return raw, st

    monkeypatch.setattr(fs_mod, "_safe_read_bytes_from_handle", _tamper_after_read)
    with pytest.raises(Exception) as exc:
        await mcp.call_tool(
            "fs_edit_file",
            {"path": "workspace/race.txt", "old_text": "alpha", "new_text": "ALPHA"},
        )
    assert "CONCURRENT_MODIFICATION" in str(exc.value)
    # External writer's content must NOT be clobbered
    assert target.read_text(encoding="utf-8") == "external update\nalpha\nbeta\n"
