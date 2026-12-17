package configstore

import (
	"crypto/rand"
	"encoding/base64"
	"fmt"
	"math/big"
	"os"
	"path/filepath"
	"sort"
	"strings"

	"gopkg.in/yaml.v3"
)

const (
	DefaultTokenEnvVar             = "NEKOPILOT_TOKEN"
	DefaultOAuthPasscodeEnvVar     = "NEKOPILOT_OAUTH_PASSCODE"
	DefaultOAuthClientSecretEnvVar = "NEKOPILOT_OAUTH_CLIENT_SECRET"
	DefaultOAuthStaticClientID     = "nekopilot-client"
)

type ServerConfig struct {
	Host                 string   `yaml:"host" json:"host"`
	Port                 int      `yaml:"port" json:"port"`
	AdminHost            string   `yaml:"admin_host" json:"admin_host"`
	AdminPort            int      `yaml:"admin_port" json:"admin_port"`
	PublicBaseURL        string   `yaml:"public_base_url" json:"public_base_url"`
	TurboMode            bool     `yaml:"turbo_mode" json:"turbo_mode"`
	EnableStreamableHTTP bool     `yaml:"enable_streamable_http" json:"enable_streamable_http"`
	EnableLegacySSE      bool     `yaml:"enable_legacy_sse" json:"enable_legacy_sse"`
	AllowedHosts         []string `yaml:"allowed_hosts" json:"allowed_hosts"`
	CorsAllowedOrigins   []string `yaml:"cors_allowed_origins" json:"cors_allowed_origins"`
	RateLimitPerMinute   int      `yaml:"rate_limit_per_minute" json:"rate_limit_per_minute"`
	MaxConcurrency       int      `yaml:"max_concurrency" json:"max_concurrency"`
	AuditLogPath         string   `yaml:"audit_log_path" json:"audit_log_path"`
	CacheDir             string   `yaml:"cache_dir" json:"cache_dir"`
	PanicHotkey          string   `yaml:"panic_hotkey" json:"panic_hotkey"`
}

type TokenEntry struct {
	ID             string   `yaml:"id" json:"id"`
	TokenEnv       string   `yaml:"token_env" json:"token_env"`
	Token          string   `yaml:"token,omitempty" json:"token"`
	AllowedModules []string `yaml:"allowed_modules" json:"allowed_modules"`
}

type OAuthConfig struct {
	Enabled                    bool     `yaml:"enabled" json:"enabled"`
	AllowDynamicRegistration   bool     `yaml:"allow_dynamic_registration" json:"allow_dynamic_registration"`
	ApprovalPasscodeEnv        string   `yaml:"approval_passcode_env,omitempty" json:"approval_passcode_env,omitempty"`
	ApprovalPasscode           string   `yaml:"approval_passcode,omitempty" json:"approval_passcode"`
	StaticClientID             string   `yaml:"static_client_id" json:"static_client_id"`
	StaticClientSecretEnv      string   `yaml:"static_client_secret_env,omitempty" json:"static_client_secret_env,omitempty"`
	StaticClientSecret         string   `yaml:"static_client_secret,omitempty" json:"static_client_secret"`
	StaticRedirectURIs         []string `yaml:"static_redirect_uris" json:"static_redirect_uris"`
	AccessTokenTTLSec          int      `yaml:"access_token_ttl_sec" json:"access_token_ttl_sec"`
	RefreshTokenTTLSec         int      `yaml:"refresh_token_ttl_sec" json:"refresh_token_ttl_sec"`
	PasscodeRefreshIntervalSec *int     `yaml:"passcode_refresh_interval_sec,omitempty" json:"passcode_refresh_interval_sec"`
	StorePath                  string   `yaml:"store_path" json:"store_path"`
}

type DeviceTrustConfig struct {
	Enabled            bool   `yaml:"enabled" json:"enabled"`
	ApprovalTimeoutSec int    `yaml:"approval_timeout_sec" json:"approval_timeout_sec"`
	StorePath          string `yaml:"store_path" json:"store_path"`
}

type AuthConfig struct {
	Tokens      []TokenEntry      `yaml:"tokens" json:"tokens"`
	OAuth       OAuthConfig       `yaml:"oauth" json:"oauth"`
	DeviceTrust DeviceTrustConfig `yaml:"device_trust" json:"device_trust"`
}

type FilesystemModuleConfig struct {
	Enabled          bool              `yaml:"enabled" json:"enabled"`
	AllowedRoots     map[string]string `yaml:"allowed_roots" json:"allowed_roots"`
	DenyGlobs        []string          `yaml:"deny_globs" json:"deny_globs"`
	MaxFileSizeBytes int               `yaml:"max_file_size_bytes" json:"max_file_size_bytes"`
	SoftDelete       bool              `yaml:"soft_delete" json:"soft_delete"`
	DisabledTools    []string          `yaml:"disabled_tools" json:"disabled_tools"`
}

