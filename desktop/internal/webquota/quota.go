package webquota

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"math"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"

	"local-pc-mcp-desktop/internal/configstore"
)

const (
	EnvClaudeSessionKey = "NEKOPILOT_CLAUDE_SESSION_KEY"
	EnvClaudeOrgID      = "NEKOPILOT_CLAUDE_ORG_ID"
	EnvChatGPTToken     = "NEKOPILOT_CHATGPT_TOKEN"
	EnvChatGPTAccountID = "NEKOPILOT_CHATGPT_ACCOUNT_ID"
	EnvGeminiCookie     = "NEKOPILOT_GEMINI_COOKIE"

	defaultCacheTTL   = 5 * time.Minute
	defaultReqTimeout = 12 * time.Second
	browserUA         = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"

	httpsScheme         = "https" + "://"
	claudeAPIHost       = "api.anthropic.com"
	claudeWebHost       = "claude.ai"
	chatgptHost         = "chatgpt.com"
	geminiWebHost       = "gemini.google.com"
	geminiCloudCodeHost = "cloudcode-pa.googleapis.com"
)

type QuotaWindow struct {
	Label       string  `json:"label"`
	Scope       string  `json:"scope,omitempty"`
	UsedPercent float64 `json:"used_percent"`
	ResetsAt    string  `json:"resets_at"`
	ResetInSec  int64   `json:"reset_in_sec"`
	Available   bool    `json:"available"`
}

type ProviderQuota struct {
	Provider       string        `json:"provider"`
	Name           string        `json:"name"`
	Status         string        `json:"status"` // ok | unconfigured | error | stale
	Source         string        `json:"source"` // auto_cli | manual_cookie | manual_token | none
	SourceLabel    string        `json:"source_label"`
	Plan           string        `json:"plan"`
	ScopeLabel     string        `json:"scope_label,omitempty"`
	Windows        []QuotaWindow `json:"windows,omitempty"`
	FiveHour       *QuotaWindow  `json:"five_hour,omitempty"`
	Weekly         *QuotaWindow  `json:"weekly,omitempty"`
	ExtraLabel     string        `json:"extra_label,omitempty"`
	UpdatedAt      string        `json:"updated_at"`
	Error          string        `json:"error,omitempty"`
	Hint           string        `json:"hint,omitempty"`
	ManualSet      bool          `json:"manual_set"`
	AutoDetected   bool          `json:"auto_detected"`
	AutoDetectNote string        `json:"auto_detect_note,omitempty"`
	WebURL         string        `json:"web_url"`
}

type QuotaSnapshot struct {
	Providers []ProviderQuota `json:"providers"`
	FetchedAt string          `json:"fetched_at"`
	Cached    bool            `json:"cached"`
}

type CredentialStatus struct {
	ClaudeSessionKeySet bool   `json:"claude_session_key_set"`
	ClaudeSessionHint   string `json:"claude_session_hint"`
	ClaudeOrgID         string `json:"claude_org_id"`
	ChatGPTTokenSet     bool   `json:"chatgpt_token_set"`
	ChatGPTTokenHint    string `json:"chatgpt_token_hint"`
	ChatGPTAccountID    string `json:"chatgpt_account_id"`
	GeminiCookieSet     bool   `json:"gemini_cookie_set"`
	GeminiCookieHint    string `json:"gemini_cookie_hint"`
	ClaudeAutoDetected  bool   `json:"claude_auto_detected"`
	ChatGPTAutoDetected bool   `json:"chatgpt_auto_detected"`
	GeminiAutoDetected  bool   `json:"gemini_auto_detected"`
}

type CredentialsUpdate struct {
	ClaudeSessionKey *string `json:"claude_session_key,omitempty"`
	ClaudeOrgID      *string `json:"claude_org_id,omitempty"`
	ChatGPTToken     *string `json:"chatgpt_token,omitempty"`
	ChatGPTAccountID *string `json:"chatgpt_account_id,omitempty"`
	GeminiCookie     *string `json:"gemini_cookie,omitempty"`
}

type Endpoints struct {
	ClaudeOAuthUsage   string
	ClaudeWebBase      string
	ChatGPTBase        string
	GeminiWebBase      string
	GeminiCloudCodeURL string
}

func defaultEndpoints() Endpoints {
	return Endpoints{
		ClaudeOAuthUsage:   httpsScheme + claudeAPIHost + "/api/oauth/usage",
		ClaudeWebBase:      httpsScheme + claudeWebHost,
		ChatGPTBase:        httpsScheme + chatgptHost,
		GeminiWebBase:      httpsScheme + geminiWebHost,
		GeminiCloudCodeURL: httpsScheme + geminiCloudCodeHost,
	}
}

type Manager struct {
	mu        sync.Mutex
	envPath   string
	homeDir   string
	client    *http.Client
	endpoints Endpoints
	cacheTTL  time.Duration
	nowFn     func() time.Time

	lastSnapshot *QuotaSnapshot
	lastFetched  time.Time
	lastGood     map[string]ProviderQuota

	authMu     sync.Mutex
	authCancel context.CancelFunc
}

func New(envPath string) *Manager {
	home, _ := os.UserHomeDir()
	return &Manager{
		envPath: envPath,
		homeDir: home,
		client: &http.Client{
			Timeout: defaultReqTimeout,
		},
		endpoints: defaultEndpoints(),
		cacheTTL:  defaultCacheTTL,
		nowFn:     time.Now,
		lastGood:  make(map[string]ProviderQuota),
	}
}

func maskSecret(v string) string {
	s := strings.TrimSpace(v)
	if s == "" {
		return ""
	}
	if len(s) <= 10 {
		return "****"
	}
	return s[:4] + "…" + s[len(s)-4:]
}

func clampPercent(v float64) float64 {
	if math.IsNaN(v) || math.IsInf(v, 0) {
		return 0
	}
	if v < 0 {
		return 0
	}
	if v > 100 {
		return 100
	}
	return math.Round(v*10) / 10
}

func (m *Manager) loadEnvValues() map[string]string {
	out := make(map[string]string)
	if m.envPath != "" {
		if parsed, err := configstore.ReadDotEnv(m.envPath); err == nil {
			for k, v := range parsed {
				out[k] = strings.TrimSpace(v)
			}
		}
	}
	for _, k := range []string{
		EnvClaudeSessionKey,
		EnvClaudeOrgID,
		EnvChatGPTToken,
		EnvChatGPTAccountID,
		EnvGeminiCookie,
	} {
		if out[k] == "" {
			if ev := strings.TrimSpace(os.Getenv(k)); ev != "" {
				out[k] = ev
			}
		}
	}
	return out
}

func (m *Manager) GetCredentialStatus() CredentialStatus {
	env := m.loadEnvValues()
	_, claudeAuto := m.readClaudeCLIToken()
	_, _, chatgptAuto := m.readCodexCLIToken()
	_, geminiAuto := m.readGeminiCLIToken()
	return CredentialStatus{
		ClaudeSessionKeySet: env[EnvClaudeSessionKey] != "",
		ClaudeSessionHint:   maskSecret(env[EnvClaudeSessionKey]),
		ClaudeOrgID:         env[EnvClaudeOrgID],
		ChatGPTTokenSet:     env[EnvChatGPTToken] != "",
		ChatGPTTokenHint:    maskSecret(env[EnvChatGPTToken]),
		ChatGPTAccountID:    env[EnvChatGPTAccountID],
		GeminiCookieSet:     env[EnvGeminiCookie] != "",
		GeminiCookieHint:    maskSecret(env[EnvGeminiCookie]),
		ClaudeAutoDetected:  claudeAuto,
		ChatGPTAutoDetected: chatgptAuto,
		GeminiAutoDetected:  geminiAuto,
	}
}

