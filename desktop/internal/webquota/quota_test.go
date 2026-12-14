package webquota

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestFetchAllProvidersAndCaching(t *testing.T) {
	now := time.Date(2026, 12, 14, 12, 0, 0, 0, time.UTC)
	fiveHReset := now.Add(3*time.Hour + 20*time.Minute)
	weekReset := now.Add(5 * 24 * time.Hour)

	claudeCalls := 0
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/oauth/usage":
			claudeCalls++
			if r.Header.Get("Authorization") != "Bearer claude-cli-tok" {
				w.WriteHeader(http.StatusUnauthorized)
				return
			}
			_ = json.NewEncoder(w).Encode(map[string]any{
				"plan": "Max",
				"five_hour": map[string]any{
					"utilization": 34.5,
					"resets_at":   fiveHReset.Format(time.RFC3339),
				},
				"seven_day": map[string]any{
					"utilization": 62.0,
					"resets_at":   weekReset.Format(time.RFC3339),
				},
				"seven_day_sonnet": map[string]any{
					"utilization": 18.0,
				},
			})
		case "/backend-api/wham/usage":
			if r.Header.Get("Authorization") != "Bearer codex-cli-tok" {
				w.WriteHeader(http.StatusUnauthorized)
				return
			}
			_ = json.NewEncoder(w).Encode(map[string]any{
				"plan_type": "pro",
				"rate_limit": map[string]any{
					"allowed": true,
					"primary_window": map[string]any{
						"used_percent":         22.0,
						"limit_window_seconds": 18000,
						"reset_at":             fiveHReset.Unix(),
					},
					"secondary_window": map[string]any{
						"used_percent":         45.0,
						"limit_window_seconds": 604800,
						"reset_at":             weekReset.Unix(),
					},
				},
			})
		case "/usage":
			if !strings.Contains(r.Header.Get("Cookie"), "__Secure-1PSID=gem-cookie") {
				w.WriteHeader(http.StatusForbidden)
				return
			}
			_, _ = w.Write([]byte(`<html><script>window.WIZ={"SNlM0e":"test_at_token","cfb2h":"boq_test"}</script></html>`))
		case "/_/BardChatUi/data/batchexecute":
			if err := r.ParseForm(); err != nil || r.FormValue("at") != "test_at_token" {
				w.WriteHeader(http.StatusForbidden)
				return
			}
			inner, _ := json.Marshal(map[string]any{
				"tier": "GOOGLE AI PRO",
				"pools": []map[string]any{
					{
						"poolType":          "GXU_FIVE_HOURLY",
						"percentageUsed":    0.42,
						"windowRefreshesAt": fiveHReset.Format(time.RFC3339),
					},
					{
						"poolType":          "GXU_WEEKLY",
						"percentageUsed":    0.15,
						"windowRefreshesAt": weekReset.Format(time.RFC3339),
					},
				},
			})
			frame, _ := json.Marshal([]any{[]any{"wrb.fr", "jSf9Qc", string(inner)}})
			_, _ = w.Write([]byte(")]}'\n\n" + fmt.Sprintf("%d\n", len(frame)) + string(frame) + "\n"))
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer srv.Close()

	tmp := t.TempDir()
	home := filepath.Join(tmp, "home")
	_ = os.MkdirAll(filepath.Join(home, ".claude"), 0o755)
	_ = os.MkdirAll(filepath.Join(home, ".codex"), 0o755)
	_ = os.WriteFile(
		filepath.Join(home, ".claude", ".credentials.json"),
		[]byte(`{"claudeAiOauth":{"accessToken":"claude-cli-tok"}}`),
		0o600,
	)
	_ = os.WriteFile(
		filepath.Join(home, ".codex", "auth.json"),
		[]byte(`{"tokens":{"access_token":"codex-cli-tok","account_id":"acc-1"}}`),
		0o600,
	)

	envPath := filepath.Join(tmp, ".env")
	mgr := New(envPath)
	mgr.homeDir = home
	mgr.nowFn = func() time.Time { return now }
	mgr.endpoints = Endpoints{
		ClaudeOAuthUsage:   srv.URL + "/api/oauth/usage",
		ClaudeWebBase:      srv.URL,
		ChatGPTBase:        srv.URL,
		GeminiWebBase:      srv.URL,
		GeminiCloudCodeURL: srv.URL,
	}

	gemCookie := "__Secure-1PSID=gem-cookie; __Secure-1PSIDTS=ts-val"
	st, err := mgr.SaveCredentials(CredentialsUpdate{GeminiCookie: &gemCookie})
	if err != nil {
		t.Fatalf("SaveCredentials failed: %v", err)
	}
	if !st.GeminiCookieSet || !st.ClaudeAutoDetected || !st.ChatGPTAutoDetected {
		t.Fatalf("unexpected credential status: %+v", st)
	}
	if strings.Contains(st.GeminiCookieHint, "gem-cookie") {
		t.Fatalf("expected masked hint, got %q", st.GeminiCookieHint)
	}

	snap := mgr.FetchAll(context.Background(), true)
	if snap.Cached {
		t.Fatalf("expected fresh snapshot on force=true")
	}
	if len(snap.Providers) != 3 {
		t.Fatalf("expected 3 providers, got %d", len(snap.Providers))
	}

	cl := snap.Providers[0]
	if cl.Status != "ok" || cl.FiveHour == nil || cl.Weekly == nil {
		t.Fatalf("unexpected claude quota: %+v", cl)
	}
	if cl.FiveHour.UsedPercent != 34.5 || cl.Weekly.UsedPercent != 62.0 {
		t.Fatalf("unexpected claude percents: 5h=%+v wk=%+v", cl.FiveHour, cl.Weekly)
	}

	cg := snap.Providers[1]
	if cg.Status != "ok" || cg.FiveHour == nil || cg.Weekly == nil {
		t.Fatalf("unexpected chatgpt quota: %+v", cg)
	}
	if cg.Plan != "Pro" || cg.FiveHour.UsedPercent != 22.0 || cg.Weekly.UsedPercent != 45.0 {
		t.Fatalf("unexpected chatgpt values: %+v", cg)
	}

	gm := snap.Providers[2]
	if gm.Status != "ok" || gm.FiveHour == nil || gm.Weekly == nil {
		t.Fatalf("unexpected gemini quota: %+v", gm)
	}
	if gm.Plan != "AI Pro" || gm.FiveHour.UsedPercent != 42.0 || gm.Weekly.UsedPercent != 15.0 {
		t.Fatalf("unexpected gemini values: %+v 5h=%+v wk=%+v", gm, gm.FiveHour, gm.Weekly)
	}

	snapCached := mgr.FetchAll(context.Background(), false)
	if !snapCached.Cached || claudeCalls != 1 {
		t.Fatalf("expected cached response without extra network call, cached=%v calls=%d", snapCached.Cached, claudeCalls)
	}

	stAfter, err := mgr.ClearProviderCredentials("gemini")
	if err != nil {
		t.Fatalf("ClearProviderCredentials failed: %v", err)
	}
	if stAfter.GeminiCookieSet {
		t.Fatalf("expected gemini cookie cleared")
	}
}

