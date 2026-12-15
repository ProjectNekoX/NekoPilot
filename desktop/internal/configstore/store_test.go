package configstore

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestLoadOrCreateCreatesDefaultConfigAndIsolatesSecretsInDotEnv(t *testing.T) {
	t.Setenv(DefaultTokenEnvVar, "")
	t.Setenv(DefaultOAuthPasscodeEnvVar, "")
	t.Setenv(DefaultOAuthClientSecretEnvVar, "")

	dir := t.TempDir()
	cfgPath := filepath.Join(dir, "config.yaml")

	cfg, err := LoadOrCreate(cfgPath)
	if err != nil {
		t.Fatalf("LoadOrCreate failed: %v", err)
	}
	if cfg.Server.Port != 8765 || cfg.Server.AdminPort != 8766 {
		t.Fatalf("unexpected default ports: %d / %d", cfg.Server.Port, cfg.Server.AdminPort)
	}
	if len(cfg.Auth.Tokens) == 0 || !strings.HasPrefix(cfg.Auth.Tokens[0].Token, "nekomcp_") {
		t.Fatalf("expected generated primary token in memory, got %+v", cfg.Auth.Tokens)
	}
	if len(cfg.Auth.OAuth.ApprovalPasscode) != 6 {
		t.Fatalf("expected 6-digit approval passcode in memory, got %q", cfg.Auth.OAuth.ApprovalPasscode)
	}
	if !strings.HasPrefix(cfg.Auth.OAuth.StaticClientSecret, "nekosec_") {
		t.Fatalf("expected generated oauth client secret in memory, got %q", cfg.Auth.OAuth.StaticClientSecret)
	}

	// Verify plaintext secrets are NOT written to config.yaml
	yamlBytes, err := os.ReadFile(cfgPath)
	if err != nil {
		t.Fatalf("read config.yaml: %v", err)
	}
	yamlText := string(yamlBytes)
	if strings.Contains(yamlText, cfg.Auth.Tokens[0].Token) {
		t.Fatalf("plaintext MCP token leaked into config.yaml")
	}
	if strings.Contains(yamlText, cfg.Auth.OAuth.ApprovalPasscode) {
		t.Fatalf("plaintext OAuth approval passcode leaked into config.yaml")
	}
	if strings.Contains(yamlText, cfg.Auth.OAuth.StaticClientSecret) {
		t.Fatalf("plaintext OAuth client secret leaked into config.yaml")
	}
	if !strings.Contains(yamlText, DefaultTokenEnvVar) ||
		!strings.Contains(yamlText, DefaultOAuthPasscodeEnvVar) ||
		!strings.Contains(yamlText, DefaultOAuthClientSecretEnvVar) {
		t.Fatalf("expected *_env references in config.yaml, got:\n%s", yamlText)
	}

	// Verify all three secrets are stored in .env
	envPath := filepath.Join(dir, ".env")
	envBytes, err := os.ReadFile(envPath)
	if err != nil {
		t.Fatalf("expected .env to exist: %v", err)
	}
	envText := string(envBytes)
	if !strings.Contains(envText, DefaultTokenEnvVar+"="+cfg.Auth.Tokens[0].Token) {
		t.Fatalf("expected .env to contain primary token")
	}
	if !strings.Contains(envText, DefaultOAuthPasscodeEnvVar+"="+cfg.Auth.OAuth.ApprovalPasscode) {
		t.Fatalf("expected .env to contain OAuth passcode")
	}
	if !strings.Contains(envText, DefaultOAuthClientSecretEnvVar+"="+cfg.Auth.OAuth.StaticClientSecret) {
		t.Fatalf("expected .env to contain OAuth client secret")
	}

	// Reloading hydrates all secrets back from .env
	reloaded, err := LoadOrCreate(cfgPath)
	if err != nil {
		t.Fatalf("reload failed: %v", err)
	}
	if reloaded.Auth.Tokens[0].Token != cfg.Auth.Tokens[0].Token {
		t.Fatalf("reloaded token mismatch")
	}
	if reloaded.Auth.OAuth.ApprovalPasscode != cfg.Auth.OAuth.ApprovalPasscode {
		t.Fatalf("reloaded passcode mismatch")
	}
	if reloaded.Auth.OAuth.StaticClientSecret != cfg.Auth.OAuth.StaticClientSecret {
		t.Fatalf("reloaded oauth secret mismatch")
	}
}

