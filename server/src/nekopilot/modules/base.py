"""Shared module execution wrapper enforcing lockdown, token module scope, concurrency, audit logging,
and actionable ToolError reporting back to MCP clients/models."""

from __future__ import annotations

import asyncio
import functools
import inspect
import logging
import re
import time
import uuid
from typing import Any, Callable

from mcp.server.mcpserver.exceptions import ToolError

from nekopilot.runtime import RuntimeState
from nekopilot.security.audit import redact_secrets_in_text
from nekopilot.security.auth import get_current_principal
from nekopilot.security.path_guard import SandboxViolationError

logger = logging.getLogger("nekopilot.tool")

_MAX_ERROR_TEXT_LEN = 800

_SANDBOX_HINTS: dict[str, str] = {
    "SERVER_LOCKED": "Resume the server from NekoPilot Desktop Panic Switch before retrying.",
    "TASK_CANCELLED": "The running automation task was cancelled or stopped by Panic Switch; inspect current state before retrying.",
    "INPUT_LOCK_TIMEOUT": "Another desktop input task currently holds exclusive control; wait for it to finish or cancel it before retrying.",
    "STALE_GUI_REF": "The target window was resized since the last gui_snapshot; call gui_snapshot(window_id=...) again to refresh @uN coordinates before clicking.",
    "MODULE_SCOPE_DENIED": "Re-authorize the token or OAuth session with this module enabled.",
    "PATH_OUTSIDE_SANDBOX": "Call sys_get_capabilities or read resource 'sandbox://capabilities' to inspect allowed workspace roots.",
    "NO_SANDBOX_ROOTS": "Configure at least one allowed workspace root in Sandbox Config.",
    "ROOT_OPERATION_FORBIDDEN": "Target a specific file or subdirectory instead of the sandbox root itself.",
    "SENSITIVE_FILE_BLOCKED": "This path matches sandbox deny_globs and cannot be accessed.",
    "UNC_OR_DEVICE_PATH_BLOCKED": "Use a local path inside an allowed workspace root.",
    "ADS_PATH_BLOCKED": "Remove alternate data stream (colon) syntax from the file path.",
    "FILE_TOO_LARGE": "Read a smaller slice/file or increase modules.filesystem.max_file_size_bytes.",
    "BINARY_FILE_BLOCKED": "This tool only handles UTF-8 text files; for images use fs_read_image.",
    "UNSUPPORTED_IMAGE_FORMAT": "Use a supported image file (.png, .jpg, .jpeg, .webp, .bmp, .gif, .tif, .tiff).",
    "CLIPBOARD_DISABLED": "Enable modules.gui.allow_clipboard in Sandbox Config (or Turbo Mode) to copy images to clipboard.",
    "COMMAND_NOT_ALLOWED": "Call term_list_rules to inspect allowlisted command_ids.",
    "SUBCOMMAND_NOT_ALLOWED": "Call term_list_rules to inspect permitted subcommands for this command_id.",
    "ARG_NOT_ALLOWED": "Call term_list_rules to inspect allowed flags and argument rules.",
    "DANGEROUS_COMMAND_BLOCKED": "Command matched a dangerous-command safety rule; adjust command or terminal policy.",
    "INVALID_CWD": "Pass an existing working directory path.",
    "WINDOW_NOT_ALLOWED": "Call gui_list_windows to get a visible allowlisted window_id.",
    "WINDOW_NOT_FOUND": "Call gui_list_windows to refresh currently available windows.",
    "FULLSCREEN_CAPTURE_BLOCKED": "Pass an allowlisted window_id from gui_list_windows, or enable allow_fullscreen_capture.",
    "FULLSCREEN_INPUT_BLOCKED": "Pass a specific allowlisted window_id, or enable Turbo Mode for global desktop input (window_id=0).",
    "COORDS_OUT_OF_SCREEN": "Use virtual desktop coordinates within screen bounds returned by gui_screenshot(window_id=0).",
    "TRAY_ICON_NOT_FOUND": "Call gui_list_tray_icons(include_taskbar_apps=true) to inspect currently available tray and taskbar icon names.",
    "TRAY_ACCESS_BLOCKED": "System tray inspection/activation requires Turbo Mode (or allow_fullscreen_capture for read-only listing).",
    "DESKTOP_LOCKED": "Unlock the Windows desktop screen (exit Lock Screen / UAC prompt) before retrying GUI or clipboard operations.",
    "GUI_BG_POST_FAILED": "Target window may be elevated (UIPI) or ignore background messages; run NekoPilot as Admin or retry with background=false.",
    "HOTKEY_BLOCKED": "This system hotkey is blocked by GUI safety rules.",
    "TEXT_TOO_LONG": "Split text input into smaller chunks or use paste_via_clipboard=true in Turbo Mode.",
    "CLIPBOARD_LIMIT_EXCEEDED": "Shorten clipboard text or increase modules.gui.max_clipboard_chars.",
    "APP_NOT_ALLOWED": "Call sys_get_capabilities or read resource 'sandbox://capabilities' to inspect configured system.allowed_apps.",
    "APP_ARGS_FORBIDDEN": "Arguments are disabled for this app alias in Sandbox Config.",
    "ELEVATION_NOT_ALLOWED": "Enable modules.system.allow_elevated_launch (or per-app allow_elevate) in Sandbox Config.",
    "RESTART_NOT_ALLOWED": "Enable modules.system.allow_engine_restart in Sandbox Config.",
    "SYSTEM_PROCESS_PROTECTED": "System processes and NekoPilot's own process tree cannot be closed.",
    "PROCESS_NOT_OWNED_OR_ALLOWED": "Only processes launched by NekoPilot or allowlisted apps can be closed.",
    "BROWSER_URL_BLOCKED": "Target URL/protocol or domain is blocked by browser sandbox rules (127.0.0.1:8766 admin plane is always forbidden).",
    "BROWSER_JS_DISABLED": "Enable modules.browser.allow_eval_js in Sandbox Config (or Turbo Mode) to run JavaScript.",
    "BROWSER_NOT_FOUND": "Install Microsoft Edge / Google Chrome or set modules.browser.executable_path in Sandbox Config.",
    "BROWSER_ELEMENT_NOT_FOUND": "Call browser_snapshot to refresh interactive @eN element refs before clicking or typing.",
    "BROWSER_SESSION_ERROR": "Call browser_tabs(action='list') or check whether the local browser debugging port is reachable.",
}