func TestGeminiCLIFallbackAndArrayParser(t *testing.T) {
	now := time.Date(2026, 12, 14, 12, 0, 0, 0, time.UTC)
	resetAt := now.Add(2 * time.Hour)

	inner, _ := json.Marshal([]any{
		[]any{1, 0.35, []any{resetAt.Unix(), 0}},
		[]any{2, 0.12, []any{now.Add(72 * time.Hour).Unix(), 0}},
	})
	frame, _ := json.Marshal([]any{[]any{"wrb.fr", "jSf9Qc", string(inner)}})
	body := []byte(")]}'\n\n" + string(frame))
	fh, wk, _, err := parseGeminiBatchExecuteResponse(body, now)
	if err != nil {
		t.Fatalf("parseGeminiBatchExecuteResponse array failed: %v", err)
	}
	if fh == nil || fh.UsedPercent != 35.0 || wk == nil || wk.UsedPercent != 12.0 {
		t.Fatalf("unexpected array parse result: 5h=%+v wk=%+v", fh, wk)
	}

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/v1internal:retrieveUserQuota" {
			_ = json.NewEncoder(w).Encode(map[string]any{
				"buckets": []map[string]any{
					{"modelId": "gemini-3.1-pro-preview", "remainingFraction": 0.72, "resetTime": resetAt.Format(time.RFC3339)},
					{"modelId": "gemini-3-flash", "remainingFraction": 0.95, "resetTime": resetAt.Format(time.RFC3339)},
				},
			})
			return
		}
		w.WriteHeader(http.StatusNotFound)
	}))
	defer srv.Close()

	tmp := t.TempDir()
	home := filepath.Join(tmp, "home")
	_ = os.MkdirAll(filepath.Join(home, ".gemini"), 0o755)
	_ = os.WriteFile(
		filepath.Join(home, ".gemini", "oauth_creds.json"),
		[]byte(`{"access_token":"gem-oauth-tok"}`),
		0o600,
	)

	mgr := New(filepath.Join(tmp, ".env"))
	mgr.homeDir = home
	mgr.nowFn = func() time.Time { return now }
	mgr.endpoints.GeminiCloudCodeURL = srv.URL

	res := mgr.fetchGemini(context.Background(), map[string]string{})
	if res.Status != "ok" || res.Source != "auto_cli" || res.FiveHour == nil || res.FiveHour.UsedPercent != 28.0 {
		t.Fatalf("unexpected gemini CLI fallback result: %+v 5h=%+v", res, res.FiveHour)
	}
}

