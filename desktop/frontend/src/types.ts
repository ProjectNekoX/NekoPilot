export type ThemeMode = 'light' | 'dark'
export type ThemePalette = 'sakura' | 'azure'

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
  block_dangerous_commands?: boolean
  custom_blocked_patterns?: string[]
  allowed_env_vars: string[]
  disabled_tools: string[]
  commands: Record<string, CommandRuleConfig>
}

export interface WindowRuleConfig {
  process_name: string
  title_regex: string
}

export interface GameAccelerationConfig {
  enable_dxgi: boolean
  enable_opencv: boolean
  enable_onnxruntime: boolean
}

export interface GuiModuleConfig {
  enabled: boolean
  allow_fullscreen_capture: boolean
  allow_clipboard: boolean
  default_background_mode?: boolean
  show_control_indicator?: boolean
  max_clipboard_chars: number
  disabled_tools: string[]
  allowed_windows: WindowRuleConfig[]
  blocked_hotkeys: string[]
  game_acceleration?: GameAccelerationConfig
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
  allow_engine_restart?: boolean
  disabled_tools: string[]
  allowed_apps: Record<string, AppAliasConfig>
}

export interface BrowserModuleConfig {
  enabled: boolean
  mode: 'managed' | 'attach' | string
  executable_path: string
  debug_port: number
  headless: boolean
  allow_eval_js: boolean
  allowed_domains: string[]
  denied_domains: string[]
  download_dir: string
  action_timeout_sec: number
  disabled_tools: string[]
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
  device_key?: string
  device_id?: string
  device_label?: string
  device_alias?: string
  device_remote_ip?: string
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
  machine_id?: string
  machine_id_source?: string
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
  machine_id?: string
  machine_id_source?: string
  alias?: string
  clients?: string[]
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

export interface DesktopConfig {
  close_action: string
  start_minimized: boolean
  run_as_admin?: boolean
  auto_check_updates?: boolean | null
  auto_download_updates?: boolean
  include_prerelease?: boolean
  ignored_version?: string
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
    browser?: BrowserModuleConfig
  }
  tunnel: TunnelConfig
  desktop?: DesktopConfig
}

export interface EngineState {
  running: boolean
  pid: number
  last_error: string
  python_exe: string
}

export interface ObservedIPRecord {
  ip: string
  is_local: boolean
  local_kind?: 'loopback' | 'local_interface' | string
  subnet?: string
  hits?: number
  last_seen_at?: number
  clients?: string[]
  authenticated?: boolean
}

export interface ObservedClientSummary {
  client_id: string
  label: string
  hits: number
  unique_ips: number
  last_seen_at: number
  authenticated: boolean
  has_local_ip: boolean
}

export interface ObservedPublicURL {
  url: string
  host: string
  source: string
  first_seen_at: number
  last_seen_at: number
  hits: number
  last_client_ip?: string
  last_client_ip_is_local?: boolean
  last_client_ip_local_kind?: 'loopback' | 'local_interface' | string
  recent_ips?: string[]
  ip_records?: ObservedIPRecord[]
  client_summaries?: ObservedClientSummary[]
  has_local_ip?: boolean
  unauthenticated_hits?: number
}

export interface DiscoveredTunnel {
  provider: 'ngrok' | 'cloudflared' | 'frpc' | 'cpolar' | 'observed' | 'builtin' | string
  name: string
  public_url: string
  target_addr: string
  matches_port: boolean
  source: string
  status: 'ready' | 'needs_login' | 'running_no_url' | string
  dashboard_url: string
  detail: string
  last_client_ip?: string
  last_client_ip_is_local?: boolean
  last_client_ip_local_kind?: 'loopback' | 'local_interface' | string
  recent_ips?: string[]
  ip_records?: ObservedIPRecord[]
  client_summaries?: ObservedClientSummary[]
  has_local_ip?: boolean
  unauthenticated_hits?: number
}