func TestLoadOrCreateRejectsCorruptYAML(t *testing.T) {
	dir := t.TempDir()
	cfgPath := filepath.Join(dir, "config.yaml")
	if err := os.WriteFile(cfgPath, []byte("server:\n  port: [invalid\n"), 0o600); err != nil {
		t.Fatalf("write corrupt yaml: %v", err)
	}

	_, err := LoadOrCreate(cfgPath)
	if err == nil {
		t.Fatalf("expected error on corrupt YAML, got nil")
	}
	if !strings.Contains(err.Error(), "parse yaml") {
		t.Fatalf("unexpected error message: %v", err)
	}
}

func TestLoadOrCreateBackfillsLegacyMissingFields(t *testing.T) {
	t.Setenv(DefaultTokenEnvVar, "")
	t.Setenv(DefaultOAuthPasscodeEnvVar, "")
	t.Setenv(DefaultOAuthClientSecretEnvVar, "")

	dir := t.TempDir()
	cfgPath := filepath.Join(dir, "config.yaml")
	legacyYAML := `
server:
  host: 127.0.0.1
  port: 8765
desktop:
  close_action: invalid_action
`
	if err := os.WriteFile(cfgPath, []byte(legacyYAML), 0o600); err != nil {
		t.Fatalf("write legacy yaml: %v", err)
	}

	cfg, err := LoadOrCreate(cfgPath)
	if err != nil {
		t.Fatalf("LoadOrCreate failed on legacy yaml: %v", err)
	}
	if cfg.Server.CacheDir != "./.cache" {
		t.Fatalf("expected backfilled CacheDir './.cache', got %q", cfg.Server.CacheDir)
	}
	if cfg.Desktop.CloseAction != "tray" {
		t.Fatalf("expected invalid close_action normalized to 'tray', got %q", cfg.Desktop.CloseAction)
	}
	if !cfg.Auth.OAuth.Enabled || cfg.Auth.OAuth.StaticClientID == "" {
		t.Fatalf("expected backfilled OAuth defaults, got %+v", cfg.Auth.OAuth)
	}
	if !cfg.Auth.DeviceTrust.Enabled || cfg.Auth.DeviceTrust.ApprovalTimeoutSec == 0 {
		t.Fatalf("expected backfilled DeviceTrust defaults, got %+v", cfg.Auth.DeviceTrust)
	}
	if cfg.Modules.Filesystem.AllowedRoots == nil || cfg.Modules.System.AllowedApps == nil {
		t.Fatalf("expected non-nil maps after backfill")
	}
}

func TestSaveStripsSecretsPreservesEnvAndDoesNotMutateCaller(t *testing.T) {
	t.Setenv(DefaultTokenEnvVar, "")
	t.Setenv(DefaultOAuthPasscodeEnvVar, "")
	t.Setenv(DefaultOAuthClientSecretEnvVar, "")

	dir := t.TempDir()
	cfgPath := filepath.Join(dir, "config.yaml")
	envPath := filepath.Join(dir, ".env")
	if err := os.WriteFile(envPath, []byte("# user comment\nCUSTOM_FLAG=keep_me\n"), 0o600); err != nil {
		t.Fatalf("seed .env: %v", err)
	}

	cfg := DefaultConfig(dir)
	origTok := cfg.Auth.Tokens[0].Token
	origPass := cfg.Auth.OAuth.ApprovalPasscode
	origSec := cfg.Auth.OAuth.StaticClientSecret

	if err := Save(cfgPath, cfg); err != nil {
		t.Fatalf("Save failed: %v", err)
	}

	// Caller's in-memory slice must remain intact
	if cfg.Auth.Tokens[0].Token != origTok {
		t.Fatalf("Save mutated caller's in-memory token slice")
	}

	yamlBytes, err := os.ReadFile(cfgPath)
	if err != nil {
		t.Fatalf("read config.yaml: %v", err)
	}
	yamlText := string(yamlBytes)
	for _, secret := range []string{origTok, origPass, origSec} {
		if strings.Contains(yamlText, secret) {
			t.Fatalf("secret %q must not appear in config.yaml", secret)
		}
	}

	envBytes, err := os.ReadFile(envPath)
	if err != nil {
		t.Fatalf("read .env: %v", err)
	}
	envText := string(envBytes)
	if !strings.Contains(envText, "CUSTOM_FLAG=keep_me") {
		t.Fatalf("Save clobbered existing unrelated .env entry")
	}
	if !strings.Contains(envText, DefaultTokenEnvVar+"="+origTok) ||
		!strings.Contains(envText, DefaultOAuthPasscodeEnvVar+"="+origPass) ||
		!strings.Contains(envText, DefaultOAuthClientSecretEnvVar+"="+origSec) {
		t.Fatalf("missing synced secrets in .env:\n%s", envText)
	}
}

