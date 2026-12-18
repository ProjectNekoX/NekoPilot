package supervisor

import (
	"bufio"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"time"
)

type EngineState struct {
	Running   bool   `json:"running"`
	PID       int    `json:"pid"`
	LastError string `json:"last_error"`
	PythonExe string `json:"python_exe"`
}

type Supervisor struct {
	mu          sync.Mutex
	logEmitMu   sync.Mutex
	repoRoot    string
	configPath  string
	adminSecret string
	cmd         *exec.Cmd
	running     bool
	lastError   string
	pythonExe   string
	logs        []string
	logFile     *os.File
	logFilePath string
	onLog       func(string)
	onState     func(EngineState)
}

const maxServerLogBytes int64 = 5 * 1024 * 1024

// GracefulRestartExitCode is emitted by the Python engine when an opt-in controlled
// MCP restart (sys_restart_engine) is requested. Supervisor automatically relaunches.
const GracefulRestartExitCode = 75

func New(repoRoot, configPath, adminSecret string, onLog func(string), onState func(EngineState)) *Supervisor {
	return &Supervisor{
		repoRoot:    repoRoot,
		configPath:  configPath,
		adminSecret: adminSecret,
		logs:        make([]string, 0, 200),
		logFilePath: filepath.Join(repoRoot, "logs", "server.log"),
		onLog:       onLog,
		onState:     onState,
	}
}

func (s *Supervisor) appendLogFileLocked(line string) {
	if s.logFilePath == "" {
		return
	}
	if s.logFile == nil {
		_ = os.MkdirAll(filepath.Dir(s.logFilePath), 0o755)
		f, err := os.OpenFile(s.logFilePath, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o644)
		if err != nil {
			return
		}
		s.logFile = f
	}
	if info, err := s.logFile.Stat(); err == nil && info.Size() >= maxServerLogBytes {
		_ = s.logFile.Close()
		s.logFile = nil
		prev := s.logFilePath + ".1"
		_ = os.Remove(prev)
		_ = os.Rename(s.logFilePath, prev)
		f, err := os.OpenFile(s.logFilePath, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o644)
		if err != nil {
			return
		}
		s.logFile = f
	}
	ts := time.Now().Format("2006-01-02 15:04:05.000")
	_, _ = fmt.Fprintf(s.logFile, "%s %s\n", ts, line)
}

func (s *Supervisor) closeLogFileLocked() {
	if s.logFile != nil {
		_ = s.logFile.Close()
		s.logFile = nil
	}
}

func (s *Supervisor) resolvePython() (string, string, error) {
	pySrc := filepath.Join(s.repoRoot, "server", "src")
	candidates := []string{
		filepath.Join(s.repoRoot, "runtime", "python", "python.exe"),
		filepath.Join(s.repoRoot, "server", ".venv", "Scripts", "python.exe"),
		filepath.Join(s.repoRoot, ".venv", "Scripts", "python.exe"),
	}
	for _, c := range candidates {
		if _, err := os.Stat(c); err == nil {
			return c, pySrc, nil
		}
	}
	if p, err := exec.LookPath("python"); err == nil {
		return p, pySrc, nil
	}
	return "", "", fmt.Errorf("未检测到可用的 Python 引擎环境（请点击「一键初始化环境」自动部署）")
}

func (s *Supervisor) Start() error {
	s.mu.Lock()
	if s.running {
		s.mu.Unlock()
		return nil
	}
	pyExe, pySrc, err := s.resolvePython()
	if err != nil {
		s.lastError = err.Error()
		s.mu.Unlock()
		return err
	}
	s.pythonExe = pyExe

	cmd := exec.Command(pyExe, "-m", "nekopilot.cli", "serve", "--config", s.configPath)
	cmd.Dir = s.repoRoot
	cmd.SysProcAttr = &syscall.SysProcAttr{
		HideWindow:    true,
		CreationFlags: 0x08000000, // CREATE_NO_WINDOW
	}

	cacheRoot := filepath.Join(s.repoRoot, ".cache")
	tmpDir := filepath.Join(cacheRoot, "tmp")
	pycacheDir := filepath.Join(cacheRoot, "pycache")
	_ = os.MkdirAll(tmpDir, 0o755)
	_ = os.MkdirAll(pycacheDir, 0o755)

	env := append(os.Environ(),
		"NEKOPILOT_ADMIN_SECRET="+s.adminSecret,
		"PYTHONUTF8=1",
		"PYTHONUNBUFFERED=1",
		"TEMP="+tmpDir,
		"TMP="+tmpDir,
		"XDG_CACHE_HOME="+cacheRoot,
		"PYTHONPYCACHEPREFIX="+pycacheDir,
	)
	if _, statErr := os.Stat(pySrc); statErr == nil {
		existing := os.Getenv("PYTHONPATH")
		if existing != "" {
			env = append(env, "PYTHONPATH="+pySrc+string(os.PathListSeparator)+existing)
		} else {
			env = append(env, "PYTHONPATH="+pySrc)
		}
	}
	cmd.Env = env

	stdout, err := cmd.StdoutPipe()
	if err != nil {
		s.lastError = err.Error()
		s.mu.Unlock()
		return err
	}
	stderr, err := cmd.StderrPipe()
	if err != nil {
		s.lastError = err.Error()
		s.mu.Unlock()
		return err
	}

	if err := cmd.Start(); err != nil {
		s.lastError = err.Error()
		s.mu.Unlock()
		return err
	}

	s.cmd = cmd
	s.running = true
	s.lastError = ""
	state := s.stateLocked()
	s.mu.Unlock()

	if s.onState != nil {
		s.onState(state)
	}

	go s.pipeLogs(stdout, "[stdout] ")
	go s.pipeLogs(stderr, "[stderr] ")
	go s.waitExit(cmd)
	return nil
}

