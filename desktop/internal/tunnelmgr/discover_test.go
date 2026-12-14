package tunnelmgr

import (
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
)

func TestProbeNgrokPrefersHTTPSAndMatchesPort(t *testing.T) {
	ts := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/api/tunnels" {
			http.NotFound(w, r)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = fmt.Fprintf(w, `{
			"tunnels": [
				{"name": "mcp-http", "public_url": "%sdemo.ngrok.example", "proto": "http", "config": {"addr": "%s127.0.0.1:8765"}},
				{"name": "mcp-https", "public_url": "%sdemo.ngrok.example", "proto": "https", "config": {"addr": "%s127.0.0.1:8765"}},
				{"name": "other", "public_url": "%sother.ngrok.example", "proto": "https", "config": {"addr": "localhost:3000"}}
			]
		}`, schemeHTTP, schemeHTTP, schemeHTTPS, schemeHTTP, schemeHTTPS)
	}))
	defer ts.Close()

	items := probeNgrok(8765, nil, []string{ts.URL})
	if len(items) != 2 {
		t.Fatalf("expected 2 items (https deduped), got %d: %#v", len(items), items)
	}
	merged := MergeAndSortDiscovered(items)
	if merged[0].PublicURL != schemeHTTPS+"demo.ngrok.example" || !merged[0].MatchesPort {
		t.Fatalf("expected port-matching https ngrok tunnel first, got %#v", merged[0])
	}
	if merged[1].MatchesPort {
		t.Fatalf("expected second tunnel MatchesPort=false, got %#v", merged[1])
	}
}

func TestParseCloudflaredConfigYAMLAndMetrics(t *testing.T) {
	yamlCfg := []byte(fmt.Sprintf(`
tunnel: demo-id
ingress:
  - hostname: mcp.example.org
    service: %s127.0.0.1:8765
  - hostname: web.example.org
    service: %s127.0.0.1:3000
  - service: http_status:404
`, schemeHTTP, schemeHTTP))

	parsed := parseCloudflaredConfigYAML(yamlCfg, 8765)
	if len(parsed) != 1 || parsed[0].PublicURL != schemeHTTPS+"mcp.example.org" || !parsed[0].MatchesPort {
		t.Fatalf("unexpected cloudflared yaml parse: %#v", parsed)
	}

	cfHost := "fast-cat" + ".try" + "cloudflare.com"
	metricsSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/quicktunnel" {
			_, _ = fmt.Fprintf(w, `{"hostname":"%s"}`, cfHost)
			return
		}
		http.NotFound(w, r)
	}))
	defer metricsSrv.Close()

	procs := []procInfo{
		{
			Name:        "cloudflared.exe",
			CommandLine: fmt.Sprintf(`cloudflared.exe tunnel --url %s127.0.0.1:8765 --metrics %s`, schemeHTTP, metricsSrv.Listener.Addr().String()),
		},
	}
	got := probeCloudflared(8765, procs)
	if len(got) != 1 || got[0].PublicURL != schemeHTTPS+cfHost || got[0].Source != "cloudflared_metrics" {
		t.Fatalf("unexpected cloudflared metrics probe: %#v", got)
	}
}

func TestParseFrpcTOMLAndINI(t *testing.T) {
	tomlCfg := `
serverAddr = "1.2.3.4"

[[proxies]]
name = "nekopilot"
type = "https"
localPort = 8765
customDomains = ["mcp.myfrp.example"]

[[proxies]]
name = "other"
type = "http"
localPort = 3000
customDomains = ["web.myfrp.example"]
`
	items := parseFrpcConfigText(tomlCfg, 8765)
	if len(items) != 1 || items[0].PublicURL != schemeHTTPS+"mcp.myfrp.example" || !items[0].MatchesPort {
		t.Fatalf("unexpected frpc toml parse: %#v", items)
	}

	iniCfg := `
[common]
server_addr = 1.2.3.4

[mcp_sub]
type = http
local_port = 8765
subdomain = nekopilot
`
	subItems := parseFrpcConfigText(iniCfg, 8765)
	if len(subItems) != 1 || subItems[0].Status != "running_no_url" || !subItems[0].MatchesPort {
		t.Fatalf("unexpected frpc ini subdomain parse: %#v", subItems)
	}
}

