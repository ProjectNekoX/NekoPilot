package webquota

import (
	"context"
	"encoding/json"
	"fmt"
	"os/exec"
	"regexp"
	"runtime"
	"strings"
	"time"
)

type BrowserAuthResult struct {
	OK               bool             `json:"ok"`
	Provider         string           `json:"provider"`
	Browser          string           `json:"browser"`
	Message          string           `json:"message"`
	CredentialStatus CredentialStatus `json:"credential_status"`
}

func (m *Manager) CancelBrowserAuth() {
	m.authMu.Lock()
	cancel := m.authCancel
	m.authCancel = nil
	m.authMu.Unlock()
	if cancel != nil {
		cancel()
	}
}

func providerAuthTarget(provider string) (targetURL string, label string, err error) {
	switch strings.ToLower(strings.TrimSpace(provider)) {
	case "claude":
		return httpsScheme + claudeWebHost + "/settings/usage", "Claude", nil
	case "chatgpt":
		return httpsScheme + chatgptHost + "/api/auth/session", "ChatGPT / Codex", nil
	case "gemini":
		return httpsScheme + geminiWebHost + "/usage", "Gemini", nil
	default:
		return "", "", fmt.Errorf("不支持的平台: %s", provider)
	}
}

func openURLInDefaultBrowser(rawURL string) error {
	switch runtime.GOOS {
	case "windows":
		return exec.Command("rundll32", "url.dll,FileProtocolHandler", rawURL).Start()
	case "darwin":
		return exec.Command("open", rawURL).Start()
	default:
		return exec.Command("xdg-open", rawURL).Start()
	}
}

// StartBrowserAuth opens the target provider page directly in the system's
// default browser (never spawning a separate isolated browser profile) and
// monitors the local clipboard for up to 3 minutes to automatically capture
// copied tokens, cookies, session JSON, or Copy-as-cURL snippets.
func (m *Manager) StartBrowserAuth(ctx context.Context, provider string, openURL func(string) error) (BrowserAuthResult, error) {
	prov := strings.ToLower(strings.TrimSpace(provider))
	targetURL, providerLabel, err := providerAuthTarget(prov)
	if err != nil {
		return BrowserAuthResult{}, err
	}

	m.CancelBrowserAuth()

	authCtx, cancel := context.WithTimeout(ctx, 3*time.Minute)
	m.authMu.Lock()
	m.authCancel = cancel
	m.authMu.Unlock()
	defer func() {
		cancel()
		m.authMu.Lock()
		m.authCancel = nil
		m.authMu.Unlock()
	}()

	// Snapshot current clipboard before opening the default browser so stale
	// clipboard contents from earlier actions are not mistakenly re-imported.
	lastSeq := getClipboardSeq()
	baselineText, _ := readClipboardText()

	if openURL != nil {
		if err := openURL(targetURL); err != nil {
			return BrowserAuthResult{}, fmt.Errorf("打开默认浏览器失败: %w", err)
		}
	} else {
		if err := openURLInDefaultBrowser(targetURL); err != nil {
			return BrowserAuthResult{}, fmt.Errorf("打开默认浏览器失败: %w", err)
		}
	}

	ticker := time.NewTicker(400 * time.Millisecond)
	defer ticker.Stop()

	for {
		select {
		case <-authCtx.Done():
			if ctx.Err() != nil {
				return BrowserAuthResult{}, fmt.Errorf("已取消 %s 网页凭据监听", providerLabel)
			}
			return BrowserAuthResult{}, fmt.Errorf("已取消或等待 %s 凭据超时（3 分钟）", providerLabel)
		case <-ticker.C:
			seq := getClipboardSeq()
			if seq == lastSeq {
				continue
			}
			lastSeq = seq

			text, ok := readClipboardText()
			if !ok || strings.TrimSpace(text) == "" || text == baselineText {
				continue
			}

			upd, msg, matched := ExtractCredentialFromText(prov, text)
			if !matched {
				continue
			}

			st, saveErr := m.SaveCredentials(upd)
			if saveErr != nil {
				return BrowserAuthResult{}, fmt.Errorf("保存 %s 凭据失败: %w", providerLabel, saveErr)
			}
			return BrowserAuthResult{
				OK:               true,
				Provider:         prov,
				Browser:          "默认浏览器",
				Message:          msg,
				CredentialStatus: st,
			}, nil
		}
	}
}

