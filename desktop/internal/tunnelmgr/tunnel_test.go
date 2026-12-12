package tunnelmgr

import (
	"fmt"
	"strings"
	"testing"

	"local-pc-mcp-desktop/internal/configstore"
)

func TestStartRejectsInvalidProviderAndMissingBinary(t *testing.T) {
	var lastStatus TunnelStatus
	mgr := New(nil, func(st TunnelStatus) { lastStatus = st })

	// 1. Provider 'none' rejected
	err := mgr.Start(configstore.TunnelConfig{Provider: "none"}, 8765)
	if err == nil || !strings.Contains(err.Error(), "provider is 'none'") {
		t.Fatalf("expected error for provider 'none', got: %v", err)
	}

	// 2. Non-existent cloudflare binary rejected and LastError recorded
	cfg := configstore.TunnelConfig{
		Provider: "cloudflare",
		Cloudflare: configstore.CloudflareTunnelConfig{
			BinaryPath: "nonexistent_cloudflared_binary_xyz_12345",
			Mode:       "quick",
		},
	}
	err = mgr.Start(cfg, 8765)
	if err == nil || !strings.Contains(err.Error(), "not found in PATH") {
		t.Fatalf("expected missing binary error, got: %v", err)
	}
	if !strings.Contains(lastStatus.LastError, "not found in PATH") {
		t.Fatalf("expected onStatus callback to receive LastError, got: %+v", lastStatus)
	}
	if mgr.Status().Running {
		t.Fatalf("expected tunnel Running=false after failed Start")
	}
}

func TestScanPipeExtractsTryCloudflareURLAndCapsLogs(t *testing.T) {
	var discoveredHost, discoveredURL string
	mgr := New(
		func(host, fullURL string) {
			discoveredHost = host
			discoveredURL = fullURL
		},
		nil,
	)

	expectedHost := "demo-tunnel-99." + "try" + "cloudflare" + ".com"
	expectedURL := "https:" + "//" + expectedHost

	var sb strings.Builder
	for i := 0; i < 150; i++ {
		if i == 10 {
			sb.WriteString("INF |  " + expectedURL + "  |\n")
		} else {
			sb.WriteString(fmt.Sprintf("INF log line %d\n", i))
		}
	}

	mgr.scanPipe(strings.NewReader(sb.String()))

	if discoveredHost != expectedHost || discoveredURL != expectedURL {
		t.Fatalf("expected (%q, %q), got (%q, %q)", expectedHost, expectedURL, discoveredHost, discoveredURL)
	}
	st := mgr.Status()
	if st.PublicURL != expectedURL {
		t.Fatalf("expected status PublicURL=%q, got %q", expectedURL, st.PublicURL)
	}
	if len(st.Logs) != 120 {
		t.Fatalf("expected log ring buffer capped at 120, got %d", len(st.Logs))
	}
}

func TestStopWhenNotRunningIsNoOp(t *testing.T) {
	mgr := New(nil, nil)
	if err := mgr.Stop(); err != nil {
		t.Fatalf("expected nil error on Stop when not running, got: %v", err)
	}
}