func (s *Supervisor) Stop() error {
	s.mu.Lock()
	cmd := s.cmd
	if !s.running || cmd == nil || cmd.Process == nil {
		s.running = false
		s.cmd = nil
		s.lastError = ""
		s.mu.Unlock()
		return nil
	}
	pid := cmd.Process.Pid
	// Detach s.cmd BEFORE terminating the process so waitExit recognizes an intentional
	// Stop/Restart instead of recording taskkill's non-zero exit status as an engine error.
	s.running = false
	s.cmd = nil
	s.lastError = ""
	s.mu.Unlock()

	// Graceful kill on Windows via taskkill /T /F (hidden window to avoid console flash)
	killCmd := exec.Command("taskkill", "/PID", fmt.Sprintf("%d", pid), "/T", "/F")
	killCmd.SysProcAttr = &syscall.SysProcAttr{
		HideWindow:    true,
		CreationFlags: 0x08000000, // CREATE_NO_WINDOW
	}
	_ = killCmd.Run()
	time.Sleep(250 * time.Millisecond)

	s.mu.Lock()
	s.closeLogFileLocked()
	state := s.stateLocked()
	s.mu.Unlock()

	if s.onState != nil {
		s.onState(state)
	}
	return nil
}

func (s *Supervisor) Restart() error {
	_ = s.Stop()
	time.Sleep(300 * time.Millisecond)
	return s.Start()
}

func (s *Supervisor) State() EngineState {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.stateLocked()
}

func (s *Supervisor) Logs() []string {
	s.mu.Lock()
	defer s.mu.Unlock()
	cp := make([]string, len(s.logs))
	copy(cp, s.logs)
	return cp
}

func (s *Supervisor) stateLocked() EngineState {
	pid := 0
	if s.cmd != nil && s.cmd.Process != nil && s.running {
		pid = s.cmd.Process.Pid
	}
	return EngineState{
		Running:   s.running,
		PID:       pid,
		LastError: s.lastError,
		PythonExe: s.pythonExe,
	}
}

func (s *Supervisor) emitLogBatch(lines []string) {
	if len(lines) == 0 {
		return
	}
	s.logEmitMu.Lock()
	defer s.logEmitMu.Unlock()

	s.mu.Lock()
	for _, line := range lines {
		if len(s.logs) >= 200 {
			s.logs = s.logs[1:]
		}
		s.logs = append(s.logs, line)
		s.appendLogFileLocked(line)
	}
	onLog := s.onLog
	s.mu.Unlock()

	if onLog != nil {
		for _, line := range lines {
			onLog(line)
		}
	}
}

func (s *Supervisor) pipeLogs(r io.Reader, prefix string) {
	scanner := bufio.NewScanner(r)
	// Raise token limit from default 64KB to 1MB so long JSON/traceback lines never stall log streaming.
	scanner.Buffer(make([]byte, 0, 64*1024), 1024*1024)
	var bannerBuf []string
	flushBanner := func() {
		if len(bannerBuf) > 0 {
			s.emitLogBatch(bannerBuf)
			bannerBuf = nil
		}
	}

	for scanner.Scan() {
		raw := scanner.Text()
		line := prefix + raw

		// Keep framed multi-line ASCII startup banners (╭ ... ╰) atomic so concurrent
		// stdout/stderr pipes never interleave another log line into the middle of the box.
		if len(bannerBuf) > 0 {
			bannerBuf = append(bannerBuf, line)
			if strings.HasPrefix(raw, "╰") || len(bannerBuf) >= 30 {
				flushBanner()
			}
			continue
		}
		if strings.HasPrefix(raw, "╭") {
			bannerBuf = []string{line}
			continue
		}

		s.emitLogBatch([]string{line})
	}
	flushBanner()
}

func (s *Supervisor) waitExit(cmd *exec.Cmd) {
	err := cmd.Wait()
	restartRequested := false
	s.mu.Lock()
	if s.cmd == cmd {
		s.running = false
		s.cmd = nil
		if cmd.ProcessState != nil && cmd.ProcessState.ExitCode() == GracefulRestartExitCode {
			restartRequested = true
			s.lastError = ""
			line := fmt.Sprintf("[supervisor] Engine requested controlled restart (exit %d); relaunching...", GracefulRestartExitCode)
			if len(s.logs) >= 200 {
				s.logs = s.logs[1:]
			}
			s.logs = append(s.logs, line)
			s.appendLogFileLocked(line)
		} else if err != nil {
			s.lastError = err.Error()
		}
		s.closeLogFileLocked()
	}
	state := s.stateLocked()
	onLog := s.onLog
	s.mu.Unlock()

	if restartRequested && onLog != nil {
		onLog(fmt.Sprintf("[supervisor] Engine requested controlled restart (exit %d); relaunching...", GracefulRestartExitCode))
	}
	if s.onState != nil {
		s.onState(state)
	}
	if restartRequested {
		go func() {
			time.Sleep(350 * time.Millisecond)
			_ = s.Start()
		}()
	}
}
