"""Server assembly: MCPServer + Data Plane (8765) + Isolated Local Admin Plane (8766)."""

from __future__ import annotations

import asyncio
from datetime import datetime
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

from nekopilot import __version__
from nekopilot.admin_api import create_admin_app
from nekopilot.config import AppConfig
from nekopilot.modules.agent import register_agent_module
from nekopilot.modules.browser import register_browser_module
from nekopilot.modules.filesystem import register_filesystem_module
from nekopilot.modules.game import (
    available_capture_backends,
    available_perception_backends,
    register_game_module,
)
from nekopilot.modules.gui import register_gui_module
from nekopilot.modules.image_utils import resolve_vision_bridge_config
from nekopilot.modules.system import register_system_module
from nekopilot.modules.terminal import register_terminal_module
from nekopilot.runtime import RESTART_EXIT_CODE, RuntimeState
from nekopilot.security.gui_guard import get_desktop_lock_status
from nekopilot.security.middleware import McpSecurityMiddleware
from nekopilot.security.oauth import build_oauth_routes

logger = logging.getLogger("nekopilot.server")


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


def build_capabilities_payload(runtime: RuntimeState) -> dict[str, Any]:
    """Build full capability snapshot and operational guidelines for Web & local MCP agents."""
    cfg = runtime.config
    turbo = cfg.server.turbo_mode
    now_local = datetime.now().astimezone()
    today_str = now_local.strftime("%Y-%m-%d")
    now_str = now_local.strftime("%Y-%m-%d %H:%M:%S")
    aliases = list(cfg.modules.filesystem.allowed_roots.keys())
    primary_alias = aliases[0] if aliases else "workspace"
    suggested_dir = f"{primary_alias}/{today_str}"
    vision_configured = bool(resolve_vision_bridge_config()["configured"])

    guidelines: list[dict[str, str]] = [
        {
            "id": "workspace_daily_subdir",
            "title": "在工作区按当天日期建立子目录后再开始工作",
            "rule": (
                f"不要直接在 '{primary_alias}' 根目录散落创建文件或项目；请先按当天本地日期建立子目录"
                f"（推荐 '{suggested_dir}/<任务或项目名>'，fs_write_file 会自动创建父目录），"
                "所有新建、编辑、测试输出与临时文件均收敛在该日期子目录下。"
                "同时避免在工作区内安装 node_modules、.venv 等海量依赖目录，防止文件审计与 Git Diff 扫描过载。"
            ),
        },
        {
            "id": "ephemeral_shell_lifecycle",
            "title": "临时终端生命周期隔离：禁止用终端启动长驻应用",
            "rule": (
                "term_exec 与 term_run_shell 运行在临时子 Shell 及其绑定的 Windows Job Object 中；"
                "一旦命令结束或超时退出，该 Shell 内拉起的所有子进程（包括 Start-Process、cmd /c start、"
                "后台守护服务或桌面 GUI 程序）都会随 Job Object 自动销毁。"
                "启动常驻桌面应用或独立长期进程必须调用 sys_launch_app（脱离 Job Object 并追踪受管 PID）；"
                "执行耗时命令时请设置合理的 timeout_sec（单次上限 600s）或拆分为多个短步骤，避免阻塞超时。"
            ),
        },
        {
            "id": "gui_and_vision_host_compat",
            "title": "Web 宿主纯文本视觉回退与后台静默 GUI 操控",
            "rule": (
                "部分网页端 MCP 宿主会过滤二进制 ImageContent 块；若无法直接看到 gui_screenshot 或 fs_read_image 图片，"
                + (
                    "优先调用 gui_analyze_image（已配置 Vision Bridge，可直接返回纯文本画面理解与 OCR；用户也可在桌面端「设置 → 视觉桥接模型」自动拉取模型、测试连通性与热生效）、"
                    if vision_configured
                    else "优先调用 gui_analyze_image（自动回退本地 WinRT OCR；用户可在桌面端「设置 → 视觉桥接模型」配置并热生效）、"
                )
                + "gui_snapshot（融合 UIA 控件与常驻热复用 WinRT OCR，返回带 @u1/@u2 编号的精简元素表）、gui_ocr_window 或 gui_inspect_ui_tree 获取目标。"
                "后续操作可直接向 gui_mouse_action / gui_keyboard_input / gui_action_batch 传入 ref='@uN' 避免盲猜像素坐标，"
                "并传 observe_after='diff'|'ocr'|'snapshot' 在同一次调用内拿回操作后状态，减少往返耗时。"
                "执行鼠标/键盘操作时默认优先使用 background=true 后台静默派发（不抢用户鼠标和前台焦点）；"
                "gui_ocr_window 与 gui_snapshot 均内置常驻热 OCR Worker 与深色主题自适应反色增强。多步连续操作"
                "（如点击 @u5 → wait_until 等待文字/像素变化 → 输入/粘贴 → 回车 → observe_after 核验）"
                "优先使用 gui_action_batch（最多 25 步，支持 click_text / if_exists_click / retry_foreground_on_no_change=true 后台无响应自动切前台重试）合并为单次调用。"
                "Turbo 模式下可传 window_id=0 进行全桌面坐标/全局热键操作，亦可使用 gui_manage_window、gui_wait_for，"
                "以及 gui_list_tray_icons / gui_tray_action 原生唤醒最小化到系统托盘的 Electron 应用（如 QQ/微信）。"
                "若遇到 [DESKTOP_LOCKED] 说明系统处于锁屏或 UAC 安全桌面，请先提示用户解锁屏幕再继续。"
                "若目标窗口为管理员提权窗口（Windows UIPI 隔离）或 DirectInput/自绘界面导致后台无响应，"
                "再开启 NekoPilot 管理员模式或改用 background=false，并在每步操作后重新读取界面确认状态。"
            ),
        },
        {
            "id": "browser_semantic_automation",
            "title": "网页任务优先使用 browser 模块的 @eN 语义快照",
            "rule": (
                "当 browser 模块已启用时，操控网页请优先使用 browser_navigate + browser_snapshot 获取带 @e1/@e2 编号的"
                "纯文本交互元素列表，再通过 browser_click / browser_type / browser_select / browser_wait 精确操作，"
                "避免用像素截屏盲猜坐标；需要查看页面画面时可用 browser_screenshot（支持 full_page 与 analyze_prompt 纯文本回退）。"
                "注意：浏览器模块永久禁止访问 127.0.0.1:8766 本地管理面。"
            ),
        },
        {
            "id": "safe_file_editing_and_deletion",
            "title": "优先精确局部编辑与软删除保护",
            "rule": (
                "修改已有文本文件时，先用 fs_read_file 核对精确行内容，再用 fs_edit_file 做最小范围查找替换，"
                "避免整文件覆写导致误改与大面积 Diff。删除文件或目录请调用 fs_delete_file（默认软删除移入 "
                ".mcp_trash / .cache/trash 并保留还原元数据），切勿使用终端 rm -rf / del 绕过回收站。"
            ),
        },
        {
            "id": "security_and_transparency",
            "title": "安全边界与操作结果透明回显",
            "rule": (
                "严禁读取或修改 .env、*.key、*.pem 等凭据文件，严禁尝试终止 NekoPilot 自身进程树或访问 "
                "127.0.0.1:8766 管理接口。每次执行本地命令或改动文件后，在回复中向用户清晰展示执行的命令、"
                "目标路径及关键输出摘要。"
            ),
        },
    ]

    return {
        "version": __version__,
        "sandbox_mode": "turbo" if turbo else "strict",
        "turbo_mode": turbo,
        "server_time": {
            "local_date": today_str,
            "local_datetime": now_str,
            "suggested_workspace_dir": suggested_dir,
        },
        "enabled_modules": cfg.modules.enabled_module_names(),
        "filesystem": {
            "enabled": cfg.modules.filesystem.enabled,
            "workspace_aliases": aliases,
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
            "window_scoped_only": not (turbo or cfg.modules.gui.allow_fullscreen_capture),
            "global_desktop_input": turbo,
            "clipboard_enabled": cfg.modules.gui.allow_clipboard or turbo,
            "default_background_mode": cfg.modules.gui.default_background_mode,
            "show_control_indicator": cfg.modules.gui.show_control_indicator,
            "vision_bridge_configured": vision_configured,
            "dark_ui_ocr_enhanced": True,
            "semantic_snapshot": True,
            "persistent_ocr_worker": True,
            "roi_upscale_ocr": True,
            "stale_ref_guard": True,
            "cancellable_tasks": True,
            "input_state_tracking": True,
            "exclusive_input_lock": True,
            "workflow_engine": True,
            "gui_agent_1_0": True,
            "game_automation": {
                "enabled": cfg.modules.gui.enabled,
                "capture_backends": available_capture_backends(),
                "perception_backends": available_perception_backends(),
                "modes": ["L1_UI", "L2_INTERACT"],
            },
            "desktop_locked": bool(get_desktop_lock_status().get("locked")),
            "allowed_window_rules": [
                {"process_name": r.process_name, "title_regex": r.title_regex}
                for r in cfg.modules.gui.allowed_windows
            ],
        },
        "system": {
            "enabled": cfg.modules.system.enabled,
            "allow_elevated_launch": cfg.modules.system.allow_elevated_launch,
            "allow_engine_restart": cfg.modules.system.allow_engine_restart,
            "uwp_app_launch": os.name == "nt",
            "allowed_app_aliases": list(cfg.modules.system.allowed_apps.keys()),
        },
        "browser": {
            "enabled": cfg.modules.browser.enabled,
            "mode": cfg.modules.browser.mode,
            "debug_port": cfg.modules.browser.debug_port,
            "headless": cfg.modules.browser.headless,
            "allow_eval_js": cfg.modules.browser.allow_eval_js or turbo,
            "allowed_domains": list(cfg.modules.browser.allowed_domains),
            "denied_domains": list(cfg.modules.browser.denied_domains),
        },
        "usage_guidelines": guidelines,
    }


