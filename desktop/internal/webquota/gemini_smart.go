package webquota

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"time"
)

const (
	diskCacheVersion        = 1
	geminiMaxRedirectHops   = 8
	geminiKeepAliveInterval = 8 * time.Minute
	geminiKeepAliveDelay    = 90 * time.Second
	googleAccountsHost      = "accounts.google" + ".com"
	googleRootHost          = "google" + ".com"
)

type geminiSessionCache struct {
	CookieFingerprint string `json:"cookie_fingerprint,omitempty"`
	SNlM0e            string `json:"snlm0e,omitempty"`
	BL                string `json:"bl,omitempty"`
	UpdatedAt         string `json:"updated_at,omitempty"`
}

type geminiBackoffState struct {
	Failures   int       `json:"failures"`
	Until      time.Time `json:"until"`
	LastReason string    `json:"last_reason"`
	AuthFailed bool      `json:"auth_failed"`
}

type diskCacheFile struct {
	Version       int                      `json:"version"`
	LastGood      map[string]ProviderQuota `json:"last_good"`
	GeminiSession geminiSessionCache       `json:"gemini_session,omitempty"`
	SavedAt       string                   `json:"saved_at"`
}

type geminiChallengeError struct {
	msg string
}

func (e *geminiChallengeError) Error() string { return e.msg }

type geminiAuthExpiredError struct {
	msg string
}

func (e *geminiAuthExpiredError) Error() string { return e.msg }

// SetCachePath configures the on-disk JSON cache used to persist last-good provider
// snapshots across app restarts so temporary fetch failures gracefully show cached data.
func (m *Manager) SetCachePath(path string) {
	cleaned := strings.TrimSpace(path)
	m.mu.Lock()
	m.cachePath = cleaned
	if cleaned != "" {
		m.loadDiskCacheLocked()
	}
	m.mu.Unlock()
}

func (m *Manager) loadDiskCacheLocked() {
	if m.cachePath == "" {
		return
	}
	raw, err := os.ReadFile(m.cachePath)
	if err != nil || len(raw) == 0 {
		return
	}
	var doc diskCacheFile
	if err := json.Unmarshal(raw, &doc); err != nil {
		return
	}
	if m.lastGood == nil {
		m.lastGood = make(map[string]ProviderQuota)
	}
	for k, v := range doc.LastGood {
		if _, exists := m.lastGood[k]; !exists && v.Status == "ok" {
			m.lastGood[k] = v
		}
	}
	if m.geminiTokenCache.SNlM0e == "" && doc.GeminiSession.SNlM0e != "" {
		m.geminiTokenCache = doc.GeminiSession
	}
}

func (m *Manager) saveDiskCacheLocked() {
	if m.cachePath == "" {
		return
	}
	dir := filepath.Dir(m.cachePath)
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return
	}
	doc := diskCacheFile{
		Version:       diskCacheVersion,
		LastGood:      make(map[string]ProviderQuota, len(m.lastGood)),
		GeminiSession: m.geminiTokenCache,
		SavedAt:       m.nowFn().UTC().Format(time.RFC3339),
	}
	for k, v := range m.lastGood {
		cp := cloneProviderQuota(v, m.nowFn())
		cp.Status = "ok"
		cp.Error = ""
		doc.LastGood[k] = cp
	}
	raw, err := json.MarshalIndent(doc, "", "  ")
	if err != nil {
		return
	}
	tmpPath := m.cachePath + ".tmp"
	if err := os.WriteFile(tmpPath, raw, 0o600); err != nil {
		return
	}
	if err := os.Rename(tmpPath, m.cachePath); err != nil {
		_ = os.Remove(m.cachePath)
		_ = os.Rename(tmpPath, m.cachePath)
	}
}

func geminiCookieFingerprint(cookieHeader string) string {
	key := strings.TrimSpace(cookieHeader)
	for _, part := range strings.Split(cookieHeader, ";") {
		p := strings.TrimSpace(part)
		if strings.HasPrefix(p, "__Secure-1PSID=") {
			key = p
			break
		}
	}
	sum := sha256.Sum256([]byte(key))
	return hex.EncodeToString(sum[:12])
}