type CommandRuleConfig struct {
	Executable         string   `yaml:"executable" json:"executable"`
	Description        string   `yaml:"description" json:"description"`
	AllowedSubcommands []string `yaml:"allowed_subcommands" json:"allowed_subcommands"`
	DeniedFlags        []string `yaml:"denied_flags" json:"denied_flags"`
	MaxTimeoutSec      int      `yaml:"max_timeout_sec" json:"max_timeout_sec"`
}

type TerminalModuleConfig struct {
	Enabled                bool                         `yaml:"enabled" json:"enabled"`
	DefaultTimeoutSec      int                          `yaml:"default_timeout_sec" json:"default_timeout_sec"`
	MaxOutputBytes         int                          `yaml:"max_output_bytes" json:"max_output_bytes"`
	BlockDangerousCommands *bool                        `yaml:"block_dangerous_commands,omitempty" json:"block_dangerous_commands"`
	CustomBlockedPatterns  []string                     `yaml:"custom_blocked_patterns,omitempty" json:"custom_blocked_patterns"`
	AllowedEnvVars         []string                     `yaml:"allowed_env_vars" json:"allowed_env_vars"`
	DisabledTools          []string                     `yaml:"disabled_tools" json:"disabled_tools"`
	Commands               map[string]CommandRuleConfig `yaml:"commands" json:"commands"`
}

type WindowRuleConfig struct {
	ProcessName string `yaml:"process_name" json:"process_name"`
	TitleRegex  string `yaml:"title_regex" json:"title_regex"`
}

type GameAccelerationConfig struct {
	EnableDXGI        bool `yaml:"enable_dxgi" json:"enable_dxgi"`
	EnableOpenCV      bool `yaml:"enable_opencv" json:"enable_opencv"`
	EnableONNXRuntime bool `yaml:"enable_onnxruntime" json:"enable_onnxruntime"`
}

type GuiModuleConfig struct {
	Enabled                bool                   `yaml:"enabled" json:"enabled"`
	AllowFullscreenCapture bool                   `yaml:"allow_fullscreen_capture" json:"allow_fullscreen_capture"`
	AllowClipboard         bool                   `yaml:"allow_clipboard" json:"allow_clipboard"`
	DefaultBackgroundMode  bool                   `yaml:"default_background_mode" json:"default_background_mode"`
	ShowControlIndicator   *bool                  `yaml:"show_control_indicator,omitempty" json:"show_control_indicator"`
	MaxClipboardChars      int                    `yaml:"max_clipboard_chars" json:"max_clipboard_chars"`
	DisabledTools          []string               `yaml:"disabled_tools" json:"disabled_tools"`
	AllowedWindows         []WindowRuleConfig     `yaml:"allowed_windows" json:"allowed_windows"`
	BlockedHotkeys         []string               `yaml:"blocked_hotkeys" json:"blocked_hotkeys"`
	GameAcceleration       GameAccelerationConfig `yaml:"game_acceleration,omitempty" json:"game_acceleration"`
}

type AppAliasConfig struct {
	Executable   string `yaml:"executable" json:"executable"`
	AllowArgs    bool   `yaml:"allow_args" json:"allow_args"`
	AllowElevate bool   `yaml:"allow_elevate,omitempty" json:"allow_elevate,omitempty"`
	Description  string `yaml:"description" json:"description"`
}

type SystemModuleConfig struct {
	Enabled              bool                      `yaml:"enabled" json:"enabled"`
	ExposeProcessCmdline bool                      `yaml:"expose_process_cmdline" json:"expose_process_cmdline"`
	AllowElevatedLaunch  bool                      `yaml:"allow_elevated_launch" json:"allow_elevated_launch"`
	AllowEngineRestart   bool                      `yaml:"allow_engine_restart" json:"allow_engine_restart"`
	DisabledTools        []string                  `yaml:"disabled_tools" json:"disabled_tools"`
	AllowedApps          map[string]AppAliasConfig `yaml:"allowed_apps" json:"allowed_apps"`
}

type BrowserModuleConfig struct {
	Enabled          bool     `yaml:"enabled" json:"enabled"`
	Mode             string   `yaml:"mode" json:"mode"`
	ExecutablePath   string   `yaml:"executable_path" json:"executable_path"`
	DebugPort        int      `yaml:"debug_port" json:"debug_port"`
	Headless         bool     `yaml:"headless" json:"headless"`
	AllowEvalJS      bool     `yaml:"allow_eval_js" json:"allow_eval_js"`
	AllowedDomains   []string `yaml:"allowed_domains" json:"allowed_domains"`
	DeniedDomains    []string `yaml:"denied_domains" json:"denied_domains"`
	DownloadDir      string   `yaml:"download_dir" json:"download_dir"`
	ActionTimeoutSec int      `yaml:"action_timeout_sec" json:"action_timeout_sec"`
	DisabledTools    []string `yaml:"disabled_tools" json:"disabled_tools"`
}