export interface TunnelDiscoveryResult {
  target_port: number
  scanned_at: string
  items: DiscoveredTunnel[]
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
  observed_public_urls?: ObservedPublicURL[]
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

export interface AuditDateEntry {
  date: string
  filename: string
  count: number
  size_bytes: number
  is_today: boolean
  is_legacy: boolean
}

export interface AuditDatesResponse {
  today: string
  dates: AuditDateEntry[]
}

export interface DiffLine {
  type: 'hunk' | 'add' | 'del' | 'ctx' | 'meta' | string
  old_line: number | null
  new_line: number | null
  text: string
}

export interface ImageDiffItem {
  path: string
  status: 'M' | 'A' | 'D' | string
  mime: string
  before_data_url?: string
  after_data_url?: string
  before_size: number
  after_size: number
  before_width?: number
  before_height?: number
  after_width?: number
  after_height?: number
  note?: string
}

export interface FileChangeRecord {
  id: string
  timestamp: string
  client_id: string
  tool: string
  action: 'create' | 'modify' | 'move' | 'delete' | string
  path: string
  abs_path: string
  dst_path: string
  dst_abs_path: string
  trash_path: string
  before_existed: boolean
  is_binary: boolean
  snapshot_truncated: boolean
  lines_added: number
  lines_removed: number
  summary: string
  rolled_back: boolean
  rolled_back_at: string
  reviewed?: boolean
  reviewed_at?: string
  can_rollback: boolean
}

export interface FileChangeDiff extends FileChangeRecord {
  lines: DiffLine[]
  images?: ImageDiffItem[]
  truncated: boolean
  note: string
}

export interface RollbackResult {
  rolled_back: boolean
  detail: string
  record: FileChangeRecord
}

export interface ReviewResult {
  reviewed: boolean
  detail: string
  record: FileChangeRecord
}

export interface ReviewAllResult {
  reviewed_count: number
  detail: string
}

export interface TrashItem {
  name: string
  trash_path: string
  original_path: string
  source: string
  deleted_at: string
  size_bytes: number
  is_dir: boolean
  can_restore: boolean
}

export interface TrashRestoreResult {
  restored: boolean
  original_path: string
  trash_path: string
}

export interface TrashDeleteResult {
  deleted: boolean
  trash_path: string
  freed_bytes: number
}

export interface TrashEmptyResult {
  emptied: boolean
  removed_items: number
  freed_bytes: number
  skipped_items: number
}

export interface GitChangedFile {
  path: string
  status: 'M' | 'A' | 'D' | 'R' | '?' | string
  staged: boolean
  unstaged: boolean
  additions: number
  deletions: number
}

export interface GitRepoChanges {
  repo_dir: string
  is_git_repo: boolean
  branch: string
  head_short: string
  files: GitChangedFile[]
  error?: string
}

export interface GitDiffResult {
  repo_dir: string
  target: string
  lines: DiffLine[]
  images?: ImageDiffItem[]
  truncated: boolean
  note?: string
}

export interface ReleaseEntry {
  version: string
  date: string
  title: string
  highlights: string[]
}

export interface GitCommitSummary {
  hash: string
  short_hash: string
  date: string
  author: string
  subject: string
  stat: string
}

export interface GitCommitFileItem {
  path: string
  old_path?: string
  status: 'M' | 'A' | 'D' | 'R' | string
  additions: number
  deletions: number
  is_binary: boolean
  is_image: boolean
}

export interface GitCommitFilesResult {
  repo_dir: string
  hash: string
  files: GitCommitFileItem[]
  error?: string
}

export interface AppChangelog {
  current_version: string
  repo_dir: string
  is_git_repo: boolean
  releases: ReleaseEntry[]
  commits: GitCommitSummary[]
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

export interface QuotaWindow {
  label: string
  scope?: string
  used_percent: number
  resets_at: string
  reset_in_sec: number
  available: boolean
}

export interface ProviderQuota {
  provider: 'claude' | 'chatgpt' | 'gemini' | string
  name: string
  status: 'ok' | 'unconfigured' | 'error' | 'stale' | string
  source: string
  source_label: string
  plan: string
  scope_label?: string
  windows?: QuotaWindow[]
  five_hour?: QuotaWindow
  weekly?: QuotaWindow
  extra_label?: string
  updated_at: string
  error?: string
  hint?: string
  manual_set: boolean
  auto_detected: boolean
  auto_detect_note?: string
  web_url: string
}

export interface QuotaSnapshot {
  providers: ProviderQuota[]
  fetched_at: string
  cached: boolean
}

export interface WebQuotaCredentialStatus {
  claude_session_key_set: boolean
  claude_session_hint: string
  claude_org_id: string
  chatgpt_token_set: boolean
  chatgpt_token_hint: string
  chatgpt_account_id: string
  gemini_cookie_set: boolean
  gemini_cookie_hint: string
  claude_auto_detected: boolean
  chatgpt_auto_detected: boolean
  gemini_auto_detected: boolean
}

export interface WebQuotaCredentialsUpdate {
  claude_session_key?: string
  claude_org_id?: string
  chatgpt_token?: string
  chatgpt_account_id?: string
  gemini_cookie?: string
}

export interface WebQuotaBrowserAuthResult {
  ok: boolean
  provider: string
  browser: string
  message: string
  credential_status: WebQuotaCredentialStatus
}

export interface VisionBridgeSettings {
  provider: 'auto' | 'gemini' | 'openai' | string
  base_url: string
  model: string
  has_api_key: boolean
  api_key_masked: string
  api_key_source: string
  effective_configured: boolean
  effective_provider: string
  effective_base_url: string
  effective_model: string
  env_path: string
}

export interface VisionBridgeUpdate {
  provider: string
  base_url: string
  model: string
  api_key: string
  clear_api_key: boolean
}

export interface VisionTestResult {
  ok: boolean
  configured: boolean
  provider: string
  base_url: string
  model: string
  latency_ms: number
  analysis: string
  error: string
}

export interface VisionModelItem {
  id: string
  label: string
  vision_likely: boolean
}

export interface VisionModelsResult {
  ok: boolean
  configured: boolean
  provider: string
  base_url: string
  models: VisionModelItem[]
  total_count: number
  error: string
}

export interface UpdatePreferences {
  auto_check_updates: boolean
  auto_download_updates: boolean
  include_prerelease: boolean
  ignored_version: string
}

export type UpdateStatus =
  | 'idle'
  | 'checking'
  | 'up_to_date'
  | 'available'
  | 'downloading'
  | 'verifying'
  | 'building'
  | 'ready'
  | 'applying'
  | 'error'

export type UpdateInstallMode =
  | 'none'
  | 'release_zip'
  | 'release_exe'
  | 'git_source'
  | 'manual_page'

export interface UpdateState {
  current_version: string
  latest_version: string
  has_update: boolean
  is_prerelease: boolean
  is_ignored: boolean
  status: UpdateStatus | string
  install_mode: UpdateInstallMode | string
  release_name: string
  release_notes: string
  release_url: string
  published_at: string
  asset_name: string
  asset_url: string
  asset_size: number
  sha256_expected: string
  sha256_verified: boolean
  signature_verified?: boolean
  downloaded_bytes: number
  total_bytes: number
  progress_pct: number
  speed_bps: number
  downloaded_path: string
  staged_dir: string
  last_checked_at: string
  status_message: string
  error: string
  is_git_repo: boolean
  git_branch: string
  git_dirty: boolean
  repo_slug: string
}

export interface RuntimeEnvStatus {
  ready: boolean
  runtime_kind: 'portable' | 'venv' | 'system' | 'missing' | string
  python_exe: string
  python_version: string
  has_server_source: boolean
  has_portable_runtime: boolean
  has_venv: boolean
  has_system_python: boolean
  system_python_exe: string
  system_python_version: string
  has_uv: boolean
  missing_deps: string[]
  can_auto_bootstrap: boolean
  summary: string
  checked_at: string
}

export interface BootstrapOptions {
  use_china_mirror: boolean
  force_reinstall: boolean
}

export interface BootstrapState {
  status: 'idle' | 'running' | 'done' | 'error' | string
  step: string
  progress_pct: number
  message: string
  error: string
  logs: string[]
  env: RuntimeEnvStatus
}


export interface AutomationInputState {
  held_keys: string[]
  held_mouse_buttons: string[]
}

export interface AutomationInputLock {
  locked: boolean
  owner_task_id: string
  owner_label: string
  acquired_at?: number
  waiter_count: number
}

export interface AutomationSafetySnapshot {
  active_task_count: number
  input_state: AutomationInputState
  input_lock: AutomationInputLock
}

export type WorkflowStepStatus =
  | 'PENDING'
  | 'RUNNING'
  | 'COMPLETED'
  | 'FAILED'
  | 'SKIPPED'
  | 'NEEDS_CONFIRMATION'
  | string

export type WorkflowTaskStatus =
  | 'CREATED'
  | 'PLANNING'
  | 'READY'
  | 'RUNNING'
  | 'WAITING'
  | 'VERIFYING'
  | 'RECOVERING'
  | 'COMPLETED'
  | 'FAILED'
  | 'CANCELLED'
  | string

export interface StepVerificationResult {
  status: 'SUCCESS' | 'FAILED' | 'UNCERTAIN' | 'NEEDS_CONFIRMATION' | string
  condition_kind?: string
  confidence?: number
  summary?: string
  evidence?: Array<Record<string, unknown>>
  elapsed_ms?: number
}

export interface WorkflowStep {
  step_id: string
  name: string
  action: string
  params: Record<string, unknown>
  idempotency_key: string
  irreversible: boolean
  risk_level?: 'LOW' | 'MEDIUM' | 'HIGH' | 'CRITICAL' | string
  confirmation_reason?: string
  verification?: StepVerificationResult | null
  max_retries: number
  timeout_sec: number
  verify: Record<string, unknown>
  status: WorkflowStepStatus
  attempts: number
  result?: Record<string, unknown> | null
  error: string
  started_at?: string | null
  finished_at?: string | null
}

export interface AgentPlanRecord {
  plan_id: string
  task_id: string
  version: number
  created_at: string
  plan: Record<string, unknown>
}

export interface AgentTaskTrace {
  task_id: string
  task: WorkflowTask
  plans: AgentPlanRecord[]
  event_count: number
  events: WorkflowTaskEvent[]
  agent_context: Record<string, unknown>
}

export interface WorkflowTaskEvent {
  id: number
  task_id: string
  timestamp: string
  level: string
  event_type: string
  message: string
  payload: Record<string, unknown>
}

export interface WorkflowTask {
  task_id: string
  name: string
  task_type: string
  status: WorkflowTaskStatus
  progress: number
  message: string
  current_step_index: number
  step_count: number
  created_at: string
  updated_at: string
  error?: string
  metadata?: Record<string, unknown>
  steps?: WorkflowStep[]
  events?: WorkflowTaskEvent[]
}

export interface WorkflowTemplate {
  workflow_id: string
  name: string
  description: string
  task_type: string
  param_schema: Record<string, string>
}

export interface AutomationTasksResponse {
  count: number
  tasks: WorkflowTask[]
  workflows: WorkflowTemplate[]
  automation: AutomationSafetySnapshot
}

export interface GameAccelerationConfig {
  enable_dxgi: boolean
  enable_opencv: boolean
  enable_onnxruntime: boolean
}

export interface GameAddonItem {
  id: 'dxgi' | 'opencv' | 'onnxruntime' | string
  name: string
  badge: string
  category: 'capture' | 'perception' | string
  description: string
  packages: string[]
  approx_size_hint: string
  installed: boolean
  enabled: boolean
  active: boolean
  version: string
  status: 'idle' | 'queued' | 'installing' | 'installed' | 'cancelled' | 'error' | string
  installing: boolean
  can_cancel?: boolean
  progress_message: string
  last_error: string
  logs: string[]
  updated_at: number
}

export interface GameAddonsStatus {
  addons: GameAddonItem[]
  any_installing: boolean
  python_exe: string
  pip_cache_dir: string
}

export interface GameAddonActionResult {
  ok: boolean
  error?: string
  started?: boolean
  cancelled?: boolean
  already_installed?: boolean
  needs_install?: boolean
  addon_id: string
  message: string
  addon: GameAddonItem
  status: GameAddonsStatus
}
