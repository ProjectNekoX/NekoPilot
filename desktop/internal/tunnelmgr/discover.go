package tunnelmgr

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"gopkg.in/yaml.v3"
)

const (
	schemeHTTP  = "http" + "://"
	schemeHTTPS = "https" + "://"
)

type DiscoveredIPRecord struct {
	IP            string   `json:"ip"`
	IsLocal       bool     `json:"is_local"`
	LocalKind     string   `json:"local_kind"`
	Subnet        string   `json:"subnet"`
	Hits          int      `json:"hits"`
	LastSeenAt    float64  `json:"last_seen_at"`
	Clients       []string `json:"clients"`
	Authenticated bool     `json:"authenticated"`
}

type DiscoveredClientSummary struct {
	ClientID      string  `json:"client_id"`
	Label         string  `json:"label"`
	Hits          int     `json:"hits"`
	UniqueIPs     int     `json:"unique_ips"`
	LastSeenAt    float64 `json:"last_seen_at"`
	Authenticated bool    `json:"authenticated"`
	HasLocalIP    bool    `json:"has_local_ip"`
}

type DiscoveredTunnel struct {
	Provider              string                    `json:"provider"`      // ngrok | cloudflared | frpc | cpolar | observed | builtin
	Name                  string                    `json:"name"`          // human-readable label
	PublicURL             string                    `json:"public_url"`    // public HTTPS root URL (empty when needs_login / unknown)
	TargetAddr            string                    `json:"target_addr"`   // local forwarded address e.g. 127.0.0.1:8765
	MatchesPort           bool                      `json:"matches_port"`  // true if forwarding to current MCP data port
	Source                string                    `json:"source"`        // ngrok_api | cloudflared_metrics | cloudflared_config | frpc_config | cpolar_process | host_header | forwarded_header | builtin
	Status                string                    `json:"status"`        // ready | needs_login | running_no_url
	DashboardURL          string                    `json:"dashboard_url"` // local management panel URL when available
	Detail                string                    `json:"detail"`
	LastClientIP          string                    `json:"last_client_ip,omitempty"`
	LastClientIPIsLocal   bool                      `json:"last_client_ip_is_local,omitempty"`
	LastClientIPLocalKind string                    `json:"last_client_ip_local_kind,omitempty"`
	RecentIPs             []string                  `json:"recent_ips,omitempty"`
	IPRecords             []DiscoveredIPRecord      `json:"ip_records,omitempty"`
	ClientSummaries       []DiscoveredClientSummary `json:"client_summaries,omitempty"`
	HasLocalIP            bool                      `json:"has_local_ip,omitempty"`
	UnauthenticatedHits   int                       `json:"unauthenticated_hits,omitempty"`
}

type TunnelDiscoveryResult struct {
	TargetPort int                `json:"target_port"`
	ScannedAt  string             `json:"scanned_at"`
	Items      []DiscoveredTunnel `json:"items"`
}

type procInfo struct {
	Name            string `json:"Name"`
	ProcessId       int    `json:"ProcessId"`
	ParentProcessId int    `json:"ParentProcessId"`
	CommandLine     string `json:"CommandLine"`
	ExecutablePath  string `json:"ExecutablePath"`
}

var (
	cpolarURLRe = regexp.MustCompile(`https?://[a-zA-Z0-9.-]+\.cpolar\.(?:top|cn|io)`)
	flagValRe   = regexp.MustCompile(`(?:--?)(config|c|metrics|url|log)(?:=|\s+)(?:"([^"]+)"|'([^']+)'|(\S+))`)
	tomlKeyRe   = regexp.MustCompile(`^\s*([A-Za-z0-9_]+)\s*=\s*(.+?)\s*$`)
)

func filterExcludedProcesses(procs []procInfo, excludePIDs []int) []procInfo {
	if len(procs) == 0 || len(excludePIDs) == 0 {
		return procs
	}
	excluded := make(map[int]bool, len(excludePIDs))
	for _, pid := range excludePIDs {
		if pid > 0 {
			excluded[pid] = true
		}
	}
	if len(excluded) == 0 {
		return procs
	}
	out := make([]procInfo, 0, len(procs))
	for _, p := range procs {
		if excluded[p.ProcessId] || (p.ParentProcessId > 0 && excluded[p.ParentProcessId]) {
			continue
		}
		out = append(out, p)
	}
	return out
}

