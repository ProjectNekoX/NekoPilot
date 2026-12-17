"""Exclusive desktop input lock and unified AutomationExecutionGuard facade."""

from __future__ import annotations

import contextlib
import threading
import time
from typing import Any, Callable, Iterator

from nekopilot.security.automation.cancellation import (
    CancellationManager,
    CancellationToken,
)
from nekopilot.security.automation.input_state import InputStateTracker
from nekopilot.security.path_guard import SandboxViolationError


class DesktopInputLock:
    """Reentrant, cancellation-aware exclusive lock preventing concurrent GUI/Game tasks from fighting over input."""

    def __init__(self) -> None:
        self._cond = threading.Condition(threading.Lock())
        self._owner_tid: int | None = None
        self._depth: int = 0
        self._owner_task_id: str = ""
        self._owner_label: str = ""
        self._acquired_at: float | None = None
        self._waiter_count: int = 0

    def notify_all(self) -> None:
        with self._cond:
            self._cond.notify_all()

    @contextlib.contextmanager
    def acquire(
        self,
        owner_task_id: str,
        label: str,
        *,
        token: CancellationToken | None = None,
        timeout_sec: float = 15.0,
    ) -> Iterator[None]:
        """Acquire exclusive desktop input access, waking immediately if token is cancelled."""
        tid = threading.get_ident()
        deadline = time.monotonic() + max(0.05, float(timeout_sec))
        acquired = False

        if token is not None:
            token.raise_if_cancelled()
            # Ensure waiting threads wake immediately when this token is cancelled
            token.on_cancel(self.notify_all)

        with self._cond:
            if self._owner_tid == tid:
                self._depth += 1
                acquired = True
            else:
                self._waiter_count += 1
                try:
                    while self._owner_tid is not None:
                        if token is not None:
                            token.raise_if_cancelled()
                        rem = deadline - time.monotonic()
                        if rem <= 0:
                            holder = self._owner_label or self._owner_task_id or "another task"
                            raise SandboxViolationError(
                                "INPUT_LOCK_TIMEOUT",
                                f"Desktop input is currently busy ({holder}); timed out after {timeout_sec:.1f}s waiting for '{label}'.",
                            )
                        self._cond.wait(timeout=min(rem, 0.05))
                    if token is not None:
                        token.raise_if_cancelled()
                    self._owner_tid = tid
                    self._depth = 1
                    self._owner_task_id = owner_task_id
                    self._owner_label = label
                    self._acquired_at = time.time()
                    acquired = True
                finally:
                    self._waiter_count = max(0, self._waiter_count - 1)

        try:
            yield
        finally:
            if acquired:
                with self._cond:
                    if self._owner_tid == tid:
                        self._depth -= 1
                        if self._depth <= 0:
                            self._owner_tid = None
                            self._depth = 0
                            self._owner_task_id = ""
                            self._owner_label = ""
                            self._acquired_at = None
                            self._cond.notify_all()

    def snapshot(self) -> dict[str, Any]:
        with self._cond:
            return {
                "locked": self._owner_tid is not None,
                "owner_task_id": self._owner_task_id,
                "owner_label": self._owner_label,
                "acquired_at": self._acquired_at,
                "waiter_count": self._waiter_count,
            }


class AutomationExecutionGuard:
    """Unified M0 safety facade shared across GUI, Browser, Agent, and future Game automation."""

    def __init__(self, *, is_locked_fn: Callable[[], bool] | None = None) -> None:
        self.cancellations = CancellationManager(is_locked_fn=is_locked_fn)
        self.input_state = InputStateTracker()
        self.input_lock = DesktopInputLock()

    def on_panic(
        self,
        reason: str = "Triggered by user panic switch",
        *,
        key_up_fn: Callable[[str], None] | None = None,
        mouse_up_fn: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """Immediately cancel all active automation tasks, wake lock waiters, and release held inputs."""
        cancelled_tasks = self.cancellations.cancel_all(reason, is_panic=True)
        self.input_lock.notify_all()
        release_report = self.input_state.release_all(
            reason=f"panic: {reason}",
            key_up_fn=key_up_fn,
            mouse_up_fn=mouse_up_fn,
        )
        return {
            "cancelled_tasks": cancelled_tasks,
            "released_keys": release_report["released_keys"],
            "released_mouse_buttons": release_report["released_mouse_buttons"],
            "release_errors": release_report["errors"],
        }

    def snapshot(self) -> dict[str, Any]:
        active = self.cancellations.list_active()
        return {
            "active_task_count": len(active),
            "active_tasks": active,
            "input_state": self.input_state.snapshot(),
            "input_lock": self.input_lock.snapshot(),
        }