func (m *Manager) SaveCredentials(upd CredentialsUpdate) (CredentialStatus, error) {
	if m.envPath == "" {
		return CredentialStatus{}, fmt.Errorf("未配置 .env 文件路径")
	}
	updates := make(map[string]string)
	var deletes []string

	applyField := func(envKey string, val *string) {
		if val == nil {
			return
		}
		trimmed := strings.TrimSpace(*val)
		if trimmed == "" {
			deletes = append(deletes, envKey)
			_ = os.Unsetenv(envKey)
			return
		}
		trimmed = strings.ReplaceAll(trimmed, "\r", "")
		trimmed = strings.ReplaceAll(trimmed, "\n", "")
		updates[envKey] = trimmed
		_ = os.Setenv(envKey, trimmed)
	}

	if upd.ClaudeSessionKey != nil && strings.TrimSpace(*upd.ClaudeSessionKey) != "" {
		if parsed, _, ok := ExtractCredentialFromText("claude", *upd.ClaudeSessionKey); ok {
			if parsed.ClaudeSessionKey != nil {
				upd.ClaudeSessionKey = parsed.ClaudeSessionKey
			}
			if (upd.ClaudeOrgID == nil || strings.TrimSpace(*upd.ClaudeOrgID) == "") && parsed.ClaudeOrgID != nil {
				upd.ClaudeOrgID = parsed.ClaudeOrgID
			}
		}
	}
	if upd.ChatGPTToken != nil && strings.TrimSpace(*upd.ChatGPTToken) != "" {
		if parsed, _, ok := ExtractCredentialFromText("chatgpt", *upd.ChatGPTToken); ok {
			if parsed.ChatGPTToken != nil {
				upd.ChatGPTToken = parsed.ChatGPTToken
			}
			if (upd.ChatGPTAccountID == nil || strings.TrimSpace(*upd.ChatGPTAccountID) == "") && parsed.ChatGPTAccountID != nil {
				upd.ChatGPTAccountID = parsed.ChatGPTAccountID
			}
		}
	}
	if upd.GeminiCookie != nil && strings.TrimSpace(*upd.GeminiCookie) != "" {
		if parsed, _, ok := ExtractCredentialFromText("gemini", *upd.GeminiCookie); ok && parsed.GeminiCookie != nil {
			upd.GeminiCookie = parsed.GeminiCookie
		}
	}

	applyField(EnvClaudeSessionKey, upd.ClaudeSessionKey)
	applyField(EnvClaudeOrgID, upd.ClaudeOrgID)
	applyField(EnvChatGPTToken, upd.ChatGPTToken)
	applyField(EnvChatGPTAccountID, upd.ChatGPTAccountID)
	applyField(EnvGeminiCookie, upd.GeminiCookie)

	if len(deletes) > 0 {
		if err := configstore.DeleteDotEnvKeys(m.envPath, deletes); err != nil {
			return CredentialStatus{}, err
		}
	}
	if len(updates) > 0 {
		if err := configstore.UpsertDotEnv(m.envPath, updates); err != nil {
			return CredentialStatus{}, err
		}
	}

	m.mu.Lock()
	m.lastSnapshot = nil
	m.lastFetched = time.Time{}
	m.mu.Unlock()

	return m.GetCredentialStatus(), nil
}

func (m *Manager) ClearProviderCredentials(provider string) (CredentialStatus, error) {
	empty := ""
	switch strings.ToLower(strings.TrimSpace(provider)) {
	case "claude":
		m.mu.Lock()
		delete(m.lastGood, "claude")
		m.mu.Unlock()
		return m.SaveCredentials(CredentialsUpdate{
			ClaudeSessionKey: &empty,
			ClaudeOrgID:      &empty,
		})
	case "chatgpt":
		m.mu.Lock()
		delete(m.lastGood, "chatgpt")
		m.mu.Unlock()
		return m.SaveCredentials(CredentialsUpdate{
			ChatGPTToken:     &empty,
			ChatGPTAccountID: &empty,
		})
	case "gemini":
		m.mu.Lock()
		delete(m.lastGood, "gemini")
		m.mu.Unlock()
		return m.SaveCredentials(CredentialsUpdate{
			GeminiCookie: &empty,
		})
	default:
		return CredentialStatus{}, fmt.Errorf("不支持的平台: %s", provider)
	}
}

func (m *Manager) FetchAll(ctx context.Context, force bool) QuotaSnapshot {
	now := m.nowFn()
	m.mu.Lock()
	if !force && m.lastSnapshot != nil && now.Sub(m.lastFetched) < m.cacheTTL {
		snap := cloneSnapshot(*m.lastSnapshot, now)
		snap.Cached = true
		m.mu.Unlock()
		return snap
	}
	m.mu.Unlock()

	env := m.loadEnvValues()
	results := make([]ProviderQuota, 3)
	var wg sync.WaitGroup
	wg.Add(3)

	go func() {
		defer wg.Done()
		pCtx, cancel := context.WithTimeout(ctx, defaultReqTimeout)
		defer cancel()
		results[0] = m.fetchClaude(pCtx, env)
	}()
	go func() {
		defer wg.Done()
		pCtx, cancel := context.WithTimeout(ctx, defaultReqTimeout)
		defer cancel()
		results[1] = m.fetchChatGPT(pCtx, env)
	}()
	go func() {
		defer wg.Done()
		pCtx, cancel := context.WithTimeout(ctx, defaultReqTimeout)
		defer cancel()
		results[2] = m.fetchGemini(pCtx, env)
	}()
	wg.Wait()

	m.mu.Lock()
	for i := range results {
		p := results[i]
		if p.Status == "ok" {
			m.lastGood[p.Provider] = p
		} else if p.Status == "error" {
			if prev, ok := m.lastGood[p.Provider]; ok {
				prev.Status = "stale"
				prev.Error = p.Error
				prev.Hint = p.Hint
				prev.ManualSet = p.ManualSet
				prev.AutoDetected = p.AutoDetected
				results[i] = prev
			}
		}
	}
	snap := QuotaSnapshot{
		Providers: results,
		FetchedAt: now.UTC().Format(time.RFC3339),
		Cached:    false,
	}
	copied := cloneSnapshot(snap, now)
	m.lastSnapshot = &copied
	m.lastFetched = now
	m.mu.Unlock()

	return snap
}

func cloneSnapshot(s QuotaSnapshot, now time.Time) QuotaSnapshot {
	out := QuotaSnapshot{
		Providers: make([]ProviderQuota, len(s.Providers)),
		FetchedAt: s.FetchedAt,
		Cached:    s.Cached,
	}
	for i, p := range s.Providers {
		cp := p
		if p.FiveHour != nil {
			w := *p.FiveHour
			w.ResetInSec = recomputeResetIn(w.ResetsAt, w.ResetInSec, now)
			cp.FiveHour = &w
		}
		if p.Weekly != nil {
			w := *p.Weekly
			w.ResetInSec = recomputeResetIn(w.ResetsAt, w.ResetInSec, now)
			cp.Weekly = &w
		}
		out.Providers[i] = cp
	}
	return out
}

func recomputeResetIn(resetsAt string, fallback int64, now time.Time) int64 {
	if resetsAt == "" {
		if fallback < 0 {
			return 0
		}
		return fallback
	}
	t, err := parseFlexibleTime(resetsAt)
	if err != nil {
		return fallback
	}
	sec := int64(math.Ceil(t.Sub(now).Seconds()))
	if sec < 0 {
		return 0
	}
	return sec
}

func parseFlexibleTime(raw string) (time.Time, error) {
	s := strings.TrimSpace(raw)
	if s == "" {
		return time.Time{}, fmt.Errorf("empty time")
	}
	layouts := []string{
		time.RFC3339Nano,
		time.RFC3339,
		"2006-01-02T15:04:05Z07:00",
		"2006-01-02 15:04:05Z07:00",
	}
	for _, layout := range layouts {
		if t, err := time.Parse(layout, s); err == nil {
			return t, nil
		}
	}
	return time.Time{}, fmt.Errorf("unsupported time format: %s", s)
}

func makeWindowFromTime(label string, usedPct float64, resetsAt string, now time.Time) *QuotaWindow {
	w := &QuotaWindow{
		Label:       label,
		UsedPercent: clampPercent(usedPct),
		Available:   true,
	}
	if t, err := parseFlexibleTime(resetsAt); err == nil {
		w.ResetsAt = t.UTC().Format(time.RFC3339)
		sec := int64(math.Ceil(t.Sub(now).Seconds()))
		if sec < 0 {
			sec = 0
		}
		w.ResetInSec = sec
	}
	return w
}

func makeWindowFromUnix(label string, usedPct float64, resetAtUnix int64, resetAfterSec int64, now time.Time) *QuotaWindow {
	w := &QuotaWindow{
		Label:       label,
		UsedPercent: clampPercent(usedPct),
		Available:   true,
	}
	if resetAtUnix > 1_000_000_000_000 {
		resetAtUnix = resetAtUnix / 1000
	}
	if resetAtUnix > 1_000_000_000 {
		t := time.Unix(resetAtUnix, 0).UTC()
		w.ResetsAt = t.Format(time.RFC3339)
		sec := int64(math.Ceil(t.Sub(now).Seconds()))
		if sec < 0 {
			sec = 0
		}
		w.ResetInSec = sec
	} else if resetAfterSec > 0 {
		t := now.Add(time.Duration(resetAfterSec) * time.Second).UTC()
		w.ResetsAt = t.Format(time.RFC3339)
		w.ResetInSec = resetAfterSec
	}
	return w
}

