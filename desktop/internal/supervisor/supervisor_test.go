package supervisor

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

func TestPipeLogsRingBufferAndFilePersistence(t *testing.T) {
	repoRoot := t.TempDir()
	var received []string
	sup := New(repoRoot, filepath.Join(repoRoot, "config.yaml"), "secret", func(line string) {
		received = append(received, line)
	}, nil)

	var sb strings.Builder
	for i := 0; i < 230; i++ {
		sb.WriteString(fmt.Sprintf("line-%03d\n", i))
	}

	sup.pipeLogs(strings.NewReader(sb.String()), "[stdout] ")
	sup.mu.Lock()
	sup.closeLogFileLocked()
	sup.mu.Unlock()

	if len(received) != 230 {
		t.Fatalf("expected 230 callbacks, got %d", len(received))
	}
	logs := sup.Logs()
	if len(logs) != 200 {
		t.Fatalf("expected memory ring buffer capped at 200, got %d", len(logs))
	}
	if logs[0] != "[stdout] line-030" || logs[199] != "[stdout] line-229" {
		t.Fatalf("unexpected ring buffer bounds: first=%q last=%q", logs[0], logs[199])
	}

	logPath := filepath.Join(repoRoot, "logs", "server.log")
	content, err := os.ReadFile(logPath)
	if err != nil {
		t.Fatalf("expected logs/server.log to be created: %v", err)
	}
	text := string(content)
	if !strings.Contains(text, "[stdout] line-000") || !strings.Contains(text, "[stdout] line-229") {
		t.Fatalf("expected persisted server.log to contain all lines")
	}
}

func TestAppendLogFileRotatesAboveMaxSize(t *testing.T) {
	repoRoot := t.TempDir()
	logPath := filepath.Join(repoRoot, "logs", "server.log")
	if err := os.MkdirAll(filepath.Dir(logPath), 0o755); err != nil {
		t.Fatalf("mkdir logs: %v", err)
	}
	// Pre-populate server.log beyond 5MB threshold to trigger rotation
	oversized := make([]byte, maxServerLogBytes+128)
	for i := range oversized {
		oversized[i] = 'A'
	}
	if err := os.WriteFile(logPath, oversized, 0o644); err != nil {
		t.Fatalf("seed oversized log: %v", err)
	}

	sup := New(repoRoot, filepath.Join(repoRoot, "config.yaml"), "secret", nil, nil)
	sup.mu.Lock()
	sup.appendLogFileLocked("[stderr] rotated entry")
	sup.closeLogFileLocked()
	sup.mu.Unlock()

	rotatedPath := logPath + ".1"
	rotInfo, err := os.Stat(rotatedPath)
	if err != nil {
		t.Fatalf("expected rotated backup server.log.1: %v", err)
	}
	if rotInfo.Size() < maxServerLogBytes {
		t.Fatalf("expected rotated file size >= %d, got %d", maxServerLogBytes, rotInfo.Size())
	}

	freshBytes, err := os.ReadFile(logPath)
	if err != nil {
		t.Fatalf("read fresh server.log: %v", err)
	}
	if !strings.Contains(string(freshBytes), "[stderr] rotated entry") {
		t.Fatalf("expected new entry in fresh server.log, got: %q", string(freshBytes))
	}
}

func TestStopWhenNotRunningIsSafe(t *testing.T) {
	sup := New(t.TempDir(), "config.yaml", "secret", nil, nil)
	if err := sup.Stop(); err != nil {
		t.Fatalf("expected nil error on Stop when idle, got: %v", err)
	}
	st := sup.State()
	if st.Running || st.PID != 0 {
		t.Fatalf("unexpected state: %+v", st)
	}
}

func TestStopDoesNotRecordIntentionalKillAsLastError(t *testing.T) {
	var (
		mu     sync.Mutex
		states []EngineState
	)
	sup := New(t.TempDir(), "config.yaml", "secret", nil, func(st EngineState) {
		mu.Lock()
		states = append(states, st)
		mu.Unlock()
	})

	cmd := exec.Command("cmd.exe", "/C", "ping -n 10 127.0.0.1 >nul")
	if err := cmd.Start(); err != nil {
		t.Fatalf("start helper cmd: %v", err)
	}
	sup.mu.Lock()
	sup.cmd = cmd
	sup.running = true
	sup.mu.Unlock()

	done := make(chan struct{})
	go func() {
		sup.waitExit(cmd)
		close(done)
	}()

	if err := sup.Stop(); err != nil {
		t.Fatalf("Stop returned error: %v", err)
	}
	<-done

	if st := sup.State(); st.LastError != "" {
		t.Fatalf("expected empty LastError after intentional Stop, got %q", st.LastError)
	}
	mu.Lock()
	defer mu.Unlock()
	for _, st := range states {
		if st.LastError != "" {
			t.Fatalf("expected no state callback with LastError on intentional Stop, got %+v", st)
		}
	}
}