def build_mcp_server(runtime: RuntimeState) -> MCPServer:
    """Create MCPServer and dynamically register only enabled modules & tools."""
    cfg = runtime.config
    enabled = cfg.modules.enabled_module_names()
    turbo = cfg.server.turbo_mode
    operational_rules = (
        "CRITICAL OPERATIONAL RULES: "
        "(1) Call 'sys_get_capabilities' (or read 'sandbox://capabilities') first to inspect active permissions, today's date, and rules. "
        "(2) Do NOT create files directly in the 'workspace' root; always create a dated subfolder 'workspace/YYYY-MM-DD/<task>' first and work inside it. "
        "(3) 'term_exec' and 'term_run_shell' run inside an ephemeral Windows Job Object that kills all spawned child processes when the command exits — NEVER use shell commands (Start-Process, cmd /c start, etc.) to launch persistent GUI/background apps; ALWAYS use 'sys_launch_app' instead. "
        "(4) In Web MCP hosts that strip binary images, prefer 'gui_snapshot' (@uN semantic controls+OCR), 'gui_analyze_image', 'gui_ocr_window', or 'gui_inspect_ui_tree'; use 'ref=@uN', 'gui_action_batch' (with wait_until/click_text), and 'observe_after' to minimize round-trips, and default to 'background=true' for non-intrusive GUI actions. "
        "(5) Always show the user the executed command, modified paths, and key stdout/stderr output clearly in your response."
    )
    if turbo:
        instructions = (
            "You are connected to NekoPilot running in TURBO UNRESTRICTED MODE. "
            f"Enabled modules: {', '.join(enabled) if enabled else 'none'}. "
            "All filesystem paths, arbitrary PowerShell/CMD commands (term_run_shell), all desktop windows & "
            "fullscreen screenshots (window_id=0), clipboard, and arbitrary app launch/close are permitted. "
            f"{operational_rules}"
        )
    else:
        instructions = (
            "You are connected to NekoPilot running in STRICT SANDBOX MODE. "
            f"Enabled modules: {', '.join(enabled) if enabled else 'none'}. "
            f"{operational_rules}"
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
        description="Current enabled modules, allowed workspace aliases, command rules, app aliases, and usage guidelines.",
        mime_type="application/json",
    )
    def read_capabilities() -> str:
        return json.dumps(build_capabilities_payload(runtime), ensure_ascii=False, indent=2)

    @mcp.resource(
        "sandbox://workspace/roots",
        name="workspace_roots",
        description="Logical workspace root aliases available to filesystem and terminal tools.",
        mime_type="application/json",
    )
    def read_workspace_roots() -> str:
        aliases = list(cfg.modules.filesystem.allowed_roots.keys())
        return json.dumps({"aliases": aliases}, ensure_ascii=False, indent=2)

    @mcp.prompt(
        name="nekopilot_usage_guide",
        title="NekoPilot MCP 调用规范与能力清单",
        description="获取当前 NekoPilot 能力边界、当天工作目录规范、临时终端生命周期限制与最佳实践。",
    )
    def nekopilot_usage_guide() -> str:
        caps = build_capabilities_payload(runtime)
        lines = [
            f"当前模式：{caps['sandbox_mode'].upper()}（启用模块：{', '.join(caps['enabled_modules'])}）",
            f"推荐当日工作目录：{caps['server_time']['suggested_workspace_dir']}/<任务名>",
            "",
            "调用注意事项：",
        ]
        for idx, item in enumerate(caps["usage_guidelines"], start=1):
            lines.append(f"{idx}. 【{item['title']}】{item['rule']}")
        lines.append("")
        lines.append("完整能力快照 JSON：")
        lines.append(json.dumps(caps, ensure_ascii=False, indent=2))
        return "\n".join(lines)

    # Register enabled capability modules dynamically
    register_filesystem_module(mcp, runtime)
    register_terminal_module(mcp, runtime)
    register_gui_module(mcp, runtime)
    register_agent_module(mcp, runtime)
    register_game_module(mcp, runtime)
    register_system_module(mcp, runtime)
    register_browser_module(mcp, runtime)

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
        _row("  | |\\  |  __/   < (_) |  __/| | | (_) | |_     NekoPilot MCP Engine"),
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

    class _GracefulUvicornServer(uvicorn.Server):
        """Uvicorn server that broadcasts shutdown to long-lived SSE streams immediately on exit signals."""

        def handle_exit(self, sig: int, frame: Any) -> None:
            runtime.notify_shutting_down()
            super().handle_exit(sig, frame)

    # Pass log_config=None & log_level=None so dual uvicorn instances never overwrite each other's loggers;
    # allow 5s graceful drain for in-flight MCP calls while SSE streams exit immediately via notify_shutting_down().
    data_uv = _GracefulUvicornServer(
        uvicorn.Config(
            app=data_app,
            host=config.server.host,
            port=config.server.port,
            log_config=None,
            log_level=None,
            access_log=False,
            use_colors=False,
            timeout_graceful_shutdown=5,
        )
    )
    admin_uv = _GracefulUvicornServer(
        uvicorn.Config(
            app=admin_app,
            host=config.server.admin_host,
            port=config.server.admin_port,
            log_config=None,
            log_level=None,
            access_log=False,
            use_colors=False,
            timeout_graceful_shutdown=5,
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
                from nekopilot.modules.gui_indicator import hide_gui_control_indicator

                hide_gui_control_indicator()
            except Exception:
                pass
            # Wake all long-lived SSE streams (e.g. /admin/audit/stream) immediately before uvicorn drains
            runtime.notify_shutting_down()
            data_uv.should_exit = True
            admin_uv.should_exit = True
            watchdog = threading.Timer(8.0, _force_restart_exit)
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
        try:
            from nekopilot.modules.browser import shutdown_managed_browsers

            await shutdown_managed_browsers()
        except Exception:
            pass
        try:
            from nekopilot.modules.image_utils import shutdown_winrt_ocr_worker

            shutdown_winrt_ocr_worker()
        except Exception:
            pass
        try:
            from nekopilot.modules.game.capture.safe_capture import shutdown_capture_worker

            shutdown_capture_worker()
        except Exception:
            pass
    return RESTART_EXIT_CODE if runtime.restart_requested else 0