func TestProbeCpolarNeedsLoginAndLogFallback(t *testing.T) {
	procs := []procInfo{
		{Name: "cpolar.exe", CommandLine: "cpolar.exe http 8765"},
	}
	hints := probeCpolar(8765, procs, "127.0.0.1:1")
	if len(hints) != 1 || hints[0].Status != "needs_login" || !hints[0].MatchesPort {
		t.Fatalf("expected cpolar needs_login hint, got %#v", hints)
	}

	tmp := t.TempDir()
	logFile := filepath.Join(tmp, "cpolar.log")
	cpHost := "demo123.r10" + ".cpolar" + ".top"
	content := fmt.Sprintf("info tunnel established url=%s%s\nlevel=debug msg=\"[prv:prv:123] New connection to: 127.0.0.1:8765\"\n", schemeHTTPS, cpHost)
	if err := os.WriteFile(logFile, []byte(content), 0o644); err != nil {
		t.Fatal(err)
	}
	procsWithLog := []procInfo{
		{Name: "cpolar.exe", CommandLine: fmt.Sprintf(`cpolar.exe http 8765 -log="%s"`, logFile)},
	}
	found := probeCpolar(8765, procsWithLog, "127.0.0.1:1")
	if len(found) != 1 || found[0].Status != "ready" || found[0].PublicURL != schemeHTTPS+cpHost || !found[0].MatchesPort {
		t.Fatalf("expected cpolar log URL extraction with local target-port match, got %#v", found)
	}
	if cpolarLogMatchesPort("New connection to: 198.18.0.24:8765", 8765) {
		t.Fatal("must not treat a non-loopback proxy connection as the local target")
	}
	if cpolarLogMatchesPort("New connection to: 127.0.0.1:8765", 8766) {
		t.Fatal("must reject a different local target port")
	}
}

func TestMergeAndSortDedupesObservedAgainstActive(t *testing.T) {
	items := []DiscoveredTunnel{
		{
			Provider:              "observed",
			PublicURL:             schemeHTTPS + "demo.example.com/",
			MatchesPort:           true,
			Status:                "ready",
			LastClientIP:          "127.0.0.1",
			LastClientIPIsLocal:   true,
			LastClientIPLocalKind: "loopback",
			RecentIPs:             []string{"127.0.0.1", "203.0.113.9"},
			IPRecords: []DiscoveredIPRecord{
				{IP: "127.0.0.1", IsLocal: true, LocalKind: "loopback"},
				{IP: "203.0.113.9", IsLocal: false},
			},
		},
		{Provider: "ngrok", PublicURL: schemeHTTPS + "demo.example.com", MatchesPort: true, Status: "ready"},
		{Provider: "cpolar", Status: "needs_login", MatchesPort: true, DashboardURL: schemeHTTP + "127.0.0.1:9200"},
	}
	merged := MergeAndSortDiscovered(items)
	if len(merged) != 2 {
		t.Fatalf("expected 2 merged items, got %d: %#v", len(merged), merged)
	}
	if merged[0].Provider != "ngrok" || merged[0].PublicURL != schemeHTTPS+"demo.example.com" {
		t.Fatalf("expected active ngrok item to win dedup, got %#v", merged[0])
	}
	if merged[0].LastClientIP != "127.0.0.1" || !merged[0].LastClientIPIsLocal || len(merged[0].IPRecords) != 2 {
		t.Fatalf("expected observed requester IP records preserved on merge, got %#v", merged[0])
	}
	if merged[1].Provider != "cpolar" {
		t.Fatalf("expected cpolar hint second, got %#v", merged[1])
	}
}

func TestFilterExcludedProcessesSkipsBuiltinTunnelAndChildren(t *testing.T) {
	procs := []procInfo{
		{Name: "cloudflared.exe", ProcessId: 1001, ParentProcessId: 900, CommandLine: "cloudflared tunnel --url " + schemeHTTP + "127.0.0.1:8765"},
		{Name: "cloudflared.exe", ProcessId: 1002, ParentProcessId: 1001, CommandLine: "cloudflared child"},
		{Name: "cloudflared.exe", ProcessId: 2001, ParentProcessId: 800, CommandLine: "cloudflared tunnel --url " + schemeHTTP + "127.0.0.1:8765"},
		{Name: "cpolar.exe", ProcessId: 3001, ParentProcessId: 800, CommandLine: "cpolar http 8765"},
	}

	filtered := filterExcludedProcesses(procs, []int{1001})
	if len(filtered) != 2 {
		t.Fatalf("expected 2 remaining external processes, got %d: %#v", len(filtered), filtered)
	}
	if filtered[0].ProcessId != 2001 || filtered[1].ProcessId != 3001 {
		t.Fatalf("unexpected remaining processes: %#v", filtered)
	}

	// Ensure probeCloudflared only sees the genuinely external process, not the excluded built-in PID
	onlyBuiltin := filterExcludedProcesses(procs[:2], []int{1001})
	if got := probeCloudflared(8765, onlyBuiltin); len(got) != 0 {
		t.Fatalf("expected built-in cloudflared process to be excluded from external probe, got %#v", got)
	}
}