func TestWaitExitRecognizesGracefulRestartExitCode(t *testing.T) {
	repoRoot := t.TempDir()
	var (
		mu   sync.Mutex
		logs []string
	)
	sup := New(repoRoot, filepath.Join(repoRoot, "config.yaml"), "secret", func(line string) {
		mu.Lock()
		logs = append(logs, line)
		mu.Unlock()
	}, nil)

	cmd := exec.Command("cmd.exe", "/C", fmt.Sprintf("exit %d", GracefulRestartExitCode))
	if err := cmd.Start(); err != nil {
		t.Fatalf("start helper cmd: %v", err)
	}
	sup.mu.Lock()
	sup.cmd = cmd
	sup.running = true
	sup.mu.Unlock()

	sup.waitExit(cmd)

	st := sup.State()
	if st.LastError != "" {
		t.Fatalf("expected empty LastError for graceful restart exit %d, got %q", GracefulRestartExitCode, st.LastError)
	}
	mu.Lock()
	joined := strings.Join(logs, "\n")
	mu.Unlock()
	if !strings.Contains(joined, "Engine requested controlled restart") {
		t.Fatalf("expected supervisor restart log message, got %q", joined)
	}
	// Let the background relaunch goroutine finish its attempt cleanly (no python in temp repo)
	time.Sleep(450 * time.Millisecond)
	_ = sup.Stop()
}

func TestPipeLogsKeepsFramedBannerAtomicAcrossConcurrentStreams(t *testing.T) {
	repoRoot := t.TempDir()
	var (
		mu      sync.Mutex
		emitted []string
	)
	sup := New(repoRoot, filepath.Join(repoRoot, "config.yaml"), "secret", func(line string) {
		// Simulate slight IPC emit delay to maximize interleaving pressure if unguarded
		time.Sleep(2 * time.Millisecond)
		mu.Lock()
		emitted = append(emitted, line)
		mu.Unlock()
	}, nil)
	defer func() {
		sup.mu.Lock()
		sup.closeLogFileLocked()
		sup.mu.Unlock()
	}()

	banner := strings.Join([]string{
		"╭──────╮",
		"│ line1│",
		"│ line2│",
		"│ line3│",
		"│ line4│",
		"╰──────╯",
	}, "\n") + "\n"
	warnings := "[WARNING] turbo 1\n[WARNING] turbo 2\n[WARNING] turbo 3\n"

	var wg sync.WaitGroup
	wg.Add(2)
	go func() {
		defer wg.Done()
		sup.pipeLogs(strings.NewReader(banner), "[stdout] ")
	}()
	go func() {
		defer wg.Done()
		sup.pipeLogs(strings.NewReader(warnings), "[stderr] ")
	}()
	wg.Wait()

	checkContiguous := func(name string, lines []string) {
		start, end := -1, -1
		for i, l := range lines {
			if strings.Contains(l, "╭") {
				start = i
			}
			if strings.Contains(l, "╰") {
				end = i
			}
		}
		if start < 0 || end < 0 || end-start != 5 {
			t.Fatalf("%s: expected contiguous 6-line banner, got start=%d end=%d lines=%v", name, start, end, lines)
		}
		for i := start; i <= end; i++ {
			if !strings.HasPrefix(lines[i], "[stdout] ") {
				t.Fatalf("%s: stderr line interleaved inside banner at index %d: %q", name, i, lines[i])
			}
		}
	}

	checkContiguous("stored logs", sup.Logs())
	mu.Lock()
	emittedCopy := append([]string(nil), emitted...)
	mu.Unlock()
	checkContiguous("emitted events", emittedCopy)
}

func TestPipeLogsHandlesLinesOver64KB(t *testing.T) {
	repoRoot := t.TempDir()
	var received []string
	sup := New(repoRoot, filepath.Join(repoRoot, "config.yaml"), "secret", func(line string) {
		received = append(received, line)
	}, nil)

	bigLine := strings.Repeat("X", 96*1024)
	sup.pipeLogs(strings.NewReader(bigLine+"\nafter-big\n"), "[stdout] ")
	sup.mu.Lock()
	sup.closeLogFileLocked()
	sup.mu.Unlock()

	if len(received) != 2 {
		t.Fatalf("expected 2 lines (96KB line + trailing line), got %d", len(received))
	}
	if received[1] != "[stdout] after-big" {
		t.Fatalf("expected trailing line after 96KB line, got %q", received[1])
	}
}