type ModulesConfig struct {
	Filesystem FilesystemModuleConfig `yaml:"filesystem" json:"filesystem"`
	Terminal   TerminalModuleConfig   `yaml:"terminal" json:"terminal"`
	Gui        GuiModuleConfig        `yaml:"gui" json:"gui"`
	System     SystemModuleConfig     `yaml:"system" json:"system"`
	Browser    BrowserModuleConfig    `yaml:"browser" json:"browser"`
}

type CloudflareTunnelConfig struct {
	BinaryPath string `yaml:"binary_path" json:"binary_path"`
	Mode       string `yaml:"mode" json:"mode"`
	TunnelName string `yaml:"tunnel_name" json:"tunnel_name"`
	Hostname   string `yaml:"hostname" json:"hostname"`
}

type FrpTunnelConfig struct {
	BinaryPath string `yaml:"binary_path" json:"binary_path"`
	ConfigPath string `yaml:"config_path" json:"config_path"`
}

type TunnelConfig struct {
	Provider   string                 `yaml:"provider" json:"provider"`
	Cloudflare CloudflareTunnelConfig `yaml:"cloudflare" json:"cloudflare"`
	Frp        FrpTunnelConfig        `yaml:"frp" json:"frp"`
}

type DesktopConfig struct {
	CloseAction         string `yaml:"close_action" json:"close_action"`
	StartMinimized      bool   `yaml:"start_minimized" json:"start_minimized"`
	RunAsAdmin          bool   `yaml:"run_as_admin,omitempty" json:"run_as_admin,omitempty"`
	AutoCheckUpdates    *bool  `yaml:"auto_check_updates,omitempty" json:"auto_check_updates"`
	AutoDownloadUpdates bool   `yaml:"auto_download_updates,omitempty" json:"auto_download_updates"`
	IncludePrerelease   bool   `yaml:"include_prerelease,omitempty" json:"include_prerelease"`
	IgnoredVersion      string `yaml:"ignored_version,omitempty" json:"ignored_version,omitempty"`
}

type AppConfig struct {
	Server  ServerConfig  `yaml:"server" json:"server"`
	Auth    AuthConfig    `yaml:"auth" json:"auth"`
	Modules ModulesConfig `yaml:"modules" json:"modules"`
	Tunnel  TunnelConfig  `yaml:"tunnel" json:"tunnel"`
	Desktop DesktopConfig `yaml:"desktop" json:"desktop"`
}

func GenerateToken() string {
	b := make([]byte, 32)
	_, _ = rand.Read(b)
	return "nekomcp_" + base64.RawURLEncoding.EncodeToString(b)
}

func GenerateAdminSecret() string {
	b := make([]byte, 32)
	_, _ = rand.Read(b)
	return base64.RawURLEncoding.EncodeToString(b)
}

func GeneratePasscode() string {
	n, err := rand.Int(rand.Reader, big.NewInt(900000))
	if err != nil {
		return "246810"
	}
	return fmt.Sprintf("%06d", n.Int64()+100000)
}

func intPtr(v int) *int {
	return &v
}

func boolPtr(v bool) *bool {
	return &v
}

func GenerateOAuthSecret() string {
	b := make([]byte, 24)
	_, _ = rand.Read(b)
	return "nekosec_" + base64.RawURLEncoding.EncodeToString(b)
}