func (m *Manager) recordGeminiBackoff(reason string, authFailed bool) {
	now := m.nowFn()
	m.mu.Lock()
	defer m.mu.Unlock()
	m.geminiBackoff.Failures++
	m.geminiBackoff.LastReason = reason
	m.geminiBackoff.AuthFailed = authFailed
	var dur time.Duration
	if authFailed {
		dur = 30 * time.Minute
	} else {
		switch {
		case m.geminiBackoff.Failures <= 1:
			dur = 15 * time.Minute
		case m.geminiBackoff.Failures == 2:
			dur = 30 * time.Minute
		default:
			dur = 60 * time.Minute
		}
	}
	m.geminiBackoff.Until = now.Add(dur)
}

func (m *Manager) clearGeminiBackoff() {
	m.mu.Lock()
	m.geminiBackoff = geminiBackoffState{}
	m.mu.Unlock()
}

func (m *Manager) checkGeminiBackoff(now time.Time) (string, bool) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.geminiBackoff.Until.IsZero() || !now.Before(m.geminiBackoff.Until) {
		return "", false
	}
	remainMin := int(m.geminiBackoff.Until.Sub(now).Minutes()) + 1
	if remainMin < 1 {
		remainMin = 1
	}
	reason := strings.TrimSpace(m.geminiBackoff.LastReason)
	if reason == "" {
		reason = "Gemini 接口暂时受限"
	}
	return fmt.Sprintf("%s（冷却中，约 %d 分钟后自动重试，或点击「刷新额度」立即重试）", reason, remainMin), true
}

func (m *Manager) getCachedGeminiSession(cookieFP string) (snlm0e, bl string, ok bool) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.geminiTokenCache.CookieFingerprint == cookieFP && m.geminiTokenCache.SNlM0e != "" {
		return m.geminiTokenCache.SNlM0e, m.geminiTokenCache.BL, true
	}
	return "", "", false
}

func (m *Manager) setCachedGeminiSession(cookieFP, snlm0e, bl string) {
	m.mu.Lock()
	m.geminiTokenCache = geminiSessionCache{
		CookieFingerprint: cookieFP,
		SNlM0e:            strings.TrimSpace(snlm0e),
		BL:                strings.TrimSpace(bl),
		UpdatedAt:         m.nowFn().UTC().Format(time.RFC3339),
	}
	m.saveDiskCacheLocked()
	m.mu.Unlock()
}

func (m *Manager) clearCachedGeminiSession() {
	m.mu.Lock()
	if m.geminiTokenCache.SNlM0e != "" || m.geminiTokenCache.BL != "" {
		m.geminiTokenCache = geminiSessionCache{}
		m.saveDiskCacheLocked()
	}
	m.mu.Unlock()
}

// StartKeepAlive launches a lightweight background goroutine that periodically calls
// Google's RotateCookies endpoint when Gemini cookies are configured, keeping
// __Secure-1PSIDTS fresh even while NekoPilot sits minimized in the system tray.
func (m *Manager) StartKeepAlive(ctx context.Context) {
	go func() {
		select {
		case <-ctx.Done():
			return
		case <-time.After(geminiKeepAliveDelay):
		}

		ticker := time.NewTicker(geminiKeepAliveInterval)
		defer ticker.Stop()

		for {
			m.runGeminiKeepAliveOnce(ctx)
			select {
			case <-ctx.Done():
				return
			case <-ticker.C:
			}
		}
	}()
}

func (m *Manager) runGeminiKeepAliveOnce(ctx context.Context) {
	webBase := strings.TrimRight(m.endpoints.GeminiWebBase, "/")
	if !strings.EqualFold(webBase, httpsScheme+geminiWebHost) {
		return
	}
	m.mu.Lock()
	blocked := m.geminiBackoff.AuthFailed || (!m.geminiBackoff.Until.IsZero() && m.nowFn().Before(m.geminiBackoff.Until))
	m.mu.Unlock()
	if blocked {
		return
	}
	env := m.loadEnvValues()
	cookieRaw := strings.TrimSpace(env[EnvGeminiCookie])
	if cookieRaw == "" {
		return
	}
	if !strings.Contains(cookieRaw, "=") {
		cookieRaw = "__Secure-1PSID=" + cookieRaw
	}
	rotCtx, cancel := context.WithTimeout(ctx, 8*time.Second)
	defer cancel()
	if rotated, ok := m.rotateGeminiGoogleCookies(rotCtx, cookieRaw); ok {
		m.persistRotatedGeminiCookie(rotated)
	}
}