// ============================= CLAUDE =============================

func (m *Manager) readClaudeCLIToken() (string, bool) {
	if m.homeDir == "" {
		return "", false
	}
	credPath := filepath.Join(m.homeDir, ".claude", ".credentials.json")
	raw, err := os.ReadFile(credPath)
	if err != nil {
		return "", false
	}
	var doc map[string]any
	if err := json.Unmarshal(raw, &doc); err != nil {
		return "", false
	}
	if oauthObj, ok := doc["claudeAiOauth"].(map[string]any); ok {
		if tok, _ := oauthObj["accessToken"].(string); strings.TrimSpace(tok) != "" {
			return strings.TrimSpace(tok), true
		}
	}
	for _, k := range []string{"accessToken", "access_token"} {
		if tok, _ := doc[k].(string); strings.TrimSpace(tok) != "" {
			return strings.TrimSpace(tok), true
		}
	}
	return "", false
}

func (m *Manager) fetchClaude(ctx context.Context, env map[string]string) ProviderQuota {
	now := m.nowFn()
	cliToken, hasAuto := m.readClaudeCLIToken()
	sessionKey := env[EnvClaudeSessionKey]
	orgID := env[EnvClaudeOrgID]
	hasManual := sessionKey != ""

	base := ProviderQuota{
		Provider:     "claude",
		Name:         "Claude",
		Status:       "unconfigured",
		Source:       "none",
		SourceLabel:  "未配置",
		UpdatedAt:    now.UTC().Format(time.RFC3339),
		ManualSet:    hasManual,
		AutoDetected: hasAuto,
		WebURL:       httpsScheme + claudeWebHost + "/settings/usage",
	}
	if hasAuto {
		base.AutoDetectNote = "已检测到本机 ~/.claude/.credentials.json"
	}

	var firstErr error
	if hasAuto {
		q, err := m.fetchClaudeOAuth(ctx, cliToken, base, now)
		if err == nil {
			return q
		}
		firstErr = err
	}

	if hasManual {
		q, err := m.fetchClaudeWeb(ctx, sessionKey, orgID, base, now)
		if err == nil {
			return q
		}
		if firstErr == nil {
			firstErr = err
		} else {
			firstErr = fmt.Errorf("%v；手动凭据也失败: %v", firstErr, err)
		}
	}

	if !hasAuto && !hasManual {
		base.Hint = "登录本机 Claude Code CLI 自动读取，或在「配置凭据」填入 claude.ai 的 sessionKey"
		return base
	}

	base.Status = "error"
	if hasManual {
		base.Source = "manual_cookie"
		base.SourceLabel = "手动凭据 (claude.ai)"
	} else {
		base.Source = "auto_cli"
		base.SourceLabel = "自动探测 (Claude CLI)"
	}
	base.Error = firstErr.Error()
	base.Hint = "请确认 Claude 登录未过期，或点击「配置凭据」更新 sessionKey"
	return base
}

func (m *Manager) fetchClaudeOAuth(ctx context.Context, token string, base ProviderQuota, now time.Time) (ProviderQuota, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, m.endpoints.ClaudeOAuthUsage, nil)
	if err != nil {
		return base, err
	}
	req.Header.Set("Authorization", "Bearer "+token)
	req.Header.Set("anthropic-beta", "oauth-2025-04-20")
	req.Header.Set("Accept", "application/json")
	req.Header.Set("User-Agent", "claude-code/2.1.0")

	body, status, err := m.doRequest(req)
	if err != nil {
		return base, fmt.Errorf("网络请求失败: %w", err)
	}
	if status == http.StatusUnauthorized || status == http.StatusForbidden {
		return base, fmt.Errorf("Claude OAuth 令牌已失效 (HTTP %d)", status)
	}
	if status < 200 || status >= 300 {
		return base, fmt.Errorf("Claude OAuth 接口异常 (HTTP %d)", status)
	}
	return parseClaudeUsageJSON(body, base, "auto_cli", "自动探测 (Claude CLI)", now)
}

func (m *Manager) fetchClaudeWeb(ctx context.Context, sessionKey string, orgID string, base ProviderQuota, now time.Time) (ProviderQuota, error) {
	cookieHeader := sessionKey
	if !strings.Contains(cookieHeader, "=") {
		cookieHeader = "sessionKey=" + cookieHeader
	}
	webBase := strings.TrimRight(m.endpoints.ClaudeWebBase, "/")

	resolvedOrg := strings.TrimSpace(orgID)
	if resolvedOrg == "" {
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, webBase+"/api/organizations", nil)
		if err != nil {
			return base, err
		}
		req.Header.Set("Cookie", cookieHeader)
		req.Header.Set("Accept", "application/json")
		req.Header.Set("User-Agent", browserUA)
		body, status, err := m.doRequest(req)
		if err != nil {
			return base, fmt.Errorf("获取 Claude 组织列表失败: %w", err)
		}
		if status == http.StatusUnauthorized || status == http.StatusForbidden {
			return base, fmt.Errorf("sessionKey 无效或被 Cloudflare 拦截 (HTTP %d)", status)
		}
		if status < 200 || status >= 300 {
			return base, fmt.Errorf("获取 Claude 组织异常 (HTTP %d)", status)
		}
		var orgs []struct {
			UUID         string   `json:"uuid"`
			Capabilities []string `json:"capabilities"`
		}
		if err := json.Unmarshal(body, &orgs); err != nil || len(orgs) == 0 {
			return base, fmt.Errorf("解析 Claude 组织信息失败，请手动补充 Org ID")
		}
		resolvedOrg = orgs[0].UUID
		for _, o := range orgs {
			for _, c := range o.Capabilities {
				if c == "chat" {
					resolvedOrg = o.UUID
					break
				}
			}
		}
	}

	req, err := http.NewRequestWithContext(ctx, http.MethodGet, webBase+"/api/organizations/"+url.PathEscape(resolvedOrg)+"/usage", nil)
	if err != nil {
		return base, err
	}
	req.Header.Set("Cookie", cookieHeader)
	req.Header.Set("Accept", "application/json")
	req.Header.Set("User-Agent", browserUA)

	body, status, err := m.doRequest(req)
	if err != nil {
		return base, fmt.Errorf("请求 Claude 额度接口失败: %w", err)
	}
	if status == http.StatusUnauthorized || status == http.StatusForbidden {
		return base, fmt.Errorf("Claude sessionKey 已过期或无权限 (HTTP %d)", status)
	}
	if status < 200 || status >= 300 {
		return base, fmt.Errorf("Claude 额度接口异常 (HTTP %d)", status)
	}
	return parseClaudeUsageJSON(body, base, "manual_cookie", "手动凭据 (claude.ai)", now)
}

func formatWindowDuration(sec int64) string {
	if sec <= 0 {
		return ""
	}
	if sec >= 28*86400 && sec <= 31*86400 {
		return "30 天"
	}
	if sec >= 48*3600 || (sec >= 86400 && sec%86400 == 0 && sec > 86400) {
		days := int64(math.Round(float64(sec) / 86400.0))
		if days >= 1 {
			return fmt.Sprintf("%d 天", days)
		}
	}
	if sec >= 3600 {
		hrs := int64(math.Round(float64(sec) / 3600.0))
		if hrs >= 1 {
			return fmt.Sprintf("%d 小时", hrs)
		}
	}
	mins := int64(math.Round(float64(sec) / 60.0))
	if mins >= 1 {
		return fmt.Sprintf("%d 分钟", mins)
	}
	return fmt.Sprintf("%d 秒", sec)
}

func appendWindow(list []QuotaWindow, w *QuotaWindow) []QuotaWindow {
	if w != nil && w.Available {
		return append(list, *w)
	}
	return list
}