func DefaultConfig(baseDir string) AppConfig {
	wsDir := filepath.Join(baseDir, "sandbox_workspace")
	_ = os.MkdirAll(wsDir, 0o755)
	_ = os.MkdirAll(filepath.Join(baseDir, "logs"), 0o755)
	_ = os.MkdirAll(filepath.Join(baseDir, ".cache"), 0o755)

	token := GenerateToken()
	return AppConfig{
		Server: ServerConfig{
			Host:                 "127.0.0.1",
			Port:                 8765,
			AdminHost:            "127.0.0.1",
			AdminPort:            8766,
			EnableStreamableHTTP: true,
			EnableLegacySSE:      true,
			AllowedHosts:         []string{"127.0.0.1:8765", "localhost:8765"},
			CorsAllowedOrigins:   []string{"http://localhost:3000", "http://localhost:5173", "http://127.0.0.1:3000"},
			RateLimitPerMinute:   60,
			MaxConcurrency:       4,
			AuditLogPath:         "./logs/audit.jsonl",
			CacheDir:             "./.cache",
			PanicHotkey:          "ctrl+alt+shift+k",
		},
		Auth: AuthConfig{
			Tokens: []TokenEntry{
				{
					ID:             "default-web-agent",
					TokenEnv:       DefaultTokenEnvVar,
					Token:          token,
					AllowedModules: []string{"filesystem", "terminal", "gui", "system", "browser"},
				},
			},
			OAuth: OAuthConfig{
				Enabled:                  true,
				AllowDynamicRegistration: true,
				ApprovalPasscodeEnv:      DefaultOAuthPasscodeEnvVar,
				ApprovalPasscode:         GeneratePasscode(),
				StaticClientID:           DefaultOAuthStaticClientID,
				StaticClientSecretEnv:    DefaultOAuthClientSecretEnvVar,
				StaticClientSecret:       GenerateOAuthSecret(),
				StaticRedirectURIs:       []string{},
				AccessTokenTTLSec:          3600,
				RefreshTokenTTLSec:         2592000,
				PasscodeRefreshIntervalSec: intPtr(60),
				StorePath:                  "./logs/oauth_store.json",
			},
			DeviceTrust: DeviceTrustConfig{
				Enabled:            true,
				ApprovalTimeoutSec: 180,
				StorePath:          "./logs/trusted_devices.json",
			},
		},
		Modules: ModulesConfig{
			Filesystem: FilesystemModuleConfig{
				Enabled:          true,
				AllowedRoots:     map[string]string{"workspace": "./sandbox_workspace"},
				DenyGlobs:        []string{"**/.env", "**/.env.*", "**/*.key", "**/*.pem", "**/.git/config"},
				MaxFileSizeBytes: 1048576,
				SoftDelete:       true,
				DisabledTools:    []string{},
			},
			Terminal: TerminalModuleConfig{
				Enabled:                false,
				DefaultTimeoutSec:      30,
				MaxOutputBytes:         65536,
				BlockDangerousCommands: boolPtr(true),
				CustomBlockedPatterns:  []string{},
				AllowedEnvVars:         []string{"PATH", "SYSTEMROOT", "TEMP", "TMP", "PYTHONUTF8", "PATHEXT", "COMSPEC"},
				DisabledTools:          []string{},
				Commands: map[string]CommandRuleConfig{
					"git_readonly": {
						Executable:         "git",
						Description:        "只读 Git 状态与日志查询",
						AllowedSubcommands: []string{"status", "diff", "log", "branch"},
						DeniedFlags:        []string{"-c", "--exec-path", "--git-dir", "--work-tree"},
						MaxTimeoutSec:      15,
					},
				},
			},
			Gui: GuiModuleConfig{
				Enabled:                false,
				AllowFullscreenCapture: false,
				AllowClipboard:         false,
				ShowControlIndicator:   boolPtr(true),
				MaxClipboardChars:      4096,
				DisabledTools:          []string{},
				AllowedWindows: []WindowRuleConfig{
					{ProcessName: "notepad.exe", TitleRegex: ".*"},
				},
				BlockedHotkeys: []string{"win+r", "win+x", "ctrl+shift+esc", "ctrl+alt+del", "alt+tab", "alt+f4"},
			},
			System: SystemModuleConfig{
				Enabled:              true,
				ExposeProcessCmdline: false,
				DisabledTools:        []string{},
				AllowedApps: map[string]AppAliasConfig{
					"notepad": {
						Executable:  "C:/Windows/System32/notepad.exe",
						AllowArgs:   false,
						Description: "Windows 记事本",
					},
				},
			},
			Browser: BrowserModuleConfig{
				Enabled:          false,
				Mode:             "managed",
				ExecutablePath:   "",
				DebugPort:        9222,
				Headless:         false,
				AllowEvalJS:      false,
				AllowedDomains:   []string{},
				DeniedDomains:    []string{},
				DownloadDir:      "",
				ActionTimeoutSec: 20,
				DisabledTools:    []string{},
			},
		},
		Tunnel: TunnelConfig{
			Provider: "none",
			Cloudflare: CloudflareTunnelConfig{
				BinaryPath: "cloudflared",
				Mode:       "quick",
			},
			Frp: FrpTunnelConfig{
				BinaryPath: "frpc",
				ConfigPath: "./frpc.toml",
			},
		},
		Desktop: DesktopConfig{
			CloseAction:         "tray",
			StartMinimized:      false,
			AutoCheckUpdates:    boolPtr(true),
			AutoDownloadUpdates: false,
			IncludePrerelease:   false,
		},
	}
}