def _sanitize_error_detail(raw: str) -> str:
    cleaned = redact_secrets_in_text(raw or "").strip()
    if len(cleaned) > _MAX_ERROR_TEXT_LEN:
        cleaned = cleaned[:_MAX_ERROR_TEXT_LEN].rstrip() + "... (truncated)"
    return cleaned


def format_tool_failure(
    module_name: str,
    tool_name: str,
    exc: Exception,
) -> tuple[str, str, str]:
    """Classify and sanitize an exception into (error_code, audit_message, model_error_text).

    The returned model_error_text is safe to surface directly to the AI model via MCP ToolError
    (is_error=True) so the model can understand why execution failed and self-correct.
    """
    raw_msg = _sanitize_error_detail(str(exc))

    if isinstance(exc, SandboxViolationError):
        code = (exc.code or "SANDBOX_VIOLATION").strip()
        detail = raw_msg
        prefix = f"{code}:"
        if detail.startswith(prefix):
            detail = detail[len(prefix) :].strip()
        if not detail:
            detail = "Operation blocked by NekoPilot sandbox policy."
        hint = _SANDBOX_HINTS.get(code, "")
        model_text = f"[{code}] {detail}"
        if hint:
            model_text += f" | Hint: {hint}"
        return code, f"{code}: {detail}", model_text

    if isinstance(exc, ToolError):
        detail = raw_msg or f"Tool '{tool_name}' failed."
        return "TOOL_ERROR", detail, detail

    code = "EXECUTION_ERROR"
    hint = ""
    detail = raw_msg or type(exc).__name__

    if isinstance(exc, FileNotFoundError):
        code = "FILE_NOT_FOUND"
        hint = "Verify the path exists via fs_list_dir or fs_search_files."
    elif isinstance(exc, FileExistsError):
        code = "FILE_ALREADY_EXISTS"
        hint = "Pass overwrite=true if you intend to replace the existing file."
    elif isinstance(exc, IsADirectoryError):
        code = "IS_A_DIRECTORY"
        hint = "Target path is a directory; use fs_list_dir instead."
    elif isinstance(exc, NotADirectoryError):
        code = "NOT_A_DIRECTORY"
        hint = "Expected a directory path."
    elif isinstance(exc, PermissionError):
        if getattr(exc, "winerror", None) == 740 or "WinError 740" in raw_msg:
            code = "ELEVATION_REQUIRED"
            hint = "Retry with elevate=true (if allowed) or run NekoPilot in Administrator Mode."
        else:
            code = "PERMISSION_DENIED"
            hint = "Check OS/file permissions or whether the target is locked by another process."
    elif isinstance(exc, re.error):
        code = "INVALID_REGEX"
        hint = "Fix the regular expression syntax and retry."
    elif isinstance(exc, UnicodeError):
        code = "ENCODING_ERROR"
        hint = "Specify a compatible text encoding or verify the file is not binary."
    elif isinstance(exc, TimeoutError):
        code = "TIMEOUT"
        hint = "Increase timeout_sec or narrow the operation scope."
    elif isinstance(exc, ValueError):
        low = raw_msg.lower()
        if tool_name == "fs_edit_file" and "not found" in low:
            code = "TEXT_NOT_FOUND"
            hint = "Call fs_read_file to verify the exact current file content before editing."
        elif tool_name == "fs_edit_file" and "matched" in low:
            code = "AMBIGUOUS_MATCH"
            hint = "Include more surrounding context in old_text or set replace_all=true."
        else:
            code = "INVALID_ARGUMENT"
            hint = "Check the tool parameter values against its schema."
    elif isinstance(exc, OSError):
        winerr = getattr(exc, "winerror", None)
        if winerr == 740:
            code = "ELEVATION_REQUIRED"
            hint = "Administrator elevation is required for this operation."
        elif winerr in (32, 33):
            code = "FILE_IN_USE"
            hint = "Close the program locking this file and retry."
        else:
            code = "OS_ERROR"
            detail = f"{type(exc).__name__}: {raw_msg}" if raw_msg else type(exc).__name__
    else:
        detail = f"{type(exc).__name__}: {raw_msg}" if raw_msg else type(exc).__name__

    model_text = f"[{code}] {detail}"
    if hint and hint not in detail:
        model_text += f" | Hint: {hint}"
    audit_msg = f"{type(exc).__name__}: {raw_msg}" if raw_msg else type(exc).__name__
    return code, audit_msg, model_text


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


