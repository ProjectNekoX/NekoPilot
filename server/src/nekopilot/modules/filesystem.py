"""Strictly sandboxed Filesystem MCP module."""

from __future__ import annotations

import contextlib
import ctypes
import fnmatch
import hashlib
import io
import json
import os
import re
import shutil
import stat
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver import Image
from mcp.types import ImageContent, TextContent, ToolAnnotations

from nekopilot.modules.base import guarded_tool
from nekopilot.modules.image_utils import (
    SUPPORTED_IMAGE_EXTS,
    copy_pil_image_to_clipboard,
    encode_pil_image,
    run_winrt_ocr,
)
from nekopilot.runtime import RuntimeState
from nekopilot.security.auth import get_current_principal
from nekopilot.security.gui_guard import require_desktop_unlocked
from nekopilot.security.path_guard import PathGuard, SandboxViolationError

_PATH_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.Lock] = {}
_MAX_PATH_LOCK_ENTRIES = 2048


def _path_lock_key(target: Path) -> str:
    return os.path.normcase(str(target.resolve(strict=False)))


@contextlib.contextmanager
def _acquire_path_locks(*targets: Path) -> Iterator[None]:
    """Acquire per-path locks in deterministic sorted order to prevent TOCTOU races & deadlocks."""
    keys = sorted({_path_lock_key(t) for t in targets})
    locks: list[threading.Lock] = []
    with _PATH_LOCKS_GUARD:
        if len(_PATH_LOCKS) > _MAX_PATH_LOCK_ENTRIES:
            unlocked = [k for k, lk in _PATH_LOCKS.items() if not lk.locked()]
            for k in unlocked[: len(unlocked) // 2]:
                _PATH_LOCKS.pop(k, None)
        for key in keys:
            lk = _PATH_LOCKS.get(key)
            if lk is None:
                lk = threading.Lock()
                _PATH_LOCKS[key] = lk
            locks.append(lk)
    acquired: list[threading.Lock] = []
    try:
        for lk in locks:
            lk.acquire()
            acquired.append(lk)
        yield
    finally:
        for lk in reversed(acquired):
            lk.release()


def _final_path_from_fd(fd: int, fallback: Path) -> Path:
    """Resolve the canonical OS path directly from an already-opened file descriptor (anti-TOCTOU)."""
    if os.name == "nt":
        try:
            import msvcrt

            handle = msvcrt.get_osfhandle(fd)
            kernel32 = ctypes.windll.kernel32
            get_final = kernel32.GetFinalPathNameByHandleW
            get_final.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32]
            get_final.restype = ctypes.c_uint32

            buf_size = 512
            for _ in range(3):
                buf = ctypes.create_unicode_buffer(buf_size)
                length = get_final(ctypes.c_void_p(handle), buf, buf_size, 0)
                if length == 0:
                    break
                if length < buf_size:
                    raw = buf.value
                    if raw.startswith("\\\\?\\UNC\\"):
                        raw = "\\\\" + raw[8:]
                    elif raw.startswith("\\\\?\\"):
                        raw = raw[4:]
                    if raw:
                        return Path(raw)
                    break
                buf_size = length + 16
        except Exception:
            pass
    else:
        proc_fd = Path(f"/proc/self/fd/{fd}")
        if proc_fd.exists():
            try:
                return Path(os.path.realpath(proc_fd))
            except OSError:
                pass
    return Path(os.path.realpath(fallback))


def _is_windows_junction(target: Path) -> bool:
    if os.name != "nt":
        return False
    is_junc = getattr(target, "is_junction", None)
    if callable(is_junc):
        try:
            if is_junc():
                return True
        except OSError:
            pass
    try:
        st = os.lstat(str(target))
        attrs = int(getattr(st, "st_file_attributes", 0) or 0)
        # FILE_ATTRIBUTE_REPARSE_POINT (0x0400) on a directory indicates junction/mount point/symlink
        if (attrs & 0x0400) != 0 and stat.S_ISDIR(st.st_mode):
            return True
    except OSError:
        pass
    return False


def _reject_symlink_in_strict(target: Path, turbo: bool) -> None:
    if not turbo and (target.is_symlink() or _is_windows_junction(target)):
        raise SandboxViolationError(
            "SYMLINK_TARGET_BLOCKED",
            "Refusing destructive filesystem operation on a symbolic link or NTFS junction in strict sandbox mode.",
        )