func TestGeminiLiveProtoArrayAndBrowserCookieExtract(t *testing.T) {
	now := time.Date(2026, 12, 14, 3, 23, 0, 0, time.UTC)
	// Exact live jSf9Qc protobuf-JSON structure
	inner := `[2,[[31376,0.35150996,2,[[1797650088,912155000]],null,null,48384],[179,0.93,1,[[1797225288,912090000]],null,null,2400]],false]`
	frame, _ := json.Marshal([]any{[]any{"wrb.fr", "jSf9Qc", inner}})
	body := []byte(")]}'\n\n" + string(frame))
	fh, wk, plan, err := parseGeminiBatchExecuteResponse(body, now)
	if err != nil {
		t.Fatalf("live jSf9Qc parse failed: %v", err)
	}
	if plan != "AI Pro" {
		t.Fatalf("expected plan AI Pro, got %q", plan)
	}
	if fh == nil || fh.UsedPercent != 93.0 {
		t.Fatalf("expected 5h used 93.0, got %+v", fh)
	}
	if wk == nil || wk.UsedPercent != 35.2 {
		t.Fatalf("expected weekly used 35.2, got %+v", wk)
	}

	// Clipboard / cURL / Session JSON credential extraction for Claude, ChatGPT, and Gemini
	curlClaude := `curl 'https://claude.ai/api/organizations' -H 'cookie: cf_clearance=abc; sessionKey=sk-ant-sid01-abcdefghijklmnopqrstuvwxyz; lastActiveOrg=org-uuid-1234'`
	updCl, _, okCl := ExtractCredentialFromText("claude", curlClaude)
	if !okCl || updCl.ClaudeSessionKey == nil || !strings.Contains(*updCl.ClaudeSessionKey, "sessionKey=sk-ant-sid01-") || updCl.ClaudeOrgID == nil || *updCl.ClaudeOrgID != "org-uuid-1234" {
		t.Fatalf("unexpected claude curl extract: ok=%v upd=%+v", okCl, updCl)
	}

	sessChatGPT := `{"user":{"email":"u@example.com"},"account":{"id":"acct-999"},"accessToken":"eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.signaturevalue12345"}`
	updCg, _, okCg := ExtractCredentialFromText("chatgpt", sessChatGPT)
	if !okCg || updCg.ChatGPTToken == nil || !strings.HasPrefix(*updCg.ChatGPTToken, "eyJhbGci") || updCg.ChatGPTAccountID == nil || *updCg.ChatGPTAccountID != "acct-999" {
		t.Fatalf("unexpected chatgpt session extract: ok=%v upd=%+v", okCg, updCg)
	}

	cmdCurlGemini := `curl ^"https://gemini.google.com/usage^" ^ -H ^"cookie: __Secure-1PSID=psid-val-1234567890; __Secure-1PSIDTS=psidts-val^"`
	updGm, _, okGm := ExtractCredentialFromText("gemini", cmdCurlGemini)
	if !okGm || updGm.GeminiCookie == nil || !strings.Contains(*updGm.GeminiCookie, "__Secure-1PSID=psid-val-1234567890") {
		t.Fatalf("unexpected gemini cmd curl extract: ok=%v upd=%+v", okGm, updGm)
	}
}