var (
	reCurlCookieFlag  = regexp.MustCompile(`(?i)(?:^|\s)(?:-b|--cookie)\s+(?:'([^']+)'|"([^"]+)")`)
	reCurlCookieHdr   = regexp.MustCompile(`(?i)(?:-H|--header)\s+(?:'\s*cookie\s*:\s*([^']+)'|"\s*cookie\s*:\s*([^"]+)")`)
	reFetchCookieHdr  = regexp.MustCompile(`(?i)["']cookie["']\s*:\s*["']([^"']+)["']`)
	reRawCookieLine   = regexp.MustCompile(`(?im)^\s*cookie\s*:\s*(.+)$`)
	reAuthBearerHdr   = regexp.MustCompile(`(?i)authorization\s*[:=]\s*["']?bearer\s+([A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]+)`)
	reAccountIDHdr    = regexp.MustCompile(`(?i)chatgpt-account-id\s*[:=]\s*["']?([A-Za-z0-9\-_]+)`)
	reClaudeOrgPair   = regexp.MustCompile(`(?:^|;\s*)lastActiveOrg=([A-Za-z0-9\-]+)`)
	reClaudeSessToken = regexp.MustCompile(`sk-ant-sid[0-9A-Za-z\-_]{16,}`)
	reJWT             = regexp.MustCompile(`^eyJ[A-Za-z0-9\-_]{10,}\.[A-Za-z0-9\-_]{10,}\.[A-Za-z0-9\-_]{10,}$`)
)

func unescapeWindowsCmdCurl(s string) string {
	// Edge/Chrome "Copy as cURL (cmd)" wraps quotes as ^" and escapes ^% ^& ^^ etc.
	if !strings.Contains(s, `^"`) {
		return s
	}
	replacer := strings.NewReplacer(
		"^\r\n", " ",
		"^\n", " ",
		`^"`, `"`,
		`^%`, `%`,
		`^&`, `&`,
		`^|`, `|`,
		`^<`, `<`,
		`^>`, `>`,
		`^^`, `^`,
	)
	return replacer.Replace(s)
}

func cleanCookieString(raw string) string {
	s := strings.TrimSpace(raw)
	s = strings.TrimPrefix(s, "Cookie:")
	s = strings.TrimPrefix(s, "cookie:")
	s = strings.TrimSpace(s)
	s = strings.Trim(s, `"'`)
	s = strings.ReplaceAll(s, "\r", "")
	s = strings.ReplaceAll(s, "\n", "")
	return strings.TrimSpace(s)
}

func extractCookieHeaderFromText(raw string) string {
	normalized := unescapeWindowsCmdCurl(raw)
	// Collapse shell line continuations
	normalized = strings.ReplaceAll(normalized, "\\\r\n", " ")
	normalized = strings.ReplaceAll(normalized, "\\\n", " ")
	normalized = strings.ReplaceAll(normalized, "`\r\n", " ")
	normalized = strings.ReplaceAll(normalized, "`\n", " ")

	for _, re := range []*regexp.Regexp{reCurlCookieFlag, reCurlCookieHdr} {
		if m := re.FindStringSubmatch(normalized); len(m) >= 3 {
			val := m[1]
			if val == "" {
				val = m[2]
			}
			if cleaned := cleanCookieString(val); cleaned != "" {
				return cleaned
			}
		}
	}
	if m := reFetchCookieHdr.FindStringSubmatch(normalized); len(m) >= 2 {
		if cleaned := cleanCookieString(m[1]); cleaned != "" {
			return cleaned
		}
	}
	if m := reRawCookieLine.FindStringSubmatch(normalized); len(m) >= 2 {
		if cleaned := cleanCookieString(m[1]); cleaned != "" {
			return cleaned
		}
	}
	return ""
}