func LoadOrCreate(configPath string) (AppConfig, error) {
	if _, err := os.Stat(configPath); os.IsNotExist(err) {
		cfg := DefaultConfig(filepath.Dir(configPath))
		// Respect pre-existing process/.env secrets even when the YAML file is being created.
		if _, _, hydrateErr := hydrateSecrets(&cfg, configPath); hydrateErr != nil {
			return AppConfig{}, fmt.Errorf("load secrets: %w", hydrateErr)
		}
		if saveErr := Save(configPath, cfg); saveErr != nil {
			return AppConfig{}, saveErr
		}
		return cfg, nil
	}
	data, err := os.ReadFile(configPath)
	if err != nil {
		return AppConfig{}, fmt.Errorf("read config: %w", err)
	}
	var cfg AppConfig
	if err := yaml.Unmarshal(data, &cfg); err != nil {
		return AppConfig{}, fmt.Errorf("parse yaml: %w", err)
	}
	if cfg.Modules.Filesystem.AllowedRoots == nil {
		cfg.Modules.Filesystem.AllowedRoots = map[string]string{}
	}
	if cfg.Modules.Terminal.Commands == nil {
		cfg.Modules.Terminal.Commands = map[string]CommandRuleConfig{}
	}
	if cfg.Modules.System.AllowedApps == nil {
		cfg.Modules.System.AllowedApps = map[string]AppAliasConfig{}
	}
	needsSave := false
	// Backfill OAuth defaults for existing config.yaml created before OAuth 2.1 support
	if cfg.Auth.OAuth.StaticClientID == "" && cfg.Auth.OAuth.StorePath == "" {
		cfg.Auth.OAuth = OAuthConfig{
			Enabled:                  true,
			AllowDynamicRegistration: true,
			ApprovalPasscodeEnv:      DefaultOAuthPasscodeEnvVar,
			ApprovalPasscode:         GeneratePasscode(),
			StaticClientID:           DefaultOAuthStaticClientID,
			StaticClientSecretEnv:    DefaultOAuthClientSecretEnvVar,
			StaticClientSecret:       GenerateOAuthSecret(),
			StaticRedirectURIs:       []string{},
			AccessTokenTTLSec:        3600,
			RefreshTokenTTLSec:       2592000,
			StorePath:                "./logs/oauth_store.json",
		}
		needsSave = true
	}
	if cfg.Server.CacheDir == "" {
		cfg.Server.CacheDir = "./.cache"
	}
	if cfg.Desktop.CloseAction != "tray" && cfg.Desktop.CloseAction != "exit" {
		cfg.Desktop.CloseAction = "tray"
	}
	if cfg.Desktop.AutoCheckUpdates == nil {
		cfg.Desktop.AutoCheckUpdates = boolPtr(true)
	}
	if cfg.Auth.OAuth.StaticRedirectURIs == nil {
		cfg.Auth.OAuth.StaticRedirectURIs = []string{}
	}
	if cfg.Auth.OAuth.PasscodeRefreshIntervalSec == nil {
		cfg.Auth.OAuth.PasscodeRefreshIntervalSec = intPtr(60)
	}
	if cfg.Modules.Gui.ShowControlIndicator == nil {
		cfg.Modules.Gui.ShowControlIndicator = boolPtr(true)
	}
	if cfg.Modules.Terminal.BlockDangerousCommands == nil {
		cfg.Modules.Terminal.BlockDangerousCommands = boolPtr(true)
	}
	if cfg.Modules.Terminal.CustomBlockedPatterns == nil {
		cfg.Modules.Terminal.CustomBlockedPatterns = []string{}
	}
	// Backfill Browser module defaults for existing config.yaml created before browser module support
	if cfg.Modules.Browser.Mode != "managed" && cfg.Modules.Browser.Mode != "attach" {
		cfg.Modules.Browser.Mode = "managed"
	}
	if cfg.Modules.Browser.DebugPort < 1024 || cfg.Modules.Browser.DebugPort > 65535 {
		cfg.Modules.Browser.DebugPort = 9222
	}
	if cfg.Modules.Browser.ActionTimeoutSec < 3 || cfg.Modules.Browser.ActionTimeoutSec > 120 {
		cfg.Modules.Browser.ActionTimeoutSec = 20
	}
	if cfg.Modules.Browser.AllowedDomains == nil {
		cfg.Modules.Browser.AllowedDomains = []string{}
	}
	if cfg.Modules.Browser.DeniedDomains == nil {
		cfg.Modules.Browser.DeniedDomains = []string{}
	}
	if cfg.Modules.Browser.DisabledTools == nil {
		cfg.Modules.Browser.DisabledTools = []string{}
	}
	// Auto-grant "browser" scope to legacy full-access tokens that already hold all 4 original modules
	for i := range cfg.Auth.Tokens {
		mods := cfg.Auth.Tokens[i].AllowedModules
		hasAllLegacy := true
		for _, reqMod := range []string{"filesystem", "terminal", "gui", "system"} {
			found := false
			for _, m := range mods {
				if m == reqMod {
					found = true
					break
				}
			}
			if !found {
				hasAllLegacy = false
				break
			}
		}
		if hasAllLegacy {
			hasBrowser := false
			for _, m := range mods {
				if m == "browser" {
					hasBrowser = true
					break
				}
			}
			if !hasBrowser {
				cfg.Auth.Tokens[i].AllowedModules = append(mods, "browser")
				needsSave = true
			}
		}
	}
	// Backfill DeviceTrust defaults for existing config.yaml created before Device Trust 2FA
	if cfg.Auth.DeviceTrust.StorePath == "" && cfg.Auth.DeviceTrust.ApprovalTimeoutSec == 0 {
		cfg.Auth.DeviceTrust = DeviceTrustConfig{
			Enabled:            true,
			ApprovalTimeoutSec: 180,
			StorePath:          "./logs/trusted_devices.json",
		}
	}
	if strings.TrimSpace(cfg.Auth.OAuth.StaticClientID) == "local-pc-"+"mcp-client" {
		cfg.Auth.OAuth.StaticClientID = DefaultOAuthStaticClientID
		needsSave = true
	}
	secretsChanged, legacyKeysToDrop, hydrateErr := hydrateSecrets(&cfg, configPath)
	if hydrateErr != nil {
		return AppConfig{}, fmt.Errorf("load secrets: %w", hydrateErr)
	}
	if secretsChanged {
		needsSave = true
	}
	if needsSave {
		if saveErr := Save(configPath, cfg); saveErr != nil {
			return AppConfig{}, fmt.Errorf("persist config migration: %w", saveErr)
		}
		if len(legacyKeysToDrop) > 0 {
			_ = DeleteDotEnvKeys(filepath.Join(filepath.Dir(configPath), ".env"), legacyKeysToDrop)
		}
	}
	return cfg, nil
}

