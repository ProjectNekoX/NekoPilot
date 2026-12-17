"""Task-level cancellation tokens and global panic cancellation manager for automation loops."""

from __future__ import annotations

import contextlib
import threading
import time
import uuid
from typing import Any, Callable, Iterator

from nekopilot.security.path_guard import SandboxViolationError


class TaskCancelledError(SandboxViolationError):
    """Raised when an in-flight automation task is cancelled by user request or Panic Lockdown."""

    def __init__(
        self,
        message: str,
        *,
        task_id: str = "",
        reason: str = "",
        is_panic: bool = False,
    ) -> None:
        self.task_id = task_id
        self.reason = reason or message
        self.is_panic = is_panic
        super().__init__("TASK_CANCELLED", message)


class CancellationToken:
    """Thread-safe cooperative cancellation token with sub-millisecond interruptible sleep."""

    def __init__(
        self,
        *,
        task_id: str = "",
        label: str = "",
        timeout_sec: float | None = None,
        is_locked_fn: Callable[[], bool] | None = None,
        parent_token: "CancellationToken | None" = None,
    ) -> None:
        self.parent_token = parent_token
        self.task_id: str = (task_id or "").strip() or f"task-{uuid.uuid4().hex[:10]}"
        self.label: str = (label or "automation").strip()
        self.created_at: float = time.time()
        self.deadline: float | None = (
            time.monotonic() + float(timeout_sec)
            if timeout_sec is not None and float(timeout_sec) > 0
            else None
        )
        self._is_locked_fn = is_locked_fn
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._reason: str = ""
        self._is_panic: bool = False
        self._cancelled_at: float | None = None
        self._callbacks: list[Callable[[], None]] = []
        if parent_token is not None:
            parent_token.on_cancel(
                lambda: self.cancel(
                    parent_token.reason or "Parent automation task cancelled",
                    is_panic=parent_token.is_panic,
                )
            )

    @property
    def is_cancelled(self) -> bool:
        if self._event.is_set():
            return True
        if self._is_locked_fn is not None:
            try:
                if self._is_locked_fn():
                    self.cancel("Server is locked down by user panic switch.", is_panic=True)
                    return True
            except Exception:
                pass
        return False

    @property
    def is_expired(self) -> bool:
        return self.deadline is not None and time.monotonic() >= self.deadline

    @property
    def reason(self) -> str:
        with self._lock:
            return self._reason

    @property
    def is_panic(self) -> bool:
        with self._lock:
            return self._is_panic

    @property
    def event(self) -> threading.Event:
        return self._event

    def on_cancel(self, callback: Callable[[], None]) -> None:
        """Register a cleanup callback executed immediately when cancelled (or right now if already cancelled)."""
        run_now = False
        with self._lock:
            if self._event.is_set():
                run_now = True
            else:
                self._callbacks.append(callback)
        if run_now:
            try:
                callback()
            except Exception:
                pass

    def cancel(self, reason: str = "Cancelled by request", *, is_panic: bool = False) -> bool:
        """Mark this token as cancelled and wake all waiters immediately. Returns True on first cancel."""
        callbacks: list[Callable[[], None]] = []
        with self._lock:
            if self._event.is_set():
                return False
            self._reason = (reason or "Cancelled").strip()
            self._is_panic = bool(is_panic)
            self._cancelled_at = time.time()
            callbacks = list(self._callbacks)
            self._callbacks.clear()
            self._event.set()
        for cb in callbacks:
            try:
                cb()
            except Exception:
                pass
        return True

    def raise_if_cancelled(self) -> None:
        """Raise for parent cancellation first, then this token's cancellation/deadline."""
        if self.parent_token is not None:
            self.parent_token.raise_if_cancelled()
        if self.is_cancelled:
            with self._lock:
                reason = self._reason or "Cancelled"
                is_panic = self._is_panic
            prefix = "Aborted by Panic Lockdown" if is_panic else "Automation task cancelled"
            raise TaskCancelledError(
                f"{prefix} (task_id={self.task_id}, label={self.label}): {reason}",
                task_id=self.task_id,
                reason=reason,
                is_panic=is_panic,
            )
        if self.is_expired:
            raise TimeoutError(f"Automation task '{self.label}' ({self.task_id}) exceeded deadline.")

    def sleep(self, seconds: float) -> None:
        """Interruptible sleep that wakes immediately on cancellation or panic."""
        self.raise_if_cancelled()
        duration = float(seconds)
        if duration <= 0:
            return
        if self.deadline is not None:
            rem_deadline = self.deadline - time.monotonic()
            if rem_deadline <= 0:
                self.raise_if_cancelled()
            wait_sec = min(duration, rem_deadline)
        else:
            wait_sec = duration

        if self._event.wait(timeout=wait_sec):
            self.raise_if_cancelled()
        self.raise_if_cancelled()

    def to_dict(self) -> dict[str, Any]:
        with self._lock:
            return {
                "task_id": self.task_id,
                "label": self.label,
                "created_at": self.created_at,
                "cancelled": self._event.is_set(),
                "is_panic": self._is_panic,
                "reason": self._reason,
                "cancelled_at": self._cancelled_at,
            }