func TestSmartDynamicWindowsForCodexFreeAndAdditionalLimits(t *testing.T) {
	now := time.Date(2026, 12, 14, 12, 0, 0, 0, time.UTC)
	reset30d := now.Add(30 * 24 * time.Hour)
	reset7d := now.Add(7 * 24 * time.Hour)

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/backend-api/wham/usage" {
			_ = json.NewEncoder(w).Encode(map[string]any{
				"plan_type": "free",
				"rate_limit": map[string]any{
					"allowed":       true,
					"limit_reached": false,
					"primary_window": map[string]any{
						"used_percent":         0.0,
						"limit_window_seconds": 2592000,
						"reset_at":             reset30d.Unix(),
					},
					"secondary_window": nil,
				},
				"code_review_rate_limit": map[string]any{
					"primary_window": map[string]any{
						"used_percent":         12.0,
						"limit_window_seconds": 604800,
						"reset_at":             reset7d.Unix(),
					},
				},
				"rate_limit_reset_credits": map[string]any{
					"available_count": 1,
				},
			})
			return
		}
		w.WriteHeader(http.StatusNotFound)
	}))
	defer srv.Close()

	tmp := t.TempDir()
	mgr := New(filepath.Join(tmp, ".env"))
	mgr.homeDir = tmp
	mgr.nowFn = func() time.Time { return now }
	mgr.endpoints.ChatGPTBase = srv.URL

	q := mgr.fetchChatGPT(context.Background(), map[string]string{
		EnvChatGPTToken: "fake-jwt-token",
	})
	if q.Status != "ok" {
		t.Fatalf("expected ok, got %+v", q)
	}
	if len(q.Windows) != 2 {
		t.Fatalf("expected 2 dynamic windows (30d codex + 7d code review), got %d: %+v", len(q.Windows), q.Windows)
	}
	if q.Windows[0].Label != "Codex 30 天额度" {
		t.Fatalf("expected human readable 'Codex 30 天额度', got %q", q.Windows[0].Label)
	}
	if q.Windows[1].Label != "代码审查 7 天额度" {
		t.Fatalf("expected '代码审查 7 天额度', got %q", q.Windows[1].Label)
	}
	if q.Weekly != nil {
		t.Fatalf("expected Weekly to remain nil when secondary_window is null, got %+v", q.Weekly)
	}
	if !strings.Contains(q.ScopeLabel, "Codex") || !strings.Contains(q.ExtraLabel, "可用重置券: 1") {
		t.Fatalf("unexpected scope/extra labels: scope=%q extra=%q", q.ScopeLabel, q.ExtraLabel)
	}
}

