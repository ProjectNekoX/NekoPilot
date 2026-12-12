"""Shared module execution wrapper enforcing lockdown, token module scope, concurrency, and audit logging."""

from __future__ import annotations

import asyncio
import functools
import inspect
import logging
import time
from typing import Any, Callable

from local_pc_mcp.runtime import RuntimeState
from local_pc_mcp.security.auth import get_current_principal
from local_pc_mcp.security.path_guard import SandboxViolationError

logger = logging.getLogger("local_pc_mcp.tool")


def check_tool_access(runtime: RuntimeState, module_name: str, tool_name: str) -> str:
    """Verify lockdown status and caller token scope before running a tool.

    Returns client_id for audit logging.
    """
    if runtime.is_locked_down:
        raise SandboxViolationError("SERVER_LOCKED", "Server is locked down by user panic switch.")

    principal = get_current_principal()
    if principal is None:
        # stdio local mode has no HTTP bearer header
        return "local-stdio"

    if module_name not in principal.allowed_modules:
        raise SandboxViolationError(
            "MODULE_SCOPE_DENIED",
            f"Token '{principal.token_id}' does not have permission for module '{module_name}'.",
        )
    return principal.token_id


def guarded_tool(
    runtime: RuntimeState,
    module_name: str,
    tool_name: str,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Decorator wrapping sync or async MCP tool functions with scope check, concurrency limit, and audit log."""

    def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        is_coro = inspect.iscoroutinefunction(fn)
        sig = inspect.signature(fn)

        @functools.wraps(fn)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            started = time.perf_counter()
            bound_args: dict[str, Any] = {}
            try:
                ba = sig.bind_partial(*args, **kwargs)
                bound_args = dict(ba.arguments)
            except Exception:
                bound_args = dict(kwargs)

            client_id = "unknown"
            try:
                client_id = check_tool_access(runtime, module_name, tool_name)
                async with runtime.concurrency_semaphore:
                    if is_coro:
                        result = await fn(*args, **kwargs)
                    else:
                        result = await asyncio.to_thread(fn, *args, **kwargs)
                duration_ms = (time.perf_counter() - started) * 1000.0
                runtime.record_decision(True)
                runtime.audit.record_sync(
                    client_id=client_id,
                    module=module_name,
                    tool=tool_name,
                    args=bound_args,
                    decision="ALLOW",
                    status="OK",
                    duration_ms=duration_ms,
                )
                logger.info(
                    "ALLOW %s.%s (client=%s, %.1fms)",
                    module_name,
                    tool_name,
                    client_id,
                    duration_ms,
                )
                return result
            except SandboxViolationError as exc:
                duration_ms = (time.perf_counter() - started) * 1000.0
                runtime.record_decision(False)
                runtime.audit.record_sync(
                    client_id=client_id,
                    module=module_name,
                    tool=tool_name,
                    args=bound_args,
                    decision="DENY",
                    status=exc.code,
                    duration_ms=duration_ms,
                    message=str(exc),
                )
                logger.warning(
                    "DENY %s.%s (code=%s, client=%s, %.1fms): %s",
                    module_name,
                    tool_name,
                    exc.code,
                    client_id,
                    duration_ms,
                    exc,
                )
                raise
            except Exception as exc:
                duration_ms = (time.perf_counter() - started) * 1000.0
                runtime.audit.record_sync(
                    client_id=client_id,
                    module=module_name,
                    tool=tool_name,
                    args=bound_args,
                    decision="ALLOW",
                    status="ERROR",
                    duration_ms=duration_ms,
                    message=f"{type(exc).__name__}: {exc}",
                )
                logger.error(
                    "ERROR %s.%s (client=%s, %.1fms): %s: %s",
                    module_name,
                    tool_name,
                    client_id,
                    duration_ms,
                    type(exc).__name__,
                    exc,
                )
                raise

        return async_wrapper

    return decorator