func applyChromeDocumentHeaders(req *http.Request) {
	req.Header.Set("User-Agent", browserUA)
	req.Header.Set("Accept", "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8")
	req.Header.Set("Accept-Language", "en-US,en;q=0.9")
	req.Header.Set("Sec-Ch-Ua", `"Chromium";v="131", "Not_A Brand";v="24"`)
	req.Header.Set("Sec-Ch-Ua-Mobile", "?0")
	req.Header.Set("Sec-Ch-Ua-Platform", `"Windows"`)
	req.Header.Set("Sec-Fetch-Dest", "document")
	req.Header.Set("Sec-Fetch-Mode", "navigate")
	req.Header.Set("Sec-Fetch-Site", "none")
	req.Header.Set("Sec-Fetch-User", "?1")
	req.Header.Set("Upgrade-Insecure-Requests", "1")
}

func isGoogleSorryURL(rawURL string) bool {
	low := strings.ToLower(rawURL)
	return strings.Contains(low, "/sorry/index") ||
		(strings.Contains(low, googleRootHost) && strings.Contains(low, "/sorry"))
}

func isGoogleLoginURL(rawURL string) bool {
	low := strings.ToLower(rawURL)
	if !strings.Contains(low, googleAccountsHost) {
		return false
	}
	return strings.Contains(low, "servicelogin") ||
		strings.Contains(low, "/signin") ||
		strings.Contains(low, "/interactive")
}

func isGoogleAbuseCaptchaHTML(body string) bool {
	low := strings.ToLower(body)
	return strings.Contains(low, "unusual traffic from your computer network") ||
		(strings.Contains(low, "g-recaptcha") && strings.Contains(low, "/sorry/"))
}

// doGeminiGetWithRedirect performs a GET request following up to geminiMaxRedirectHops
// redirects while merging Set-Cookie headers (such as GOOGLE_ABUSE_EXEMPTION and rotated
// __Secure-1PSIDTS) on EVERY hop so Google's abuse exemption redirect succeeds instead of
// looping 10 times.
func (m *Manager) doGeminiGetWithRedirect(
	ctx context.Context,
	startURL string,
	cookieHeader string,
) (body string, finalURL string, updatedCookie string, cookieDirty bool, statusCode int, err error) {
	noRedirectClient := &http.Client{
		Transport: m.client.Transport,
		Timeout:   m.client.Timeout,
		CheckRedirect: func(req *http.Request, via []*http.Request) error {
			return http.ErrUseLastResponse
		},
	}

	curURL := startURL
	updatedCookie = cookieHeader
	sorryHits := 0

	for hop := 0; hop <= geminiMaxRedirectHops; hop++ {
		req, reqErr := http.NewRequestWithContext(ctx, http.MethodGet, curURL, nil)
		if reqErr != nil {
			return "", curURL, updatedCookie, cookieDirty, 0, reqErr
		}
		if updatedCookie != "" {
			req.Header.Set("Cookie", updatedCookie)
		}
		applyChromeDocumentHeaders(req)

		resp, doErr := noRedirectClient.Do(req)
		if doErr != nil {
			return "", curURL, updatedCookie, cookieDirty, 0, doErr
		}

		if merged, changed := mergeCookieHeaderWithSetCookies(updatedCookie, resp.Cookies()); changed {
			updatedCookie = merged
			cookieDirty = true
		}

		statusCode = resp.StatusCode
		if statusCode >= 300 && statusCode < 400 {
			loc := strings.TrimSpace(resp.Header.Get("Location"))
			_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, 16*1024))
			resp.Body.Close()

			if loc == "" {
				return "", curURL, updatedCookie, cookieDirty, statusCode, fmt.Errorf("Gemini 页面返回空重定向 (HTTP %d)", statusCode)
			}
			baseU, parseBaseErr := url.Parse(curURL)
			locU, parseLocErr := url.Parse(loc)
			if parseBaseErr != nil || parseLocErr != nil {
				return "", curURL, updatedCookie, cookieDirty, statusCode, fmt.Errorf("无法解析重定向地址")
			}
			nextURL := baseU.ResolveReference(locU).String()

			if isGoogleLoginURL(nextURL) {
				return "", nextURL, updatedCookie, cookieDirty, statusCode, &geminiAuthExpiredError{
					msg: "Gemini 网页登录态已过期，请点击右下角「网页获取」重新复制最新 Cookie / cURL 更新",
				}
			}
			if isGoogleSorryURL(nextURL) {
				sorryHits++
				if sorryHits > 1 {
					return "", nextURL, updatedCookie, cookieDirty, statusCode, &geminiChallengeError{
						msg: "触发 Google 人机验证风控（/sorry），请在浏览器打开 Gemini 用量页通过验证或稍后重试",
					}
				}
			}
			curURL = nextURL
			continue
		}

		rawBody, readErr := io.ReadAll(io.LimitReader(resp.Body, 4*1024*1024))
		resp.Body.Close()
		if readErr != nil {
			return "", curURL, updatedCookie, cookieDirty, statusCode, readErr
		}
		body = string(rawBody)
		finalURL = curURL

		if statusCode == http.StatusTooManyRequests || isGoogleSorryURL(finalURL) || isGoogleAbuseCaptchaHTML(body) {
			return body, finalURL, updatedCookie, cookieDirty, statusCode, &geminiChallengeError{
				msg: "触发 Google 人机验证风控（/sorry），请在浏览器打开 Gemini 用量页通过验证或稍后重试",
			}
		}
		if statusCode == http.StatusUnauthorized || statusCode == http.StatusForbidden {
			return body, finalURL, updatedCookie, cookieDirty, statusCode, fmt.Errorf("Gemini Cookie 无效或无权限 (HTTP %d)", statusCode)
		}
		return body, finalURL, updatedCookie, cookieDirty, statusCode, nil
	}

	return "", curURL, updatedCookie, cookieDirty, statusCode, &geminiChallengeError{
		msg: "Gemini 页面重定向次数过多（可能触发风控），请稍后重试或重新网页获取",
	}
}