func parseClaudeUsageJSON(body []byte, base ProviderQuota, source, sourceLabel string, now time.Time) (ProviderQuota, error) {
	type bucket struct {
		Utilization *float64 `json:"utilization"`
		ResetsAt    string   `json:"resets_at"`
	}
	var resp struct {
		FiveHour       *bucket `json:"five_hour"`
		SevenDay       *bucket `json:"seven_day"`
		SevenDaySonnet *bucket `json:"seven_day_sonnet"`
		SevenDayOpus   *bucket `json:"seven_day_opus"`
		ExtraUsage     *struct {
			IsEnabled   bool     `json:"is_enabled"`
			Utilization *float64 `json:"utilization"`
			ResetsAt    string   `json:"resets_at"`
		} `json:"extra_usage"`
		Plan string `json:"plan"`
	}
	if err := json.Unmarshal(body, &resp); err != nil {
		return base, fmt.Errorf("解析 Claude 额度 JSON 失败: %w", err)
	}

	out := base
	out.Status = "ok"
	out.Source = source
	out.SourceLabel = sourceLabel
	out.Plan = resp.Plan

	if resp.FiveHour != nil && resp.FiveHour.Utilization != nil {
		out.FiveHour = makeWindowFromTime("5 小时额度", *resp.FiveHour.Utilization, resp.FiveHour.ResetsAt, now)
		out.Windows = appendWindow(out.Windows, out.FiveHour)
	}
	if resp.SevenDay != nil && resp.SevenDay.Utilization != nil {
		out.Weekly = makeWindowFromTime("7 天周限额度", *resp.SevenDay.Utilization, resp.SevenDay.ResetsAt, now)
		out.Windows = appendWindow(out.Windows, out.Weekly)
	}
	if resp.ExtraUsage != nil && resp.ExtraUsage.IsEnabled && resp.ExtraUsage.Utilization != nil {
		ew := makeWindowFromTime("额外用量额度", *resp.ExtraUsage.Utilization, resp.ExtraUsage.ResetsAt, now)
		out.Windows = appendWindow(out.Windows, ew)
	}

	var extras []string
	if resp.SevenDaySonnet != nil && resp.SevenDaySonnet.Utilization != nil {
		if len(out.Windows) == 0 {
			sw := makeWindowFromTime("Sonnet 7 天额度", *resp.SevenDaySonnet.Utilization, resp.SevenDaySonnet.ResetsAt, now)
			out.Windows = appendWindow(out.Windows, sw)
		} else {
			extras = append(extras, fmt.Sprintf("Sonnet 周限 %.0f%%", clampPercent(*resp.SevenDaySonnet.Utilization)))
		}
	}
	if resp.SevenDayOpus != nil && resp.SevenDayOpus.Utilization != nil {
		if len(out.Windows) == 0 {
			ow := makeWindowFromTime("Opus 7 天额度", *resp.SevenDayOpus.Utilization, resp.SevenDayOpus.ResetsAt, now)
			out.Windows = appendWindow(out.Windows, ow)
		} else {
			extras = append(extras, fmt.Sprintf("Opus 周限 %.0f%%", clampPercent(*resp.SevenDayOpus.Utilization)))
		}
	}
	if len(out.Windows) == 0 {
		return base, fmt.Errorf("Claude 返回中未包含可用额度窗口字段")
	}
	out.ExtraLabel = strings.Join(extras, " · ")
	return out, nil
}

// ============================= CHATGPT / CODEX =============================

func (m *Manager) readCodexCLIToken() (token string, accountID string, ok bool) {
	if m.homeDir == "" {
		return "", "", false
	}
	authPath := filepath.Join(m.homeDir, ".codex", "auth.json")
	raw, err := os.ReadFile(authPath)
	if err != nil {
		return "", "", false
	}
	var doc map[string]any
	if err := json.Unmarshal(raw, &doc); err != nil {
		return "", "", false
	}
	if tokens, okMap := doc["tokens"].(map[string]any); okMap {
		tok, _ := tokens["access_token"].(string)
		acc, _ := tokens["account_id"].(string)
		if strings.TrimSpace(tok) != "" {
			return strings.TrimSpace(tok), strings.TrimSpace(acc), true
		}
	}
	for _, k := range []string{"access_token", "accessToken"} {
		if tok, _ := doc[k].(string); strings.TrimSpace(tok) != "" {
			acc, _ := doc["account_id"].(string)
			return strings.TrimSpace(tok), strings.TrimSpace(acc), true
		}
	}
	return "", "", false
}

func normalizeChatGPTManualInput(raw string) (accessToken string, cookieHeader string) {
	s := strings.TrimSpace(raw)
	if s == "" {
		return "", ""
	}
	if strings.HasPrefix(s, "{") {
		var sess struct {
			AccessToken string `json:"accessToken"`
		}
		if err := json.Unmarshal([]byte(s), &sess); err == nil && strings.TrimSpace(sess.AccessToken) != "" {
			return strings.TrimSpace(sess.AccessToken), ""
		}
	}
	if strings.HasPrefix(strings.ToLower(s), "bearer ") {
		return strings.TrimSpace(s[7:]), ""
	}
	if strings.Contains(s, "session-token=") || strings.Contains(s, ";") {
		return "", s
	}
	return s, ""
}

func (m *Manager) fetchChatGPT(ctx context.Context, env map[string]string) ProviderQuota {
	now := m.nowFn()
	cliToken, cliAccID, hasAuto := m.readCodexCLIToken()
	manualRaw := env[EnvChatGPTToken]
	manualAccID := env[EnvChatGPTAccountID]
	hasManual := manualRaw != ""

	base := ProviderQuota{
		Provider:     "chatgpt",
		Name:         "ChatGPT / Codex",
		Status:       "unconfigured",
		Source:       "none",
		SourceLabel:  "未配置",
		UpdatedAt:    now.UTC().Format(time.RFC3339),
		ManualSet:    hasManual,
		AutoDetected: hasAuto,
		WebURL:       httpsScheme + chatgptHost + "/codex/settings/usage",
	}
	if hasAuto {
		base.AutoDetectNote = "已检测到本机 ~/.codex/auth.json"
	}

	var firstErr error
	if hasAuto {
		q, err := m.fetchChatGPTUsage(ctx, cliToken, cliAccID, base, "auto_cli", "自动探测 (Codex CLI)", now)
		if err == nil {
			return q
		}
		firstErr = err
	}

	if hasManual {
		tok, cookie := normalizeChatGPTManualInput(manualRaw)
		src := "manual_token"
		srcLabel := "手动凭据 (Access Token)"
		var err error
		if tok == "" && cookie != "" {
			src = "manual_cookie"
			srcLabel = "手动凭据 (chatgpt.com Cookie)"
			tok, err = m.exchangeChatGPTCookieForToken(ctx, cookie)
		}
		if err == nil && tok != "" {
			var q ProviderQuota
			q, err = m.fetchChatGPTUsage(ctx, tok, manualAccID, base, src, srcLabel, now)
			if err == nil {
				return q
			}
		}
		if err != nil {
			if firstErr == nil {
				firstErr = err
			} else {
				firstErr = fmt.Errorf("%v；手动凭据也失败: %v", firstErr, err)
			}
		}
	}

	if !hasAuto && !hasManual {
		base.Hint = "登录本机 Codex CLI 自动读取，或在「配置凭据」粘贴 chatgpt.com/api/auth/session 里的 accessToken"
		return base
	}

	base.Status = "error"
	if hasManual {
		base.Source = "manual_token"
		base.SourceLabel = "手动凭据 (ChatGPT)"
	} else {
		base.Source = "auto_cli"
		base.SourceLabel = "自动探测 (Codex CLI)"
	}
	base.Error = firstErr.Error()
	base.Hint = "请重新登录 Codex CLI，或在「配置凭据」更新 ChatGPT accessToken"
	return base
}

func (m *Manager) exchangeChatGPTCookieForToken(ctx context.Context, cookie string) (string, error) {
	u := strings.TrimRight(m.endpoints.ChatGPTBase, "/") + "/api/auth/session"
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, u, nil)
	if err != nil {
		return "", err
	}
	req.Header.Set("Cookie", cookie)
	req.Header.Set("Accept", "application/json")
	req.Header.Set("User-Agent", browserUA)

	body, status, err := m.doRequest(req)
	if err != nil {
		return "", fmt.Errorf("通过 Cookie 获取 ChatGPT Session 失败: %w", err)
	}
	if status < 200 || status >= 300 {
		return "", fmt.Errorf("ChatGPT Session 接口异常 (HTTP %d)", status)
	}
	var sess struct {
		AccessToken string `json:"accessToken"`
	}
	if err := json.Unmarshal(body, &sess); err != nil || strings.TrimSpace(sess.AccessToken) == "" {
		return "", fmt.Errorf("ChatGPT Cookie 已失效，未能获取 accessToken")
	}
	return strings.TrimSpace(sess.AccessToken), nil
}