// DiscoverLocalTunnels concurrently probes ngrok, cloudflared, frpc, and cpolar on the local machine.
// Any process matching excludePIDs (or spawned directly by them, e.g. NekoPilot's built-in managed tunnel)
// is skipped so built-in tunnels are not duplicated as external processes.
func DiscoverLocalTunnels(targetPort int, repoRoot string, fallbackFrpConfig string, excludePIDs ...int) TunnelDiscoveryResult {
	res := TunnelDiscoveryResult{
		TargetPort: targetPort,
		ScannedAt:  time.Now().Format(time.RFC3339),
		Items:      []DiscoveredTunnel{},
	}
	procs := filterExcludedProcesses(listTunnelProcesses(), excludePIDs)

	var (
		mu    sync.Mutex
		wg    sync.WaitGroup
		found []DiscoveredTunnel
	)
	addItems := func(items ...DiscoveredTunnel) {
		if len(items) == 0 {
			return
		}
		mu.Lock()
		found = append(found, items...)
		mu.Unlock()
	}

	ngrokBases := []string{
		schemeHTTP + "127.0.0.1:4040",
		schemeHTTP + "127.0.0.1:4041",
	}

	wg.Add(4)
	go func() {
		defer wg.Done()
		addItems(probeNgrok(targetPort, procs, ngrokBases)...)
	}()
	go func() {
		defer wg.Done()
		addItems(probeCloudflared(targetPort, procs)...)
	}()
	go func() {
		defer wg.Done()
		addItems(probeFrpc(targetPort, procs, repoRoot, fallbackFrpConfig)...)
	}()
	go func() {
		defer wg.Done()
		addItems(probeCpolar(targetPort, procs, "127.0.0.1:9200")...)
	}()
	wg.Wait()

	res.Items = MergeAndSortDiscovered(found)
	return res
}

// MergeAndSortDiscovered deduplicates discovered tunnels by normalized PublicURL (or provider+status)
// and orders port-matching ready URLs first.
func MergeAndSortDiscovered(items []DiscoveredTunnel) []DiscoveredTunnel {
	out := make([]DiscoveredTunnel, 0, len(items))
	urlIdx := make(map[string]int)
	hintSeen := make(map[string]bool)

	for _, it := range items {
		it.PublicURL = strings.TrimRight(strings.TrimSpace(it.PublicURL), "/")
		if it.PublicURL != "" {
			key := strings.ToLower(it.PublicURL)
			if idx, ok := urlIdx[key]; ok {
				prev := out[idx]
				if (prev.Provider == "observed" && it.Provider != "observed") || (!prev.MatchesPort && it.MatchesPort) {
					// Preserve passively observed requester IP history when upgrading to an active probe
					if it.LastClientIP == "" && prev.LastClientIP != "" {
						it.LastClientIP = prev.LastClientIP
						it.LastClientIPIsLocal = prev.LastClientIPIsLocal
						it.LastClientIPLocalKind = prev.LastClientIPLocalKind
					}
					if len(it.RecentIPs) == 0 && len(prev.RecentIPs) > 0 {
						it.RecentIPs = prev.RecentIPs
					}
					if len(it.IPRecords) == 0 && len(prev.IPRecords) > 0 {
						it.IPRecords = prev.IPRecords
					}
					if len(it.ClientSummaries) == 0 && len(prev.ClientSummaries) > 0 {
						it.ClientSummaries = prev.ClientSummaries
					}
					if !it.HasLocalIP && prev.HasLocalIP {
						it.HasLocalIP = true
					}
					if it.UnauthenticatedHits == 0 && prev.UnauthenticatedHits > 0 {
						it.UnauthenticatedHits = prev.UnauthenticatedHits
					}
					out[idx] = it
				} else {
					if prev.LastClientIP == "" && it.LastClientIP != "" {
						prev.LastClientIP = it.LastClientIP
						prev.LastClientIPIsLocal = it.LastClientIPIsLocal
						prev.LastClientIPLocalKind = it.LastClientIPLocalKind
					}
					if len(prev.RecentIPs) == 0 && len(it.RecentIPs) > 0 {
						prev.RecentIPs = it.RecentIPs
					}
					if len(prev.IPRecords) == 0 && len(it.IPRecords) > 0 {
						prev.IPRecords = it.IPRecords
					}
					if len(prev.ClientSummaries) == 0 && len(it.ClientSummaries) > 0 {
						prev.ClientSummaries = it.ClientSummaries
					}
					if !prev.HasLocalIP && it.HasLocalIP {
						prev.HasLocalIP = true
					}
					if prev.UnauthenticatedHits == 0 && it.UnauthenticatedHits > 0 {
						prev.UnauthenticatedHits = it.UnauthenticatedHits
					}
					out[idx] = prev
				}
				continue
			}
			urlIdx[key] = len(out)
			out = append(out, it)
			continue
		}
		hintKey := fmt.Sprintf("%s|%s|%s", it.Provider, it.Status, it.DashboardURL)
		if hintSeen[hintKey] {
			continue
		}
		hintSeen[hintKey] = true
		out = append(out, it)
	}

	rank := func(it DiscoveredTunnel) int {
		score := 0
		if it.Status == "ready" && it.PublicURL != "" {
			score += 100
		} else if it.Status == "needs_login" {
			score += 40
		} else {
			score += 20
		}
		if it.MatchesPort {
			score += 50
		}
		if strings.HasPrefix(strings.ToLower(it.PublicURL), schemeHTTPS) {
			score += 10
		}
		if it.Provider == "builtin" {
			score += 5
		}
		return score
	}
	sort.SliceStable(out, func(i, j int) bool {
		return rank(out[i]) > rank(out[j])
	})
	return out
}