class CancellationManager:
    """Registry tracking all active cancellable automation tasks so Panic can abort them instantly."""

    def __init__(self, *, is_locked_fn: Callable[[], bool] | None = None) -> None:
        self._lock = threading.Lock()
        self._tokens: dict[str, CancellationToken] = {}
        self._history: list[dict[str, Any]] = []
        self._is_locked_fn = is_locked_fn

    def set_locked_checker(self, is_locked_fn: Callable[[], bool] | None) -> None:
        with self._lock:
            self._is_locked_fn = is_locked_fn

    def register(self, token: CancellationToken) -> CancellationToken:
        with self._lock:
            self._tokens[token.task_id] = token
        return token

    def unregister(self, task_id: str) -> None:
        with self._lock:
            tok = self._tokens.pop(task_id, None)
            if tok is not None and tok.is_cancelled:
                self._history.append(tok.to_dict())
                if len(self._history) > 50:
                    self._history = self._history[-50:]

    def create_token(
        self,
        label: str,
        *,
        task_id: str = "",
        timeout_sec: float | None = None,
    ) -> CancellationToken:
        with self._lock:
            locked_fn = self._is_locked_fn
        tok = CancellationToken(
            task_id=task_id,
            label=label,
            timeout_sec=timeout_sec,
            is_locked_fn=locked_fn,
        )
        tok.raise_if_cancelled()
        return self.register(tok)

    @contextlib.contextmanager
    def scoped_token(
        self,
        label: str,
        *,
        task_id: str = "",
        timeout_sec: float | None = None,
    ) -> Iterator[CancellationToken]:
        tok = self.create_token(label, task_id=task_id, timeout_sec=timeout_sec)
        try:
            yield tok
        finally:
            self.unregister(tok.task_id)

    def cancel_task(
        self, task_id: str, reason: str = "Cancelled by request", *, is_panic: bool = False
    ) -> bool:
        with self._lock:
            tok = self._tokens.get(task_id)
        if tok is None:
            return False
        return tok.cancel(reason, is_panic=is_panic)

    def cancel_all(
        self, reason: str = "Triggered by user panic switch", *, is_panic: bool = True
    ) -> list[str]:
        with self._lock:
            active = list(self._tokens.values())
        cancelled_ids: list[str] = []
        for tok in active:
            if tok.cancel(reason, is_panic=is_panic):
                cancelled_ids.append(tok.task_id)
        return cancelled_ids

    def list_active(self) -> list[dict[str, Any]]:
        with self._lock:
            return [tok.to_dict() for tok in self._tokens.values()]

    def recent_cancellations(self, limit: int = 10) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._history[-max(1, limit) :])