func (m *Manager) callGeminiUsageRPC(
	ctx context.Context,
	webBase string,
	cookieHeader string,
	snlm0e string,
	bl string,
	now time.Time,
) (*QuotaWindow, *QuotaWindow, string, string, bool, int, error) {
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
		return nil, nil, "", cookieHeader, false, 0, err
	}
	req.Header.Set("Cookie", cookieHeader)
	req.Header.Set("User-Agent", browserUA)
	req.Header.Set("Content-Type", "application/x-www-form-urlencoded;charset=UTF-8")
	req.Header.Set("Origin", webBase)
	req.Header.Set("Referer", webBase+"/usage")
	req.Header.Set("X-Same-Domain", "1")
	req.Header.Set("Sec-Fetch-Dest", "empty")
	req.Header.Set("Sec-Fetch-Mode", "cors")
	req.Header.Set("Sec-Fetch-Site", "same-origin")

	noRedirectClient := &http.Client{
		Transport: m.client.Transport,
		Timeout:   m.client.Timeout,
		CheckRedirect: func(req *http.Request, via []*http.Request) error {
			return http.ErrUseLastResponse
		},
	}

	resp, err := noRedirectClient.Do(req)
	if err != nil {
		return nil, nil, "", cookieHeader, false, 0, fmt.Errorf("请求 Gemini 用量 RPC 失败: %w", err)
	}
	defer resp.Body.Close()

	updatedCookie := cookieHeader
	cookieDirty := false
	if merged, ok := mergeCookieHeaderWithSetCookies(updatedCookie, resp.Cookies()); ok {
		updatedCookie = merged
		cookieDirty = true
	}

	status := resp.StatusCode
	if status >= 300 && status < 400 {
		loc := resp.Header.Get("Location")
		_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, 16*1024))
		if isGoogleSorryURL(loc) {
			return nil, nil, "", updatedCookie, cookieDirty, status, &geminiChallengeError{
				msg: "触发 Google 人机验证风控（/sorry），请在浏览器打开 Gemini 用量页通过验证或稍后重试",
			}
		}
		return nil, nil, "", updatedCookie, cookieDirty, status, &geminiAuthExpiredError{
			msg: "Gemini 网页登录态已过期，请点击右下角「网页获取」重新复制最新 Cookie / cURL 更新",
		}
	}

	body, err := io.ReadAll(io.LimitReader(resp.Body, 2*1024*1024))
	if err != nil {
		return nil, nil, "", updatedCookie, cookieDirty, status, fmt.Errorf("读取 Gemini 用量响应失败: %w", err)
	}
	if status == http.StatusTooManyRequests {
		return nil, nil, "", updatedCookie, cookieDirty, status, &geminiChallengeError{
			msg: "Gemini 请求过于频繁 (HTTP 429)，已进入冷却退避",
		}
	}
	if status == http.StatusUnauthorized || status == http.StatusForbidden {
		return nil, nil, "", updatedCookie, cookieDirty, status, fmt.Errorf("Gemini 用量接口鉴权失败 (HTTP %d)", status)
	}
	if status < 200 || status >= 300 {
		return nil, nil, "", updatedCookie, cookieDirty, status, fmt.Errorf("Gemini 用量接口异常 (HTTP %d)", status)
	}

	fiveH, weekly, plan, parseErr := parseGeminiBatchExecuteResponse(body, now)
	if parseErr != nil {
		return nil, nil, "", updatedCookie, cookieDirty, status, parseErr
	}
	return fiveH, weekly, plan, updatedCookie, cookieDirty, status, nil
}

