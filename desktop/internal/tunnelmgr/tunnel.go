package tunnelmgr

import (
	"bufio"
	"fmt"
	"io"
	"net/url"
	"os/exec"
	"regexp"
	"sync"
	"syscall"

	"local-pc-mcp-desktop/internal/configstore"
)

var tryCloudflareRe = regexp.MustCompile(`https://[a-zA-Z0-9-]+\.trycloudflare\.com`)

type TunnelStatus struct {
	Running   bool     `json:"running"`
	Provider  string   `json:"provider"`
	PublicURL string   `json:"public_url"`
	LastError string   `json:"last_error"`
	Logs      []string `json:"logs"`
}

type Manager struct {
	mu           sync.Mutex
	cmd          *exec.Cmd
	running      bool
	provider     string
	publicURL    string
	lastError    string
	logs         []string
	onPublicHost func(host string, fullURL string)
	onStatus     func(TunnelStatus)
}

func New(onPublicHost func(host, fullURL string), onStatus func(TunnelStatus)) *Manager {
	return &Manager{
		logs:         make([]string, 0, 120),
		onPublicHost: onPublicHost,
		onStatus:     onStatus,
	}
}

func (m *Manager) Start(cfg configstore.TunnelConfig, localPort int) error {
	m.mu.Lock()
	if m.running {
		m.mu.Unlock()
		return nil
	}
	var cmd *exec.Cmd
	var bin string
	switch cfg.Provider {
	case "cloudflare":
		bin = cfg.Cloudflare.BinaryPath
		if bin == "" {
			bin = "cloudflared"
		}
		if cfg.Cloudflare.Mode == "named" && cfg.Cloudflare.TunnelName != "" {
			cmd = exec.Command(bin, "tunnel", "run", cfg.Cloudflare.TunnelName)
		} else {
			target := fmt.Sprintf("http://127.0.0.1:%d", localPort)
			cmd = exec.Command(bin, "tunnel", "--url", target)
		}
	case "frp":
		bin = cfg.Frp.BinaryPath
		if bin == "" {
			bin = "frpc"
		}
		cmd = exec.Command(bin, "-c", cfg.Frp.ConfigPath)
	default:
		m.mu.Unlock()
		return fmt.Errorf("tunnel provider is 'none'; select cloudflare or frp first")
	}

	if _, err := exec.LookPath(bin); err != nil {
		m.lastError = fmt.Sprintf("executable '%s' not found in PATH", bin)
		st := m.statusLocked()
		m.mu.Unlock()
		if m.onStatus != nil {
			m.onStatus(st)
		}
		return fmt.Errorf("%s", m.lastError)
	}

	cmd.SysProcAttr = &syscall.SysProcAttr{
		HideWindow:    true,
		CreationFlags: 0x08000000,
	}
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		m.mu.Unlock()
		return err
	}
	stderr, err := cmd.StderrPipe()
	if err != nil {
		m.mu.Unlock()
		return err
	}

	if err := cmd.Start(); err != nil {
		m.lastError = err.Error()
		m.mu.Unlock()
		return err
	}

	m.cmd = cmd
	m.running = true
	m.provider = cfg.Provider
	m.publicURL = ""
	if cfg.Provider == "cloudflare" && cfg.Cloudflare.Mode == "named" && cfg.Cloudflare.Hostname != "" {
		m.publicURL = "https://" + cfg.Cloudflare.Hostname
	}
	m.lastError = ""
	m.logs = m.logs[:0]
	st := m.statusLocked()
	m.mu.Unlock()

	if m.onStatus != nil {
		m.onStatus(st)
	}
	if st.PublicURL != "" && m.onPublicHost != nil {
		if u, err := url.Parse(st.PublicURL); err == nil {
			m.onPublicHost(u.Host, st.PublicURL)
		}
	}

	go m.scanPipe(stdout)
	go m.scanPipe(stderr)
	go m.waitExit(cmd)
	return nil
}

func (m *Manager) Stop() error {
	m.mu.Lock()
	cmd := m.cmd
	if !m.running || cmd == nil || cmd.Process == nil {
		m.running = false
		m.mu.Unlock()
		return nil
	}
	pid := cmd.Process.Pid
	m.mu.Unlock()

	_ = exec.Command("taskkill", "/PID", fmt.Sprintf("%d", pid), "/T", "/F").Run()

	m.mu.Lock()
	m.running = false
	m.cmd = nil
	m.publicURL = ""
	st := m.statusLocked()
	m.mu.Unlock()

	if m.onStatus != nil {
		m.onStatus(st)
	}
	return nil
}

func (m *Manager) Status() TunnelStatus {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.statusLocked()
}

func (m *Manager) PID() int {
	m.mu.Lock()
	defer m.mu.Unlock()
	if !m.running || m.cmd == nil || m.cmd.Process == nil {
		return 0
	}
	return m.cmd.Process.Pid
}

func (m *Manager) ClearLogs() TunnelStatus {
	m.mu.Lock()
	m.logs = m.logs[:0]
	st := m.statusLocked()
	m.mu.Unlock()
	if m.onStatus != nil {
		m.onStatus(st)
	}
	return st
}

func (m *Manager) statusLocked() TunnelStatus {
	cp := make([]string, len(m.logs))
	copy(cp, m.logs)
	return TunnelStatus{
		Running:   m.running,
		Provider:  m.provider,
		PublicURL: m.publicURL,
		LastError: m.lastError,
		Logs:      cp,
	}
}

func (m *Manager) scanPipe(r io.Reader) {
	scanner := bufio.NewScanner(r)
	for scanner.Scan() {
		line := scanner.Text()
		var discoveredURL string
		var discoveredHost string

		m.mu.Lock()
		if len(m.logs) >= 120 {
			m.logs = m.logs[1:]
		}
		m.logs = append(m.logs, line)
		if m.publicURL == "" {
			if match := tryCloudflareRe.FindString(line); match != "" {
				m.publicURL = match
				discoveredURL = match
				if u, err := url.Parse(match); err == nil {
					discoveredHost = u.Host
				}
			}
		}
		st := m.statusLocked()
		m.mu.Unlock()

		if discoveredHost != "" && m.onPublicHost != nil {
			m.onPublicHost(discoveredHost, discoveredURL)
		}
		if m.onStatus != nil {
			m.onStatus(st)
		}
	}
}

func (m *Manager) waitExit(cmd *exec.Cmd) {
	err := cmd.Wait()
	m.mu.Lock()
	if m.cmd == cmd {
		m.running = false
		m.cmd = nil
		if err != nil {
			m.lastError = err.Error()
		}
	}
	st := m.statusLocked()
	m.mu.Unlock()

	if m.onStatus != nil {
		m.onStatus(st)
	}
}