def _safe_read_bytes_from_handle(
    target: Path,
    guard: PathGuard,
    max_bytes: int,
    *,
    display_path: str = "",
) -> tuple[bytes, os.stat_result]:
    """Open file once, verify OS handle stays inside sandbox & size limit, and read directly from fd."""
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(str(target), flags)
    except FileNotFoundError:
        raise FileNotFoundError(f"File not found: {display_path or target}") from None
    except PermissionError:
        if target.exists() and target.is_dir():
            raise FileNotFoundError(f"File not found: {display_path or target}") from None
        raise

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise FileNotFoundError(f"File not found: {display_path or target}")
        if st.st_size > max_bytes:
            raise SandboxViolationError(
                "FILE_TOO_LARGE",
                f"File size ({st.st_size} bytes) exceeds limit ({max_bytes} bytes).",
            )
        final_path = _final_path_from_fd(fd, target)
        guard.validate_resolved_path(final_path, allow_root=False)

        chunks: list[bytes] = []
        total = 0
        limit_plus_one = max_bytes + 1
        while total < limit_plus_one:
            chunk = os.read(fd, min(65536, limit_plus_one - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total > max_bytes:
            raise SandboxViolationError(
                "FILE_TOO_LARGE",
                f"File size exceeds limit ({max_bytes} bytes) while reading.",
            )
        return b"".join(chunks), st
    finally:
        os.close(fd)


def _exclusive_create_bytes(target: Path, data: bytes) -> None:
    """Create a new file exclusively via O_CREAT | O_EXCL to eliminate overwrite=False races."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(str(target), flags, 0o644)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
    except Exception:
        try:
            os.unlink(target)
        except OSError:
            pass
        raise


def _current_client_id() -> str:
    principal = get_current_principal()
    return principal.token_id if principal is not None else "local-stdio"


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    """Atomically write bytes to target via same-directory temp file + fsync + os.replace."""
    fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=".mcp_tmp_")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp_name, target)
    except Exception:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise


def register_filesystem_module(mcp: MCPServer, runtime: RuntimeState) -> None:
    cfg = runtime.config.modules.filesystem
    if not cfg.enabled:
        return

    guard = PathGuard(runtime.config)
    turbo = runtime.config.server.turbo_mode
    max_file_bytes = max(cfg.max_file_size_bytes, 20_000_000) if turbo else cfg.max_file_size_bytes
    disabled = set(cfg.disabled_tools)

    def _enabled(name: str) -> bool:
        return name not in disabled

    if _enabled("fs_list_dir"):

        @mcp.tool(
            name="fs_list_dir",
            description="List files and subdirectories inside an allowed sandbox workspace directory.",
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "filesystem", "fs_list_dir")
        def fs_list_dir(
            path: str = "workspace",
            max_depth: int = 2,
            include_hidden: bool = False,
        ) -> dict[str, Any]:
            alias, target = guard.resolve_and_validate(path, allow_root=True)
            if not target.exists():
                raise FileNotFoundError(f"Directory not found: {path}")
            if not target.is_dir():
                raise NotADirectoryError(f"Path is not a directory: {path}")

            depth_limit = max(1, min(max_depth, 5))
            entries: list[dict[str, Any]] = []
            max_entries = 300

            def _walk(curr: Path, depth: int) -> None:
                if depth > depth_limit or len(entries) >= max_entries:
                    return
                try:
                    children = sorted(curr.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
                except PermissionError:
                    return
                for child in children:
                    if len(entries) >= max_entries:
                        return
                    if not include_hidden and child.name.startswith("."):
                        continue
                    try:
                        c_alias, c_res = guard.resolve_and_validate(str(child), allow_root=True)
                    except SandboxViolationError:
                        continue
                    is_dir = c_res.is_dir()
                    size = 0 if is_dir else c_res.stat().st_size
                    entries.append(
                        {
                            "path": guard.format_sandbox_path(c_alias, c_res),
                            "name": c_res.name,
                            "type": "directory" if is_dir else "file",
                            "size_bytes": size,
                        }
                    )
                    if is_dir and depth < depth_limit:
                        _walk(c_res, depth + 1)

            _walk(target, 1)
            return {
                "root": guard.format_sandbox_path(alias, target),
                "count": len(entries),
                "truncated": len(entries) >= max_entries,
                "entries": entries,
            }

    if _enabled("fs_read_file"):

        @mcp.tool(
            name="fs_read_file",
            description="Read a UTF-8 text file inside the sandbox workspace by line range.",
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "filesystem", "fs_read_file")
        def fs_read_file(
            path: str,
            start_line: int = 1,
            end_line: int = 200,
            encoding: str = "utf-8",
        ) -> dict[str, Any]:
            alias, target = guard.resolve_and_validate(path, allow_root=False)
            raw, _ = _safe_read_bytes_from_handle(
                target, guard, max_file_bytes, display_path=path
            )
            if b"\x00" in raw[:4096]:
                raise SandboxViolationError("BINARY_FILE_BLOCKED", "Binary files cannot be read as text.")

            text = raw.decode(encoding, errors="replace")
            lines = text.splitlines()
            s = max(1, start_line)
            e = min(len(lines), max(s, end_line))
            sliced = lines[s - 1 : e]
            return {
                "path": guard.format_sandbox_path(alias, target),
                "total_lines": len(lines),
                "start_line": s,
                "end_line": e,
                "content": "\n".join(sliced),
            }

    if _enabled("fs_read_image"):

        @mcp.tool(
            name="fs_read_image",
            description=(
                "Read a local image file (.png/.jpg/.jpeg/.webp/.bmp/.gif/.tif/.tiff) inside the sandbox workspace "
                "(or anywhere in Turbo Mode) and return standard MCP ImageContent plus JSON metadata. "
                "Set include_ocr=true to attach local Windows OCR text with pixel coordinates, or "
                "copy_to_clipboard=true to copy the image bitmap to the Windows clipboard for direct Ctrl+V paste "
                "into Web AI chat hosts that strip binary ImageContent blocks."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "filesystem", "fs_read_image")
        def fs_read_image(
            path: str,
            format: Literal["jpeg", "png"] = "jpeg",
            quality: int = 75,
            max_width: int = 1280,
            include_ocr: bool = False,
            ocr_language: str = "",
            copy_to_clipboard: bool = False,
        ) -> list[ImageContent | TextContent]:
            alias, target = guard.resolve_and_validate(path, allow_root=False)
            if not target.exists() or not target.is_file():
                raise FileNotFoundError(f"Image file not found: {path}")

            ext = target.suffix.lower()
            if ext not in SUPPORTED_IMAGE_EXTS:
                raise SandboxViolationError(
                    "UNSUPPORTED_IMAGE_FORMAT",
                    f"Unsupported image extension '{ext or '(none)'}'.",
                )

            max_image_bytes = max(max_file_bytes, 30_000_000)
            img_raw, img_stat = _safe_read_bytes_from_handle(
                target, guard, max_image_bytes, display_path=path
            )
            size = img_stat.st_size

            if copy_to_clipboard and not (runtime.config.modules.gui.allow_clipboard or turbo):
                raise SandboxViolationError(
                    "CLIPBOARD_DISABLED",
                    "Clipboard access is disabled; enable allow_clipboard or Turbo Mode to copy images.",
                )
            if copy_to_clipboard:
                require_desktop_unlocked("clipboard image copy")

            from PIL import Image as PILImage  # type: ignore

            with PILImage.open(io.BytesIO(img_raw)) as opened:
                opened.load()
                pil_img = opened.copy()

            orig_w, orig_h = pil_img.width, pil_img.height
            raw, actual_fmt, out_w, out_h = encode_pil_image(pil_img, format, quality, max_width)
            img_content = Image(data=raw, format=actual_fmt).to_image_content()

            copied = False
            if copy_to_clipboard:
                copied = copy_pil_image_to_clipboard(pil_img)

            meta: dict[str, Any] = {
                "path": guard.format_sandbox_path(alias, target),
                "source_format": ext.lstrip("."),
                "source_bytes": size,
                "original_size": {"width": orig_w, "height": orig_h},
                "image_size": {"width": out_w, "height": out_h},
                "coord_scale": {
                    "x": round(orig_w / float(max(1, out_w)), 4),
                    "y": round(orig_h / float(max(1, out_h)), 4),
                },
                "format": actual_fmt,
                "bytes": len(raw),
            }
            if copy_to_clipboard:
                meta["copied_to_clipboard"] = copied
            if include_ocr:
                meta["ocr"] = run_winrt_ocr(str(target), scale_x=1.0, scale_y=1.0, language=ocr_language)

            return [img_content, TextContent(type="text", text=json.dumps(meta, ensure_ascii=False))]

    if _enabled("fs_search_files"):

        @mcp.tool(
            name="fs_search_files",
            description="Search filenames (glob) and/or text content (regex) inside the sandbox workspace.",
            annotations=ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "filesystem", "fs_search_files")
        def fs_search_files(
            root_path: str = "workspace",
            glob_pattern: str = "*",
            content_regex: str = "",
            max_results: int = 50,
        ) -> dict[str, Any]:
            alias, root = guard.resolve_and_validate(root_path, allow_root=True)
            if not root.exists() or not root.is_dir():
                raise FileNotFoundError(f"Directory not found: {root_path}")

            compiled = re.compile(content_regex, re.IGNORECASE) if content_regex else None
            limit = max(1, min(max_results, 200))
            matches: list[dict[str, Any]] = []

            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [d for d in dirnames if not d.startswith(".")]
                for fname in filenames:
                    if len(matches) >= limit:
                        break
                    if not fnmatch.fnmatch(fname, glob_pattern):
                        continue
                    candidate = Path(dirpath) / fname
                    try:
                        c_alias, c_res = guard.resolve_and_validate(str(candidate), allow_root=False)
                    except SandboxViolationError:
                        continue
                    sandbox_rel = guard.format_sandbox_path(c_alias, c_res)
                    if compiled is None:
                        matches.append({"path": sandbox_rel})
                    else:
                        try:
                            raw, _ = _safe_read_bytes_from_handle(
                                c_res, guard, cfg.max_file_size_bytes
                            )
                            if b"\x00" in raw[:2048]:
                                continue
                            for lineno, line in enumerate(
                                raw.decode("utf-8", errors="replace").splitlines(), start=1
                            ):
                                if compiled.search(line):
                                    matches.append(
                                        {
                                            "path": sandbox_rel,
                                            "line": lineno,
                                            "snippet": line[:200],
                                        }
                                    )
                                    if len(matches) >= limit:
                                        break
                        except (OSError, SandboxViolationError):
                            continue
                if len(matches) >= limit:
                    break

            return {
                "root": guard.format_sandbox_path(alias, root),
                "count": len(matches),
                "truncated": len(matches) >= limit,
                "matches": matches,
            }

    if _enabled("fs_write_file"):

        @mcp.tool(
            name="fs_write_file",
            description=(
                "Atomically create or overwrite a UTF-8 text file inside the sandbox workspace (auto-creates parent dirs). "
                "Best practice: organize new files under a dated subfolder like 'workspace/YYYY-MM-DD/<task>/...' "
                "instead of placing files directly in the 'workspace' root."
            ),
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "filesystem", "fs_write_file")
        def fs_write_file(
            path: str,
            content: str,
            overwrite: bool = False,
        ) -> dict[str, Any]:
            alias, target = guard.resolve_and_validate(path, allow_root=False)
            data = content.encode("utf-8")
            if len(data) > max_file_bytes:
                raise SandboxViolationError(
                    "FILE_TOO_LARGE",
                    f"Content size ({len(data)} bytes) exceeds limit ({max_file_bytes} bytes).",
                )

            sandbox_display = guard.format_sandbox_path(alias, target)
            with _acquire_path_locks(target):
                _reject_symlink_in_strict(target, turbo)
                target.parent.mkdir(parents=True, exist_ok=True)
                # Re-verify parent after creation
                guard.resolve_and_validate(str(target.parent), allow_root=True)

                before_bytes: bytes | None = None
                if not overwrite:
                    try:
                        _exclusive_create_bytes(target, data)
                    except FileExistsError:
                        raise FileExistsError(
                            f"File already exists: {sandbox_display}. Set overwrite=True to replace."
                        ) from None
                else:
                    if target.exists() and target.is_file():
                        try:
                            before_bytes, _ = _safe_read_bytes_from_handle(
                                target, guard, max_file_bytes, display_path=path
                            )
                        except SandboxViolationError as exc:
                            if exc.code == "FILE_TOO_LARGE":
                                before_bytes = None
                            else:
                                raise
                        except OSError:
                            before_bytes = None
                    _reject_symlink_in_strict(target, turbo)
                    _atomic_write_bytes(target, data)

            try:
                runtime.changes.record_write(
                    client_id=_current_client_id(),
                    path=sandbox_display,
                    abs_path=target,
                    before_bytes=before_bytes,
                    after_bytes=data,
                )
            except Exception:
                pass

            return {
                "path": sandbox_display,
                "bytes_written": len(data),
                "overwritten": overwrite,
            }

    if _enabled("fs_edit_file"):

        @mcp.tool(
            name="fs_edit_file",
            description="Atomically perform an exact search-and-replace edit on a UTF-8 text file inside the sandbox.",
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "filesystem", "fs_edit_file")
        def fs_edit_file(
            path: str,
            old_text: str,
            new_text: str,
            replace_all: bool = False,
        ) -> dict[str, Any]:
            alias, target = guard.resolve_and_validate(path, allow_root=False)
            if not old_text:
                raise ValueError("old_text must be non-empty.")

            with _acquire_path_locks(target):
                _reject_symlink_in_strict(target, turbo)
                raw_before, before_stat = _safe_read_bytes_from_handle(
                    target, guard, max_file_bytes, display_path=path
                )
                text = raw_before.decode("utf-8")
                count = text.count(old_text)
                if count == 0:
                    raise ValueError("old_text was not found in the target file.")
                if count > 1 and not replace_all:
                    raise ValueError(
                        f"old_text matched {count} times. Provide more surrounding context or set replace_all=True."
                    )

                updated = text.replace(old_text, new_text) if replace_all else text.replace(old_text, new_text, 1)
                encoded = updated.encode("utf-8")
                if len(encoded) > max_file_bytes:
                    raise SandboxViolationError(
                        "FILE_TOO_LARGE",
                        f"Edited file ({len(encoded)} bytes) exceeds limit ({max_file_bytes} bytes).",
                    )

                # Detect external concurrent modification or symlink swap right before atomic replace
                try:
                    cur_lstat = target.lstat()
                except FileNotFoundError:
                    raise RuntimeError(
                        "CONCURRENT_MODIFICATION: Target file disappeared during edit."
                    ) from None
                if not turbo and stat.S_ISLNK(cur_lstat.st_mode):
                    raise SandboxViolationError(
                        "SYMLINK_TARGET_BLOCKED",
                        "Target file was replaced with a symbolic link during edit.",
                    )
                if (
                    cur_lstat.st_mtime_ns != before_stat.st_mtime_ns
                    or cur_lstat.st_size != before_stat.st_size
                ):
                    raise RuntimeError(
                        "CONCURRENT_MODIFICATION: Target file was modified externally during edit; please re-read and retry."
                    )

                _atomic_write_bytes(target, encoded)

            sandbox_display = guard.format_sandbox_path(alias, target)
            replacements = count if replace_all else 1
            try:
                runtime.changes.record_edit(
                    client_id=_current_client_id(),
                    path=sandbox_display,
                    abs_path=target,
                    before_text=text,
                    after_text=updated,
                    replacements=replacements,
                )
            except Exception:
                pass
            return {
                "path": sandbox_display,
                "replacements": replacements,
                "bytes_written": len(encoded),
            }

    if _enabled("fs_move_file"):

        @mcp.tool(
            name="fs_move_file",
            description="Move or rename a file or directory strictly inside the sandbox workspace.",
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "filesystem", "fs_move_file")
        def fs_move_file(src_path: str, dst_path: str) -> dict[str, Any]:
            src_alias, src = guard.resolve_and_validate(src_path, allow_root=False)
            dst_alias, dst = guard.resolve_and_validate(dst_path, allow_root=False)
            with _acquire_path_locks(src, dst):
                if not src.exists():
                    raise FileNotFoundError(f"Source not found: {src_path}")
                _reject_symlink_in_strict(src, turbo)
                _reject_symlink_in_strict(dst, turbo)
                dst.parent.mkdir(parents=True, exist_ok=True)
                guard.resolve_and_validate(str(dst.parent), allow_root=True)
                shutil.move(str(src), str(dst))
            src_disp = guard.format_sandbox_path(src_alias, src)
            dst_disp = guard.format_sandbox_path(dst_alias, dst)
            try:
                runtime.changes.record_move(
                    client_id=_current_client_id(),
                    src_path=src_disp,
                    src_abs_path=src,
                    dst_path=dst_disp,
                    dst_abs_path=dst,
                )
            except Exception:
                pass
            return {
                "src": src_disp,
                "dst": dst_disp,
            }

    if _enabled("fs_delete_file"):

        @mcp.tool(
            name="fs_delete_file",
            description="Delete a file or directory inside the sandbox (soft-deleted into .mcp_trash by default).",
            annotations=ToolAnnotations(
                readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False
            ),
        )
        @guarded_tool(runtime, "filesystem", "fs_delete_file")
        def fs_delete_file(path: str) -> dict[str, Any]:
            alias, target = guard.resolve_and_validate(path, allow_root=False)
            with _acquire_path_locks(target):
                if not target.exists():
                    raise FileNotFoundError(f"Target not found: {path}")
                _reject_symlink_in_strict(target, turbo)

                sandbox_display = guard.format_sandbox_path(alias, target)
                before_bytes: bytes | None = None
                if target.is_file():
                    try:
                        before_bytes, _ = _safe_read_bytes_from_handle(
                            target, guard, max_file_bytes, display_path=path
                        )
                    except (OSError, SandboxViolationError):
                        before_bytes = None

                if cfg.soft_delete:
                    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                    if alias in guard.roots:
                        root_dir = guard.roots[alias]
                        trash_dir = root_dir / ".mcp_trash"
                        trash_dir.mkdir(parents=True, exist_ok=True)
                        trash_dest = trash_dir / f"{stamp}_{target.name}"
                        if trash_dest.exists():
                            suffix = hashlib.sha256(f"{target}:{stamp}".encode("utf-8")).hexdigest()[:6]
                            trash_dest = trash_dir / f"{stamp}_{suffix}_{target.name}"
                        shutil.move(str(target), str(trash_dest))
                        meta_path = trash_dir / f"{trash_dest.name}.meta.json"
                        meta_payload = json.dumps(
                            {
                                "original_path": str(target),
                                "trash_path": str(trash_dest),
                                "deleted_at": datetime.now(timezone.utc).isoformat(),
                            },
                            ensure_ascii=False,
                            indent=2,
                        ).encode("utf-8")
                        try:
                            _atomic_write_bytes(meta_path, meta_payload)
                        except OSError:
                            pass
                        try:
                            runtime.changes.record_delete(
                                client_id=_current_client_id(),
                                path=sandbox_display,
                                abs_path=target,
                                soft_deleted=True,
                                trash_abs_path=str(trash_dest),
                                before_bytes=before_bytes,
                            )
                        except Exception:
                            pass
                        return {
                            "deleted": sandbox_display,
                            "soft_deleted": True,
                            "trash_path": guard.format_sandbox_path(alias, trash_dest),
                        }

                    # Unified soft-delete for Turbo external paths into centralized cache trash with metadata
                    trash_dir = runtime.config.resolved_cache_dir() / "trash"
                    trash_dir.mkdir(parents=True, exist_ok=True)
                    path_hash = hashlib.sha256(str(target).encode("utf-8")).hexdigest()[:8]
                    trash_dest = trash_dir / f"{stamp}_{path_hash}_{target.name}"
                    if trash_dest.exists():
                        extra = hashlib.sha256(f"{target}:{stamp}:dup".encode("utf-8")).hexdigest()[:4]
                        trash_dest = trash_dir / f"{stamp}_{path_hash}_{extra}_{target.name}"
                    shutil.move(str(target), str(trash_dest))
                    meta_path = trash_dir / f"{trash_dest.name}.meta.json"
                    meta_payload = json.dumps(
                        {
                            "original_path": str(target),
                            "trash_path": str(trash_dest),
                            "deleted_at": datetime.now(timezone.utc).isoformat(),
                        },
                        ensure_ascii=False,
                        indent=2,
                    ).encode("utf-8")
                    _atomic_write_bytes(meta_path, meta_payload)
                    try:
                        runtime.changes.record_delete(
                            client_id=_current_client_id(),
                            path=sandbox_display,
                            abs_path=target,
                            soft_deleted=True,
                            trash_abs_path=str(trash_dest),
                            before_bytes=before_bytes,
                        )
                    except Exception:
                        pass
                    return {
                        "deleted": sandbox_display,
                        "soft_deleted": True,
                        "trash_path": str(trash_dest),
                    }

                if target.is_dir():
                    shutil.rmtree(target)
                else:
                    target.unlink()
            try:
                runtime.changes.record_delete(
                    client_id=_current_client_id(),
                    path=sandbox_display,
                    abs_path=target,
                    soft_deleted=False,
                    trash_abs_path="",
                    before_bytes=before_bytes,
                )
            except Exception:
                pass
            return {"deleted": sandbox_display, "soft_deleted": False}