func TestLoadOrCreatePrefersProcessEnvAndMigratesLegacyPlaintextYAML(t *testing.T) {
	dir := t.TempDir()
	cfgPath := filepath.Join(dir, "config.yaml")
	legacyPlainYAML := `
server:
  host: 127.0.0.1
  port: 8765
auth:
  tokens:
    - id: default-web-agent
      token: nekomcp_legacy_plain_tok_123
      allowed_modules: [filesystem]
  oauth:
    enabled: true
    approval_passcode: "654321"
    static_client_id: nekopilot-client
    static_client_secret: nekosec_legacy_plain_sec_999
    store_path: ./logs/oauth_store.json
`
	if err := os.WriteFile(cfgPath, []byte(legacyPlainYAML), 0o600); err != nil {
		t.Fatalf("write legacy plain yaml: %v", err)
	}

	// First load migrates plaintext YAML secrets into .env and removes them from config.yaml
	t.Setenv(DefaultTokenEnvVar, "")
	t.Setenv(DefaultOAuthPasscodeEnvVar, "")
	t.Setenv(DefaultOAuthClientSecretEnvVar, "")

	migrated, err := LoadOrCreate(cfgPath)
	if err != nil {
		t.Fatalf("LoadOrCreate migration failed: %v", err)
	}
	if migrated.Auth.Tokens[0].Token != "nekomcp_legacy_plain_tok_123" ||
		migrated.Auth.OAuth.ApprovalPasscode != "654321" ||
		migrated.Auth.OAuth.StaticClientSecret != "nekosec_legacy_plain_sec_999" {
		t.Fatalf("unexpected migrated values: %+v", migrated.Auth)
	}

	yamlAfter, err := os.ReadFile(cfgPath)
	if err != nil {
		t.Fatalf("read migrated yaml: %v", err)
	}
	for _, secret := range []string{"nekomcp_legacy_plain_tok_123", "654321", "nekosec_legacy_plain_sec_999"} {
		if strings.Contains(string(yamlAfter), secret) {
			t.Fatalf("legacy plaintext secret %q still present in config.yaml after migration", secret)
		}
	}

	// Process environment variables take precedence over .env
	t.Setenv(DefaultTokenEnvVar, "nekomcp_from_proc_env")
	t.Setenv(DefaultOAuthPasscodeEnvVar, "998877")
	t.Setenv(DefaultOAuthClientSecretEnvVar, "nekosec_from_proc_env")

	fromEnv, err := LoadOrCreate(cfgPath)
	if err != nil {
		t.Fatalf("LoadOrCreate with process env failed: %v", err)
	}
	if fromEnv.Auth.Tokens[0].Token != "nekomcp_from_proc_env" ||
		fromEnv.Auth.OAuth.ApprovalPasscode != "998877" ||
		fromEnv.Auth.OAuth.StaticClientSecret != "nekosec_from_proc_env" {
		t.Fatalf("expected process env values to override .env, got %+v", fromEnv.Auth)
	}
}

func TestResolveEnvSecretPrecedence(t *testing.T) {
	t.Setenv("NEKOPILOT_TEST_SECRET", "process-value")
	dotEnv := map[string]string{"NEKOPILOT_TEST_SECRET": "dotenv-value"}
	if got := resolveEnvSecret("NEKOPILOT_TEST_SECRET", dotEnv, "yaml-value"); got != "process-value" {
		t.Fatalf("process environment should win, got %q", got)
	}

	t.Setenv("NEKOPILOT_TEST_SECRET", "")
	if got := resolveEnvSecret("NEKOPILOT_TEST_SECRET", dotEnv, "yaml-value"); got != "dotenv-value" {
		t.Fatalf(".env should win over YAML fallback, got %q", got)
	}
	if got := resolveEnvSecret("MISSING_NEKOPILOT_TEST_SECRET", dotEnv, "yaml-value"); got != "yaml-value" {
		t.Fatalf("legacy YAML should be the final fallback, got %q", got)
	}
}