func listTunnelProcesses() []procInfo {
	ctx, cancel := context.WithTimeout(context.Background(), 2500*time.Millisecond)
	defer cancel()
	ps := `[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; ` +
		`$p = @(Get-CimInstance Win32_Process -Filter "Name='ngrok.exe' OR Name='cloudflared.exe' OR Name='frpc.exe' OR Name='cpolar.exe'" -ErrorAction SilentlyContinue | Select-Object Name,ProcessId,ParentProcessId,CommandLine,ExecutablePath); ` +
		`if ($p.Count -eq 0) { '[]' } else { ConvertTo-Json -InputObject $p -Compress }`
	cmd := exec.CommandContext(ctx, "powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps)
	cmd.SysProcAttr = &syscall.SysProcAttr{
		HideWindow:    true,
		CreationFlags: 0x08000000,
	}
	out, err := cmd.Output()
	if err != nil {
		return nil
	}
	raw := strings.TrimSpace(string(out))
	if raw == "" || raw == "null" {
		return nil
	}
	var list []procInfo
	if strings.HasPrefix(raw, "[") {
		_ = json.Unmarshal([]byte(raw), &list)
	} else {
		var single procInfo
		if json.Unmarshal([]byte(raw), &single) == nil && single.Name != "" {
			list = append(list, single)
		}
	}
	return list
}

func hasProcess(procs []procInfo, exeName string) []procInfo {
	target := strings.ToLower(exeName)
	var matched []procInfo
	for _, p := range procs {
		if strings.ToLower(strings.TrimSpace(p.Name)) == target {
			matched = append(matched, p)
		}
	}
	return matched
}

func addrMatchesPort(addr string, targetPort int) bool {
	if targetPort <= 0 {
		return false
	}
	s := strings.TrimSpace(addr)
	if s == "" {
		return false
	}
	portStr := strconv.Itoa(targetPort)
	if s == portStr {
		return true
	}
	if strings.Contains(s, "://") {
		if u, err := url.Parse(s); err == nil {
			if u.Port() == portStr {
				return true
			}
		}
	}
	if _, p, err := net.SplitHostPort(s); err == nil && p == portStr {
		return true
	}
	return strings.HasSuffix(s, ":"+portStr)
}

func extractCmdFlags(cmdLine string) map[string]string {
	flags := make(map[string]string)
	for _, m := range flagValRe.FindAllStringSubmatch(cmdLine, -1) {
		key := strings.ToLower(m[1])
		val := m[2]
		if val == "" {
			val = m[3]
		}
		if val == "" {
			val = m[4]
		}
		flags[key] = strings.TrimSpace(val)
	}
	return flags
}

// --- Probe 1: ngrok ---

type ngrokAPITunnels struct {
	Tunnels []struct {
		Name      string `json:"name"`
		PublicURL string `json:"public_url"`
		Proto     string `json:"proto"`
		Config    struct {
			Addr string `json:"addr"`
		} `json:"config"`
	} `json:"tunnels"`
}

func probeNgrok(targetPort int, procs []procInfo, apiBases []string) []DiscoveredTunnel {
	client := &http.Client{Timeout: 650 * time.Millisecond}
	var out []DiscoveredTunnel
	httpsSeenByAddr := make(map[string]bool)

	for _, base := range apiBases {
		resp, err := client.Get(strings.TrimRight(base, "/") + "/api/tunnels")
		if err != nil {
			continue
		}
		body, readErr := io.ReadAll(io.LimitReader(resp.Body, 256*1024))
		resp.Body.Close()
		if readErr != nil || resp.StatusCode != http.StatusOK {
			continue
		}
		var parsed ngrokAPITunnels
		if json.Unmarshal(body, &parsed) != nil {
			continue
		}
		for _, t := range parsed.Tunnels {
			if strings.HasPrefix(strings.ToLower(t.PublicURL), schemeHTTPS) {
				httpsSeenByAddr[strings.TrimSpace(t.Config.Addr)] = true
			}
		}
		for _, t := range parsed.Tunnels {
			pub := strings.TrimRight(strings.TrimSpace(t.PublicURL), "/")
			if pub == "" {
				continue
			}
			if strings.HasPrefix(strings.ToLower(pub), schemeHTTP) && httpsSeenByAddr[strings.TrimSpace(t.Config.Addr)] {
				continue
			}
			matches := addrMatchesPort(t.Config.Addr, targetPort)
			detail := fmt.Sprintf("由本机 ngrok API (%s) 直接探测", strings.TrimPrefix(base, schemeHTTP))
			if !matches && t.Config.Addr != "" {
				detail += fmt.Sprintf("（当前转发至 %s，与数据端口 %d 不同）", t.Config.Addr, targetPort)
			}
			out = append(out, DiscoveredTunnel{
				Provider:     "ngrok",
				Name:         fmt.Sprintf("ngrok · %s", fallbackStr(t.Name, "tunnel")),
				PublicURL:    pub,
				TargetAddr:   t.Config.Addr,
				MatchesPort:  matches,
				Source:       "ngrok_api",
				Status:       "ready",
				DashboardURL: base,
				Detail:       detail,
			})
		}
	}

	if len(out) == 0 && len(hasProcess(procs, "ngrok.exe")) > 0 {
		out = append(out, DiscoveredTunnel{
			Provider:     "ngrok",
			Name:         "ngrok 本地进程",
			Status:       "running_no_url",
			Source:       "ngrok_process",
			DashboardURL: schemeHTTP + "127.0.0.1:4040",
			Detail:       "检测到 ngrok.exe 正在运行，但未能连接本机管理接口 127.0.0.1:4040/4041（可能未启用 inspect 或隧道尚未就绪）。",
		})
	}
	return out
}

// --- Probe 2: cloudflared ---

type cloudflaredIngressConfig struct {
	Ingress []struct {
		Hostname string `yaml:"hostname"`
		Service  string `yaml:"service"`
	} `yaml:"ingress"`
}

func parseCloudflaredConfigYAML(data []byte, targetPort int) []DiscoveredTunnel {
	var cfg cloudflaredIngressConfig
	if yaml.Unmarshal(data, &cfg) != nil {
		return nil
	}
	var out []DiscoveredTunnel
	for _, ing := range cfg.Ingress {
		host := strings.TrimSpace(ing.Hostname)
		if host == "" {
			continue
		}
		if !addrMatchesPort(ing.Service, targetPort) {
			continue
		}
		out = append(out, DiscoveredTunnel{
			Provider:    "cloudflared",
			Name:        "Cloudflare Named Tunnel",
			PublicURL:   schemeHTTPS + host,
			TargetAddr:  ing.Service,
			MatchesPort: true,
			Source:      "cloudflared_config",
			Status:      "ready",
			Detail:      fmt.Sprintf("从 cloudflared 配置文件解析（转发至 %s）", ing.Service),
		})
	}
	return out
}

func probeCloudflared(targetPort int, procs []procInfo) []DiscoveredTunnel {
	cfProcs := hasProcess(procs, "cloudflared.exe")
	if len(cfProcs) == 0 {
		return nil
	}
	client := &http.Client{Timeout: 650 * time.Millisecond}
	var out []DiscoveredTunnel

	for _, p := range cfProcs {
		flags := extractCmdFlags(p.CommandLine)
		targetURL := flags["url"]
		matchesPort := addrMatchesPort(targetURL, targetPort)
		foundForProc := false

		if metricsAddr := flags["metrics"]; metricsAddr != "" {
			if strings.HasPrefix(metricsAddr, ":") {
				metricsAddr = "127.0.0.1" + metricsAddr
			}
			if !strings.HasPrefix(metricsAddr, schemeHTTP) && !strings.HasPrefix(metricsAddr, schemeHTTPS) {
				metricsAddr = schemeHTTP + metricsAddr
			}
			if resp, err := client.Get(strings.TrimRight(metricsAddr, "/") + "/quicktunnel"); err == nil {
				body, readErr := io.ReadAll(io.LimitReader(resp.Body, 64*1024))
				resp.Body.Close()
				if readErr == nil && resp.StatusCode == http.StatusOK {
					var qt struct {
						Hostname string `json:"hostname"`
					}
					if json.Unmarshal(body, &qt) == nil && strings.TrimSpace(qt.Hostname) != "" {
						out = append(out, DiscoveredTunnel{
							Provider:    "cloudflared",
							Name:        "Cloudflare Quick Tunnel",
							PublicURL:   schemeHTTPS + strings.TrimSpace(qt.Hostname),
							TargetAddr:  targetURL,
							MatchesPort: matchesPort || targetURL == "",
							Source:      "cloudflared_metrics",
							Status:      "ready",
							Detail:      "通过 cloudflared --metrics 接口实时读取公网域名",
						})
						foundForProc = true
					}
				}
			}
		}

		cfgPath := flags["config"]
		if cfgPath == "" {
			cfgPath = flags["c"]
		}
		if cfgPath == "" && strings.Contains(strings.ToLower(p.CommandLine), " run ") {
			if home, err := os.UserHomeDir(); err == nil {
				cand := filepath.Join(home, ".cloudflared", "config.yml")
				if _, stErr := os.Stat(cand); stErr == nil {
					cfgPath = cand
				}
			}
		}
		if cfgPath != "" {
			if data, err := os.ReadFile(cfgPath); err == nil {
				parsed := parseCloudflaredConfigYAML(data, targetPort)
				if len(parsed) > 0 {
					out = append(out, parsed...)
					foundForProc = true
				}
			}
		}

		if !foundForProc {
			detail := "检测到外部 cloudflared 进程运行中"
			if targetURL != "" {
				detail += fmt.Sprintf("（指向 %s）", targetURL)
			}
			detail += "，未开启 --metrics 接口无法直接读取随机域名；外部访问一次后将自动捕获，或在下方使用内置 Cloudflare Tunnel 启动。"
			out = append(out, DiscoveredTunnel{
				Provider:    "cloudflared",
				Name:        "Cloudflare 外部进程",
				TargetAddr:  targetURL,
				MatchesPort: matchesPort,
				Source:      "cloudflared_process",
				Status:      "running_no_url",
				Detail:      detail,
			})
		}
	}
	return out
}

// --- Probe 3: frpc ---

func parseFrpcConfigText(text string, targetPort int) []DiscoveredTunnel {
	lines := strings.Split(strings.ReplaceAll(text, "\r\n", "\n"), "\n")
	type proxyBlock struct {
		name          string
		proxyType     string
		localPort     int
		customDomains []string
		subdomain     string
	}
	var blocks []proxyBlock
	var cur *proxyBlock

	flush := func() {
		if cur != nil {
			blocks = append(blocks, *cur)
			cur = nil
		}
	}

	for _, rawLine := range lines {
		line := strings.TrimSpace(rawLine)
		if line == "" || strings.HasPrefix(line, "#") || strings.HasPrefix(line, ";") {
			continue
		}
		if idx := strings.Index(line, " #"); idx >= 0 {
			line = strings.TrimSpace(line[:idx])
		}
		if strings.HasPrefix(line, "[[proxies]]") {
			flush()
			cur = &proxyBlock{}
			continue
		}
		if strings.HasPrefix(line, "[") && strings.HasSuffix(line, "]") && !strings.HasPrefix(line, "[[") {
			flush()
			sec := strings.TrimSpace(line[1 : len(line)-1])
			if strings.ToLower(sec) != "common" {
				cur = &proxyBlock{name: sec}
			}
			continue
		}
		if cur == nil {
			continue
		}
		m := tomlKeyRe.FindStringSubmatch(line)
		if len(m) != 3 {
			continue
		}
		key := strings.ToLower(strings.TrimSpace(m[1]))
		val := strings.TrimSpace(m[2])
		unq := strings.Trim(val, `"'`)

		switch key {
		case "name":
			cur.name = unq
		case "type":
			cur.proxyType = strings.ToLower(unq)
		case "localport", "local_port":
			if n, err := strconv.Atoi(unq); err == nil {
				cur.localPort = n
			}
		case "subdomain":
			cur.subdomain = unq
		case "customdomains", "custom_domains":
			cleaned := strings.Trim(val, "[]")
			for _, part := range strings.Split(cleaned, ",") {
				d := strings.Trim(strings.TrimSpace(part), `"'`)
				if d != "" {
					cur.customDomains = append(cur.customDomains, d)
				}
			}
		}
	}
	flush()

	var out []DiscoveredTunnel
	for _, b := range blocks {
		if b.localPort != targetPort {
			continue
		}
		if len(b.customDomains) > 0 {
			for _, dom := range b.customDomains {
				out = append(out, DiscoveredTunnel{
					Provider:    "frpc",
					Name:        fmt.Sprintf("FRP · %s", fallbackStr(b.name, "proxy")),
					PublicURL:   schemeHTTPS + dom,
					TargetAddr:  fmt.Sprintf("127.0.0.1:%d", b.localPort),
					MatchesPort: true,
					Source:      "frpc_config",
					Status:      "ready",
					Detail:      fmt.Sprintf("从 frpc 配置解析到自定义域名（localPort=%d）", b.localPort),
				})
			}
		} else if b.subdomain != "" {
			out = append(out, DiscoveredTunnel{
				Provider:    "frpc",
				Name:        fmt.Sprintf("FRP · %s", fallbackStr(b.name, b.subdomain)),
				TargetAddr:  fmt.Sprintf("127.0.0.1:%d", b.localPort),
				MatchesPort: true,
				Source:      "frpc_config",
				Status:      "running_no_url",
				Detail:      fmt.Sprintf("已匹配到 localPort=%d 的子域 '%s'，请结合你的 frps 根域名补全完整 HTTPS 地址。", b.localPort, b.subdomain),
			})
		}
	}
	return out
}

func probeFrpc(targetPort int, procs []procInfo, repoRoot string, fallbackFrpConfig string) []DiscoveredTunnel {
	frpProcs := hasProcess(procs, "frpc.exe")
	if len(frpProcs) == 0 {
		return nil
	}
	var out []DiscoveredTunnel
	seenCfg := make(map[string]bool)

	for _, p := range frpProcs {
		flags := extractCmdFlags(p.CommandLine)
		cfgPath := flags["c"]
		if cfgPath == "" {
			cfgPath = flags["config"]
		}
		if cfgPath == "" {
			cfgPath = fallbackFrpConfig
		}
		if cfgPath != "" && !filepath.IsAbs(cfgPath) {
			if p.ExecutablePath != "" {
				cand := filepath.Join(filepath.Dir(p.ExecutablePath), cfgPath)
				if _, err := os.Stat(cand); err == nil {
					cfgPath = cand
				}
			}
			if !filepath.IsAbs(cfgPath) && repoRoot != "" {
				cfgPath = filepath.Join(repoRoot, cfgPath)
			}
		}
		if cfgPath != "" && !seenCfg[cfgPath] {
			seenCfg[cfgPath] = true
			if data, err := os.ReadFile(cfgPath); err == nil {
				out = append(out, parseFrpcConfigText(string(data), targetPort)...)
			}
		}
	}

	if len(out) == 0 {
		out = append(out, DiscoveredTunnel{
			Provider: "frpc",
			Name:     "frpc 本地进程",
			Status:   "running_no_url",
			Source:   "frpc_process",
			Detail:   fmt.Sprintf("检测到 frpc.exe 正在运行，但未在配置文件中找到指向端口 %d 的 customDomains。", targetPort),
		})
	}
	return out
}

// --- Probe 4: cpolar ---

// cpolarLogMatchesPort detects the local service endpoint in cpolar's proxy log.
// cpolar start-all processes commonly keep their target ports in YAML config,
// not in the process command line, so command-line matching alone is insufficient.
func cpolarLogMatchesPort(logText string, targetPort int) bool {
	if targetPort <= 0 {
		return false
	}
	expectedPort := strconv.Itoa(targetPort)
	const marker = "New connection to:"
	for _, line := range strings.Split(logText, "\n") {
		idx := strings.Index(strings.ToLower(line), strings.ToLower(marker))
		if idx < 0 {
			continue
		}
		rest := strings.TrimSpace(line[idx+len(marker):])
		fields := strings.Fields(strings.Trim(rest, `\"'`))
		if len(fields) == 0 {
			continue
		}
		host, port, err := net.SplitHostPort(fields[0])
		if err != nil || port != expectedPort {
			continue
		}
		host = strings.Trim(host, "[]")
		if strings.EqualFold(host, "localhost") {
			return true
		}
		if ip := net.ParseIP(host); ip != nil && ip.IsLoopback() {
			return true
		}
	}
	return false
}

func probeCpolar(targetPort int, procs []procInfo, webAddr string) []DiscoveredTunnel {
	cpProcs := hasProcess(procs, "cpolar.exe")
	tcpReachable := false
	if conn, err := net.DialTimeout("tcp", webAddr, 300*time.Millisecond); err == nil {
		tcpReachable = true
		_ = conn.Close()
	}
	if len(cpProcs) == 0 && !tcpReachable {
		return nil
	}

	var out []DiscoveredTunnel
	if tcpReachable {
		client := &http.Client{Timeout: 550 * time.Millisecond}
		for _, ep := range []string{"/api/v1/tunnels", "/status"} {
			resp, err := client.Get(schemeHTTP + webAddr + ep)
			if err != nil {
				continue
			}
			body, readErr := io.ReadAll(io.LimitReader(resp.Body, 128*1024))
			resp.Body.Close()
			if readErr != nil || resp.StatusCode != http.StatusOK {
				continue
			}
			for _, u := range cpolarURLRe.FindAllString(string(body), 8) {
				if strings.HasPrefix(strings.ToLower(u), schemeHTTPS) {
					out = append(out, DiscoveredTunnel{
						Provider:     "cpolar",
						Name:         "cpolar 本地隧道",
						PublicURL:    strings.TrimRight(u, "/"),
						MatchesPort:  true,
						Source:       "cpolar_status",
						Status:       "ready",
						DashboardURL: schemeHTTP + webAddr,
						Detail:       "从本机 cpolar 面板状态直接探测到公网域名",
					})
				}
			}
		}
	}

	cmdMentionsPort := false
	for _, p := range cpProcs {
		if strings.Contains(p.CommandLine, strconv.Itoa(targetPort)) {
			cmdMentionsPort = true
		}
		flags := extractCmdFlags(p.CommandLine)
		if logPath := flags["log"]; logPath != "" {
			if data, err := os.ReadFile(logPath); err == nil {
				logText := string(data)
				matchesPort := cmdMentionsPort || cpolarLogMatchesPort(logText, targetPort)
				matches := cpolarURLRe.FindAllString(logText, -1)
				for i := len(matches) - 1; i >= 0; i-- {
					u := matches[i]
					if strings.HasPrefix(strings.ToLower(u), schemeHTTPS) {
						out = append(out, DiscoveredTunnel{
							Provider:     "cpolar",
							Name:         "cpolar 本地隧道",
							PublicURL:    strings.TrimRight(u, "/"),
							MatchesPort:  matchesPort,
							Source:       "cpolar_log",
							Status:       "ready",
							DashboardURL: schemeHTTP + webAddr,
							Detail:       "从 cpolar 运行日志探测到最新公网域名",
						})
						break
					}
				}
			}
		}
	}

	if len(out) == 0 {
		out = append(out, DiscoveredTunnel{
			Provider:     "cpolar",
			Name:         "cpolar 本地隧道（运行中）",
			MatchesPort:  cmdMentionsPort,
			Source:       "cpolar_process",
			Status:       "needs_login",
			DashboardURL: schemeHTTP + webAddr,
			Detail:       fmt.Sprintf("检测到 cpolar 正在运行（本地面板 %s 需要登录验证，无法直接读取动态随机域名）。可点击右侧打开本地面板复制地址，或用外部客户端访问一次后由 NekoPilot 自动捕获。", webAddr),
		})
	}
	return out
}

func fallbackStr(s, def string) string {
	if strings.TrimSpace(s) == "" {
		return def
	}
	return strings.TrimSpace(s)
}
