"""CLI entrypoint for NekoPilot (init, serve, check-config)."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Literal

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from local_pc_mcp.config import init_workspace_config, load_config
from local_pc_mcp.runtime import RuntimeState
from local_pc_mcp.server import build_mcp_server, configure_server_logging, run_dual_servers

app = typer.Typer(
    name="local-pc-mcp",
    help="Strict-sandboxed Local PC Control MCP Server for Web Agents.",
    no_args_is_help=True,
)
console = Console()


@app.command("init")
def init_cmd(
    directory: Path = typer.Option(
        Path("."),
        "--dir",
        "-d",
        help="Target directory where config.yaml, .env, and sandbox_workspace will be created.",
    ),
    workspace_name: str = typer.Option(
        "sandbox_workspace",
        "--workspace",
        help="Name of the sandbox workspace subdirectory.",
    ),
    overwrite: bool = typer.Option(
        False,
        "--overwrite",
        help="Overwrite existing config.yaml if present.",
    ),
) -> None:
    """Initialize config.yaml, a high-entropy Bearer token, and an isolated sandbox workspace."""
    try:
        cfg_file, ws_dir, token = init_workspace_config(
            directory, workspace_name=workspace_name, overwrite=overwrite
        )
    except FileExistsError as exc:
        console.print(f"[red]{exc}[/red] (pass --overwrite to replace)")
        raise typer.Exit(code=1)

    console.print(
        Panel.fit(
            f"[bold green]NekoPilot initialized successfully![/bold green]\n\n"
            f"Config:    [cyan]{cfg_file}[/cyan]\n"
            f"Workspace: [cyan]{ws_dir}[/cyan]\n"
            f"Token:     [yellow]{token}[/yellow]\n\n"
            f"Start server with:\n"
            f"  [bold]local-pc-mcp serve --config \"{cfg_file}\"[/bold]",
            title="NekoPilot Init",
        )
    )


@app.command("check-config")
def check_config_cmd(
    config: Path = typer.Option(
        Path("config.yaml"),
        "--config",
        "-c",
        help="Path to config.yaml",
    ),
) -> None:
    """Validate config.yaml and display effective sandbox boundaries."""
    try:
        cfg = load_config(config)
    except Exception as exc:
        console.print(f"[bold red]Configuration error:[/bold red] {exc}")
        raise typer.Exit(code=1)

    table = Table(title="NekoPilot Effective Configuration")
    table.add_column("Section", style="cyan")
    table.add_column("Details", style="white")
    table.add_row(
        "Data Plane",
        f"http://{cfg.server.host}:{cfg.server.port}/mcp (SSE={cfg.server.enable_legacy_sse}, Turbo={cfg.server.turbo_mode})",
    )
    if cfg.server.public_base_url:
        table.add_row("Public Base URL", cfg.server.public_base_url)
    table.add_row(
        "Admin Plane",
        f"http://{cfg.server.admin_host}:{cfg.server.admin_port} (Loopback only)",
    )
    table.add_row(
        "Auth Security",
        f"OAuth={cfg.auth.oauth.enabled}, DeviceTrust2FA={cfg.auth.device_trust.enabled}",
    )
    table.add_row("Enabled Modules", ", ".join(cfg.modules.enabled_module_names()) or "none")
    roots = cfg.resolved_allowed_roots() if cfg.modules.filesystem.enabled else {}
    table.add_row(
        "Sandbox Roots",
        "\n".join(f"{k} -> {v}" for k, v in roots.items()) or "(filesystem disabled)",
    )
    table.add_row("Terminal Rules", ", ".join(cfg.modules.terminal.commands.keys()) or "(none)")
    table.add_row(
        "GUI Allowed Windows",
        ", ".join(r.process_name for r in cfg.modules.gui.allowed_windows) or "(none)",
    )
    table.add_row("Allowed Apps", ", ".join(cfg.modules.system.allowed_apps.keys()) or "(none)")
    console.print(table)


@app.command("serve")
def serve_cmd(
    config: Path = typer.Option(
        Path("config.yaml"),
        "--config",
        "-c",
        help="Path to config.yaml",
    ),
    transport: Literal["http", "stdio"] = typer.Option(
        "http",
        "--transport",
        "-t",
        help="Transport mode: 'http' (Streamable HTTP + SSE + Admin API) or 'stdio' (local CLI debug).",
    ),
) -> None:
    """Start the NekoPilot MCP server."""
    configure_server_logging(split_streams=(transport != "stdio"))
    try:
        cfg = load_config(config)
    except Exception as exc:
        console.print(f"[bold red]Failed to load config:[/bold red] {exc}")
        raise typer.Exit(code=1)

    if transport == "stdio":
        runtime = RuntimeState(cfg, config_path=config.resolve())
        mcp = build_mcp_server(runtime)
        mcp.run(transport="stdio")
        return

    rc = asyncio.run(run_dual_servers(cfg, config_path=config.resolve()))
    if rc:
        raise typer.Exit(code=rc)


if __name__ == "__main__":
    app()
