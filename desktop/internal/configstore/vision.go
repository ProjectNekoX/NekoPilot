package configstore

import (
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"strings"
)

const (
	EnvVisionProvider = "NEKOPILOT_VISION_PROVIDER"
	EnvVisionBaseURL  = "NEKOPILOT_VISION_BASE_URL"
	EnvVisionAPIKey   = "NEKOPILOT_VISION_API_KEY"
	EnvVisionModel    = "NEKOPILOT_VISION_MODEL"
	EnvGeminiAPIKey   = "GEMINI_API_KEY"
	EnvGoogleAPIKey   = "GOOGLE_API_KEY"
	EnvOpenAIAPIKey   = "OPENAI_API_KEY"
)

type VisionBridgeSettings struct {
	Provider            string `json:"provider"`
	BaseURL             string `json:"base_url"`
	Model               string `json:"model"`
	HasAPIKey           bool   `json:"has_api_key"`
	APIKeyMasked        string `json:"api_key_masked"`
	APIKeySource        string `json:"api_key_source"`
	EffectiveConfigured bool   `json:"effective_configured"`
	EffectiveProvider   string `json:"effective_provider"`
	EffectiveBaseURL    string `json:"effective_base_url"`
	EffectiveModel      string `json:"effective_model"`
	EnvPath             string `json:"env_path"`
}

type VisionBridgeUpdate struct {
	Provider    string `json:"provider"`
	BaseURL     string `json:"base_url"`
	Model       string `json:"model"`
	APIKey      string `json:"api_key"`
	ClearAPIKey bool   `json:"clear_api_key"`
}

func maskVisionSecret(secret string) string {
	s := strings.TrimSpace(secret)
	if s == "" {
		return ""
	}
	if len(s) <= 8 {
		return "••••" + s[len(s)-minInt(2, len(s)):]
	}
	return s[:4] + "••••" + s[len(s)-4:]
}

func minInt(a, b int) int {
	if a < b {
		return a
	}
	return b
}

func isLocalEndpointURL(rawURL string) bool {
	u, err := url.Parse(strings.TrimSpace(rawURL))
	if err != nil {
		return false
	}
	host := strings.ToLower(strings.TrimSpace(u.Hostname()))
	return host == "127.0.0.1" || host == "localhost" || host == "::1"
}

func readVisionEnvValue(dotEnv map[string]string, key string) string {
	if v := strings.TrimSpace(dotEnv[key]); v != "" {
		return v
	}
	return strings.TrimSpace(os.Getenv(key))
}

// LoadVisionBridgeSettings reads Vision Bridge configuration from .env (with process env fallback)
// and computes the exact effective provider/endpoint/model resolution matching Python image_utils.py.
func LoadVisionBridgeSettings(envPath string) (VisionBridgeSettings, error) {
	dotEnv, err := ReadDotEnv(envPath)
	if err != nil {
		return VisionBridgeSettings{}, err
	}

	rawProvider := strings.ToLower(readVisionEnvValue(dotEnv, EnvVisionProvider))
	if rawProvider != "gemini" && rawProvider != "openai" {
		rawProvider = "auto"
	}
	baseURL := readVisionEnvValue(dotEnv, EnvVisionBaseURL)
	visionModel := readVisionEnvValue(dotEnv, EnvVisionModel)
	visionKey := readVisionEnvValue(dotEnv, EnvVisionAPIKey)
	geminiKey := readVisionEnvValue(dotEnv, EnvGeminiAPIKey)
	googleKey := readVisionEnvValue(dotEnv, EnvGoogleAPIKey)
	openaiKey := readVisionEnvValue(dotEnv, EnvOpenAIAPIKey)

	geminiCompatKey := geminiKey
	geminiCompatSrc := EnvGeminiAPIKey
	if geminiCompatKey == "" && googleKey != "" {
		geminiCompatKey = googleKey
		geminiCompatSrc = EnvGoogleAPIKey
	}

	geminiHost := "generativelanguage.googleapis.com"
	openaiHost := "api.openai.com"
	httpsPrefix := "https" + "://"

	useGemini := false
	switch rawProvider {
	case "gemini":
		useGemini = true
	case "openai":
		useGemini = false
	default:
		if strings.Contains(strings.ToLower(baseURL), geminiHost) {
			useGemini = true
		} else if baseURL == "" && visionKey == "" && geminiCompatKey != "" {
			useGemini = true
		}
	}

	out := VisionBridgeSettings{
		Provider: rawProvider,
		BaseURL:  baseURL,
		Model:    visionModel,
		EnvPath:  filepath.Clean(envPath),
	}

	if useGemini {
		effKey := visionKey
		keySrc := EnvVisionAPIKey
		if effKey == "" && geminiCompatKey != "" {
			effKey = geminiCompatKey
			keySrc = geminiCompatSrc
		}
		if effKey == "" {
			keySrc = ""
		}
		effBase := strings.TrimRight(baseURL, "/")
		if effBase == "" {
			effBase = httpsPrefix + geminiHost
		}
		effModel := visionModel
		if effModel == "" {
			effModel = "gemini-3.5-flash-lite"
		}
		out.HasAPIKey = effKey != ""
		out.APIKeyMasked = maskVisionSecret(effKey)
		out.APIKeySource = keySrc
		out.EffectiveConfigured = effKey != ""
		out.EffectiveProvider = "gemini"
		out.EffectiveBaseURL = effBase
		out.EffectiveModel = effModel
		return out, nil
	}

	effKey := visionKey
	keySrc := EnvVisionAPIKey
	if effKey == "" && openaiKey != "" {
		effKey = openaiKey
		keySrc = EnvOpenAIAPIKey
	}
	if effKey == "" {
		keySrc = ""
	}
	effBase := strings.TrimRight(baseURL, "/")
	if effBase == "" && effKey != "" {
		effBase = httpsPrefix + openaiHost + "/v1"
	}
	isOllama := strings.Contains(effBase, ":11434")
	effModel := visionModel
	if effModel == "" {
		if isOllama {
			effModel = "qwen2.5vl:7b"
		} else {
			effModel = "gpt-4o-mini"
		}
	}

	out.HasAPIKey = effKey != ""
	out.APIKeyMasked = maskVisionSecret(effKey)
	out.APIKeySource = keySrc
	out.EffectiveConfigured = effBase != "" && (effKey != "" || isLocalEndpointURL(effBase))
	out.EffectiveProvider = "openai"
	out.EffectiveBaseURL = effBase
	out.EffectiveModel = effModel
	return out, nil
}

