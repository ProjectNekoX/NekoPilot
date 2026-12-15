package configstore

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestVisionBridgeSettingsSaveLoadAndClear(t *testing.T) {
	for _, k := range []string{
		EnvVisionProvider,
		EnvVisionBaseURL,
		EnvVisionAPIKey,
		EnvVisionModel,
		EnvGeminiAPIKey,
		EnvGoogleAPIKey,
		EnvOpenAIAPIKey,
	} {
		t.Setenv(k, "")
	}

	dir := t.TempDir()
	envPath := filepath.Join(dir, ".env")
	if err := os.WriteFile(envPath, []byte("NEKOPILOT_TOKEN=nekomcp_keep_me\n"), 0o600); err != nil {
		t.Fatalf("seed .env: %v", err)
	}

	// 1. Save Gemini config
	st, err := SaveVisionBridgeSettings(envPath, VisionBridgeUpdate{
		Provider: "gemini",
		Model:    "gemini-3.5-flash-lite",
		APIKey:   "AIzaSyDemoVisionKey1234",
	})
	if err != nil {
		t.Fatalf("save gemini failed: %v", err)
	}
	if !st.EffectiveConfigured || st.EffectiveProvider != "gemini" || st.EffectiveModel != "gemini-3.5-flash-lite" {
		t.Fatalf("unexpected gemini status: %+v", st)
	}
	if !st.HasAPIKey || !strings.HasPrefix(st.APIKeyMasked, "AIza") || !strings.HasSuffix(st.APIKeyMasked, "1234") {
		t.Fatalf("unexpected masked key: %q", st.APIKeyMasked)
	}

	// 2. Updating model without passing APIKey preserves existing key
	st2, err := SaveVisionBridgeSettings(envPath, VisionBridgeUpdate{
		Provider: "gemini",
		Model:    "gemini-2.5-flash",
	})
	if err != nil {
		t.Fatalf("update model failed: %v", err)
	}
	if !st2.HasAPIKey || st2.EffectiveModel != "gemini-2.5-flash" {
		t.Fatalf("expected key preserved & model updated, got %+v", st2)
	}

	// 3. Switch to local Ollama (no API key needed) & clear API key
	ollamaURL := "http" + "://127.0.0.1:11434/v1"
	st3, err := SaveVisionBridgeSettings(envPath, VisionBridgeUpdate{
		Provider:    "openai",
		BaseURL:     ollamaURL,
		Model:       "qwen2.5vl:7b",
		ClearAPIKey: true,
	})
	if err != nil {
		t.Fatalf("save ollama failed: %v", err)
	}
	if !st3.EffectiveConfigured || st3.EffectiveProvider != "openai" || st3.HasAPIKey {
		t.Fatalf("expected configured local ollama without key, got %+v", st3)
	}

	// 4. Clear all vision settings and ensure unrelated token in .env is untouched
	st4, err := ClearVisionBridgeSettings(envPath)
	if err != nil {
		t.Fatalf("clear failed: %v", err)
	}
	if st4.EffectiveConfigured || st4.HasAPIKey {
		t.Fatalf("expected unconfigured after clear, got %+v", st4)
	}
	raw, err := os.ReadFile(envPath)
	if err != nil {
		t.Fatalf("read .env: %v", err)
	}
	if !strings.Contains(string(raw), "NEKOPILOT_TOKEN=nekomcp_keep_me") {
		t.Fatalf("unrelated .env token was clobbered:\n%s", string(raw))
	}

	// 5. Reject invalid schemes and local admin plane port 8766
	for _, badURL := range []string{
		"file:///etc/passwd",
		"ftp://example.invalid/v1",
		"http" + "://127.0.0.1:8766",
		"http" + "://localhost:8766/v1",
	} {
		if _, err := SaveVisionBridgeSettings(envPath, VisionBridgeUpdate{
			Provider: "openai",
			BaseURL:  badURL,
			APIKey:   "sk-demo",
		}); err == nil {
			t.Fatalf("expected error for blocked base URL %q, got nil", badURL)
		}
	}
}