func (m *Manager) fetchChatGPTUsage(
	ctx context.Context,
	accessToken string,
	accountID string,
	base ProviderQuota,
	source string,
	sourceLabel string,
	now time.Time,
) (ProviderQuota, error) {
	u := strings.TrimRight(m.endpoints.ChatGPTBase, "/") + "/backend-api/wham/usage"
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, u, nil)
	if err != nil {
		return base, err
	}
	req.Header.Set("Authorization", "Bearer "+accessToken)
	req.Header.Set("Accept", "application/json")
	req.Header.Set("User-Agent", browserUA)
	if strings.TrimSpace(accountID) != "" {
		req.Header.Set("ChatGPT-Account-Id", strings.TrimSpace(accountID))
	}

	body, status, err := m.doRequest(req)
	if err != nil {
		return base, fmt.Errorf("请求 ChatGPT 额度接口失败: %w", err)
	}
	if status == http.StatusUnauthorized || status == http.StatusForbidden {
		return base, fmt.Errorf("ChatGPT 凭据已过期或无权限 (HTTP %d)", status)
	}
	if status < 200 || status >= 300 {
		return base, fmt.Errorf("ChatGPT 额度接口异常 (HTTP %d)", status)
	}

	type winDTO struct {
		UsedPercent        *float64 `json:"used_percent"`
		LimitWindowSeconds int64    `json:"limit_window_seconds"`
		ResetAfterSeconds  int64    `json:"reset_after_seconds"`
		ResetAt            int64    `json:"reset_at"`
	}
	type rateLimitBlock struct {
		Allowed         *bool   `json:"allowed"`
		LimitReached    bool    `json:"limit_reached"`
		PrimaryWindow   *winDTO `json:"primary_window"`
		SecondaryWindow *winDTO `json:"secondary_window"`
	}
	var resp struct {
		PlanType             string          `json:"plan_type"`
		RateLimit            *rateLimitBlock `json:"rate_limit"`
		CodeReviewRateLimit  *rateLimitBlock `json:"code_review_rate_limit"`
		AdditionalRateLimits []struct {
			LimitName      string          `json:"limit_name"`
			MeteredFeature string          `json:"metered_feature"`
			RateLimit      *rateLimitBlock `json:"rate_limit"`
		} `json:"additional_rate_limits"`
		Credits *struct {
			HasCredits bool   `json:"has_credits"`
			Unlimited  bool   `json:"unlimited"`
			Balance    string `json:"balance"`
		} `json:"credits"`
		RateLimitResetCredits *struct {
			AvailableCount           int `json:"available_count"`
			ApplicableAvailableCount int `json:"applicable_available_count"`
		} `json:"rate_limit_reset_credits"`
	}
	if err := json.Unmarshal(body, &resp); err != nil {
		return base, fmt.Errorf("解析 ChatGPT 额度 JSON 失败: %w", err)
	}

	buildWindow := func(prefix string, fallbackLabel string, w *winDTO) *QuotaWindow {
		if w == nil || w.UsedPercent == nil {
			return nil
		}
		dur := formatWindowDuration(w.LimitWindowSeconds)
		label := fallbackLabel
		if dur != "" {
			if prefix != "" {
				label = fmt.Sprintf("%s %s额度", prefix, dur)
			} else {
				label = fmt.Sprintf("%s额度", dur)
			}
		} else if prefix != "" && fallbackLabel != "" {
			label = fmt.Sprintf("%s %s", prefix, fallbackLabel)
		}
		return makeWindowFromUnix(label, *w.UsedPercent, w.ResetAt, w.ResetAfterSeconds, now)
	}

	out := base
	out.Status = "ok"
	out.Source = source
	out.SourceLabel = sourceLabel
	out.ScopeLabel = "Codex 独立额度池（与 ChatGPT 网页对话不共享）"
	if resp.PlanType != "" {
		out.Plan = strings.ToUpper(resp.PlanType[:1]) + resp.PlanType[1:]
	}

	if resp.RateLimit != nil {
		if pw := buildWindow("Codex", "主窗口额度", resp.RateLimit.PrimaryWindow); pw != nil {
			out.FiveHour = pw
			out.Windows = appendWindow(out.Windows, pw)
		}
		if sw := buildWindow("Codex", "长周期额度", resp.RateLimit.SecondaryWindow); sw != nil {
			out.Weekly = sw
			out.Windows = appendWindow(out.Windows, sw)
		}
	}

	if resp.CodeReviewRateLimit != nil {
		if cw := buildWindow("代码审查", "额度", resp.CodeReviewRateLimit.PrimaryWindow); cw != nil {
			out.Windows = appendWindow(out.Windows, cw)
		}
		if cw2 := buildWindow("代码审查", "周期额度", resp.CodeReviewRateLimit.SecondaryWindow); cw2 != nil {
			out.Windows = appendWindow(out.Windows, cw2)
		}
	}

	for _, extraRL := range resp.AdditionalRateLimits {
		if extraRL.RateLimit == nil {
			continue
		}
		name := strings.TrimSpace(extraRL.LimitName)
		if name == "" {
			name = strings.TrimSpace(extraRL.MeteredFeature)
		}
		if name == "" {
			name = "附加模型"
		}
		if ew := buildWindow(name, "额度", extraRL.RateLimit.PrimaryWindow); ew != nil {
			out.Windows = appendWindow(out.Windows, ew)
		}
		if ew2 := buildWindow(name, "周期额度", extraRL.RateLimit.SecondaryWindow); ew2 != nil {
			out.Windows = appendWindow(out.Windows, ew2)
		}
	}

	if len(out.Windows) == 0 {
		return base, fmt.Errorf("ChatGPT / Codex 返回中未包含可用额度窗口信息")
	}

	var extras []string
	if resp.RateLimit != nil && (resp.RateLimit.LimitReached || (resp.RateLimit.Allowed != nil && !*resp.RateLimit.Allowed)) {
		extras = append(extras, "当前已触发限流")
	}
	if resp.Credits != nil {
		if resp.Credits.Unlimited {
			extras = append(extras, "额外额度无上限")
		} else if resp.Credits.HasCredits && strings.TrimSpace(resp.Credits.Balance) != "" {
			extras = append(extras, fmt.Sprintf("额外余额: %s", strings.TrimSpace(resp.Credits.Balance)))
		}
	}
	if resp.RateLimitResetCredits != nil && resp.RateLimitResetCredits.AvailableCount > 0 {
		extras = append(extras, fmt.Sprintf("可用重置券: %d", resp.RateLimitResetCredits.AvailableCount))
	}
	out.ExtraLabel = strings.Join(extras, " · ")
	return out, nil
}

// ============================= GEMINI =============================

func (m *Manager) readGeminiCLIToken() (string, bool) {
	if m.homeDir == "" {
		return "", false
	}
	credPath := filepath.Join(m.homeDir, ".gemini", "oauth_creds.json")
	raw, err := os.ReadFile(credPath)
	if err != nil {
		return "", false
	}
	var doc struct {
		AccessToken string `json:"access_token"`
	}
	if err := json.Unmarshal(raw, &doc); err != nil {
		return "", false
	}
	if strings.TrimSpace(doc.AccessToken) == "" {
		return "", false
	}
	return strings.TrimSpace(doc.AccessToken), true
}

var (
	reSNlM0e     = regexp.MustCompile(`"SNlM0e"\s*:\s*"([^"]+)"`)
	reGeminiBL   = regexp.MustCompile(`"cfb2h"\s*:\s*"([^"]+)"`)
	reJSONNumber = regexp.MustCompile(`^-?\d+(\.\d+)?$`)
	rePoolPct    = regexp.MustCompile(`"percentageUsed"\s*:\s*([0-9.]+)`)
	rePoolReset  = regexp.MustCompile(`"windowRefreshesAt"\s*:\s*"([^"]+)"`)
	rePoolResetN = regexp.MustCompile(`"windowRefreshesAt"\s*:\s*(\d{10,13})`)
)

func (m *Manager) fetchGemini(ctx context.Context, env map[string]string) ProviderQuota {
	now := m.nowFn()
	cookieRaw := env[EnvGeminiCookie]
	hasManual := cookieRaw != ""
	cliToken, hasAuto := m.readGeminiCLIToken()

	base := ProviderQuota{
		Provider:     "gemini",
		Name:         "Gemini",
		Status:       "unconfigured",
		Source:       "none",
		SourceLabel:  "未配置",
		UpdatedAt:    now.UTC().Format(time.RFC3339),
		ManualSet:    hasManual,
		AutoDetected: hasAuto,
		WebURL:       httpsScheme + geminiWebHost + "/usage",
	}
	if hasAuto {
		base.AutoDetectNote = "已检测到本机 ~/.gemini/oauth_creds.json"
	}

	var firstErr error
	if hasManual {
		q, err := m.fetchGeminiWeb(ctx, cookieRaw, base, now)
		if err == nil {
			return q
		}
		firstErr = err
	}

	if hasAuto {
		q, err := m.fetchGeminiCLIQuota(ctx, cliToken, base, now)
		if err == nil {
			if firstErr != nil {
				q.Hint = fmt.Sprintf("网页 Cookie 暂不可用（%v），当前展示 Gemini CLI OAuth 额度", firstErr)
			} else {
				q.Hint = "如需查看 Gemini 网页端精确 5h / 周限额度，可在「配置凭据」粘贴 gemini.google.com 的 Cookie"
			}
			return q
		}
		if firstErr == nil {
			firstErr = err
		} else {
			firstErr = fmt.Errorf("%v；Gemini CLI 也失败: %v", firstErr, err)
		}
	}

	if !hasManual && !hasAuto {
		base.Hint = "在「配置凭据」粘贴 gemini.google.com 的 Cookie 读取网页端 5h / 周限额度，或登录 Gemini CLI 自动探测"
		return base
	}

	base.Status = "error"
	if hasManual {
		base.Source = "manual_cookie"
		base.SourceLabel = "网页端 (gemini.google.com)"
	} else {
		base.Source = "auto_cli"
		base.SourceLabel = "自动探测 (Gemini CLI)"
	}
	base.Error = firstErr.Error()
	base.Hint = "请点击右下角「网页获取」在默认浏览器复制最新 Cookie 或 Copy as cURL 更新"
	return base
}