func TestLoadOrCreateMigratesDotEnvBeforeLegacyYAML(t *testing.T) {
	t.Setenv(DefaultTokenEnvVar, "")
	t.Setenv(DefaultOAuthPasscodeEnvVar, "")
	t.Setenv(DefaultOAuthClientSecretEnvVar, "")

	dir := t.TempDir()
	cfgPath := filepath.Join(dir, "config.yaml")
	envPath := filepath.Join(dir, ".env")
	legacyYAML := `
auth:
  tokens:
    - id: default-web-agent
      token_env: NEKOPILOT_TOKEN
      token: nekomcp_yaml_fallback_value
      allowed_modules: [filesystem]
  oauth:
    enabled: true
    approval_passcode_env: NEKOPILOT_OAUTH_PASSCODE
    approval_passcode: "123456"
    static_client_id: nekopilot-client
    static_client_secret_env: NEKOPILOT_OAUTH_CLIENT_SECRET
    static_client_secret: nekosec_yaml_fallback_value
    store_path: ./logs/oauth_store.json
`
	if err := os.WriteFile(cfgPath, []byte(legacyYAML), 0o600); err != nil {
		t.Fatalf("write legacy YAML: %v", err)
	}
	if err := os.WriteFile(envPath, []byte(
		"NEKOPILOT_TOKEN=nekomcp_dotenv_value\n"+
			"NEKOPILOT_OAUTH_PASSCODE=777888\n"+
			"NEKOPILOT_OAUTH_CLIENT_SECRET=nekosec_dotenv_value\n"+
			"CUSTOM_SETTING=preserve\n",
	), 0o600); err != nil {
		t.Fatalf("write .env: %v", err)
	}

	cfg, err := LoadOrCreate(cfgPath)
	if err != nil {
		t.Fatalf("LoadOrCreate failed: %v", err)
	}
	if cfg.Auth.Tokens[0].Token != "nekomcp_dotenv_value" ||
		cfg.Auth.OAuth.ApprovalPasscode != "777888" ||
		cfg.Auth.OAuth.StaticClientSecret != "nekosec_dotenv_value" {
		t.Fatalf(".env values should override legacy YAML secrets")
	}

	yamlBytes, err := os.ReadFile(cfgPath)
	if err != nil {
		t.Fatalf("read migrated YAML: %v", err)
	}
	for _, secret := range []string{"nekomcp_yaml_fallback_value", "123456", "nekosec_yaml_fallback_value", "nekomcp_dotenv_value", "777888", "nekosec_dotenv_value"} {
		if strings.Contains(string(yamlBytes), secret) {
			t.Fatalf("plaintext secret remains in config.yaml")
		}
	}
	envBytes, err := os.ReadFile(envPath)
	if err != nil {
		t.Fatalf("read .env: %v", err)
	}
	if !strings.Contains(string(envBytes), "CUSTOM_SETTING=preserve") {
		t.Fatalf("unrelated .env setting was not preserved")
	}
}