// ExtractCredentialFromText parses raw credentials, session JSON, Cookie headers,
// or browser DevTools "Copy as cURL / fetch" snippets for a given provider.
func ExtractCredentialFromText(provider string, raw string) (CredentialsUpdate, string, bool) {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" {
		return CredentialsUpdate{}, "", false
	}
	prov := strings.ToLower(strings.TrimSpace(provider))

	switch prov {
	case "claude":
		if cookie := extractCookieHeaderFromText(trimmed); cookie != "" && strings.Contains(cookie, "sessionKey=") {
			upd := CredentialsUpdate{ClaudeSessionKey: &cookie}
			if m := reClaudeOrgPair.FindStringSubmatch(cookie); len(m) >= 2 {
				org := m[1]
				upd.ClaudeOrgID = &org
			}
			return upd, "已自动捕获 Claude 网页 Cookie（含 sessionKey）", true
		}
		if strings.Contains(trimmed, "sessionKey=") {
			cookie := cleanCookieString(trimmed)
			if strings.Contains(cookie, "sessionKey=") && len(cookie) >= 24 {
				upd := CredentialsUpdate{ClaudeSessionKey: &cookie}
				if m := reClaudeOrgPair.FindStringSubmatch(cookie); len(m) >= 2 {
					org := m[1]
					upd.ClaudeOrgID = &org
				}
				return upd, "已自动捕获 Claude sessionKey 凭据", true
			}
		}
		if m := reClaudeSessToken.FindString(trimmed); m != "" && !strings.ContainsAny(trimmed, "\r\n") && len(trimmed) < 512 {
			tok := m
			return CredentialsUpdate{ClaudeSessionKey: &tok}, "已自动捕获 Claude sessionKey 凭据", true
		}
		return CredentialsUpdate{}, "", false

	case "chatgpt":
		// 1. /api/auth/session JSON (copied directly with Ctrl+A, Ctrl+C)
		if strings.HasPrefix(trimmed, "{") {
			var sess struct {
				AccessToken string `json:"accessToken"`
				Account     *struct {
					ID string `json:"id"`
				} `json:"account"`
			}
			if json.Unmarshal([]byte(trimmed), &sess) == nil && len(strings.TrimSpace(sess.AccessToken)) >= 20 {
				tok := strings.TrimSpace(sess.AccessToken)
				upd := CredentialsUpdate{ChatGPTToken: &tok}
				if sess.Account != nil && strings.TrimSpace(sess.Account.ID) != "" {
					acc := strings.TrimSpace(sess.Account.ID)
					upd.ChatGPTAccountID = &acc
				}
				return upd, "已自动从 /api/auth/session JSON 捕获 ChatGPT Access Token", true
			}
		}
		// 2. Authorization: Bearer <JWT> inside cURL/headers
		norm := unescapeWindowsCmdCurl(trimmed)
		if m := reAuthBearerHdr.FindStringSubmatch(norm); len(m) >= 2 {
			tok := strings.TrimSpace(m[1])
			upd := CredentialsUpdate{ChatGPTToken: &tok}
			if am := reAccountIDHdr.FindStringSubmatch(norm); len(am) >= 2 {
				acc := strings.TrimSpace(am[1])
				upd.ChatGPTAccountID = &acc
			}
			return upd, "已自动从请求头捕获 ChatGPT Access Token", true
		}
		// 3. Raw Bearer JWT or raw JWT
		noBearer := strings.TrimSpace(trimmed)
		if strings.HasPrefix(strings.ToLower(noBearer), "bearer ") {
			noBearer = strings.TrimSpace(noBearer[7:])
		}
		if reJWT.MatchString(noBearer) {
			return CredentialsUpdate{ChatGPTToken: &noBearer}, "已自动捕获 ChatGPT Access Token", true
		}
		// 4. Cookie containing next-auth.session-token (from cURL or raw Cookie)
		if cookie := extractCookieHeaderFromText(trimmed); cookie != "" && strings.Contains(cookie, "next-auth.session-token") {
			return CredentialsUpdate{ChatGPTToken: &cookie}, "已自动捕获 ChatGPT 会话 Cookie", true
		}
		if strings.Contains(trimmed, "next-auth.session-token=") {
			cookie := cleanCookieString(trimmed)
			return CredentialsUpdate{ChatGPTToken: &cookie}, "已自动捕获 ChatGPT 会话 Cookie", true
		}
		return CredentialsUpdate{}, "", false

	case "gemini":
		if cookie := extractCookieHeaderFromText(trimmed); cookie != "" && strings.Contains(cookie, "__Secure-1PSID=") {
			return CredentialsUpdate{GeminiCookie: &cookie}, "已自动捕获 Gemini 网页 Cookie", true
		}
		if strings.Contains(trimmed, "__Secure-1PSID=") {
			cookie := cleanCookieString(trimmed)
			if strings.Contains(cookie, "__Secure-1PSID=") && len(cookie) >= 32 {
				return CredentialsUpdate{GeminiCookie: &cookie}, "已自动捕获 Gemini 网页 Cookie", true
			}
		}
		return CredentialsUpdate{}, "", false
	}

	return CredentialsUpdate{}, "", false
}
