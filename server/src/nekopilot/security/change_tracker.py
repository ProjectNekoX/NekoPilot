"""Lightweight file change history, unified diff generation, snapshot rollback, and trash restore."""

from __future__ import annotations

import base64
import difflib
import json
import os
import shutil
import stat
import struct
import tempfile
import threading
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MAX_SNAPSHOT_BYTES = 2 * 1024 * 1024  # 2 MB per snapshot file
MAX_IMAGE_PREVIEW_BYTES = 8 * 1024 * 1024  # 8 MB per image side
MAX_HISTORY_RECORDS = 200
MAX_DIFF_LINES = 20000

_IMAGE_MIME_BY_EXT: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".bmp": "image/bmp",
    ".avif": "image/avif",
}


def _image_mime_for_path(path_str: str) -> tuple[str, str]:
    ext = Path(path_str).suffix.lower()
    return ext, _IMAGE_MIME_BY_EXT.get(ext, "")


def _detect_image_dimensions(ext: str, data: bytes) -> tuple[int, int]:
    if not data:
        return 0, 0
    try:
        if ext == ".png" and len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n":
            w, h = struct.unpack(">II", data[16:24])
            return int(w), int(h)
        if ext == ".gif" and len(data) >= 10 and data[:6] in (b"GIF87a", b"GIF89a"):
            w, h = struct.unpack("<HH", data[6:10])
            return int(w), int(h)
        if ext == ".bmp" and len(data) >= 26 and data[:2] == b"BM":
            w, h = struct.unpack("<ii", data[18:26])
            return abs(int(w)), abs(int(h))
        if ext == ".ico" and len(data) >= 22 and data[:4] == b"\x00\x00\x01\x00":
            count = struct.unpack("<H", data[4:6])[0]
            max_w, max_h = 0, 0
            for i in range(count):
                off = 6 + i * 16
                if off + 16 > len(data):
                    break
                w = data[off] or 256
                h = data[off + 1] or 256
                if w * h > max_w * max_h:
                    max_w, max_h = w, h
            return max_w, max_h
        if ext == ".webp" and len(data) >= 30 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            chunk = data[12:16]
            if chunk == b"VP8X":
                w = 1 + (data[24] | (data[25] << 8) | (data[26] << 16))
                h = 1 + (data[27] | (data[28] << 8) | (data[29] << 16))
                return w, h
            if chunk == b"VP8L" and data[20] == 0x2F:
                bits = struct.unpack("<I", data[21:25])[0]
                return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
            if chunk == b"VP8 " and data[23:26] == b"\x9d\x01\x2a":
                w, h = struct.unpack("<HH", data[26:30])
                return w & 0x3FFF, h & 0x3FFF
        if ext in (".jpg", ".jpeg"):
            try:
                from PIL import Image  # type: ignore
                import io

                with Image.open(io.BytesIO(data)) as im:
                    return int(im.width), int(im.height)
            except Exception:
                pass
    except Exception:
        pass
    return 0, 0


def _build_image_diff_item(
    path_str: str,
    action: str,
    before_bytes: bytes | None,
    after_bytes: bytes | None,
) -> dict[str, Any]:
    ext, mime = _image_mime_for_path(path_str)
    status = "M"
    if action == "create" or (not before_bytes and after_bytes):
        status = "A"
    elif action == "delete" or (before_bytes and not after_bytes):
        status = "D"
    item: dict[str, Any] = {
        "path": path_str,
        "status": status,
        "mime": mime,
        "before_size": len(before_bytes) if before_bytes else 0,
        "after_size": len(after_bytes) if after_bytes else 0,
    }
    if before_bytes:
        bw, bh = _detect_image_dimensions(ext, before_bytes)
        if bw > 0 and bh > 0:
            item["before_width"] = bw
            item["before_height"] = bh
        if len(before_bytes) <= MAX_IMAGE_PREVIEW_BYTES:
            item["before_data_url"] = f"data:{mime};base64,{base64.b64encode(before_bytes).decode('ascii')}"
        else:
            item["note"] = "修改前图片体积超过 8 MB，跳过预览"
    if after_bytes:
        aw, ah = _detect_image_dimensions(ext, after_bytes)
        if aw > 0 and ah > 0:
            item["after_width"] = aw
            item["after_height"] = ah
        if len(after_bytes) <= MAX_IMAGE_PREVIEW_BYTES:
            item["after_data_url"] = f"data:{mime};base64,{base64.b64encode(after_bytes).decode('ascii')}"
        elif not item.get("note"):
            item["note"] = "修改后图片体积超过 8 MB，跳过预览"
    return item


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=".mcp_restore_")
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


def _is_binary_bytes(raw: bytes) -> bool:
    return b"\x00" in raw[:4096]


