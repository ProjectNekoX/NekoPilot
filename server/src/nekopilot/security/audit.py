"""Append-only JSONL audit logger with real-time async SSE broadcast."""

from __future__ import annotations

import asyncio
import json
import re
import threading
import uuid
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_SECRET_KEY_KEYWORDS = (
    "token",
    "password",
    "passwd",
    "secret",
    "apikey",
    "api_key",
    "authorization",
    "passcode",
    "private_key",
    "credential",
    "device_proof",
)

_SECRET_VALUE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # Authorization headers and Bearer/Basic credentials
    (
        re.compile(r"(?i)(authorization\s*[:=]\s*(?:bearer|basic)\s+)([^\s'\",;]+)"),
        r"\1***REDACTED***",
    ),
    (
        re.compile(r"(?i)(\bbearer\s+)([A-Za-z0-9._~+/=-]{8,})"),
        r"\1***REDACTED***",
    ),
    # Signed device proofs (header/cookie or raw v1/v2 proof strings)
    (
        re.compile(r"(?i)((?:x-device-proof|nekopilot_device_proof)\s*[:=]\s*['\"]?)([^\s'\",;&]+)"),
        r"\1***REDACTED***",
    ),
    (
        re.compile(r"\bv[12]\.dev_[A-Za-z0-9_:-]{6,64}\.[A-Za-z0-9._:-]{6,64}(?:\.\d{9,12})?\.[0-9a-fA-F]{64}\b"),
        "***REDACTED***",
    ),
    # NekoPilot and common third-party API token prefixes
    (
        re.compile(
            r"\b(?:nekomcp|nekooauth|nekoref|nekocode|nekosec|neko_csec|lpcmcp|lpcoauth|lpcref|lpccode|lpcsec|lpc_csec)_[A-Za-z0-9_-]{8,}\b"
            r"|\bsk-[A-Za-z0-9_-]{16,}\b"
            r"|\bgh[pousr]_[A-Za-z0-9]{20,}\b"
            r"|\bAIza[0-9A-Za-z_-]{20,}\b"
        ),
        "***REDACTED***",
    ),
    # CLI flags like --token=abc, --password secret, -p secret
    (
        re.compile(
            r"(?i)(--?(?:token|password|passwd|pwd|secret|api[-_]?key|access[-_]?token|refresh[-_]?token|client[-_]?secret|passcode))(\s*=\s*|\s+)([^\s'\",;]+)"
        ),
        r"\1\2***REDACTED***",
    ),
    # Key-value pairs in text/commands like password=xxx, api_key: xxx
    (
        re.compile(
            r"(?i)(\b(?:password|passwd|secret|client_secret|api_key|apikey|access_token|refresh_token|approval_passcode|token)\s*[:=]\s*['\"]?)([^\s'\",;&]+)"
        ),
        r"\1***REDACTED***",
    ),
]


def redact_secrets_in_text(text: str) -> str:
    """Mask common tokens, passwords, and Bearer credentials embedded inside free-form text."""
    if not text:
        return text
    out = text
    for pat, repl in _SECRET_VALUE_PATTERNS:
        out = pat.sub(repl, out)
    return out


def _sanitize_value(val: Any, max_str_len: int, depth: int) -> Any:
    if depth >= 6:
        return "... (max depth)"
    if isinstance(val, str):
        masked = redact_secrets_in_text(val)
        if len(masked) > max_str_len:
            return f"{masked[:max_str_len]}... ({len(masked)} chars)"
        return masked
    if isinstance(val, dict):
        cleaned: dict[str, Any] = {}
        for k, v in val.items():
            key_str = str(k)
            if key_str == "ctx":
                continue
            if any(s in key_str.lower() for s in _SECRET_KEY_KEYWORDS):
                cleaned[key_str] = "***REDACTED***"
            else:
                cleaned[key_str] = _sanitize_value(v, max_str_len, depth + 1)
        return cleaned
    if isinstance(val, (list, tuple)):
        items = [_sanitize_value(item, max_str_len, depth + 1) for item in val[:20]]
        if len(val) > 20:
            items.append(f"... (+{len(val) - 20} items)")
        return items
    if isinstance(val, (int, float, bool, type(None))):
        return val
    return redact_secrets_in_text(str(val))[:max_str_len]


def sanitize_args(args: dict[str, Any], max_str_len: int = 240) -> dict[str, Any]:
    """Recursively truncate large payloads and mask secret keys & inline credentials before audit logging."""
    result = _sanitize_value(args, max_str_len=max_str_len, depth=0)
    return result if isinstance(result, dict) else {}