func mergeCookieHeaderWithSetCookies(existingHeader string, setCookies []*http.Cookie) (string, bool) {
	if len(setCookies) == 0 {
		return existingHeader, false
	}
	var order []string
	kv := make(map[string]string)
	for _, part := range strings.Split(existingHeader, ";") {
		p := strings.TrimSpace(part)
		if p == "" {
			continue
		}
		eq := strings.IndexByte(p, '=')
		if eq <= 0 {
			continue
		}
		k := strings.TrimSpace(p[:eq])
		v := strings.TrimSpace(p[eq+1:])
		if _, exists := kv[k]; !exists {
			order = append(order, k)
		}
		kv[k] = v
	}

	changed := false
	for _, c := range setCookies {
		if c == nil || strings.TrimSpace(c.Name) == "" || strings.TrimSpace(c.Value) == "" {
			continue
		}
		if c.MaxAge < 0 {
			continue
		}
		if oldVal, exists := kv[c.Name]; !exists || oldVal != c.Value {
			if !exists {
				order = append(order, c.Name)
			}
			kv[c.Name] = c.Value
			changed = true
		}
	}
	if !changed {
		return existingHeader, false
	}

	var out []string
	for _, k := range order {
		if v := kv[k]; v != "" {
			out = append(out, k+"="+v)
		}
	}
	return strings.Join(out, "; "), true
}

func (m *Manager) persistRotatedGeminiCookie(newHeader string) {
	if m.envPath == "" || strings.TrimSpace(newHeader) == "" {
		return
	}
	_ = os.Setenv(EnvGeminiCookie, newHeader)
	_ = configstore.UpsertDotEnv(m.envPath, map[string]string{
		EnvGeminiCookie: newHeader,
	})
}

func (m *Manager) rotateGeminiGoogleCookies(ctx context.Context, cookieHeader string) (string, bool) {
	reqCtx, cancel := context.WithTimeout(ctx, 6*time.Second)
	defer cancel()
	req, err := http.NewRequestWithContext(
		reqCtx,
		http.MethodPost,
		"https://accounts.google.com/RotateCookies",
		strings.NewReader(`[000,"-0000000000000000000"]`),
	)
	if err != nil {
		return cookieHeader, false
	}
	req.Header.Set("Cookie", cookieHeader)
	req.Header.Set("User-Agent", browserUA)
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Origin", "https://gemini.google.com")
	req.Header.Set("Referer", "https://gemini.google.com/")

	resp, err := m.client.Do(req)
	if err != nil {
		return cookieHeader, false
	}
	defer resp.Body.Close()
	_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, 64*1024))
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return cookieHeader, false
	}
	return mergeCookieHeaderWithSetCookies(cookieHeader, resp.Cookies())
}

func (m *Manager) fetchGeminiWeb(ctx context.Context, cookieRaw string, base ProviderQuota, now time.Time) (ProviderQuota, error) {
	cookieHeader := strings.TrimSpace(cookieRaw)
	if !strings.Contains(cookieHeader, "=") {
		cookieHeader = "__Secure-1PSID=" + cookieHeader
	}
	cookieDirty := false
	webBase := strings.TrimRight(m.endpoints.GeminiWebBase, "/")

	fetchPage := func(path string) (string, string, error) {
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, webBase+path, nil)
		if err != nil {
			return "", "", err
		}
		req.Header.Set("Cookie", cookieHeader)
		req.Header.Set("User-Agent", browserUA)
		req.Header.Set("Accept", "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8")
		req.Header.Set("Accept-Language", "en-US,en;q=0.9")

		resp, err := m.client.Do(req)
		if err != nil {
			return "", "", err
		}
		defer resp.Body.Close()
		if updated, ok := mergeCookieHeaderWithSetCookies(cookieHeader, resp.Cookies()); ok {
			cookieHeader = updated
			cookieDirty = true
		}
		finalURL := ""
		if resp.Request != nil && resp.Request.URL != nil {
			finalURL = resp.Request.URL.String()
		}
		b, err := io.ReadAll(io.LimitReader(resp.Body, 4*1024*1024))
		if err != nil {
			return "", finalURL, err
		}
		if resp.StatusCode == http.StatusUnauthorized || resp.StatusCode == http.StatusForbidden {
			return "", finalURL, fmt.Errorf("Gemini Cookie 无效或无权限 (HTTP %d)", resp.StatusCode)
		}
		return string(b), finalURL, nil
	}

	htmlBody, finalURL, err := fetchPage("/usage")
	if err != nil {
		return base, fmt.Errorf("访问 gemini.google.com/usage 失败: %w", err)
	}
	if strings.Contains(finalURL, "accounts.google.com") {
		return base, fmt.Errorf("Gemini 网页登录态已过期，请点击右下角「网页获取」重新复制最新 Cookie / cURL 更新")
	}

	if fiveH, weekly, plan, ok := parseGeminiUsageFromHTML(htmlBody, now); ok {
		if cookieDirty {
			m.persistRotatedGeminiCookie(cookieHeader)
		}
		out := base
		out.Status = "ok"
		out.Source = "manual_cookie"
		out.SourceLabel = "网页端 (gemini.google.com)"
		out.Plan = plan
		out.FiveHour = fiveH
		out.Weekly = weekly
		out.Windows = appendWindow(out.Windows, fiveH)
		out.Windows = appendWindow(out.Windows, weekly)
		return out, nil
	}

	snlm0e := extractRegexGroup1(reSNlM0e, htmlBody)
	bl := extractRegexGroup1(reGeminiBL, htmlBody)
	if snlm0e == "" {
		appHTML, appURL, appErr := fetchPage("/app")
		if appErr == nil && !strings.Contains(appURL, "accounts.google.com") {
			snlm0e = extractRegexGroup1(reSNlM0e, appHTML)
			if bl == "" {
				bl = extractRegexGroup1(reGeminiBL, appHTML)
			}
		}
	}
	if snlm0e == "" {
		hasPSID := strings.Contains(cookieHeader, "__Secure-1PSID=")
		hasPSIDTS := strings.Contains(cookieHeader, "__Secure-1PSIDTS=")
		if hasPSID && hasPSIDTS {
			return base, fmt.Errorf("Gemini 网页登录态已过期，请点击右下角「网页获取」重新复制最新 Cookie / cURL 更新")
		}
		return base, fmt.Errorf("未能从 Gemini 页面提取会话令牌，请确认复制的 Cookie 包含 __Secure-1PSID 与 __Secure-1PSIDTS")
	}

	params := url.Values{}
	params.Set("rpcids", "jSf9Qc")
	params.Set("source-path", "/usage")
	params.Set("hl", "en")
	params.Set("rt", "c")
	if bl != "" {
		params.Set("bl", bl)
	}
	rpcURL := webBase + "/_/BardChatUi/data/batchexecute?" + params.Encode()

	form := url.Values{}
	form.Set("f.req", `[[["jSf9Qc","[]",null,"generic"]]]`)
	form.Set("at", snlm0e)

	req, err := http.NewRequestWithContext(ctx, http.MethodPost, rpcURL, strings.NewReader(form.Encode()))
	if err != nil {
		return base, err
	}
	req.Header.Set("Cookie", cookieHeader)
	req.Header.Set("User-Agent", browserUA)
	req.Header.Set("Content-Type", "application/x-www-form-urlencoded;charset=UTF-8")
	req.Header.Set("Origin", webBase)
	req.Header.Set("Referer", webBase+"/usage")
	req.Header.Set("X-Same-Domain", "1")

	resp, err := m.client.Do(req)
	if err != nil {
		return base, fmt.Errorf("请求 Gemini 用量 RPC 失败: %w", err)
	}
	defer resp.Body.Close()
	if updated, ok := mergeCookieHeaderWithSetCookies(cookieHeader, resp.Cookies()); ok {
		cookieHeader = updated
		cookieDirty = true
	}
	body, err := io.ReadAll(io.LimitReader(resp.Body, 2*1024*1024))
	if err != nil {
		return base, fmt.Errorf("读取 Gemini 用量响应失败: %w", err)
	}
	status := resp.StatusCode
	if status == http.StatusUnauthorized || status == http.StatusForbidden {
		return base, fmt.Errorf("Gemini 用量接口鉴权失败 (HTTP %d)", status)
	}
	if status < 200 || status >= 300 {
		return base, fmt.Errorf("Gemini 用量接口异常 (HTTP %d)", status)
	}

	fiveH, weekly, plan, err := parseGeminiBatchExecuteResponse(body, now)
	if err != nil {
		return base, err
	}
	if strings.EqualFold(webBase, httpsScheme+geminiWebHost) {
		if rotated, ok := m.rotateGeminiGoogleCookies(ctx, cookieHeader); ok {
			cookieHeader = rotated
			cookieDirty = true
		}
	}
	if cookieDirty {
		m.persistRotatedGeminiCookie(cookieHeader)
	}
	out := base
	out.Status = "ok"
	out.Source = "manual_cookie"
	out.SourceLabel = "网页端 (gemini.google.com)"
	out.Plan = plan
	out.FiveHour = fiveH
	out.Weekly = weekly
	out.Windows = appendWindow(out.Windows, fiveH)
	out.Windows = appendWindow(out.Windows, weekly)
	return out, nil
}