func Save(configPath string, cfg AppConfig) error {
	baseDir := filepath.Dir(configPath)
	if err := os.MkdirAll(baseDir, 0o755); err != nil {
		return err
	}

	// Build a disk-safe copy so secrets are persisted only in .env and never written in plaintext to config.yaml,
	// without mutating the caller's in-memory slices.
	toDisk := cfg
	toDisk.Auth.Tokens = append([]TokenEntry(nil), cfg.Auth.Tokens...)
	envUpdates := make(map[string]string)

	for i := range toDisk.Auth.Tokens {
		envKey := strings.TrimSpace(toDisk.Auth.Tokens[i].TokenEnv)
		secretVal := strings.TrimSpace(toDisk.Auth.Tokens[i].Token)
		if envKey == "" && secretVal != "" {
			envKey = deriveTokenEnvName(toDisk.Auth.Tokens[i].ID, i)
		}
		toDisk.Auth.Tokens[i].TokenEnv = envKey
		if secretVal != "" && envKey != "" {
			envUpdates[envKey] = secretVal
		}
		toDisk.Auth.Tokens[i].Token = ""
	}

	passEnv := strings.TrimSpace(toDisk.Auth.OAuth.ApprovalPasscodeEnv)
	passVal := strings.TrimSpace(toDisk.Auth.OAuth.ApprovalPasscode)
	if passEnv == "" && passVal != "" {
		passEnv = DefaultOAuthPasscodeEnvVar
	}
	toDisk.Auth.OAuth.ApprovalPasscodeEnv = passEnv
	if passVal != "" && passEnv != "" {
		envUpdates[passEnv] = passVal
	}
	toDisk.Auth.OAuth.ApprovalPasscode = ""

	secretEnv := strings.TrimSpace(toDisk.Auth.OAuth.StaticClientSecretEnv)
	secretVal := strings.TrimSpace(toDisk.Auth.OAuth.StaticClientSecret)
	if secretEnv == "" && secretVal != "" {
		secretEnv = DefaultOAuthClientSecretEnvVar
	}
	toDisk.Auth.OAuth.StaticClientSecretEnv = secretEnv
	if secretVal != "" && secretEnv != "" {
		envUpdates[secretEnv] = secretVal
	}
	toDisk.Auth.OAuth.StaticClientSecret = ""

	// Write .env first so config.yaml never references missing environment variables on crash.
	if len(envUpdates) > 0 {
		envPath := filepath.Join(baseDir, ".env")
		if err := upsertDotEnv(envPath, envUpdates); err != nil {
			return fmt.Errorf("write .env: %w", err)
		}
	}

	data, err := yaml.Marshal(&toDisk)
	if err != nil {
		return fmt.Errorf("marshal yaml: %w", err)
	}
	if err := atomicWriteFile(configPath, data, 0o600); err != nil {
		return err
	}
	return nil
}

func migrateLegacyEnvKey(envKey string) (string, bool) {
	k := strings.TrimSpace(envKey)
	legacyPrefix := "LOCAL_PC_" + "MCP_"
	if strings.HasPrefix(k, legacyPrefix) {
		return "NEKOPILOT_" + strings.TrimPrefix(k, legacyPrefix), true
	}
	return k, false
}

