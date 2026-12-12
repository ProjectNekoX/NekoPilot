"""Security tests for PathGuard: traversal, symlink escape, UNC, ADS, deny_globs."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from local_pc_mcp.config import AppConfig, FilesystemModuleConfig, ModulesConfig
from local_pc_mcp.security.path_guard import PathGuard, SandboxViolationError


def _make_guard(workspace: Path) -> PathGuard:
    cfg = AppConfig(
        modules=ModulesConfig(
            filesystem=FilesystemModuleConfig(
                enabled=True,
                allowed_roots={"workspace": str(workspace)},
            )
        )
    )
    return PathGuard(cfg)


def test_valid_logical_and_relative_paths(tmp_path: Path) -> None:
    ws = tmp_path / "sandbox"
    ws.mkdir()
    f = ws / "hello.txt"
    f.write_text("hi", encoding="utf-8")

    guard = _make_guard(ws)
    alias, resolved = guard.resolve_and_validate("workspace/hello.txt")
    assert alias == "workspace"
    assert resolved == f.resolve()
    assert guard.format_sandbox_path(alias, resolved) == "workspace/hello.txt"

    alias2, resolved2 = guard.resolve_and_validate("hello.txt")
    assert alias2 == "workspace"
    assert resolved2 == f.resolve()


def test_blocks_parent_traversal(tmp_path: Path) -> None:
    ws = tmp_path / "sandbox"
    ws.mkdir()
    secret = tmp_path / "outside.txt"
    secret.write_text("secret", encoding="utf-8")

    guard = _make_guard(ws)
    with pytest.raises(SandboxViolationError) as exc:
        guard.resolve_and_validate("workspace/../outside.txt")
    assert exc.value.code == "PATH_OUTSIDE_SANDBOX"

    with pytest.raises(SandboxViolationError) as exc2:
        guard.resolve_and_validate(str(secret))
    assert exc2.value.code == "PATH_OUTSIDE_SANDBOX"


def test_blocks_unc_device_ads_and_null_byte(tmp_path: Path) -> None:
    ws = tmp_path / "sandbox"
    ws.mkdir()
    guard = _make_guard(ws)

    for bad in (r"\\127.0.0.1\c$\Windows", r"\\.\PhysicalDrive0", "//server/share/a"):
        with pytest.raises(SandboxViolationError) as exc:
            guard.resolve_and_validate(bad)
        assert exc.value.code == "UNC_OR_DEVICE_PATH_BLOCKED"

    with pytest.raises(SandboxViolationError) as exc_ads:
        guard.resolve_and_validate("workspace/note.txt:hidden_stream")
    assert exc_ads.value.code == "ADS_PATH_BLOCKED"

    with pytest.raises(SandboxViolationError) as exc_null:
        guard.resolve_and_validate("workspace/a\x00.txt")
    assert exc_null.value.code == "INVALID_PATH"


def test_blocks_sensitive_deny_globs(tmp_path: Path) -> None:
    ws = tmp_path / "sandbox"
    ws.mkdir()
    guard = _make_guard(ws)

    for sensitive in ("workspace/.env", "workspace/sub/.env.local", "workspace/certs/server.key"):
        with pytest.raises(SandboxViolationError) as exc:
            guard.resolve_and_validate(sensitive)
        assert exc.value.code == "SENSITIVE_FILE_BLOCKED"


def test_blocks_root_deletion(tmp_path: Path) -> None:
    ws = tmp_path / "sandbox"
    ws.mkdir()
    guard = _make_guard(ws)

    with pytest.raises(SandboxViolationError) as exc:
        guard.resolve_and_validate("workspace", allow_root=False)
    assert exc.value.code == "ROOT_OPERATION_FORBIDDEN"


def test_blocks_symlink_escape(tmp_path: Path) -> None:
    ws = tmp_path / "sandbox"
    ws.mkdir()
    outside = tmp_path / "outside_dir"
    outside.mkdir()
    (outside / "secret.txt").write_text("top-secret", encoding="utf-8")

    link = ws / "escape_link"
    try:
        os.symlink(outside, link, target_is_directory=True)
    except OSError:
        pytest.skip("Symlink creation requires elevated privileges / Developer Mode on Windows")

    guard = _make_guard(ws)
    with pytest.raises(SandboxViolationError) as exc:
        guard.resolve_and_validate("workspace/escape_link/secret.txt")
    assert exc.value.code == "PATH_OUTSIDE_SANDBOX"