def _decode_text(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace")


def _compute_line_stats(before_text: str, after_text: str) -> tuple[int, int]:
    before_lines = before_text.splitlines()
    after_lines = after_text.splitlines()
    matcher = difflib.SequenceMatcher(None, before_lines, after_lines)
    added = 0
    removed = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "replace":
            removed += i2 - i1
            added += j2 - j1
        elif tag == "delete":
            removed += i2 - i1
        elif tag == "insert":
            added += j2 - j1
    return added, removed


def build_structured_diff(
    before_text: str,
    after_text: str,
    from_label: str = "before",
    to_label: str = "after",
    max_lines: int = MAX_DIFF_LINES,
) -> tuple[list[dict[str, Any]], bool]:
    """Return structured unified diff lines for UI rendering."""
    before_lines = before_text.splitlines()
    after_lines = after_text.splitlines()
    raw_diff = list(
        difflib.unified_diff(
            before_lines,
            after_lines,
            fromfile=from_label,
            tofile=to_label,
            lineterm="",
            n=3,
        )
    )
    structured: list[dict[str, Any]] = []
    old_no = 0
    new_no = 0
    truncated = False

    for line in raw_diff:
        if len(structured) >= max_lines:
            truncated = True
            break
        if line.startswith("---") or line.startswith("+++"):
            continue
        if line.startswith("@@"):
            # Parse @@ -a,b +c,d @@
            try:
                parts = line.split(" ")
                old_part = parts[1].lstrip("-")
                new_part = parts[2].lstrip("+")
                old_no = int(old_part.split(",")[0])
                new_no = int(new_part.split(",")[0])
            except Exception:
                old_no = 0
                new_no = 0
            structured.append(
                {"type": "hunk", "old_line": None, "new_line": None, "text": line}
            )
        elif line.startswith("+"):
            structured.append(
                {"type": "add", "old_line": None, "new_line": new_no, "text": line[1:]}
            )
            new_no += 1
        elif line.startswith("-"):
            structured.append(
                {"type": "del", "old_line": old_no, "new_line": None, "text": line[1:]}
            )
            old_no += 1
        else:
            content = line[1:] if line.startswith(" ") else line
            structured.append(
                {"type": "ctx", "old_line": old_no, "new_line": new_no, "text": content}
            )
            old_no += 1
            new_no += 1

    return structured, truncated


@dataclass
class FileChangeRecord:
    id: str
    timestamp: str
    client_id: str
    tool: str
    action: str  # create | modify | move | delete
    path: str
    abs_path: str
    dst_path: str = ""
    dst_abs_path: str = ""
    trash_path: str = ""
    before_existed: bool = False
    before_snapshot: str = ""
    after_snapshot: str = ""
    is_binary: bool = False
    snapshot_truncated: bool = False
    lines_added: int = 0
    lines_removed: int = 0
    summary: str = ""
    rolled_back: bool = False
    rolled_back_at: str = ""
    reviewed: bool = False
    reviewed_at: str = ""

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "timestamp": self.timestamp,
            "client_id": self.client_id,
            "tool": self.tool,
            "action": self.action,
            "path": self.path,
            "abs_path": self.abs_path,
            "dst_path": self.dst_path,
            "dst_abs_path": self.dst_abs_path,
            "trash_path": self.trash_path,
            "before_existed": self.before_existed,
            "is_binary": self.is_binary,
            "snapshot_truncated": self.snapshot_truncated,
            "lines_added": self.lines_added,
            "lines_removed": self.lines_removed,
            "summary": self.summary,
            "rolled_back": self.rolled_back,
            "rolled_back_at": self.rolled_back_at,
            "reviewed": self.reviewed,
            "reviewed_at": self.reviewed_at,
            "can_rollback": self._can_rollback_hint(),
        }

    def _can_rollback_hint(self) -> bool:
        if self.rolled_back:
            return False
        if self.action == "create":
            return True
        if self.action == "modify":
            return bool(self.before_snapshot) and not self.snapshot_truncated
        if self.action == "move":
            return bool(self.dst_abs_path) and bool(self.abs_path)
        if self.action == "delete":
            return bool(self.trash_path) or (bool(self.before_snapshot) and not self.snapshot_truncated)
        return False


