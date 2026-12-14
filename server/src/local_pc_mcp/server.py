"""Server assembly: MCPServer + Data Plane (8765) + Isolated Local Admin Plane (8766)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import threading
from pathlib import Path
from typing import Any

import uvicorn
from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.types import ASGIApp

from local_pc_mcp import __version__
from local_pc_mcp.admin_api import create_admin_app
from local_pc_mcp.config import AppConfig
from local_pc_mcp.modules.filesystem import register_filesystem_module
from local_pc_mcp.modules.gui import register_gui_module
from local_pc_mcp.modules.image_utils import resolve_vision_bridge_config
from local_pc_mcp.modules.system import register_system_module
from local_pc_mcp.modules.terminal import register_terminal_module
from local_pc_mcp.runtime import RESTART_EXIT_CODE, RuntimeState
from local_pc_mcp.security.middleware import McpSecurityMiddleware
from local_pc_mcp.security.oauth import build_oauth_routes

logger = logging.getLogger("local_pc_mcp.server")


class _StatelessSessionLogFilter(logging.Filter):
    """Drop repetitive per-request 'Terminating session: None' noise in stateless HTTP mode."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno < logging.WARNING:
            msg = record.getMessage()
            if msg == "Terminating session: None":
                return False
        return True


class _MaxLevelFilter(logging.Filter):
    """Allow log records strictly below a given level (used to route INFO/DEBUG to stdout)."""

    def __init__(self, max_level_exclusive: int) -> None:
        super().__init__()
        self._max_level_exclusive = max_level_exclusive

    def filter(self, record: logging.LogRecord) -> bool:
        return record.levelno < self._max_level_exclusive


class _CleanServerFormatter(logging.Formatter):
    """Normalize uvicorn's misleading 'uvicorn.error' logger name to 'uvicorn'."""

    def format(self, record: logging.LogRecord) -> str:
        orig_name = record.name
        if orig_name == "uvicorn.error":
            record.name = "uvicorn"
        try:
            return super().format(record)
        finally:
            record.name = orig_name


