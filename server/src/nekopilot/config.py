"""Pydantic v2 configuration models and safety validators for NekoPilot."""

from __future__ import annotations

import os
import secrets
from pathlib import Path
from typing import Literal

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator, model_validator


class ServerConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = Field(default=8765, ge=1024, le=65535)
    admin_host: str = "127.0.0.1"
    admin_port: int = Field(default=8766, ge=1024, le=65535)
    # Optional external HTTPS base URL for third-party tunnels (cpolar/ngrok/FRP), e.g. https://your-tunnel.example.com
    public_base_url: str = ""
    # High-risk unrestricted mode: bypasses sandbox allowlists & enables arbitrary shell/path/GUI access
    turbo_mode: bool = False
    enable_streamable_http: bool = True
    enable_legacy_sse: bool = True
    allowed_hosts: list[str] = Field(
        default_factory=lambda: ["127.0.0.1:8765", "localhost:8765"]
    )
    cors_allowed_origins: list[str] = Field(
        default_factory=lambda: [
            "http://localhost:3000",
            "http://localhost:5173",
            "http://127.0.0.1:3000",
        ]
    )
    rate_limit_per_minute: int = Field(default=60, ge=1, le=6000)
    max_concurrency: int = Field(default=4, ge=1, le=64)
    audit_log_path: str = "./logs/audit.jsonl"
    cache_dir: str = "./.cache"
    panic_hotkey: str = "ctrl+alt+shift+k"

    @field_validator("admin_host")
    @classmethod
    def enforce_admin_loopback(cls, value: str) -> str:
        if value not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("admin_host must stay bound to loopback (127.0.0.1 / localhost)")
        return value

    @model_validator(mode="after")
    def ensure_distinct_ports(self) -> "ServerConfig":
        if self.port == self.admin_port:
            raise ValueError("server.port and server.admin_port must be distinct")
        return self