func extractRegexGroup1(re *regexp.Regexp, text string) string {
	m := re.FindStringSubmatch(text)
	if len(m) >= 2 {
		return strings.TrimSpace(m[1])
	}
	return ""
}

func parseGeminiUsageFromHTML(htmlBody string, now time.Time) (*QuotaWindow, *QuotaWindow, string, bool) {
	if !strings.Contains(htmlBody, "GXU_FIVE_HOURLY") && !strings.Contains(htmlBody, "GXU_WEEKLY") {
		return nil, nil, "", false
	}
	extractPool := func(marker, label string) *QuotaWindow {
		idx := strings.Index(htmlBody, marker)
		if idx < 0 {
			return nil
		}
		end := idx + 600
		if end > len(htmlBody) {
			end = len(htmlBody)
		}
		seg := htmlBody[idx:end]
		m := rePoolPct.FindStringSubmatch(seg)
		if len(m) < 2 {
			return nil
		}
		rawVal, err := strconv.ParseFloat(m[1], 64)
		if err != nil {
			return nil
		}
		pct := normalizeGeminiPercent(rawVal)
		if rs := extractRegexGroup1(rePoolReset, seg); rs != "" {
			return makeWindowFromTime(label, pct, rs, now)
		}
		if rn := extractRegexGroup1(rePoolResetN, seg); rn != "" {
			if ts, err := strconv.ParseInt(rn, 10, 64); err == nil {
				return makeWindowFromUnix(label, pct, ts, 0, now)
			}
		}
		return &QuotaWindow{Label: label, UsedPercent: clampPercent(pct), Available: true}
	}

	fiveH := extractPool("GXU_FIVE_HOURLY", "5 小时额度")
	weekly := extractPool("GXU_WEEKLY", "7 天周限额度")
	if fiveH == nil && weekly == nil {
		return nil, nil, "", false
	}
	plan := detectGeminiPlan(htmlBody)
	return fiveH, weekly, plan, true
}

func normalizeGeminiPercent(raw float64) float64 {
	if raw > 0 && raw <= 1.0 {
		return raw * 100.0
	}
	return raw
}

func detectGeminiPlan(text string) string {
	upper := strings.ToUpper(text)
	switch {
	case strings.Contains(upper, "ULTRA"):
		return "AI Ultra"
	case strings.Contains(upper, "AI_PRO") || strings.Contains(upper, "GOOGLE AI PRO") || strings.Contains(upper, `"PRO"`):
		return "AI Pro"
	case strings.Contains(upper, "AI_PLUS") || strings.Contains(upper, "GOOGLE AI PLUS"):
		return "AI Plus"
	default:
		return ""
	}
}

func parseGeminiBatchExecuteResponse(body []byte, now time.Time) (*QuotaWindow, *QuotaWindow, string, error) {
	text := strings.TrimSpace(string(body))
	text = strings.TrimPrefix(text, ")]}'")
	text = strings.TrimSpace(text)

	var innerPayloads []any
	var rawInnerStrings []string

	for _, line := range strings.Split(text, "\n") {
		l := strings.TrimSpace(line)
		if l == "" || reJSONNumber.MatchString(l) {
			continue
		}
		var outer []any
		if err := json.Unmarshal([]byte(l), &outer); err != nil {
			continue
		}
		for _, item := range outer {
			frame, ok := item.([]any)
			if !ok || len(frame) < 3 {
				continue
			}
			tag, _ := frame[0].(string)
			rpcID, _ := frame[1].(string)
			if tag == "wrb.fr" && rpcID == "jSf9Qc" {
				if innerStr, ok := frame[2].(string); ok && strings.TrimSpace(innerStr) != "" {
					rawInnerStrings = append(rawInnerStrings, innerStr)
					var parsed any
					if err := json.Unmarshal([]byte(innerStr), &parsed); err == nil {
						innerPayloads = append(innerPayloads, parsed)
					}
				}
			}
		}
	}

	if len(innerPayloads) == 0 {
		return nil, nil, "", fmt.Errorf("Gemini 用量 RPC 未返回有效额度数据（可能登录态失效或账号暂未开放用量面板）")
	}

	joinedRaw := strings.Join(rawInnerStrings, "\n")
	plan := detectGeminiPlan(joinedRaw)

	var fiveH, weekly *QuotaWindow
	walkGeminiObjects(innerPayloads, &fiveH, &weekly, now)
	if fiveH != nil || weekly != nil {
		return fiveH, weekly, plan, nil
	}

	walkGeminiArrays(innerPayloads, &fiveH, &weekly, now)
	if fiveH != nil || weekly != nil {
		if plan == "" {
			plan = detectGeminiTierFromPayloads(innerPayloads)
		}
		return fiveH, weekly, plan, nil
	}

	return nil, nil, "", fmt.Errorf("已收到 Gemini 响应但未能识别 5h/周限字段结构")
}

func detectGeminiTierFromPayloads(payloads []any) string {
	for _, p := range payloads {
		arr, ok := p.([]any)
		if !ok || len(arr) < 2 {
			continue
		}
		if tierF, okTier := arr[0].(float64); okTier {
			switch int(tierF) {
			case 3:
				return "AI Ultra"
			case 2:
				return "AI Pro"
			case 1:
				return "AI Plus"
			}
		}
	}
	return ""
}

func walkGeminiObjects(node any, fiveH **QuotaWindow, weekly **QuotaWindow, now time.Time) {
	switch v := node.(type) {
	case map[string]any:
		poolType := ""
		for _, k := range []string{"type", "poolType", "quotaType", "windowType", "id"} {
			if s, ok := v[k].(string); ok && s != "" {
				poolType = s
				break
			}
		}
		if strings.Contains(poolType, "FIVE_HOURLY") || strings.Contains(poolType, "WEEKLY") {
			if pct, ok := findFloatInMap(v, "percentageUsed", "usedPercent", "utilization"); ok {
				label := "5 小时额度"
				target := fiveH
				if strings.Contains(poolType, "WEEKLY") {
					label = "7 天周限额度"
					target = weekly
				}
				normPct := normalizeGeminiPercent(pct)
				if resetStr, ok := findStringInMap(v, "windowRefreshesAt", "resetsAt", "resetTime"); ok {
					*target = makeWindowFromTime(label, normPct, resetStr, now)
				} else if resetNum, ok := findIntInMap(v, "windowRefreshesAt", "resetAt", "resetTimestamp"); ok {
					*target = makeWindowFromUnix(label, normPct, resetNum, 0, now)
				} else {
					*target = &QuotaWindow{Label: label, UsedPercent: clampPercent(normPct), Available: true}
				}
			}
		}
		for _, child := range v {
			walkGeminiObjects(child, fiveH, weekly, now)
		}
	case []any:
		for _, child := range v {
			walkGeminiObjects(child, fiveH, weekly, now)
		}
	}
}