func TestLoadOrCreateUsesExistingEnvWhenCreatingConfig(t *testing.T) {
	t.Setenv(DefaultTokenEnvVar, "")
	t.Setenv(DefaultOAuthPasscodeEnvVar, "")
	t.Setenv(DefaultOAuthClientSecretEnvVar, "")

	dir := t.TempDir()
	cfgPath := filepath.Join(dir, "config.yaml")
	envPath := filepath.Join(dir, ".env")
	content := "# existing settings\n" +
		DefaultTokenEnvVar + "=nekomcp_existing_dotenv_token\n" +
		DefaultOAuthPasscodeEnvVar + "=111222\n" +
		DefaultOAuthClientSecretEnvVar + "=nekosec_existing_dotenv_secret\n" +
		"CUSTOM_FLAG=keep\n"
	if err := os.WriteFile(envPath, []byte(content), 0o600); err != nil {
		t.Fatalf("seed .env: %v", err)
	}

	cfg, err := LoadOrCreate(cfgPath)
	if err != nil {
		t.Fatalf("LoadOrCreate failed: %v", err)
	}
	if cfg.Auth.Tokens[0].Token != "nekomcp_existing_dotenv_token" ||
		cfg.Auth.OAuth.ApprovalPasscode != "111222" ||
		cfg.Auth.OAuth.StaticClientSecret != "nekosec_existing_dotenv_secret" {
		t.Fatalf("existing .env values were not used for first-run config")
	}
	yamlBytes, err := os.ReadFile(cfgPath)
	if err != nil {
		t.Fatalf("read config.yaml: %v", err)
	}
	for _, secret := range []string{cfg.Auth.Tokens[0].Token, cfg.Auth.OAuth.ApprovalPasscode, cfg.Auth.OAuth.StaticClientSecret} {
		if strings.Contains(string(yamlBytes), secret) {
			t.Fatalf("new config.yaml contains plaintext secret")
		}
	}
	envBytes, err := os.ReadFile(envPath)
	if err != nil {
		t.Fatalf("read .env: %v", err)
	}
	if !strings.Contains(string(envBytes), "CUSTOM_FLAG=keep") {
		t.Fatalf("first-run config creation clobbered unrelated .env setting")
	}
}

func TestLoadOrCreatePersistsMissingEnvReferences(t *testing.T) {
	t.Setenv(DefaultTokenEnvVar, "")
	t.Setenv(DefaultOAuthPasscodeEnvVar, "")
	t.Setenv(DefaultOAuthClientSecretEnvVar, "")

	dir := t.TempDir()
	cfgPath := filepath.Join(dir, "config.yaml")
	legacyYAML := `
auth:
  tokens:
    - id: default-web-agent
      allowed_modules: [filesystem]
  oauth:
    enabled: true
    static_client_id: nekopilot-client
    store_path: ./logs/oauth_store.json
`
	if err := os.WriteFile(cfgPath, []byte(legacyYAML), 0o600); err != nil {
		t.Fatalf("write legacy YAML: %v", err)
	}
	if _, err := LoadOrCreate(cfgPath); err != nil {
		t.Fatalf("LoadOrCreate failed: %v", err)
	}
	yamlBytes, err := os.ReadFile(cfgPath)
	if err != nil {
		t.Fatalf("read config.yaml: %v", err)
	}
	yamlText := string(yamlBytes)
	for _, envName := range []string{DefaultTokenEnvVar, DefaultOAuthPasscodeEnvVar, DefaultOAuthClientSecretEnvVar} {
		if !strings.Contains(yamlText, envName) {
			t.Fatalf("missing persisted env reference %q", envName)
		}
	}
}

func TestSaveStopsWhenExistingDotEnvCannotBeRead(t *testing.T) {
	dir := t.TempDir()
	cfgPath := filepath.Join(dir, "config.yaml")
	if err := os.Mkdir(filepath.Join(dir, ".env"), 0o700); err != nil {
		t.Fatalf("create invalid .env directory: %v", err)
	}
	cfg := DefaultConfig(dir)
	if err := Save(cfgPath, cfg); err == nil {
		t.Fatalf("expected Save to fail when existing .env is not a readable file")
	}
	if _, err := os.Stat(cfgPath); !os.IsNotExist(err) {
		t.Fatalf("config.yaml must not be written after .env update failure")
	}
}

func TestSaveWritesEnvBeforeAtomicConfigReplacement(t *testing.T) {
	dir := t.TempDir()
	cfgPath := filepath.Join(dir, "config.yaml")
	if err := os.Mkdir(cfgPath, 0o700); err != nil {
		t.Fatalf("create destination directory: %v", err)
	}
	cfg := DefaultConfig(dir)
	if err := Save(cfgPath, cfg); err == nil {
		t.Fatalf("expected atomic YAML replacement to fail for directory destination")
	}
	envBytes, err := os.ReadFile(filepath.Join(dir, ".env"))
	if err != nil {
		t.Fatalf(".env should be written before config replacement: %v", err)
	}
	envText := string(envBytes)
	if !strings.Contains(envText, DefaultTokenEnvVar+"="+cfg.Auth.Tokens[0].Token) ||
		!strings.Contains(envText, DefaultOAuthPasscodeEnvVar+"="+cfg.Auth.OAuth.ApprovalPasscode) ||
		!strings.Contains(envText, DefaultOAuthClientSecretEnvVar+"="+cfg.Auth.OAuth.StaticClientSecret) {
		t.Fatalf(".env is missing secrets after the subsequent YAML replacement failure")
	}
}