class TokenEntry(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    token_env: str = ""
    token: str = ""
    allowed_modules: list[Literal["filesystem", "terminal", "gui", "system", "browser"]] = Field(
        default_factory=lambda: ["filesystem", "system"]
    )

    def resolve_secret(self) -> str:
        if self.token_env:
            env_val = os.environ.get(self.token_env, "").strip()
            if env_val:
                return env_val
        return self.token.strip()


class OAuthConfig(BaseModel):
    enabled: bool = True
    allow_dynamic_registration: bool = True
    # Passcode required on the local browser consent page to approve OAuth authorization
    approval_passcode_env: str = ""
    approval_passcode: str = ""
    # Optional static client for platforms that require pre-configured Client ID / Secret
    static_client_id: str = "nekopilot-client"
    static_client_secret_env: str = ""
    static_client_secret: str = ""
    static_redirect_uris: list[str] = Field(default_factory=list)
    access_token_ttl_sec: int = Field(default=3600, ge=60, le=86400)
    refresh_token_ttl_sec: int = Field(default=2_592_000, ge=300, le=31_536_000)
    passcode_refresh_interval_sec: int = Field(default=60, ge=0, le=3600)
    passcode_grace_sec: int = Field(default=15, ge=0, le=120)
    passcode_max_failures: int = Field(default=5, ge=1, le=20)
    passcode_lockout_sec: int = Field(default=30, ge=0, le=600)
    store_path: str = "./logs/oauth_store.json"

    def resolve_approval_passcode(self) -> str:
        if self.approval_passcode_env:
            env_val = os.environ.get(self.approval_passcode_env, "").strip()
            if env_val:
                return env_val
        return self.approval_passcode.strip()

    def resolve_static_client_secret(self) -> str:
        if self.static_client_secret_env:
            env_val = os.environ.get(self.static_client_secret_env, "").strip()
            if env_val:
                return env_val
        return self.static_client_secret.strip()


class DeviceTrustConfig(BaseModel):
    enabled: bool = True
    require_device_signature: bool = True
    device_proof_ttl_sec: int = Field(default=2_592_000, ge=300, le=31_536_000)
    approval_timeout_sec: int = Field(default=180, ge=30, le=600)
    store_path: str = "./logs/trusted_devices.json"


class AuthConfig(BaseModel):
    tokens: list[TokenEntry] = Field(default_factory=list)
    oauth: OAuthConfig = Field(default_factory=OAuthConfig)
    device_trust: DeviceTrustConfig = Field(default_factory=DeviceTrustConfig)


class FilesystemModuleConfig(BaseModel):
    enabled: bool = True
    allowed_roots: dict[str, str] = Field(
        default_factory=lambda: {"workspace": "./sandbox_workspace"}
    )
    allow_dangerous_root: bool = False
    deny_globs: list[str] = Field(
        default_factory=lambda: [
            "**/.env",
            "**/.env.*",
            "**/*.key",
            "**/*.pem",
            "**/.git/config",
        ]
    )
    max_file_size_bytes: int = Field(default=1_048_576, ge=1024, le=50_000_000)
    soft_delete: bool = True
    disabled_tools: list[str] = Field(default_factory=list)


class CommandRuleConfig(BaseModel):
    executable: str = Field(min_length=1)
    description: str = ""
    allowed_subcommands: list[str] = Field(default_factory=list)
    denied_flags: list[str] = Field(default_factory=list)
    max_timeout_sec: int = Field(default=30, ge=1, le=300)


class TerminalModuleConfig(BaseModel):
    enabled: bool = False
    default_timeout_sec: int = Field(default=30, ge=1, le=300)
    max_output_bytes: int = Field(default=65536, ge=1024, le=1_048_576)
    block_dangerous_commands: bool = True
    custom_blocked_patterns: list[str] = Field(default_factory=list)
    allowed_env_vars: list[str] = Field(
        default_factory=lambda: [
            "PATH",
            "SYSTEMROOT",
            "TEMP",
            "TMP",
            "PYTHONUTF8",
            "PATHEXT",
            "COMSPEC",
        ]
    )
    disabled_tools: list[str] = Field(default_factory=list)
    commands: dict[str, CommandRuleConfig] = Field(default_factory=dict)


class WindowRuleConfig(BaseModel):
    process_name: str = Field(min_length=1)
    title_regex: str = ".*"


class GameAccelerationConfig(BaseModel):
    enable_dxgi: bool = False
    enable_opencv: bool = False
    enable_onnxruntime: bool = False


class GuiModuleConfig(BaseModel):
    enabled: bool = False
    allow_fullscreen_capture: bool = False
    allow_clipboard: bool = False
    default_background_mode: bool = False
    show_control_indicator: bool = True
    max_clipboard_chars: int = Field(default=0, ge=0)
    disabled_tools: list[str] = Field(default_factory=list)
    allowed_windows: list[WindowRuleConfig] = Field(default_factory=list)
    blocked_hotkeys: list[str] = Field(
        default_factory=lambda: [
            "win+r",
            "win+x",
            "ctrl+shift+esc",
            "ctrl+alt+del",
            "alt+tab",
            "alt+f4",
        ]
    )
    game_acceleration: GameAccelerationConfig = Field(default_factory=GameAccelerationConfig)


class AppAliasConfig(BaseModel):
    executable: str = Field(min_length=1)
    allow_args: bool = False
    allow_elevate: bool = False
    description: str = ""


class SystemModuleConfig(BaseModel):
    enabled: bool = True
    expose_process_cmdline: bool = False
    allow_elevated_launch: bool = False
    allow_engine_restart: bool = False
    disabled_tools: list[str] = Field(default_factory=list)
    allowed_apps: dict[str, AppAliasConfig] = Field(default_factory=dict)


class BrowserModuleConfig(BaseModel):
    enabled: bool = False
    mode: Literal["managed", "attach"] = "managed"
    executable_path: str = ""
    debug_port: int = Field(default=9222, ge=1024, le=65535)
    headless: bool = False
    allow_eval_js: bool = False
    allowed_domains: list[str] = Field(default_factory=list)
    denied_domains: list[str] = Field(default_factory=list)
    download_dir: str = ""
    action_timeout_sec: int = Field(default=20, ge=3, le=120)
    disabled_tools: list[str] = Field(default_factory=list)


class ModulesConfig(BaseModel):
    filesystem: FilesystemModuleConfig = Field(default_factory=FilesystemModuleConfig)
    terminal: TerminalModuleConfig = Field(default_factory=TerminalModuleConfig)
    gui: GuiModuleConfig = Field(default_factory=GuiModuleConfig)
    system: SystemModuleConfig = Field(default_factory=SystemModuleConfig)
    browser: BrowserModuleConfig = Field(default_factory=BrowserModuleConfig)

    def enabled_module_names(self) -> list[str]:
        names: list[str] = []
        if self.filesystem.enabled:
            names.append("filesystem")
        if self.terminal.enabled:
            names.append("terminal")
        if self.gui.enabled:
            names.append("gui")
        if self.system.enabled:
            names.append("system")
        if self.browser.enabled:
            names.append("browser")
        return names


class CloudflareTunnelConfig(BaseModel):
    binary_path: str = "cloudflared"
    mode: Literal["quick", "named"] = "quick"
    tunnel_name: str = ""
    hostname: str = ""


class FrpTunnelConfig(BaseModel):
    binary_path: str = "frpc"
    config_path: str = "./frpc.toml"


class TunnelConfig(BaseModel):
    provider: Literal["none", "cloudflare", "frp"] = "none"
    cloudflare: CloudflareTunnelConfig = Field(default_factory=CloudflareTunnelConfig)
    frp: FrpTunnelConfig = Field(default_factory=FrpTunnelConfig)


class DesktopConfig(BaseModel):
    close_action: Literal["tray", "exit"] = "tray"
    start_minimized: bool = False
    run_as_admin: bool = False
    auto_check_updates: bool = True
    auto_download_updates: bool = False
    include_prerelease: bool = False
    ignored_version: str = ""


class AppConfig(BaseModel):
    server: ServerConfig = Field(default_factory=ServerConfig)
    auth: AuthConfig = Field(default_factory=AuthConfig)
    modules: ModulesConfig = Field(default_factory=ModulesConfig)
    tunnel: TunnelConfig = Field(default_factory=TunnelConfig)
    desktop: DesktopConfig = Field(default_factory=DesktopConfig)
    # Non-serialized runtime metadata: base directory of the loaded config file
    base_dir: Path = Field(default_factory=Path.cwd, exclude=True)

    def resolve_path(self, raw_path: str) -> Path:
        p = Path(raw_path).expanduser()
        if not p.is_absolute():
            p = self.base_dir / p
        return p.resolve(strict=False)

    def resolved_allowed_roots(self) -> dict[str, Path]:
        resolved: dict[str, Path] = {}
        for alias, raw in self.modules.filesystem.allowed_roots.items():
            resolved_path = self.resolve_path(raw)
            if not self.modules.filesystem.allow_dangerous_root:
                _validate_safe_root(resolved_path)
            resolved[alias] = resolved_path
        return resolved

    def resolved_audit_log_path(self) -> Path:
        return self.resolve_path(self.server.audit_log_path)

    def resolved_cache_dir(self) -> Path:
        return self.resolve_path(self.server.cache_dir)

    def resolved_oauth_store_path(self) -> Path:
        return self.resolve_path(self.auth.oauth.store_path)

    def resolved_device_trust_store_path(self) -> Path:
        return self.resolve_path(self.auth.device_trust.store_path)

    def effective_allowed_hosts(self) -> set[str]:
        from urllib.parse import urlparse

        hosts = {h.lower().strip() for h in self.server.allowed_hosts if h.strip()}
        hosts.add(f"127.0.0.1:{self.server.port}")
        hosts.add(f"localhost:{self.server.port}")
        hosts.add("127.0.0.1")
        hosts.add("localhost")
        if self.server.public_base_url.strip():
            parsed = urlparse(self.server.public_base_url.strip())
            if parsed.netloc:
                hosts.add(parsed.netloc.lower())
            if parsed.hostname:
                hosts.add(parsed.hostname.lower())
        if self.tunnel.provider == "cloudflare" and self.tunnel.cloudflare.hostname:
            hosts.add(self.tunnel.cloudflare.hostname.lower().strip())
        return hosts


def _validate_safe_root(path: Path) -> None:
    """Block drive roots (e.g., C:\\), Windows system folders, or user home root."""
    normalized = path.resolve(strict=False)
    # Drive root check: parent == self
    if normalized.parent == normalized:
        raise ValueError(
            f"Refusing to expose drive root '{normalized}' as sandbox root. "
            "Use a dedicated subdirectory or set allow_dangerous_root: true."
        )
    home = Path.home().resolve(strict=False)
    if normalized == home:
        raise ValueError(
            f"Refusing to expose user home root '{normalized}' as sandbox root. "
            "Use a dedicated subdirectory."
        )
    win_dir = os.environ.get("WINDIR") or os.environ.get("SYSTEMROOT")
    if win_dir:
        win_path = Path(win_dir).resolve(strict=False)
        if normalized == win_path or win_path in normalized.parents:
            raise ValueError(
                f"Refusing to expose Windows system directory '{normalized}' as sandbox root."
            )


def load_config(config_path: str | Path) -> AppConfig:
    path = Path(config_path).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path}")

    env_path = path.parent / ".env"
    if env_path.exists():
        load_dotenv(env_path, override=False)

    raw_data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    cfg = AppConfig.model_validate(raw_data)
    cfg.base_dir = path.parent
    # Eagerly validate sandbox roots when filesystem module is enabled
    if cfg.modules.filesystem.enabled:
        cfg.resolved_allowed_roots()
    return cfg