_DATE_STR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class AuditLogger:
    """Thread-safe daily-rotated JSONL writer + async pub/sub queue for live desktop streaming."""

    def __init__(self, log_path: Path, max_memory_events: int = 500) -> None:
        self.log_path = log_path
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._stem = log_path.stem or "audit"
        self._suffix = log_path.suffix or ".jsonl"
        self._daily_name_re = re.compile(
            rf"^{re.escape(self._stem)}-(\d{{4}}-\d{{2}}-\d{{2}}){re.escape(self._suffix)}$"
        )
        self._file_lock = threading.Lock()
        self._recent: deque[dict[str, Any]] = deque(maxlen=max_memory_events)
        self._active_date: str = self.today_str()
        self._subscribers: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = (
            set()
        )
        self._sub_lock = threading.Lock()
        self._load_tail()

    @staticmethod
    def today_str() -> str:
        """Return current local calendar date string (YYYY-MM-DD)."""
        return datetime.now().astimezone().strftime("%Y-%m-%d")

    def path_for_date(self, date_str: str) -> Path:
        cleaned = date_str.strip()
        if cleaned == "legacy":
            return self.log_path
        if not _DATE_STR_RE.match(cleaned):
            raise ValueError(f"Invalid audit log date: {date_str!r} (expected YYYY-MM-DD or 'legacy')")
        return self.log_path.parent / f"{self._stem}-{cleaned}{self._suffix}"

    @property
    def current_log_path(self) -> Path:
        return self.path_for_date(self.today_str())

    def _read_events_from_file(self, path: Path, max_tail: int | None = None) -> list[dict[str, Any]]:
        if not path.exists():
            return []
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except Exception:
            return []
        if max_tail is not None and len(lines) > max_tail:
            lines = lines[-max_tail:]
        events: list[dict[str, Any]] = []
        for line in lines:
            if not line.strip():
                continue
            try:
                parsed = json.loads(line)
                if isinstance(parsed, dict):
                    events.append(parsed)
            except json.JSONDecodeError:
                continue
        return events

    def _load_tail(self) -> None:
        today = self.today_str()
        self._active_date = today
        self._recent.clear()
        daily_path = self.path_for_date(today)
        for ev in self._read_events_from_file(daily_path, max_tail=self._recent.maxlen):
            self._recent.append(ev)

    def _ensure_active_day_locked(self) -> str:
        today = self.today_str()
        if today != self._active_date:
            self._active_date = today
            self._recent.clear()
            daily_path = self.path_for_date(today)
            for ev in self._read_events_from_file(daily_path, max_tail=self._recent.maxlen):
                self._recent.append(ev)
        return today

    def list_dates(self) -> list[dict[str, Any]]:
        """List all available daily audit log files (newest first) plus legacy single-file archive if present."""
        today = self.today_str()
        entries: dict[str, dict[str, Any]] = {}
        legacy_entry: dict[str, Any] | None = None

        def _count_lines(path: Path) -> tuple[int, int]:
            try:
                st = path.stat()
                size = int(st.st_size)
                if size == 0:
                    return 0, 0
                with path.open("rb") as fh:
                    count = sum(1 for raw in fh if raw.strip())
                return count, size
            except OSError:
                return 0, 0

        with self._file_lock:
            parent = self.log_path.parent
            if parent.exists():
                for child in parent.iterdir():
                    if not child.is_file():
                        continue
                    m = self._daily_name_re.match(child.name)
                    if m:
                        d_str = m.group(1)
                        cnt, sz = _count_lines(child)
                        entries[d_str] = {
                            "date": d_str,
                            "filename": child.name,
                            "count": cnt,
                            "size_bytes": sz,
                            "is_today": d_str == today,
                            "is_legacy": False,
                        }
                if self.log_path.exists() and self.log_path.is_file():
                    cnt, sz = _count_lines(self.log_path)
                    if cnt > 0:
                        legacy_entry = {
                            "date": "legacy",
                            "filename": self.log_path.name,
                            "count": cnt,
                            "size_bytes": sz,
                            "is_today": False,
                            "is_legacy": True,
                        }

        if today not in entries:
            entries[today] = {
                "date": today,
                "filename": self.path_for_date(today).name,
                "count": 0,
                "size_bytes": 0,
                "is_today": True,
                "is_legacy": False,
            }

        ordered = [entries[k] for k in sorted(entries.keys(), reverse=True)]
        if legacy_entry is not None:
            ordered.append(legacy_entry)
        return ordered

    def record_sync(
        self,
        *,
        client_id: str,
        module: str,
        tool: str,
        args: dict[str, Any],
        decision: str,
        status: str,
        duration_ms: float,
        message: str = "",
    ) -> dict[str, Any]:
        event = {
            "id": uuid.uuid4().hex[:12],
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "client_id": client_id,
            "module": module,
            "tool": tool,
            "args": sanitize_args(args),
            "decision": decision,
            "status": status,
            "duration_ms": round(duration_ms, 2),
            "message": redact_secrets_in_text(message)[:500],
        }
        line = json.dumps(event, ensure_ascii=False)
        with self._file_lock:
            today = self._ensure_active_day_locked()
            target_path = self.path_for_date(today)
            target_path.parent.mkdir(parents=True, exist_ok=True)
            with target_path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
            self._recent.append(event)

        self._broadcast(event)
        return event

    def _broadcast(self, event: dict[str, Any]) -> None:
        with self._sub_lock:
            subs = list(self._subscribers)
        for loop, queue in subs:
            if loop.is_closed():
                continue
            try:
                loop.call_soon_threadsafe(_safe_put, queue, event)
            except Exception:
                pass

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=200)
        with self._sub_lock:
            self._subscribers.add((loop, queue))
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        with self._sub_lock:
            to_remove = [item for item in self._subscribers if item[1] is queue]
            for item in to_remove:
                self._subscribers.discard(item)

    def recent(
        self,
        limit: int = 100,
        module: str | None = None,
        decision: str | None = None,
        date: str | None = None,
    ) -> list[dict[str, Any]]:
        cleaned_date = (date or "").strip()
        with self._file_lock:
            today = self._ensure_active_day_locked()
            if not cleaned_date or cleaned_date == today:
                items = list(self._recent)
            else:
                target_path = self.path_for_date(cleaned_date)
                items = self._read_events_from_file(target_path)
        if module:
            items = [e for e in items if e.get("module") == module]
        if decision:
            items = [e for e in items if e.get("decision") == decision]
        return items[-limit:]


def _safe_put(queue: asyncio.Queue[dict[str, Any]], item: dict[str, Any]) -> None:
    if queue.full():
        try:
            queue.get_nowait()
        except asyncio.QueueEmpty:
            pass
    try:
        queue.put_nowait(item)
    except asyncio.QueueFull:
        pass