// SaveVisionBridgeSettings persists Vision Bridge settings cleanly into .env without touching unrelated keys.
func SaveVisionBridgeSettings(envPath string, upd VisionBridgeUpdate) (VisionBridgeSettings, error) {
	provider := strings.ToLower(strings.TrimSpace(upd.Provider))
	if provider == "" {
		provider = "auto"
	}
	if provider != "auto" && provider != "gemini" && provider != "openai" {
		return VisionBridgeSettings{}, fmt.Errorf("不支持的视觉桥接协议: %s", upd.Provider)
	}

	baseURL := strings.TrimSpace(upd.BaseURL)
	if baseURL != "" {
		parsed, err := url.Parse(baseURL)
		if err != nil || (parsed.Scheme != "http" && parsed.Scheme != "https") || parsed.Host == "" {
			return VisionBridgeSettings{}, fmt.Errorf("API Base URL 格式无效，请以 http:// 或 https:// 开头")
		}
		host := strings.ToLower(strings.TrimSpace(parsed.Hostname()))
		if (host == "127.0.0.1" || host == "localhost" || host == "::1" || host == "0.0.0.0") && parsed.Port() == "8766" {
			return VisionBridgeSettings{}, fmt.Errorf("禁止将视觉桥接地址指向 NekoPilot 本地管理面端口（8766）")
		}
		baseURL = strings.TrimRight(baseURL, "/")
	}

	model := strings.TrimSpace(upd.Model)
	apiKey := strings.TrimSpace(upd.APIKey)

	updates := map[string]string{}
	deletes := []string{}

	if provider == "auto" {
		deletes = append(deletes, EnvVisionProvider)
	} else {
		updates[EnvVisionProvider] = provider
	}

	if baseURL == "" {
		deletes = append(deletes, EnvVisionBaseURL)
	} else {
		updates[EnvVisionBaseURL] = baseURL
	}

	if model == "" {
		deletes = append(deletes, EnvVisionModel)
	} else {
		updates[EnvVisionModel] = model
	}

	if upd.ClearAPIKey {
		deletes = append(deletes, EnvVisionAPIKey, EnvGeminiAPIKey, EnvGoogleAPIKey, EnvOpenAIAPIKey)
	} else if apiKey != "" {
		updates[EnvVisionAPIKey] = apiKey
	}

	if len(deletes) > 0 {
		if err := DeleteDotEnvKeys(envPath, deletes); err != nil {
			return VisionBridgeSettings{}, fmt.Errorf("清理 .env 视觉桥接项失败: %w", err)
		}
	}
	if len(updates) > 0 {
		if err := UpsertDotEnv(envPath, updates); err != nil {
			return VisionBridgeSettings{}, fmt.Errorf("写入 .env 视觉桥接配置失败: %w", err)
		}
	}

	return LoadVisionBridgeSettings(envPath)
}

// ClearVisionBridgeSettings removes all Vision Bridge settings from .env while preserving other secrets.
func ClearVisionBridgeSettings(envPath string) (VisionBridgeSettings, error) {
	keys := []string{
		EnvVisionProvider,
		EnvVisionBaseURL,
		EnvVisionAPIKey,
		EnvVisionModel,
		EnvGeminiAPIKey,
		EnvGoogleAPIKey,
		EnvOpenAIAPIKey,
	}
	if err := DeleteDotEnvKeys(envPath, keys); err != nil {
		return VisionBridgeSettings{}, fmt.Errorf("重置 .env 视觉桥接配置失败: %w", err)
	}
	return LoadVisionBridgeSettings(envPath)
}