func hydrateSecrets(cfg *AppConfig, configPath string) (bool, []string, error) {
	dotEnv, err := readDotEnv(filepath.Join(filepath.Dir(configPath), ".env"))
	if err != nil {
		return false, nil, err
	}
	configChanged := false
	var legacyKeysToDrop []string

	for i := range cfg.Auth.Tokens {
		rawPlain := strings.TrimSpace(cfg.Auth.Tokens[i].Token)
		if rawPlain != "" {
			configChanged = true
		}
		oldKey := strings.TrimSpace(cfg.Auth.Tokens[i].TokenEnv)
		if oldKey == "" {
			cfg.Auth.Tokens[i].TokenEnv = deriveTokenEnvName(cfg.Auth.Tokens[i].ID, i)
			configChanged = true
			cfg.Auth.Tokens[i].Token = resolveEnvSecret(cfg.Auth.Tokens[i].TokenEnv, dotEnv, rawPlain)
		} else if newKey, migrated := migrateLegacyEnvKey(oldKey); migrated {
			val := resolveEnvSecret(newKey, dotEnv, "")
			if val == "" {
				val = resolveEnvSecret(oldKey, dotEnv, rawPlain)
			}
			cfg.Auth.Tokens[i].TokenEnv = newKey
			cfg.Auth.Tokens[i].Token = val
			legacyKeysToDrop = append(legacyKeysToDrop, oldKey)
			configChanged = true
		} else {
			cfg.Auth.Tokens[i].Token = resolveEnvSecret(oldKey, dotEnv, rawPlain)
		}
	}

	rawPass := strings.TrimSpace(cfg.Auth.OAuth.ApprovalPasscode)
	if rawPass != "" {
		configChanged = true
	}
	oldPassKey := strings.TrimSpace(cfg.Auth.OAuth.ApprovalPasscodeEnv)
	if oldPassKey == "" {
		cfg.Auth.OAuth.ApprovalPasscodeEnv = DefaultOAuthPasscodeEnvVar
		configChanged = true
		cfg.Auth.OAuth.ApprovalPasscode = resolveEnvSecret(cfg.Auth.OAuth.ApprovalPasscodeEnv, dotEnv, rawPass)
	} else if newPassKey, migrated := migrateLegacyEnvKey(oldPassKey); migrated {
		val := resolveEnvSecret(newPassKey, dotEnv, "")
		if val == "" {
			val = resolveEnvSecret(oldPassKey, dotEnv, rawPass)
		}
		cfg.Auth.OAuth.ApprovalPasscodeEnv = newPassKey
		cfg.Auth.OAuth.ApprovalPasscode = val
		legacyKeysToDrop = append(legacyKeysToDrop, oldPassKey)
		configChanged = true
	} else {
		cfg.Auth.OAuth.ApprovalPasscode = resolveEnvSecret(oldPassKey, dotEnv, rawPass)
	}

	rawSecret := strings.TrimSpace(cfg.Auth.OAuth.StaticClientSecret)
	if rawSecret != "" {
		configChanged = true
	}
	oldSecretKey := strings.TrimSpace(cfg.Auth.OAuth.StaticClientSecretEnv)
	if oldSecretKey == "" {
		cfg.Auth.OAuth.StaticClientSecretEnv = DefaultOAuthClientSecretEnvVar
		configChanged = true
		cfg.Auth.OAuth.StaticClientSecret = resolveEnvSecret(cfg.Auth.OAuth.StaticClientSecretEnv, dotEnv, rawSecret)
	} else if newSecretKey, migrated := migrateLegacyEnvKey(oldSecretKey); migrated {
		val := resolveEnvSecret(newSecretKey, dotEnv, "")
		if val == "" {
			val = resolveEnvSecret(oldSecretKey, dotEnv, rawSecret)
		}
		cfg.Auth.OAuth.StaticClientSecretEnv = newSecretKey
		cfg.Auth.OAuth.StaticClientSecret = val
		legacyKeysToDrop = append(legacyKeysToDrop, oldSecretKey)
		configChanged = true
	} else {
		cfg.Auth.OAuth.StaticClientSecret = resolveEnvSecret(oldSecretKey, dotEnv, rawSecret)
	}

	return configChanged, legacyKeysToDrop, nil
}

func resolveEnvSecret(envKey string, dotEnv map[string]string, fallback string) string {
	key := strings.TrimSpace(envKey)
	if key != "" {
		if v, ok := os.LookupEnv(key); ok {
			if trimmed := strings.TrimSpace(v); trimmed != "" {
				return trimmed
			}
		}
		if v, ok := dotEnv[key]; ok {
			if trimmed := strings.TrimSpace(v); trimmed != "" {
				return trimmed
			}
		}
	}
	return strings.TrimSpace(fallback)
}

func deriveTokenEnvName(id string, idx int) string {
	if idx == 0 {
		return DefaultTokenEnvVar
	}
	var b strings.Builder
	for _, r := range strings.ToUpper(strings.TrimSpace(id)) {
		if (r >= 'A' && r <= 'Z') || (r >= '0' && r <= '9') {
			b.WriteRune(r)
		} else {
			b.WriteByte('_')
		}
	}
	cleaned := strings.Trim(b.String(), "_")
	if cleaned == "" {
		return fmt.Sprintf("%s_%d", DefaultTokenEnvVar, idx)
	}
	return DefaultTokenEnvVar + "_" + cleaned
}