func (m *Manager) fetchGeminiWebSmart(ctx context.Context, cookieRaw string, base ProviderQuota, now time.Time, force bool) (ProviderQuota, error) {
	if !force {
		if msg, cooling := m.checkGeminiBackoff(now); cooling {
			return base, errors.New(msg)
		}
	}

	cookieHeader := strings.TrimSpace(cookieRaw)
	if !strings.Contains(cookieHeader, "=") {
		cookieHeader = "__Secure-1PSID=" + cookieHeader
	}
	cookieDirty := false
	webBase := strings.TrimRight(m.endpoints.GeminiWebBase, "/")
	isRealGoogle := strings.EqualFold(webBase, httpsScheme+geminiWebHost)
	cookieFP := geminiCookieFingerprint(cookieHeader)

	buildSuccess := func(fiveH, weekly *QuotaWindow, plan string) ProviderQuota {
		m.clearGeminiBackoff()
		if isRealGoogle {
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
		out.SourceLabel = "网页端 (" + geminiWebHost + ")"
		out.Plan = plan
		out.FiveHour = fiveH
		out.Weekly = weekly
		out.Windows = appendWindow(out.Windows, fiveH)
		out.Windows = appendWindow(out.Windows, weekly)
		return out
	}

	// Fast path: reuse cached SNlM0e + bl to call lightweight batchexecute RPC directly
	// without re-downloading ~900KB HTML pages (faster and far less likely to trigger /sorry).
	if cachedAt, cachedBL, hasSession := m.getCachedGeminiSession(cookieFP); hasSession {
		fiveH, weekly, plan, nextCookie, dirty, _, rpcErr := m.callGeminiUsageRPC(ctx, webBase, cookieHeader, cachedAt, cachedBL, now)
		if dirty {
			cookieHeader = nextCookie
			cookieDirty = true
		}
		if rpcErr == nil {
			return buildSuccess(fiveH, weekly, plan), nil
		}
		var chalErr *geminiChallengeError
		if errors.As(rpcErr, &chalErr) {
			if cookieDirty {
				m.persistRotatedGeminiCookie(cookieHeader)
			}
			m.recordGeminiBackoff(chalErr.Error(), false)
			return base, chalErr
		}
		// Cached session token likely expired — clear it and fall through to refresh HTML
		m.clearCachedGeminiSession()
		if isRealGoogle {
			if rotated, ok := m.rotateGeminiGoogleCookies(ctx, cookieHeader); ok {
				cookieHeader = rotated
				cookieDirty = true
			}
		}
	}

	fetchHTML := func(path string) (string, string, error) {
		body, finalURL, nextCookie, dirty, _, err := m.doGeminiGetWithRedirect(ctx, webBase+path, cookieHeader)
		if dirty {
			cookieHeader = nextCookie
			cookieDirty = true
		}
		return body, finalURL, err
	}

	htmlBody, finalURL, err := fetchHTML("/usage")
	if err != nil {
		if cookieDirty {
			m.persistRotatedGeminiCookie(cookieHeader)
		}
		var chalErr *geminiChallengeError
		if errors.As(err, &chalErr) {
			m.recordGeminiBackoff(chalErr.Error(), false)
			return base, chalErr
		}
		var authErr *geminiAuthExpiredError
		if errors.As(err, &authErr) {
			m.recordGeminiBackoff("Gemini 网页登录态已过期", true)
			return base, authErr
		}
		return base, fmt.Errorf("访问 Gemini 用量页失败: %w", err)
	}
	if strings.Contains(finalURL, googleAccountsHost) {
		if cookieDirty {
			m.persistRotatedGeminiCookie(cookieHeader)
		}
		m.recordGeminiBackoff("Gemini 网页登录态已过期", true)
		return base, fmt.Errorf("Gemini 网页登录态已过期，请点击右下角「网页获取」重新复制最新 Cookie / cURL 更新")
	}

	if fiveH, weekly, plan, ok := parseGeminiUsageFromHTML(htmlBody, now); ok {
		if snl := extractRegexGroup1(reSNlM0e, htmlBody); snl != "" {
			m.setCachedGeminiSession(cookieFP, snl, extractRegexGroup1(reGeminiBL, htmlBody))
		}
		return buildSuccess(fiveH, weekly, plan), nil
	}

	snlm0e := extractRegexGroup1(reSNlM0e, htmlBody)
	bl := extractRegexGroup1(reGeminiBL, htmlBody)
	if snlm0e == "" {
		appHTML, appURL, appErr := fetchHTML("/app")
		if appErr == nil && !strings.Contains(appURL, googleAccountsHost) {
			snlm0e = extractRegexGroup1(reSNlM0e, appHTML)
			if bl == "" {
				bl = extractRegexGroup1(reGeminiBL, appHTML)
			}
		}
	}

	// Self-heal attempt: if SNlM0e was missing on real Google, try RotateCookies once and re-probe /usage.
	if snlm0e == "" && isRealGoogle {
		if rotated, ok := m.rotateGeminiGoogleCookies(ctx, cookieHeader); ok {
			cookieHeader = rotated
			cookieDirty = true
			if retryHTML, retryURL, retryErr := fetchHTML("/usage"); retryErr == nil && !strings.Contains(retryURL, googleAccountsHost) {
				snlm0e = extractRegexGroup1(reSNlM0e, retryHTML)
				if bl == "" {
					bl = extractRegexGroup1(reGeminiBL, retryHTML)
				}
			}
		}
	}

	if snlm0e == "" {
		if cookieDirty {
			m.persistRotatedGeminiCookie(cookieHeader)
		}
		hasPSID := strings.Contains(cookieHeader, "__Secure-1PSID=")
		hasPSIDTS := strings.Contains(cookieHeader, "__Secure-1PSIDTS=")
		if hasPSID && hasPSIDTS {
			m.recordGeminiBackoff("Gemini 网页登录态已过期", true)
			return base, fmt.Errorf("Gemini 网页登录态已过期，请点击右下角「网页获取」重新复制最新 Cookie / cURL 更新")
		}
		return base, fmt.Errorf("未能从 Gemini 页面提取会话令牌，请确认复制的 Cookie 包含 __Secure-1PSID 与 __Secure-1PSIDTS")
	}

	m.setCachedGeminiSession(cookieFP, snlm0e, bl)

	fiveH, weekly, plan, nextCookie, dirty, _, rpcErr := m.callGeminiUsageRPC(ctx, webBase, cookieHeader, snlm0e, bl, now)
	if dirty {
		cookieHeader = nextCookie
		cookieDirty = true
	}
	if rpcErr != nil {
		if cookieDirty {
			m.persistRotatedGeminiCookie(cookieHeader)
		}
		var chalErr *geminiChallengeError
		if errors.As(rpcErr, &chalErr) {
			m.recordGeminiBackoff(chalErr.Error(), false)
			return base, chalErr
		}
		var authErr *geminiAuthExpiredError
		if errors.As(rpcErr, &authErr) {
			m.clearCachedGeminiSession()
			m.recordGeminiBackoff("Gemini 网页登录态已过期", true)
			return base, authErr
		}
		return base, rpcErr
	}

	return buildSuccess(fiveH, weekly, plan), nil
}