func TestGeminiExpiredSessionDetectionAndCookieRotation(t *testing.T) {
	now := time.Date(2026, 12, 14, 14, 30, 0, 0, time.UTC)

	// 1. Logged-out HTTP 200 page containing ServiceLogin should report expired session clearly
	srvExpired := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = w.Write([]byte(`<html><a href="` + httpsScheme + `accounts.google.com/ServiceLogin">Sign in</a></html>`))
	}))
	defer srvExpired.Close()

	tmp := t.TempDir()
	envPath := filepath.Join(tmp, ".env")
	mgr := New(envPath)
	mgr.homeDir = tmp
	mgr.nowFn = func() time.Time { return now }
	mgr.endpoints.GeminiWebBase = srvExpired.URL

	qExp := mgr.fetchGemini(context.Background(), map[string]string{
		EnvGeminiCookie: "__Secure-1PSID=old-psid; __Secure-1PSIDTS=expired-ts",
	})
	if qExp.Status != "error" || !strings.Contains(qExp.Error, "登录态已过期") {
		t.Fatalf("expected expired session error, got %+v", qExp)
	}

	// 1b. Logged-in HTML also embeds ServiceLogin in account switcher; must NOT false-positive when SNlM0e is present
	srvLoggedIn := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/usage" {
			_, _ = w.Write([]byte(`<html><a href="` + httpsScheme + `accounts.google.com/ServiceLogin">Add</a><script>{"SNlM0e":"tok-valid","cfb2h":"bl-1"}</script></html>`))
			return
		}
		if strings.Contains(r.URL.Path, "batchexecute") {
			inner := `[2,[[1440,0.4,1,[[1797243288,912090000]],null,null,2400],[30237,0.375,2,[[1797650088,912155000]],null,null,48384]],false]`
			frame, _ := json.Marshal([]any{[]any{"wrb.fr", "jSf9Qc", inner}})
			_, _ = w.Write([]byte(")]}'\n\n" + string(frame)))
			return
		}
		w.WriteHeader(http.StatusNotFound)
	}))
	defer srvLoggedIn.Close()
	mgr.endpoints.GeminiWebBase = srvLoggedIn.URL
	qOk := mgr.fetchGemini(context.Background(), map[string]string{
		EnvGeminiCookie: "__Secure-1PSID=valid-psid; __Secure-1PSIDTS=valid-ts",
	})
	if qOk.Status != "ok" || qOk.FiveHour == nil || qOk.FiveHour.UsedPercent != 40.0 || qOk.Weekly == nil || qOk.Weekly.UsedPercent != 37.5 {
		t.Fatalf("expected valid Gemini quota even when HTML contains ServiceLogin link, got %+v 5h=%+v wk=%+v", qOk, qOk.FiveHour, qOk.Weekly)
	}

	// 2. Set-Cookie rotation should update __Secure-1PSIDTS in .env
	merged, changed := mergeCookieHeaderWithSetCookies(
		"__Secure-1PSID=keep-psid; __Secure-1PSIDTS=old-ts; SIDCC=old-sidcc",
		[]*http.Cookie{
			{Name: "__Secure-1PSIDTS", Value: "new-rotated-ts"},
			{Name: "SIDCC", Value: "new-sidcc"},
		},
	)
	if !changed || !strings.Contains(merged, "__Secure-1PSID=keep-psid") || !strings.Contains(merged, "__Secure-1PSIDTS=new-rotated-ts") {
		t.Fatalf("unexpected merged cookie: changed=%v merged=%q", changed, merged)
	}
	mgr.persistRotatedGeminiCookie(merged)
	savedEnv := mgr.loadEnvValues()
	if savedEnv[EnvGeminiCookie] != merged {
		t.Fatalf("expected persisted rotated cookie %q, got %q", merged, savedEnv[EnvGeminiCookie])
	}
}