func walkGeminiArrays(node any, fiveH **QuotaWindow, weekly **QuotaWindow, now time.Time) {
	arr, ok := node.([]any)
	if !ok {
		return
	}
	// Format A (live Gemini jSf9Qc protobuf-JSON):
	// [remaining_units, used_fraction, window_type(1=5h,2=weekly), [[reset_unix_sec, nanos]], ..., total_units]
	if len(arr) >= 4 && len(arr) <= 10 {
		if codeF, okCode := arr[2].(float64); okCode && (codeF == 1 || codeF == 2) {
			if pct, okPct := extractNestedFloat(arr[1]); okPct && pct >= 0 && pct <= 100 {
				ts := extractNestedTimestamp(arr[3:])
				if ts > 1_700_000_000 {
					normPct := normalizeGeminiPercent(pct)
					if codeF == 1 && *fiveH == nil {
						*fiveH = makeWindowFromUnix("5 小时额度", normPct, ts, 0, now)
					} else if codeF == 2 && *weekly == nil {
						*weekly = makeWindowFromUnix("7 天周限额度", normPct, ts, 0, now)
					}
					return
				}
			}
		}
	}
	// Format B (compact positional fallback): [window_type(1|2), used_fraction, [reset_unix_sec, nanos]]
	if len(arr) >= 2 && len(arr) <= 8 {
		if codeF, okCode := arr[0].(float64); okCode && (codeF == 1 || codeF == 2) {
			if pct, okPct := extractNestedFloat(arr[1]); okPct && pct >= 0 && pct <= 100 {
				ts := extractNestedTimestamp(arr[1:])
				if ts > 1_700_000_000 {
					normPct := normalizeGeminiPercent(pct)
					if codeF == 1 && *fiveH == nil {
						*fiveH = makeWindowFromUnix("5 小时额度", normPct, ts, 0, now)
					} else if codeF == 2 && *weekly == nil {
						*weekly = makeWindowFromUnix("7 天周限额度", normPct, ts, 0, now)
					}
					return
				}
			}
		}
	}
	for _, child := range arr {
		walkGeminiArrays(child, fiveH, weekly, now)
	}
}

func extractNestedFloat(v any) (float64, bool) {
	switch x := v.(type) {
	case float64:
		return x, true
	case []any:
		for _, item := range x {
			if f, ok := item.(float64); ok && f >= 0 && f <= 100 {
				return f, true
			}
		}
	}
	return 0, false
}

func extractNestedTimestamp(items []any) int64 {
	for _, item := range items {
		switch x := item.(type) {
		case float64:
			iv := int64(x)
			if iv > 1_700_000_000 && iv < 4_000_000_000 {
				return iv
			}
			if iv > 1_700_000_000_000 && iv < 4_000_000_000_000 {
				return iv / 1000
			}
		case string:
			if t, err := parseFlexibleTime(x); err == nil {
				return t.Unix()
			}
		case []any:
			if ts := extractNestedTimestamp(x); ts > 0 {
				return ts
			}
		}
	}
	return 0
}

func findFloatInMap(m map[string]any, keys ...string) (float64, bool) {
	for _, k := range keys {
		if v, ok := m[k].(float64); ok {
			return v, true
		}
	}
	for _, child := range m {
		if sub, ok := child.(map[string]any); ok {
			if v, ok := findFloatInMap(sub, keys...); ok {
				return v, true
			}
		}
	}
	return 0, false
}

func findStringInMap(m map[string]any, keys ...string) (string, bool) {
	for _, k := range keys {
		if v, ok := m[k].(string); ok && strings.TrimSpace(v) != "" {
			return strings.TrimSpace(v), true
		}
	}
	for _, child := range m {
		if sub, ok := child.(map[string]any); ok {
			if v, ok := findStringInMap(sub, keys...); ok {
				return v, true
			}
		}
	}
	return "", false
}

func findIntInMap(m map[string]any, keys ...string) (int64, bool) {
	for _, k := range keys {
		if v, ok := m[k].(float64); ok && v > 1_000_000_000 {
			return int64(v), true
		}
	}
	for _, child := range m {
		if sub, ok := child.(map[string]any); ok {
			if v, ok := findIntInMap(sub, keys...); ok {
				return v, true
			}
		}
	}
	return 0, false
}

func (m *Manager) fetchGeminiCLIQuota(ctx context.Context, accessToken string, base ProviderQuota, now time.Time) (ProviderQuota, error) {
	endpoint := strings.TrimRight(m.endpoints.GeminiCloudCodeURL, "/") + "/v1internal:retrieveUserQuota"
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, endpoint, bytes.NewReader([]byte(`{}`)))
	if err != nil {
		return base, err
	}
	req.Header.Set("Authorization", "Bearer "+accessToken)
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "application/json")

	body, status, err := m.doRequest(req)
	if err != nil {
		return base, fmt.Errorf("请求 Gemini CLI 额度接口失败: %w", err)
	}
	if status == http.StatusUnauthorized || status == http.StatusForbidden {
		return base, fmt.Errorf("Gemini CLI OAuth 令牌已过期 (HTTP %d)，请重新运行 gemini 登录", status)
	}
	if status < 200 || status >= 300 {
		return base, fmt.Errorf("Gemini CLI 额度接口异常 (HTTP %d)", status)
	}

	var resp struct {
		Buckets []struct {
			ModelID           string   `json:"modelId"`
			RemainingFraction *float64 `json:"remainingFraction"`
			ResetTime         string   `json:"resetTime"`
		} `json:"buckets"`
	}
	if err := json.Unmarshal(body, &resp); err != nil {
		return base, fmt.Errorf("解析 Gemini CLI 额度响应失败: %w", err)
	}
	if len(resp.Buckets) == 0 {
		return base, fmt.Errorf("Gemini CLI 返回的额度桶为空")
	}

	type bucketInfo struct {
		modelID string
		rem     float64
		reset   string
	}
	var proBucket, flashBucket, otherBucket *bucketInfo
	pickTighter := func(cur **bucketInfo, modelID string, rem float64, reset string) {
		if *cur == nil || rem < (*cur).rem {
			*cur = &bucketInfo{modelID: modelID, rem: rem, reset: reset}
		}
	}
	for _, b := range resp.Buckets {
		if b.RemainingFraction == nil {
			continue
		}
		lower := strings.ToLower(b.ModelID)
		switch {
		case strings.Contains(lower, "pro"):
			pickTighter(&proBucket, b.ModelID, *b.RemainingFraction, b.ResetTime)
		case strings.Contains(lower, "flash"):
			pickTighter(&flashBucket, b.ModelID, *b.RemainingFraction, b.ResetTime)
		default:
			pickTighter(&otherBucket, b.ModelID, *b.RemainingFraction, b.ResetTime)
		}
	}

	out := base
	out.Status = "ok"
	out.Source = "auto_cli"
	out.SourceLabel = "自动探测 (Gemini CLI)"
	out.Plan = "Code Assist"
	out.ScopeLabel = "Gemini CLI 独立额度（按模型分组）"

	var repModels []string
	if proBucket != nil {
		usedPct := clampPercent((1.0 - proBucket.rem) * 100.0)
		w := makeWindowFromTime("Gemini Pro 额度", usedPct, proBucket.reset, now)
		out.FiveHour = w
		out.Windows = appendWindow(out.Windows, w)
		if proBucket.modelID != "" {
			repModels = append(repModels, proBucket.modelID)
		}
	}
	if flashBucket != nil {
		usedPct := clampPercent((1.0 - flashBucket.rem) * 100.0)
		w := makeWindowFromTime("Gemini Flash 额度", usedPct, flashBucket.reset, now)
		if out.FiveHour == nil {
			out.FiveHour = w
		}
		out.Windows = appendWindow(out.Windows, w)
		if flashBucket.modelID != "" {
			repModels = append(repModels, flashBucket.modelID)
		}
	}
	if len(out.Windows) == 0 && otherBucket != nil {
		usedPct := clampPercent((1.0 - otherBucket.rem) * 100.0)
		w := makeWindowFromTime("模型窗口额度", usedPct, otherBucket.reset, now)
		out.FiveHour = w
		out.Windows = appendWindow(out.Windows, w)
		if otherBucket.modelID != "" {
			repModels = append(repModels, otherBucket.modelID)
		}
	}
	if len(out.Windows) == 0 {
		return base, fmt.Errorf("Gemini CLI 额度桶缺少 remainingFraction 字段")
	}
	if len(repModels) > 0 {
		out.ExtraLabel = fmt.Sprintf("模型: %s", strings.Join(repModels, " · "))
	}
	return out, nil
}

func (m *Manager) doRequest(req *http.Request) ([]byte, int, error) {
	resp, err := m.client.Do(req)
	if err != nil {
		return nil, 0, err
	}
	defer resp.Body.Close()
	body, err := io.ReadAll(io.LimitReader(resp.Body, 2*1024*1024))
	return body, resp.StatusCode, err
}