def require_filesystem_read_access(runtime: RuntimeState, tool_name: str) -> None:
    """Enforce filesystem module toggle and caller token 'filesystem' scope before cross-module file reads (S2)."""
    if not runtime.config.server.turbo_mode and not runtime.config.modules.filesystem.enabled:
        raise SandboxViolationError(
            "MODULE_DISABLED",
            f"Tool '{tool_name}' requires modules.filesystem.enabled=true to read local files.",
        )
    principal = get_current_principal()
    if principal is not None and "filesystem" not in principal.allowed_modules:
        raise SandboxViolationError(
            "MODULE_SCOPE_DENIED",
            f"Token '{principal.token_id}' does not have 'filesystem' module scope required by '{tool_name}' to read local files.",
        )


def guarded_tool(
    runtime: RuntimeState,
    module_name: str,
    tool_name: str,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Decorator wrapping sync or async MCP tool functions with scope check, concurrency limit,
    audit logging, and structured ToolError forwarding so models always receive clear failure details."""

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
            call_id = uuid.uuid4().hex[:10]
            try:
                client_id = check_tool_access(runtime, module_name, tool_name)
                logger.info("START %s.%s (client=%s, call=%s)", module_name, tool_name, client_id, call_id)
                runtime.begin_tool_call(call_id, module=module_name, tool=tool_name, client_id=client_id)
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
                err_code, audit_msg, model_text = format_tool_failure(module_name, tool_name, exc)
                runtime.record_decision(False)
                runtime.audit.record_sync(
                    client_id=client_id,
                    module=module_name,
                    tool=tool_name,
                    args=bound_args,
                    decision="DENY",
                    status=err_code,
                    duration_ms=duration_ms,
                    message=audit_msg,
                )
                logger.warning(
                    "DENY %s.%s (code=%s, client=%s, %.1fms): %s",
                    module_name,
                    tool_name,
                    err_code,
                    client_id,
                    duration_ms,
                    audit_msg,
                )
                # Raise ToolError so MCP SDK surfaces the sanitized error & hint to the model (is_error=True)
                raise ToolError(model_text) from exc
            except Exception as exc:
                duration_ms = (time.perf_counter() - started) * 1000.0
                err_code, audit_msg, model_text = format_tool_failure(module_name, tool_name, exc)
                runtime.audit.record_sync(
                    client_id=client_id,
                    module=module_name,
                    tool=tool_name,
                    args=bound_args,
                    decision="ALLOW",
                    status=err_code,
                    duration_ms=duration_ms,
                    message=audit_msg,
                )
                logger.error(
                    "ERROR %s.%s (code=%s, client=%s, %.1fms): %s",
                    module_name,
                    tool_name,
                    err_code,
                    client_id,
                    duration_ms,
                    audit_msg,
                )
                if isinstance(exc, ToolError):
                    raise
                raise ToolError(model_text) from exc
            finally:
                runtime.end_tool_call(call_id)

        return async_wrapper

    return decorator