def generate_token(nbytes: int = 32) -> str:
    return f"nekomcp_{secrets.token_urlsafe(nbytes)}"


def generate_passcode() -> str:
    return f"{secrets.randbelow(900000) + 100000}"


def _restrict_file_permissions(path: Path) -> None:
    """Best-effort restriction of sensitive local files to owner read/write."""
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def init_workspace_config(
    target_dir: str | Path,
    workspace_name: str = "sandbox_workspace",
    overwrite: bool = False,
) -> tuple[Path, Path, str]:
    """Initialize config.yaml, .env (with random secrets), and sandbox workspace folder."""
    base = Path(target_dir).expanduser().resolve()
    base.mkdir(parents=True, exist_ok=True)

    config_file = base / "config.yaml"
    env_file = base / ".env"
    workspace_dir = base / workspace_name
    logs_dir = base / "logs"

    workspace_dir.mkdir(parents=True, exist_ok=True)
    logs_dir.mkdir(parents=True, exist_ok=True)

    token = generate_token()
    passcode = generate_passcode()
    oauth_secret = f"nekosec_{secrets.token_urlsafe(24)}"

    if config_file.exists() and not overwrite:
        raise FileExistsError(f"Config already exists: {config_file}")

    default_cfg = AppConfig(
        auth=AuthConfig(
            tokens=[
                TokenEntry(
                    id="default-web-agent",
                    token_env="NEKOPILOT_TOKEN",
                    token="",
                    allowed_modules=["filesystem", "terminal", "gui", "system", "browser"],
                )
            ],
            oauth=OAuthConfig(
                enabled=True,
                allow_dynamic_registration=True,
                approval_passcode_env="NEKOPILOT_OAUTH_PASSCODE",
                approval_passcode="",
                static_client_id="nekopilot-client",
                static_client_secret_env="NEKOPILOT_OAUTH_CLIENT_SECRET",
                static_client_secret="",
            ),
        ),
        modules=ModulesConfig(
            filesystem=FilesystemModuleConfig(
                enabled=True,
                allowed_roots={"workspace": f"./{workspace_name}"},
            ),
            terminal=TerminalModuleConfig(
                enabled=False,
                commands={
                    "git_readonly": CommandRuleConfig(
                        executable="git",
                        description="只读 Git 状态与日志查询",
                        allowed_subcommands=["status", "diff", "log", "branch"],
                        denied_flags=[
                            "-c",
                            "--exec-path",
                            "--git-dir",
                            "--work-tree",
                            "--no-index",
                            "--output",
                            "--ext-diff",
                            "--textconv",
                            "--delete",
                            "--move",
                            "--copy",
                            "--force",
                            "--edit-description",
                            "--set-upstream-to",
                            "--unset-upstream",
                        ],
                        max_timeout_sec=15,
                    )
                },
            ),
            gui=GuiModuleConfig(
                enabled=False,
                allowed_windows=[
                    WindowRuleConfig(process_name="notepad.exe", title_regex=".*")
                ],
            ),
            system=SystemModuleConfig(
                enabled=True,
                allowed_apps={
                    "notepad": AppAliasConfig(
                        executable="C:/Windows/System32/notepad.exe",
                        allow_args=False,
                        description="Windows 记事本",
                    )
                },
            ),
        ),
    )

    dumped = yaml.safe_dump(
        default_cfg.model_dump(mode="json"),
        sort_keys=False,
        allow_unicode=True,
    )
    config_file.write_text(dumped, encoding="utf-8")
    env_file.write_text(
        f"NEKOPILOT_TOKEN={token}\n"
        f"NEKOPILOT_OAUTH_PASSCODE={passcode}\n"
        f"NEKOPILOT_OAUTH_CLIENT_SECRET={oauth_secret}\n",
        encoding="utf-8",
    )
    _restrict_file_permissions(config_file)
    _restrict_file_permissions(env_file)
    return config_file, workspace_dir, token