func ReadDotEnv(envPath string) (map[string]string, error) {
	return readDotEnv(envPath)
}

func UpsertDotEnv(envPath string, updates map[string]string) error {
	return upsertDotEnv(envPath, updates)
}

func DeleteDotEnvKeys(envPath string, keys []string) error {
	if len(keys) == 0 {
		return nil
	}
	drop := make(map[string]bool, len(keys))
	for _, k := range keys {
		drop[strings.TrimSpace(k)] = true
	}
	raw, err := os.ReadFile(envPath)
	if os.IsNotExist(err) {
		return nil
	}
	if err != nil {
		return err
	}
	text := strings.ReplaceAll(string(raw), "\r\n", "\n")
	text = strings.TrimRight(text, "\n")
	if text == "" {
		return nil
	}
	var outLines []string
	for _, line := range strings.Split(text, "\n") {
		trimmed := strings.TrimSpace(line)
		if trimmed != "" && !strings.HasPrefix(trimmed, "#") {
			if eq := strings.IndexByte(trimmed, '='); eq > 0 {
				k := strings.TrimSpace(trimmed[:eq])
				if drop[k] {
					continue
				}
			}
		}
		outLines = append(outLines, line)
	}
	payload := ""
	if len(outLines) > 0 {
		payload = strings.Join(outLines, "\n") + "\n"
	}
	return atomicWriteFile(envPath, []byte(payload), 0o600)
}

func readDotEnv(envPath string) (map[string]string, error) {
	out := make(map[string]string)
	raw, err := os.ReadFile(envPath)
	if os.IsNotExist(err) {
		return out, nil
	}
	if err != nil {
		return nil, err
	}
	for _, line := range strings.Split(string(raw), "\n") {
		trimmed := strings.TrimSpace(line)
		if trimmed == "" || strings.HasPrefix(trimmed, "#") {
			continue
		}
		eq := strings.IndexByte(trimmed, '=')
		if eq <= 0 {
			continue
		}
		k := strings.TrimSpace(trimmed[:eq])
		v := strings.TrimSpace(trimmed[eq+1:])
		if len(v) >= 2 && ((v[0] == '"' && v[len(v)-1] == '"') || (v[0] == '\'' && v[len(v)-1] == '\'')) {
			v = v[1 : len(v)-1]
		}
		if k != "" {
			out[k] = v
		}
	}
	return out, nil
}

func upsertDotEnv(envPath string, updates map[string]string) error {
	var existingLines []string
	raw, err := os.ReadFile(envPath)
	if err != nil && !os.IsNotExist(err) {
		return err
	}
	if err == nil {
		text := strings.ReplaceAll(string(raw), "\r\n", "\n")
		text = strings.TrimRight(text, "\n")
		if text != "" {
			existingLines = strings.Split(text, "\n")
		}
	}

	written := make(map[string]bool, len(updates))
	outLines := make([]string, 0, len(existingLines)+len(updates))
	for _, line := range existingLines {
		trimmed := strings.TrimSpace(line)
		if trimmed == "" || strings.HasPrefix(trimmed, "#") {
			outLines = append(outLines, line)
			continue
		}
		eq := strings.IndexByte(trimmed, '=')
		if eq > 0 {
			k := strings.TrimSpace(trimmed[:eq])
			if newVal, ok := updates[k]; ok {
				if !written[k] {
					outLines = append(outLines, fmt.Sprintf("%s=%s", k, newVal))
					written[k] = true
				}
				continue
			}
		}
		outLines = append(outLines, line)
	}

	var remaining []string
	for k := range updates {
		if !written[k] {
			remaining = append(remaining, k)
		}
	}
	sort.Strings(remaining)
	for _, k := range remaining {
		outLines = append(outLines, fmt.Sprintf("%s=%s", k, updates[k]))
	}

	payload := strings.Join(outLines, "\n") + "\n"
	return atomicWriteFile(envPath, []byte(payload), 0o600)
}

func atomicWriteFile(path string, data []byte, perm os.FileMode) error {
	dir := filepath.Dir(path)
	tmp, err := os.CreateTemp(dir, ".cfg_tmp_*")
	if err != nil {
		return err
	}
	tmpName := tmp.Name()
	cleanup := true
	defer func() {
		if cleanup {
			_ = os.Remove(tmpName)
		}
	}()

	if err := tmp.Chmod(perm); err != nil {
		_ = tmp.Close()
		return err
	}
	if _, err := tmp.Write(data); err != nil {
		_ = tmp.Close()
		return err
	}
	if err := tmp.Sync(); err != nil {
		_ = tmp.Close()
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}
	if err := os.Rename(tmpName, path); err != nil {
		return err
	}
	cleanup = false
	return nil
}
