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
    # NekoPilot and common third-party API token prefixes
    (
        re.compile(
            r"\b(?:lpcmcp|lpcoauth|lpcref|lpccode|lpcsec)_[A-Za-z0-9_-]{8,}\b"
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


class AuditLogger:
    """Thread-safe JSONL writer + async pub/sub queue for live desktop streaming."""

    def __init__(self, log_path: Path, max_memory_events: int = 500) -> None:
        self.log_path = log_path
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._file_lock = threading.Lock()
        self._recent: deque[dict[str, Any]] = deque(maxlen=max_memory_events)
        self._subscribers: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = (
            set()
        )
        self._sub_lock = threading.Lock()
        self._load_tail()

    def _load_tail(self) -> None:
        if not self.log_path.exists():
            return
        try:
            lines = self.log_path.read_text(encoding="utf-8").splitlines()
            for line in lines[-self._recent.maxlen :]:
                if line.strip():
                    try:
                        self._recent.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        except Exception:
            pass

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
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as fh:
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
    ) -> list[dict[str, Any]]:
        with self._file_lock:
            items = list(self._recent)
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