func TestLoadOrCreateMigratesLegacyEnvKeysAndClientID(t *testing.T) {
	dir := t.TempDir()
	cfgPath := filepath.Join(dir, "config.yaml")
	envPath := filepath.Join(dir, ".env")

	legacyPrefix := "LOCAL_PC_" + "MCP_"
	t.Setenv(legacyPrefix+"TOKEN", "")
	t.Setenv(legacyPrefix+"OAUTH_PASSCODE", "")
	t.Setenv(legacyPrefix+"OAUTH_CLIENT_SECRET", "")
	t.Setenv(DefaultTokenEnvVar, "")
	t.Setenv(DefaultOAuthPasscodeEnvVar, "")
	t.Setenv(DefaultOAuthClientSecretEnvVar, "")
	legacyClient := "local-pc-" + "mcp-client"

	envBody := legacyPrefix + "TOKEN=tok_legacy_123\n" +
		legacyPrefix + "OAUTH_PASSCODE=654321\n" +
		legacyPrefix + "OAUTH_CLIENT_SECRET=sec_legacy_456\n"
	if err := os.WriteFile(envPath, []byte(envBody), 0o600); err != nil {
		t.Fatal(err)
	}

	cfgYAML := "auth:\n" +
		"  tokens:\n" +
		"    - id: primary\n" +
		"      token_env: " + legacyPrefix + "TOKEN\n" +
		"      allowed_modules: [filesystem, terminal, gui, system, browser]\n" +
		"  oauth:\n" +
		"    enabled: true\n" +
		"    approval_passcode_env: " + legacyPrefix + "OAUTH_PASSCODE\n" +
		"    static_client_id: " + legacyClient + "\n" +
		"    static_client_secret_env: " + legacyPrefix + "OAUTH_CLIENT_SECRET\n" +
		"    store_path: ./logs/oauth_store.json\n"
	if err := os.WriteFile(cfgPath, []byte(cfgYAML), 0o600); err != nil {
		t.Fatal(err)
	}

	cfg, err := LoadOrCreate(cfgPath)
	if err != nil {
		t.Fatalf("LoadOrCreate failed: %v", err)
	}
	if cfg.Auth.Tokens[0].TokenEnv != DefaultTokenEnvVar || cfg.Auth.Tokens[0].Token != "tok_legacy_123" {
		t.Fatalf("unexpected migrated token: %+v", cfg.Auth.Tokens[0])
	}
	if cfg.Auth.OAuth.StaticClientID != DefaultOAuthStaticClientID {
		t.Fatalf("expected StaticClientID=%q, got %q", DefaultOAuthStaticClientID, cfg.Auth.OAuth.StaticClientID)
	}
	if cfg.Auth.OAuth.ApprovalPasscodeEnv != DefaultOAuthPasscodeEnvVar || cfg.Auth.OAuth.ApprovalPasscode != "654321" {
		t.Fatalf("unexpected migrated passcode: env=%q val=%q", cfg.Auth.OAuth.ApprovalPasscodeEnv, cfg.Auth.OAuth.ApprovalPasscode)
	}
	if cfg.Auth.OAuth.StaticClientSecretEnv != DefaultOAuthClientSecretEnvVar || cfg.Auth.OAuth.StaticClientSecret != "sec_legacy_456" {
		t.Fatalf("unexpected migrated client secret: env=%q val=%q", cfg.Auth.OAuth.StaticClientSecretEnv, cfg.Auth.OAuth.StaticClientSecret)
	}

	envAfter, err := ReadDotEnv(envPath)
	if err != nil {
		t.Fatal(err)
	}
	if envAfter[DefaultTokenEnvVar] != "tok_legacy_123" || envAfter[DefaultOAuthPasscodeEnvVar] != "654321" || envAfter[DefaultOAuthClientSecretEnvVar] != "sec_legacy_456" {
		t.Fatalf("expected NEKOPILOT_* keys in .env, got %+v", envAfter)
	}
	if _, exists := envAfter[legacyPrefix+"TOKEN"]; exists {
		t.Fatalf("legacy TOKEN key was not cleaned up from .env: %+v", envAfter)
	}
}