def configure_server_logging(*, split_streams: bool = True) -> None:
    """Configure clean, unified logging without stateless session spam or dual-uvicorn clobbering."""
    fmt = _CleanServerFormatter(
        fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for h in list(root.handlers):
        root.removeHandler(h)

    if split_streams:
        out_handler = logging.StreamHandler(sys.stdout)
        out_handler.setLevel(logging.DEBUG)
        out_handler.addFilter(_MaxLevelFilter(logging.WARNING))
        out_handler.setFormatter(fmt)

        err_handler = logging.StreamHandler(sys.stderr)
        err_handler.setLevel(logging.WARNING)
        err_handler.setFormatter(fmt)

        root.addHandler(out_handler)
        root.addHandler(err_handler)
    else:
        # In stdio MCP transport mode, stdout is reserved for JSON-RPC frames
        err_handler = logging.StreamHandler(sys.stderr)
        err_handler.setLevel(logging.DEBUG)
        err_handler.setFormatter(fmt)
        root.addHandler(err_handler)

    # Silence repetitive stateless session teardown noise while preserving real sessions & warnings
    streamable_logger = logging.getLogger("mcp.server.streamable_http")
    streamable_logger.filters = [
        f for f in streamable_logger.filters if not isinstance(f, _StatelessSessionLogFilter)
    ]
    streamable_logger.addFilter(_StatelessSessionLogFilter())

    # Suppress duplicate dual-uvicorn INFO startup banners (Data + Admin planes both log them);
    # keep WARNING/ERROR routed through root handlers so port bind failures and ASGI errors still show up.
    for uv_name in ("uvicorn", "uvicorn.error"):
        uv_logger = logging.getLogger(uv_name)
        uv_logger.handlers = []
        uv_logger.propagate = True
        uv_logger.setLevel(logging.WARNING)
    # Data-plane HTTP access logs are emitted cleanly by McpSecurityMiddleware (avoiding admin_uv polling noise)
    uv_access = logging.getLogger("uvicorn.access")
    uv_access.handlers = []
    uv_access.propagate = False


def build_mcp_server(runtime: RuntimeState) -> MCPServer:
    """Create MCPServer and dynamically register only enabled modules & tools."""
    cfg = runtime.config
    enabled = cfg.modules.enabled_module_names()
    turbo = cfg.server.turbo_mode
    echo_hint = (
        "When executing local commands or modifying files, always show the user the executed command "
        "and key stdout/stderr output clearly in your response."
    )
    if turbo:
        instructions = (
            "You are connected to NekoPilot running in TURBO UNRESTRICTED MODE. "
            f"Enabled modules: {', '.join(enabled) if enabled else 'none'}. "
            "All filesystem paths, arbitrary PowerShell/CMD commands (term_run_shell), all desktop windows & "
            "fullscreen screenshots (window_id=0), clipboard, and arbitrary app launch/close are permitted. "
            f"{echo_hint} Read resource 'sandbox://capabilities' to inspect active capabilities."
        )
    else:
        instructions = (
            "You are connected to NekoPilot running in STRICT SANDBOX MODE. "
            f"Enabled modules: {', '.join(enabled) if enabled else 'none'}. "
            f"{echo_hint} Read resource 'sandbox://capabilities' first to inspect allowed workspace roots, "
            "terminal command rules, GUI allowed windows, and app aliases."
        )

    mcp = MCPServer(
        name="NekoPilot",
        title="NekoPilot Local PC Control MCP Server",
        description="NekoPilot local PC control MCP server for Web agents with strict sandbox and opt-in Turbo Mode.",
        instructions=instructions,
        version=__version__,
    )

    # Register read-only capability discovery resources
    @mcp.resource(
        "sandbox://capabilities",
        name="sandbox_capabilities",
        description="Current enabled modules, allowed workspace aliases, command rules, and app aliases.",
        mime_type="application/json",
    )
    def read_capabilities() -> str:
        payload: dict[str, Any] = {
            "version": __version__,
            "sandbox_mode": "turbo" if turbo else "strict",
            "turbo_mode": turbo,
            "enabled_modules": cfg.modules.enabled_module_names(),
            "filesystem": {
                "enabled": cfg.modules.filesystem.enabled,
                "workspace_aliases": list(cfg.modules.filesystem.allowed_roots.keys()),
                "soft_delete": cfg.modules.filesystem.soft_delete,
                "max_file_size_bytes": cfg.modules.filesystem.max_file_size_bytes,
            },
            "terminal": {
                "enabled": cfg.modules.terminal.enabled,
                "block_dangerous_commands": cfg.modules.terminal.block_dangerous_commands,
                "custom_blocked_patterns_count": len(cfg.modules.terminal.custom_blocked_patterns),
                "allowed_command_ids": list(cfg.modules.terminal.commands.keys()),
            },
            "gui": {
                "enabled": cfg.modules.gui.enabled,
                "window_scoped_only": not cfg.modules.gui.allow_fullscreen_capture,
                "clipboard_enabled": cfg.modules.gui.allow_clipboard,
                "default_background_mode": cfg.modules.gui.default_background_mode,
                "show_control_indicator": cfg.modules.gui.show_control_indicator,
                "vision_bridge_configured": bool(resolve_vision_bridge_config()["configured"]),
                "allowed_window_rules": [
                    {"process_name": r.process_name, "title_regex": r.title_regex}
                    for r in cfg.modules.gui.allowed_windows
                ],
            },
            "system": {
                "enabled": cfg.modules.system.enabled,
                "allow_elevated_launch": cfg.modules.system.allow_elevated_launch,
                "allow_engine_restart": cfg.modules.system.allow_engine_restart,
                "allowed_app_aliases": list(cfg.modules.system.allowed_apps.keys()),
            },
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)

    @mcp.resource(
        "sandbox://workspace/roots",
        name="workspace_roots",
        description="Logical workspace root aliases available to filesystem and terminal tools.",
        mime_type="application/json",
    )
    def read_workspace_roots() -> str:
        aliases = list(cfg.modules.filesystem.allowed_roots.keys())
        return json.dumps({"aliases": aliases}, ensure_ascii=False, indent=2)

    # Register enabled capability modules dynamically
    register_filesystem_module(mcp, runtime)
    register_terminal_module(mcp, runtime)
    register_gui_module(mcp, runtime)
    register_system_module(mcp, runtime)

    return mcp


def build_data_plane_app(mcp: MCPServer, runtime: RuntimeState) -> ASGIApp:
    """Build combined Streamable HTTP (/mcp) + optional legacy SSE (/sse) app wrapped in security middleware."""
    cfg = runtime.config.server
    # Our McpSecurityMiddleware dynamically checks allowed_hosts (including runtime tunnel hosts)
    # and CORS+PNA, so disable static SDK DNS-rebinding rejection to prevent double-blocking tunnels.
    no_sdk_dns_check = TransportSecuritySettings(enable_dns_rebinding_protection=False)

    if cfg.enable_streamable_http:
        app = mcp.streamable_http_app(
            streamable_http_path="/mcp",
            json_response=True,
            stateless_http=True,
            transport_security=no_sdk_dns_check,
            host=cfg.host,
        )
        if cfg.enable_legacy_sse:
            sse_sub = mcp.sse_app(
                sse_path="/sse",
                message_path="/messages/",
                transport_security=no_sdk_dns_check,
                host=cfg.host,
            )
            app.router.routes.extend(sse_sub.routes)
    elif cfg.enable_legacy_sse:
        app = mcp.sse_app(
            sse_path="/sse",
            message_path="/messages/",
            transport_security=no_sdk_dns_check,
            host=cfg.host,
        )
    else:
        raise ValueError("At least one of enable_streamable_http or enable_legacy_sse must be true.")

    # Mount OAuth 2.1 discovery, dynamic registration, authorize, token & revoke routes
    if runtime.oauth.enabled:
        app.router.routes.extend(
            build_oauth_routes(
                runtime.oauth,
                runtime.config,
                audit=runtime.audit,
                device_trust=runtime.device_trust,
            )
        )

    return McpSecurityMiddleware(app, runtime)


def build_startup_banner(config: AppConfig) -> str:
    """Render a distinctive, fixed-width ASCII startup banner for NekoPilot logs."""
    inner_w = 70

    def _row(text: str) -> str:
        if len(text) > inner_w:
            text = text[: inner_w - 3] + "..."
        return f"│{text:<{inner_w}}│"

    mode_str = "TURBO UNRESTRICTED" if config.server.turbo_mode else "STRICT SANDBOX"
    auth_parts: list[str] = []
    if config.auth.oauth.enabled:
        auth_parts.append("OAuth2.1")
    if config.auth.device_trust.enabled:
        auth_parts.append("2FA")
    auth_str = " + ".join(auth_parts) if auth_parts else "Bearer Token"
    sse_str = "Enabled" if config.server.enable_legacy_sse else "Disabled"
    enabled_mods = ", ".join(config.modules.enabled_module_names()) or "none"
    data_url = f"http://{config.server.host}:{config.server.port}/mcp"
    admin_url = f"http://{config.server.admin_host}:{config.server.admin_port} (loopback only)"
    public_url = config.server.public_base_url.strip().rstrip("/")
    ver_tag = f"v{__version__}"

    lines = [
        "╭" + "─" * inner_w + "╮",
        _row("   _   _      _         ____  _ _       _           /\\_/\\"),
        _row(f"  | \\ | | ___| | _____ |  _ \\(_) | ___ | |_        ( ^.^ )  {ver_tag}"),
        _row("  |  \\| |/ _ \\ |/ / _ \\| |_) | | |/ _ \\| __|        > ^ <"),
        _row("  | |\\  |  __/   < (_) |  __/| | | (_) | |_     Local PC MCP Engine"),
        _row("  |_| \\_|\\___|_|\\_\\___/|_|   |_|_|\\___/ \\__|    Sakura Control Core"),
        "├" + "─" * inner_w + "┤",
        _row(f"  Mode    : {mode_str:<26} | Auth : {auth_str}"),
        _row(f"  Data    : {data_url:<26} | SSE  : {sse_str}"),
        _row(f"  Admin   : {admin_url}"),
    ]
    if public_url:
        lines.append(_row(f"  Public  : {public_url}/mcp"))
    lines.append(_row(f"  Modules : {enabled_mods}"))
    lines.append("╰" + "─" * inner_w + "╯")
    return "\n".join(lines)


async def run_dual_servers(config: AppConfig, config_path: Path | None = None) -> int:
    """Run MCP Data Plane (8765) and Local Admin Plane (8766) concurrently in one event loop."""
    configure_server_logging(split_streams=True)
    runtime = RuntimeState(config, config_path=config_path)
    mcp = build_mcp_server(runtime)
    data_app = build_data_plane_app(mcp, runtime)
    admin_app = create_admin_app(runtime)

    # Pass log_config=None & log_level=None so dual uvicorn instances never overwrite each other's loggers;
    # bound graceful shutdown so keep-alive / StreamableHTTP connections never stall controlled restarts.
    data_uv = uvicorn.Server(
        uvicorn.Config(
            app=data_app,
            host=config.server.host,
            port=config.server.port,
            log_config=None,
            log_level=None,
            access_log=False,
            use_colors=False,
            timeout_graceful_shutdown=2,
        )
    )
    admin_uv = uvicorn.Server(
        uvicorn.Config(
            app=admin_app,
            host=config.server.admin_host,
            port=config.server.admin_port,
            log_config=None,
            log_level=None,
            access_log=False,
            use_colors=False,
            timeout_graceful_shutdown=2,
        )
    )

    loop = asyncio.get_running_loop()
    restart_watchdog: list[threading.Timer] = []

    def _schedule_graceful_restart() -> None:
        def _force_restart_exit() -> None:
            logger.warning(
                "Graceful shutdown exceeded timeout during controlled restart; forcing process exit (exit=%d).",
                RESTART_EXIT_CODE,
            )
            try:
                sys.stdout.flush()
                sys.stderr.flush()
            except Exception:
                pass
            os._exit(RESTART_EXIT_CODE)

        def _trigger_exit() -> None:
            logger.info(
                "Controlled engine restart requested; shutting down servers cleanly (exit=%d)...",
                RESTART_EXIT_CODE,
            )
            try:
                from local_pc_mcp.modules.gui_indicator import hide_gui_control_indicator

                hide_gui_control_indicator()
            except Exception:
                pass
            data_uv.should_exit = True
            admin_uv.should_exit = True
            watchdog = threading.Timer(4.0, _force_restart_exit)
            watchdog.daemon = True
            watchdog.start()
            restart_watchdog.append(watchdog)

        # Wait ~350ms so the current MCP HTTP response flushes cleanly to the client before exit
        loop.call_soon_threadsafe(loop.call_later, 0.35, _trigger_exit)

    runtime.set_restart_callback(_schedule_graceful_restart)

    # Emit distinctive NekoPilot ASCII startup banner to stdout (HTTP mode only; never interferes with stdio)
    try:
        sys.stdout.write(build_startup_banner(config) + "\n")
        sys.stdout.flush()
    except Exception:
        pass
    # Brief yield so stdout pipe delivers the full banner cleanly before stderr logs start
    await asyncio.sleep(0.08)

    if config.server.turbo_mode:
        logger.warning(
            "!!! WARNING: TURBO UNRESTRICTED MODE IS ENABLED !!! "
            "All filesystem paths, arbitrary PowerShell/CMD shell execution (term_run_shell), "
            "all desktop windows/fullscreen screenshots, and arbitrary app control are UNLOCKED."
        )

    enabled_mods = ",".join(config.modules.enabled_module_names()) or "none"
    public_url = config.server.public_base_url.strip().rstrip("/")
    public_part = f" | Public={public_url}/mcp" if public_url else ""
    logger.info(
        "Starting NekoPilot Data Plane on http://%s:%d/mcp%s "
        "(SSE=%s, Turbo=%s, OAuth=%s, DeviceTrust=%s, Modules=%s) | Admin Plane on http://%s:%d",
        config.server.host,
        config.server.port,
        public_part,
        config.server.enable_legacy_sse,
        config.server.turbo_mode,
        config.auth.oauth.enabled,
        config.auth.device_trust.enabled,
        enabled_mods,
        config.server.admin_host,
        config.server.admin_port,
    )

    try:
        await asyncio.gather(data_uv.serve(), admin_uv.serve())
    finally:
        for t in restart_watchdog:
            t.cancel()
    return RESTART_EXIT_CODE if runtime.restart_requested else 0
