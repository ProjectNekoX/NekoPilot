export interface ServerConfig {
  host: string
  port: number
  admin_host: string
  admin_port: number
  public_base_url: string
  turbo_mode: boolean
  enable_streamable_http: boolean
  enable_legacy_sse: boolean
  allowed_hosts: string[]
  cors_allowed_origins: string[]
  rate_limit_per_minute: number
  max_concurrency: number
  audit_log_path: string
  cache_dir?: string
  panic_hotkey: string
}

export interface TokenEntry {
  id: string
  token_env: string
  token: string
  allowed_modules: string[]
}

export interface FilesystemModuleConfig {
  enabled: boolean
  allowed_roots: Record<string, string>
  deny_globs: string[]
  max_file_size_bytes: number
  soft_delete: boolean
  disabled_tools: string[]
}

export interface CommandRuleConfig {
  executable: string
  description: string
  allowed_subcommands: string[]
  denied_flags: string[]
  max_timeout_sec: number
}

export interface TerminalModuleConfig {
  enabled: boolean
  default_timeout_sec: number
  max_output_bytes: number
  allowed_env_vars: string[]
  disabled_tools: string[]
  commands: Record<string, CommandRuleConfig>
}

export interface WindowRuleConfig {
  process_name: string
  title_regex: string
}

export interface GuiModuleConfig {
  enabled: boolean
  allow_fullscreen_capture: boolean
  allow_clipboard: boolean
  default_background_mode?: boolean
  max_clipboard_chars: number
  disabled_tools: string[]
  allowed_windows: WindowRuleConfig[]
  blocked_hotkeys: string[]
}

export interface AppAliasConfig {
  executable: string
  allow_args: boolean
  allow_elevate?: boolean
  description: string
}

export interface SystemModuleConfig {
  enabled: boolean
  expose_process_cmdline: boolean
  allow_elevated_launch?: boolean
  disabled_tools: string[]
  allowed_apps: Record<string, AppAliasConfig>
}

export interface TunnelConfig {
  provider: 'none' | 'cloudflare' | 'frp' | string
  cloudflare: {
    binary_path: string
    mode: 'quick' | 'named' | string
    tunnel_name: string
    hostname: string
  }
  frp: {
    binary_path: string
    config_path: string
  }
}

export interface OAuthConfig {
  enabled: boolean
  allow_dynamic_registration: boolean
  approval_passcode_env?: string
  approval_passcode: string
  static_client_id: string
  static_client_secret_env?: string
  static_client_secret: string
  static_redirect_uris: string[]
  access_token_ttl_sec: number
  refresh_token_ttl_sec: number
  passcode_refresh_interval_sec?: number
  store_path: string
}

export interface OAuthSession {
  token_id: string
  client_id: string
  client_name: string
  allowed_modules: string[]
  issued_at: number
  expires_at: number
  active: boolean
}

export interface OAuthState {
  enabled: boolean
  allow_dynamic_registration: boolean
  approval_passcode: string
  passcode_refresh_interval_sec?: number
  passcode_expires_in_sec?: number
  passcode_lockout_remaining_sec?: number
  static_client_id: string
  has_static_secret: boolean
  registered_client_count: number
  sessions: OAuthSession[]
}

export interface DeviceTrustConfig {
  enabled: boolean
  approval_timeout_sec: number
  store_path: string
}

export interface PendingApproval {
  approval_id: string
  device_key: string
  label: string
  auth_type: 'oauth' | 'bearer' | string
  client_name: string
  remote_ip: string
  user_agent: string
  redirect_uri: string
  requested_modules: string[]
  created_at: number
  expires_at: number
  status: string
}

export interface TrustedDevice {
  device_key: string
  label: string
  auth_type: 'oauth' | 'bearer' | string
  client_name: string
  remote_ip: string
  user_agent: string
  redirect_host: string
  approved_at: number
  last_seen_at: number
}

export interface DeviceTrustState {
  enabled: boolean
  approval_timeout_sec: number
  pending: PendingApproval[]
  trusted: TrustedDevice[]
}

export interface DeviceApprovalEvent {
  action: 'new_pending' | 'resolved' | 'removed_trusted' | string
  approval?: PendingApproval
  device_key?: string
}

export interface AppConfig {
  server: ServerConfig
  auth: {
    tokens: TokenEntry[]
    oauth: OAuthConfig
    device_trust?: DeviceTrustConfig
  }
  modules: {
    filesystem: FilesystemModuleConfig
    terminal: TerminalModuleConfig
    gui: GuiModuleConfig
    system: SystemModuleConfig
  }
  tunnel: TunnelConfig
}

export interface EngineState {
  running: boolean
  pid: number
  last_error: string
  python_exe: string
}

export interface HealthSnapshot {
  status: string
  locked_down: boolean
  lockdown_reason: string
  uptime_sec: number
  host: string
  port: number
  admin_port: number
  active_requests: number
  total_allowed: number
  total_denied: number
  enabled_modules: string[]
  managed_process_count: number
  oauth_enabled?: boolean
  turbo_mode?: boolean
  is_admin?: boolean
  config_path: string
}

export interface AuditEvent {
  id: string
  timestamp: string
  client_id: string
  module: string
  tool: string
  args: Record<string, unknown>
  decision: 'ALLOW' | 'DENY' | string
  status: string
  duration_ms: number
  message: string
}

export interface DiscoveredWindow {
  window_id: number
  title: string
  process_name: string
  pid: number
  width: number
  height: number
}

export interface DesktopSettings {
  close_action: 'tray' | 'exit' | string
  start_minimized: boolean
  auto_start: boolean
  run_as_admin: boolean
  is_admin: boolean
  tray_ready: boolean
  cache_dir: string
  config_path: string
}

export interface CacheCategoryStat {
  key: string
  label: string
  bytes: number
  files: number
  can_clear: boolean
  note: string
}

export interface CacheStats {
  cache_dir: string
  total_bytes: number
  total_files: number
  categories: CacheCategoryStat[]
}

export interface CacheCleanResult {
  freed_bytes: number
  removed_files: number
  skipped_files: number
  after: CacheStats
}

export interface TunnelStatus {
  running: boolean
  provider: string
  public_url: string
  last_error: string
  logs: string[]
}