class ChangeTracker:
    """Thread-safe tracker storing AI file modifications, snapshots, and rollback/trash operations."""

    def __init__(self, snapshots_dir: Path, cache_dir: Path) -> None:
        self._dir = snapshots_dir
        self._cache_dir = cache_dir
        self._index_path = self._dir / "changes.jsonl"
        self._lock = threading.RLock()
        self._records: list[FileChangeRecord] = []
        self._by_id: dict[str, FileChangeRecord] = {}
        self._dir.mkdir(parents=True, exist_ok=True)
        self._load_existing()

    def _load_existing(self) -> None:
        if not self._index_path.exists():
            return
        try:
            lines = self._index_path.read_text(encoding="utf-8", errors="replace").splitlines()
            loaded: list[FileChangeRecord] = []
            for raw in lines[-MAX_HISTORY_RECORDS:]:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    data = json.loads(raw)
                    rec = FileChangeRecord(**data)
                    loaded.append(rec)
                except Exception:
                    continue
            self._records = loaded
            self._by_id = {r.id: r for r in loaded}
        except Exception:
            pass

    def _persist_locked(self) -> None:
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
            if len(self._records) > MAX_HISTORY_RECORDS:
                evicted = self._records[:-MAX_HISTORY_RECORDS]
                self._records = self._records[-MAX_HISTORY_RECORDS:]
                self._by_id = {r.id: r for r in self._records}
                for old in evicted:
                    for snap in (old.before_snapshot, old.after_snapshot):
                        if snap:
                            try:
                                (self._dir / snap).unlink(missing_ok=True)
                            except OSError:
                                pass
            payload = "\n".join(
                json.dumps(asdict(r), ensure_ascii=False) for r in self._records
            )
            if payload:
                payload += "\n"
            _atomic_write_bytes(self._index_path, payload.encode("utf-8"))
        except Exception:
            pass

    def _save_snapshot_locked(self, change_id: str, tag: str, raw: bytes) -> tuple[str, bool]:
        if len(raw) > MAX_SNAPSHOT_BYTES:
            return "", True
        fname = f"{change_id}_{tag}.snap"
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
            (self._dir / fname).write_bytes(raw)
            return fname, False
        except OSError:
            return "", True

    def _append_locked(self, rec: FileChangeRecord) -> FileChangeRecord:
        self._records.append(rec)
        self._by_id[rec.id] = rec
        self._persist_locked()
        return rec

    def record_write(
        self,
        *,
        client_id: str,
        path: str,
        abs_path: Path,
        before_bytes: bytes | None,
        after_bytes: bytes,
    ) -> FileChangeRecord:
        change_id = uuid.uuid4().hex[:12]
        existed = before_bytes is not None
        action = "modify" if existed else "create"
        is_bin = _is_binary_bytes(after_bytes) or (
            before_bytes is not None and _is_binary_bytes(before_bytes)
        )

        with self._lock:
            before_snap = ""
            after_snap = ""
            truncated = False
            if before_bytes is not None:
                before_snap, t1 = self._save_snapshot_locked(change_id, "before", before_bytes)
                truncated = truncated or t1
            after_snap, t2 = self._save_snapshot_locked(change_id, "after", after_bytes)
            truncated = truncated or t2

            added = 0
            removed = 0
            if not is_bin:
                b_txt = _decode_text(before_bytes) if before_bytes is not None else ""
                a_txt = _decode_text(after_bytes)
                added, removed = _compute_line_stats(b_txt, a_txt)

            if action == "create":
                summary = f"新建文件 (+{added} 行)" if not is_bin else f"新建文件 ({len(after_bytes)} B)"
            else:
                summary = f"覆盖写入 (+{added} / -{removed} 行)" if not is_bin else f"覆盖写入 ({len(after_bytes)} B)"

            rec = FileChangeRecord(
                id=change_id,
                timestamp=_now_iso(),
                client_id=client_id,
                tool="fs_write_file",
                action=action,
                path=path,
                abs_path=str(abs_path),
                before_existed=existed,
                before_snapshot=before_snap,
                after_snapshot=after_snap,
                is_binary=is_bin,
                snapshot_truncated=truncated,
                lines_added=added,
                lines_removed=removed,
                summary=summary,
            )
            return self._append_locked(rec)

    def record_edit(
        self,
        *,
        client_id: str,
        path: str,
        abs_path: Path,
        before_text: str,
        after_text: str,
        replacements: int,
    ) -> FileChangeRecord:
        change_id = uuid.uuid4().hex[:12]
        before_bytes = before_text.encode("utf-8")
        after_bytes = after_text.encode("utf-8")
        added, removed = _compute_line_stats(before_text, after_text)

        with self._lock:
            before_snap, t1 = self._save_snapshot_locked(change_id, "before", before_bytes)
            after_snap, t2 = self._save_snapshot_locked(change_id, "after", after_bytes)
            rec = FileChangeRecord(
                id=change_id,
                timestamp=_now_iso(),
                client_id=client_id,
                tool="fs_edit_file",
                action="modify",
                path=path,
                abs_path=str(abs_path),
                before_existed=True,
                before_snapshot=before_snap,
                after_snapshot=after_snap,
                is_binary=False,
                snapshot_truncated=t1 or t2,
                lines_added=added,
                lines_removed=removed,
                summary=f"局部替换 {replacements} 处 (+{added} / -{removed} 行)",
            )
            return self._append_locked(rec)

    def record_move(
        self,
        *,
        client_id: str,
        src_path: str,
        src_abs_path: Path,
        dst_path: str,
        dst_abs_path: Path,
    ) -> FileChangeRecord:
        change_id = uuid.uuid4().hex[:12]
        with self._lock:
            rec = FileChangeRecord(
                id=change_id,
                timestamp=_now_iso(),
                client_id=client_id,
                tool="fs_move_file",
                action="move",
                path=src_path,
                abs_path=str(src_abs_path),
                dst_path=dst_path,
                dst_abs_path=str(dst_abs_path),
                before_existed=True,
                summary=f"移动/重命名 → {dst_path}",
            )
            return self._append_locked(rec)

    def record_delete(
        self,
        *,
        client_id: str,
        path: str,
        abs_path: Path,
        soft_deleted: bool,
        trash_abs_path: str,
        before_bytes: bytes | None,
    ) -> FileChangeRecord:
        change_id = uuid.uuid4().hex[:12]
        is_bin = before_bytes is not None and _is_binary_bytes(before_bytes)
        removed = 0
        if before_bytes is not None and not is_bin:
            removed = len(_decode_text(before_bytes).splitlines())

        with self._lock:
            before_snap = ""
            truncated = False
            if before_bytes is not None:
                before_snap, truncated = self._save_snapshot_locked(change_id, "before", before_bytes)
            summary = "软删除至回收站" if soft_deleted else "永久删除"
            if removed > 0:
                summary += f" (-{removed} 行)"
            rec = FileChangeRecord(
                id=change_id,
                timestamp=_now_iso(),
                client_id=client_id,
                tool="fs_delete_file",
                action="delete",
                path=path,
                abs_path=str(abs_path),
                trash_path=trash_abs_path,
                before_existed=True,
                before_snapshot=before_snap,
                after_snapshot="",
                is_binary=is_bin,
                snapshot_truncated=truncated,
                lines_added=0,
                lines_removed=removed,
                summary=summary,
            )
            return self._append_locked(rec)

    def list_changes(self, limit: int = 100) -> list[dict[str, Any]]:
        limit = max(1, min(limit, MAX_HISTORY_RECORDS))
        with self._lock:
            return [r.to_public_dict() for r in reversed(self._records[-limit:])]

    def get_diff(self, change_id: str) -> dict[str, Any] | None:
        with self._lock:
            rec = self._by_id.get(change_id)
            if rec is None:
                return None

            meta = rec.to_public_dict()
            ext, img_mime = _image_mime_for_path(rec.path)
            images: list[dict[str, Any]] = []
            if img_mime and rec.action != "move":
                before_bytes: bytes | None = None
                after_bytes: bytes | None = None
                if rec.before_snapshot:
                    bp = self._dir / rec.before_snapshot
                    if bp.is_file():
                        before_bytes = bp.read_bytes()
                if rec.after_snapshot:
                    ap = self._dir / rec.after_snapshot
                    if ap.is_file():
                        after_bytes = ap.read_bytes()
                elif rec.action in ("create", "modify") and not rec.rolled_back:
                    disk_p = Path(rec.abs_path)
                    if disk_p.is_file() and disk_p.stat().st_size <= MAX_IMAGE_PREVIEW_BYTES:
                        after_bytes = disk_p.read_bytes()
                if before_bytes or after_bytes:
                    images.append(_build_image_diff_item(rec.path, rec.action, before_bytes, after_bytes))

            if rec.action == "move":
                return {
                    **meta,
                    "lines": [],
                    "images": images,
                    "truncated": False,
                    "note": f"路径从 {rec.path} 移动至 {rec.dst_path}",
                }
            if rec.is_binary:
                return {
                    **meta,
                    "lines": [],
                    "images": images,
                    "truncated": False,
                    "note": "" if images else "二进制文件暂不支持文本行级 Diff 预览",
                }
            if rec.snapshot_truncated:
                return {
                    **meta,
                    "lines": [],
                    "images": images,
                    "truncated": True,
                    "note": ""
                    if images
                    else f"文件体积超过快照上限 ({MAX_SNAPSHOT_BYTES // 1024} KB)，未保存完整文本快照",
                }

            before_text = ""
            after_text = ""
            if rec.before_snapshot:
                p = self._dir / rec.before_snapshot
                if p.is_file():
                    before_text = _decode_text(p.read_bytes())
            if rec.after_snapshot:
                p = self._dir / rec.after_snapshot
                if p.is_file():
                    after_text = _decode_text(p.read_bytes())

            lines, truncated = build_structured_diff(
                before_text,
                after_text,
                from_label=f"a/{rec.path}",
                to_label=f"b/{rec.path}",
            )
            return {
                **meta,
                "lines": lines,
                "images": images,
                "truncated": truncated,
                "note": "" if (lines or images) else "文件内容无行级差异",
            }

    def review_change(self, change_id: str, *, reviewed: bool = True) -> dict[str, Any]:
        """Mark or unmark a file change record as reviewed/approved by the user."""
        with self._lock:
            rec = self._by_id.get(change_id)
            if rec is None:
                raise KeyError(f"Change record '{change_id}' not found.")
            if rec.rolled_back:
                raise ValueError("该改动已回滚，无需标记检查通过。")
            rec.reviewed = bool(reviewed)
            rec.reviewed_at = _now_iso() if rec.reviewed else ""
            self._persist_locked()
            detail = (
                f"已标记检查通过: {rec.path}"
                if rec.reviewed
                else f"已取消检查通过状态: {rec.path}"
            )
            return {
                "reviewed": rec.reviewed,
                "detail": detail,
                "record": rec.to_public_dict(),
            }

    def review_all_pending(self) -> dict[str, Any]:
        """Mark all non-rolled-back, unreviewed file changes as approved."""
        with self._lock:
            now_str = _now_iso()
            count = 0
            for rec in self._records:
                if not rec.rolled_back and not rec.reviewed:
                    rec.reviewed = True
                    rec.reviewed_at = now_str
                    count += 1
            if count > 0:
                self._persist_locked()
            return {
                "reviewed_count": count,
                "detail": f"已批量标记 {count} 条改动为检查通过" if count > 0 else "当前没有待检查的改动",
            }

    def rollback_change(self, change_id: str) -> dict[str, Any]:
        with self._lock:
            rec = self._by_id.get(change_id)
            if rec is None:
                raise KeyError(f"Change record '{change_id}' not found.")
            if rec.rolled_back:
                raise ValueError("该改动已回滚，无需重复操作。")

            target = Path(rec.abs_path)
            if rec.action == "create":
                if target.exists():
                    # Move created file into cache trash as an extra safety net instead of hard-deleting
                    trash_dir = self._cache_dir / "trash"
                    trash_dir.mkdir(parents=True, exist_ok=True)
                    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                    trash_dest = trash_dir / f"{stamp}_rollback_{target.name}"
                    shutil.move(str(target), str(trash_dest))
                    meta_path = trash_dir / f"{trash_dest.name}.meta.json"
                    meta_payload = json.dumps(
                        {
                            "original_path": str(target),
                            "trash_path": str(trash_dest),
                            "deleted_at": _now_iso(),
                            "reason": f"rollback:{rec.id}",
                        },
                        ensure_ascii=False,
                        indent=2,
                    ).encode("utf-8")
                    _atomic_write_bytes(meta_path, meta_payload)
                detail = f"已撤销新建文件并移入回收站: {rec.path}"

            elif rec.action == "modify":
                if not rec.before_snapshot or rec.snapshot_truncated:
                    raise ValueError("该改动未保存修改前完整快照，无法自动回滚。")
                snap_file = self._dir / rec.before_snapshot
                if not snap_file.is_file():
                    raise FileNotFoundError("修改前快照文件已被清理，无法回滚。")
                raw = snap_file.read_bytes()
                _atomic_write_bytes(target, raw)
                detail = f"已将文件恢复至修改前快照: {rec.path}"

            elif rec.action == "move":
                dst = Path(rec.dst_abs_path)
                if not dst.exists():
                    raise FileNotFoundError(f"目标路径已不存在，无法移回: {rec.dst_path}")
                if target.exists():
                    raise FileExistsError(f"原路径已存在同名文件，取消回滚以免覆盖: {rec.path}")
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(dst), str(target))
                detail = f"已将文件从 {rec.dst_path} 移回 {rec.path}"

            elif rec.action == "delete":
                if target.exists():
                    raise FileExistsError(f"原路径已存在同名文件，取消恢复以免覆盖: {rec.path}")
                restored = False
                if rec.trash_path:
                    trash_p = Path(rec.trash_path)
                    if trash_p.exists():
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(trash_p), str(target))
                        meta_p = trash_p.parent / f"{trash_p.name}.meta.json"
                        if meta_p.is_file():
                            try:
                                meta_p.unlink()
                            except OSError:
                                pass
                        restored = True
                if not restored:
                    if rec.before_snapshot and not rec.snapshot_truncated:
                        snap_file = self._dir / rec.before_snapshot
                        if snap_file.is_file():
                            _atomic_write_bytes(target, snap_file.read_bytes())
                            restored = True
                if not restored:
                    raise FileNotFoundError("回收站文件与备份快照均不可用，无法恢复。")
                detail = f"已恢复被删除的文件: {rec.path}"
            else:
                raise ValueError(f"Unsupported change action: {rec.action}")

            rec.rolled_back = True
            rec.rolled_back_at = _now_iso()
            self._persist_locked()
            return {
                "rolled_back": True,
                "detail": detail,
                "record": rec.to_public_dict(),
            }

    def _trash_scan_dirs(self, allowed_roots: dict[str, Path]) -> list[tuple[str, Path, Path | None]]:
        dirs: list[tuple[str, Path, Path | None]] = [
            ("cache_trash", self._cache_dir / "trash", None),
        ]
        for alias, root in allowed_roots.items():
            dirs.append((f"workspace:{alias}", root / ".mcp_trash", root))
        return dirs

    @staticmethod
    def _entry_size_bytes(entry: Path) -> int:
        try:
            if not entry.is_dir():
                return entry.stat().st_size
            total = 0
            counted = 0
            for root_dir, _dirs, files in os.walk(entry):
                for fname in files:
                    counted += 1
                    if counted > 4000:
                        return total
                    try:
                        total += (Path(root_dir) / fname).stat().st_size
                    except OSError:
                        continue
            return total
        except OSError:
            return 0

    def _resolve_valid_trash_candidate(
        self, trash_path: str, allowed_roots: dict[str, Path]
    ) -> tuple[Path, Path | None]:
        candidate = Path(trash_path).resolve()
        valid_dirs = [
            (self._cache_dir / "trash").resolve(),
            *[(root / ".mcp_trash").resolve() for root in allowed_roots.values()],
        ]
        matched_root: Path | None = None
        in_valid_trash = False
        for idx, tdir in enumerate(valid_dirs):
            try:
                rel = candidate.relative_to(tdir)
                # Must be a child inside the trash directory, never the trash root itself
                if str(rel) in ("", "."):
                    continue
                in_valid_trash = True
                if idx > 0:
                    matched_root = tdir.parent
                break
            except ValueError:
                continue

        if not in_valid_trash or candidate.name.endswith(".meta.json"):
            raise PermissionError("仅允许操作受控回收站目录 (.mcp_trash 或 .cache/trash) 内的条目。")
        return candidate, matched_root

    def list_trash_items(self, allowed_roots: dict[str, Path]) -> list[dict[str, Any]]:
        """Scan both centralized .cache/trash and each workspace's .mcp_trash."""
        items: list[dict[str, Any]] = []
        scan_dirs = self._trash_scan_dirs(allowed_roots)

        seen_paths: set[str] = set()
        for source, tdir, ws_root in scan_dirs:
            if not tdir.exists() or not tdir.is_dir():
                continue
            try:
                children = sorted(
                    tdir.iterdir(),
                    key=lambda p: p.stat().st_mtime if p.exists() else 0.0,
                    reverse=True,
                )
            except OSError:
                continue
            for entry in children:
                if entry.name.endswith(".meta.json"):
                    continue
                resolved_key = str(entry.resolve())
                if resolved_key in seen_paths:
                    continue
                seen_paths.add(resolved_key)

                meta_file = tdir / f"{entry.name}.meta.json"
                original_path = ""
                deleted_at = ""
                if meta_file.is_file():
                    try:
                        meta = json.loads(meta_file.read_text(encoding="utf-8", errors="replace"))
                        original_path = str(meta.get("original_path") or "")
                        deleted_at = str(meta.get("deleted_at") or "")
                    except Exception:
                        pass

                if not original_path and ws_root is not None:
                    # Fallback infer name by stripping YYYYMMDDTHHMMSSZ_ prefix
                    raw_name = entry.name
                    parts = raw_name.split("_", 1)
                    inferred = parts[1] if len(parts) == 2 and len(parts[0]) == 16 and parts[0].endswith("Z") else raw_name
                    original_path = str(ws_root / inferred)

                try:
                    st = entry.stat()
                    size_bytes = self._entry_size_bytes(entry)
                    if not deleted_at:
                        deleted_at = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat()
                except OSError:
                    size_bytes = 0

                items.append(
                    {
                        "name": entry.name,
                        "trash_path": str(entry),
                        "original_path": original_path,
                        "source": source,
                        "deleted_at": deleted_at,
                        "size_bytes": size_bytes,
                        "is_dir": entry.is_dir(),
                        "can_restore": bool(original_path),
                    }
                )

        items.sort(key=lambda x: x.get("deleted_at", ""), reverse=True)
        return items

    def restore_trash_item(
        self,
        trash_path: str,
        allowed_roots: dict[str, Path],
        *,
        path_guard: Any | None = None,
    ) -> dict[str, Any]:
        candidate, matched_root = self._resolve_valid_trash_candidate(trash_path, allowed_roots)
        if not candidate.exists():
            raise FileNotFoundError("回收站中未找到该文件，可能已被还原或清理。")

        meta_file = candidate.parent / f"{candidate.name}.meta.json"
        original_path = ""
        if meta_file.is_file():
            try:
                meta = json.loads(meta_file.read_text(encoding="utf-8", errors="replace"))
                original_path = str(meta.get("original_path") or "").strip()
            except Exception:
                pass
        if not original_path and matched_root is not None:
            raw_name = candidate.name
            parts = raw_name.split("_", 1)
            inferred = parts[1] if len(parts) == 2 and len(parts[0]) == 16 and parts[0].endswith("Z") else raw_name
            original_path = str(matched_root / inferred)
        if not original_path:
            raise ValueError("缺少原始路径元数据，无法自动还原该回收站条目。")

        dest = Path(original_path)
        # Reject symlink / Windows NTFS junction targets or ancestors
        def _is_reparse_link(p: Path) -> bool:
            if p.is_symlink():
                return True
            if os.name == "nt":
                is_junc = getattr(p, "is_junction", None)
                if callable(is_junc):
                    try:
                        if is_junc():
                            return True
                    except OSError:
                        pass
                try:
                    st = os.lstat(str(p))
                    attrs = int(getattr(st, "st_file_attributes", 0) or 0)
                    if (attrs & 0x0400) != 0 and stat.S_ISDIR(st.st_mode):
                        return True
                except OSError:
                    pass
            return False

        if _is_reparse_link(dest):
            raise PermissionError(f"拒绝还原：目标路径为符号链接或目录联接点 ({dest})")

        # P0-4 security check: validate destination via PathGuard (enforces deny_globs, allow_root=False,
        # .mcp_trash blocking, symlink/junction containment, and Windows reserved/trailing-dot rules).
        dest_resolved = dest.resolve(strict=False)
        if path_guard is not None and not getattr(path_guard, "turbo", False):
            _, dest_resolved = path_guard.resolve_and_validate(original_path, allow_root=False)
            if matched_root is not None:
                try:
                    dest_resolved.relative_to(matched_root.resolve())
                except ValueError as exc:
                    raise PermissionError(
                        f"拒绝还原：回收站元数据中的目标路径超出所属沙箱根目录 ({dest_resolved})"
                    ) from exc
        elif matched_root is not None:
            root_resolved = matched_root.resolve()
            try:
                rel = dest_resolved.relative_to(root_resolved)
            except ValueError as exc:
                raise PermissionError(
                    f"拒绝还原：回收站元数据中的目标路径超出所属沙箱根目录 ({dest_resolved})"
                ) from exc
            if dest_resolved == root_resolved:
                raise PermissionError(f"拒绝还原：目标路径不能指向沙箱根目录本身 ({dest_resolved})")
            if any(part.lower() == ".mcp_trash" for part in rel.parts):
                raise PermissionError(f"拒绝还原：目标路径不能指向 .mcp_trash 内部目录 ({dest_resolved})")
            # Walk existing ancestors inside root to guard against symlink/junction traversal
            cur = dest.parent
            while cur != root_resolved and len(cur.parts) >= len(root_resolved.parts):
                if cur.exists() and _is_reparse_link(cur):
                    raise PermissionError(f"拒绝还原：目标路径祖先包含符号链接或目录联接点 ({cur})")
                if cur.parent == cur:
                    break
                cur = cur.parent
        elif allowed_roots:
            in_allowed = False
            for rpath in allowed_roots.values():
                r_res = rpath.resolve()
                try:
                    rel = dest_resolved.relative_to(r_res)
                    if dest_resolved == r_res:
                        raise PermissionError(f"拒绝还原：目标路径不能指向沙箱根目录本身 ({dest_resolved})")
                    if any(part.lower() == ".mcp_trash" for part in rel.parts):
                        raise PermissionError(f"拒绝还原：目标路径不能指向 .mcp_trash 内部目录 ({dest_resolved})")
                    in_allowed = True
                    break
                except ValueError:
                    continue
            if not in_allowed:
                # Only allow restoring outside allowed_roots if this trash item came from internal .cache/trash
                # AND matches an audited delete record recorded by ChangeTracker itself (e.g. Turbo mode delete).
                verified_turbo_delete = False
                with self._lock:
                    for rec in self._records:
                        if (
                            rec.action == "delete"
                            and rec.trash_path
                            and Path(rec.trash_path).resolve() == candidate
                            and rec.abs_path
                            and Path(rec.abs_path).resolve(strict=False) == dest_resolved
                        ):
                            verified_turbo_delete = True
                            break
                if not verified_turbo_delete:
                    raise PermissionError(
                        f"拒绝还原：目标路径不在允许的沙箱目录内且无对应删除审计记录 ({dest_resolved})"
                    )
        if dest_resolved.exists():
            raise FileExistsError(f"原始位置已存在同名文件，取消还原以免覆盖: {dest_resolved}")
        dest_resolved.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(candidate), str(dest_resolved))
        if meta_file.is_file():
            try:
                meta_file.unlink()
            except OSError:
                pass

        # Mark any matching delete record as rolled back
        with self._lock:
            changed = False
            for rec in self._records:
                if (
                    rec.action == "delete"
                    and not rec.rolled_back
                    and rec.trash_path
                    and Path(rec.trash_path).resolve() == candidate
                ):
                    rec.rolled_back = True
                    rec.rolled_back_at = _now_iso()
                    changed = True
            if changed:
                self._persist_locked()

        return {
            "restored": True,
            "original_path": str(dest),
            "trash_path": str(candidate),
        }

    def delete_trash_item(
        self, trash_path: str, allowed_roots: dict[str, Path]
    ) -> dict[str, Any]:
        """Permanently delete a single item (and its metadata sidecar) from a controlled trash directory."""
        candidate, _ = self._resolve_valid_trash_candidate(trash_path, allowed_roots)
        if not candidate.exists() and not candidate.is_symlink():
            raise FileNotFoundError("回收站中未找到该文件，可能已被还原或清理。")

        freed_bytes = self._entry_size_bytes(candidate)
        if candidate.is_dir() and not candidate.is_symlink():
            shutil.rmtree(candidate)
        else:
            candidate.unlink()

        meta_file = candidate.parent / f"{candidate.name}.meta.json"
        if meta_file.is_file():
            try:
                freed_bytes += meta_file.stat().st_size
                meta_file.unlink()
            except OSError:
                pass

        # Clear stale trash_path references on matching change records so UI no longer thinks it can restore from trash
        with self._lock:
            changed = False
            for rec in self._records:
                if rec.trash_path and Path(rec.trash_path).resolve() == candidate:
                    rec.trash_path = ""
                    changed = True
            if changed:
                self._persist_locked()

        return {
            "deleted": True,
            "trash_path": str(candidate),
            "freed_bytes": freed_bytes,
        }

    def empty_trash(self, allowed_roots: dict[str, Path]) -> dict[str, Any]:
        """Permanently empty all controlled trash directories (.mcp_trash and .cache/trash)."""
        removed_items = 0
        freed_bytes = 0
        skipped_items = 0
        removed_resolved: set[str] = set()
        seen_dirs: set[str] = set()

        for _source, tdir, _ws_root in self._trash_scan_dirs(allowed_roots):
            if not tdir.exists() or not tdir.is_dir():
                continue
            dir_key = str(tdir.resolve())
            if dir_key in seen_dirs:
                continue
            seen_dirs.add(dir_key)

            try:
                children = list(tdir.iterdir())
            except OSError:
                continue

            # Remove primary items first, then orphaned/paired .meta.json files
            for entry in children:
                if entry.name.endswith(".meta.json"):
                    continue
                size = self._entry_size_bytes(entry)
                try:
                    resolved_str = str(entry.resolve())
                    if entry.is_dir() and not entry.is_symlink():
                        shutil.rmtree(entry)
                    else:
                        entry.unlink()
                    removed_items += 1
                    freed_bytes += size
                    removed_resolved.add(resolved_str)
                except OSError:
                    skipped_items += 1

            # Clean up all metadata sidecars whose target no longer exists
            try:
                remaining = list(tdir.iterdir())
            except OSError:
                remaining = []
            for entry in remaining:
                if not entry.name.endswith(".meta.json"):
                    continue
                target_name = entry.name[: -len(".meta.json")]
                if not (tdir / target_name).exists():
                    try:
                        freed_bytes += entry.stat().st_size
                        entry.unlink()
                    except OSError:
                        pass

        if removed_resolved:
            with self._lock:
                changed = False
                for rec in self._records:
                    if rec.trash_path:
                        try:
                            if str(Path(rec.trash_path).resolve()) in removed_resolved:
                                rec.trash_path = ""
                                changed = True
                        except OSError:
                            pass
                if changed:
                    self._persist_locked()

        return {
            "emptied": True,
            "removed_items": removed_items,
            "freed_bytes": freed_bytes,
            "skipped_items": skipped_items,
        }
