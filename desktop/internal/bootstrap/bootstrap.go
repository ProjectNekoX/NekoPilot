package bootstrap

import (
	"archive/zip"
	"bufio"
	"context"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
)

const (
	RuntimePortable = "portable"
	RuntimeVenv     = "venv"
	RuntimeSystem   = "system"
	RuntimeMissing  = "missing"

	StatusIdle    = "idle"
	StatusRunning = "running"
	StatusDone    = "done"
	StatusError   = "error"

	ChinaPyPIMirrorURL = "https://pypi.tuna.tsinghua.edu.cn/simple"
	uvDownloadURL      = "https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip"
)

var (
	pyVersionRe = regexp.MustCompile(`(\d+)\.(\d+)(?:\.(\d+))?`)
	coreModules = []string{
		"mcp",
		"starlette",
		"uvicorn",
		"pydantic",
		"yaml",
		"psutil",
		"PIL",
		"nekopilot",
	}
)

type EnvStatus struct {
	Ready               bool     `json:"ready"`
	RuntimeKind         string   `json:"runtime_kind"`
	PythonExe           string   `json:"python_exe"`
	PythonVersion       string   `json:"python_version"`
	HasServerSource     bool     `json:"has_server_source"`
	HasPortableRuntime  bool     `json:"has_portable_runtime"`
	HasVenv             bool     `json:"has_venv"`
	HasSystemPython     bool     `json:"has_system_python"`
	SystemPythonExe     string   `json:"system_python_exe"`
	SystemPythonVersion string   `json:"system_python_version"`
	HasUv               bool     `json:"has_uv"`
	MissingDeps         []string `json:"missing_deps"`
	CanAutoBootstrap    bool     `json:"can_auto_bootstrap"`
	Summary             string   `json:"summary"`
	CheckedAt           string   `json:"checked_at"`
}

type Options struct {
	UseChinaMirror bool `json:"use_china_mirror"`
	ForceReinstall bool `json:"force_reinstall"`
}

type State struct {
	Status      string    `json:"status"`
	Step        string    `json:"step"`
	ProgressPct float64   `json:"progress_pct"`
	Message     string    `json:"message"`
	Error       string    `json:"error"`
	Logs        []string  `json:"logs"`
	Env         EnvStatus `json:"env"`
}

type Manager struct {
	mu       sync.Mutex
	repoRoot string
	cacheDir string
	onChange func(State)
	state    State
	running  bool
	cancelFn context.CancelFunc
}

func NewManager(repoRoot, cacheDir string, onChange func(State)) *Manager {
	root := filepath.Clean(strings.TrimSpace(repoRoot))
	cache := filepath.Clean(strings.TrimSpace(cacheDir))
	if cache == "" || cache == "." {
		cache = filepath.Join(root, ".cache")
	}
	return &Manager{
		repoRoot: root,
		cacheDir: cache,
		onChange: onChange,
		state: State{
			Status: StatusIdle,
			Logs:   []string{},
		},
	}
}

func (m *Manager) GetState() State {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.cloneStateLocked()
}

func (m *Manager) cloneStateLocked() State {
	cp := m.state
	cp.Logs = append([]string(nil), m.state.Logs...)
	cp.Env.MissingDeps = append([]string(nil), m.state.Env.MissingDeps...)
	return cp
}

func (m *Manager) emitLocked() {
	cb := m.onChange
	if cb == nil {
		return
	}
	st := m.cloneStateLocked()
	go cb(st)
}

func (m *Manager) appendLog(line string) {
	line = strings.TrimRight(line, "\r\n")
	if line == "" {
		return
	}
	m.mu.Lock()
	if len(m.state.Logs) >= 300 {
		m.state.Logs = m.state.Logs[len(m.state.Logs)-299:]
	}
	m.state.Logs = append(m.state.Logs, line)
	m.emitLocked()
	m.mu.Unlock()
}

func (m *Manager) setProgress(step string, pct float64, msg string) {
	m.mu.Lock()
	m.state.Step = step
	m.state.ProgressPct = pct
	m.state.Message = msg
	m.emitLocked()
	m.mu.Unlock()
}

// Inspect probes the local Python runtimes and verifies core MCP engine dependencies.
func (m *Manager) Inspect() EnvStatus {
	env := InspectEnv(m.repoRoot, m.cacheDir)
	m.mu.Lock()
	m.state.Env = env
	m.mu.Unlock()
	return env
}

// InspectEnv is a pure helper that probes portable, venv, and system Python runtimes.
func InspectEnv(repoRoot, cacheDir string) EnvStatus {
	root := filepath.Clean(strings.TrimSpace(repoRoot))
	if cacheDir == "" {
		cacheDir = filepath.Join(root, ".cache")
	}
	pySrc := filepath.Join(root, "server", "src")
	pyproject := filepath.Join(root, "server", "pyproject.toml")

	hasSource := fileExists(pyproject) && dirExists(filepath.Join(pySrc, "nekopilot"))
	portablePy := filepath.Join(root, "runtime", "python", "python.exe")
	venvPy := filepath.Join(root, "server", ".venv", "Scripts", "python.exe")
	altVenvPy := filepath.Join(root, ".venv", "Scripts", "python.exe")

	hasPortable := fileExists(portablePy)
	hasVenv := fileExists(venvPy) || fileExists(altVenvPy)
	if !fileExists(venvPy) && fileExists(altVenvPy) {
		venvPy = altVenvPy
	}

	sysPy, sysVer := detectSystemPython()
	hasSys := sysPy != "" && isPythonAtLeast311(sysVer)
	_, hasUv := findUvExecutable(cacheDir)

	st := EnvStatus{
		RuntimeKind:         RuntimeMissing,
		HasServerSource:     hasSource,
		HasPortableRuntime:  hasPortable,
		HasVenv:             hasVenv,
		HasSystemPython:     hasSys,
		SystemPythonExe:     sysPy,
		SystemPythonVersion: sysVer,
		HasUv:               hasUv,
		MissingDeps:         []string{},
		CanAutoBootstrap:    hasSource,
		CheckedAt:           time.Now().Format(time.RFC3339),
	}

	if !hasSource && !hasPortable {
		st.Summary = "未找到 server/pyproject.toml 引擎源码目录，请确认安装包解压完整"
		st.CanAutoBootstrap = false
		return st
	}

	// Pick active runtime in same priority order as Supervisor.resolvePython()
	var activePy string
	switch {
	case hasPortable:
		st.RuntimeKind = RuntimePortable
		activePy = portablePy
	case hasVenv:
		st.RuntimeKind = RuntimeVenv
		activePy = venvPy
	case hasSys:
		st.RuntimeKind = RuntimeSystem
		activePy = sysPy
	}

	if activePy != "" {
		st.PythonExe = activePy
		ver, missing, probeErr := probePythonRuntime(activePy, pySrc)
		st.PythonVersion = ver
		st.MissingDeps = missing
		if probeErr == nil && isPythonAtLeast311(ver) && len(missing) == 0 {
			st.Ready = true
			switch st.RuntimeKind {
			case RuntimePortable:
				st.Summary = fmt.Sprintf("便携 Python %s 运行时已就绪（开箱即用）", ver)
			case RuntimeVenv:
				st.Summary = fmt.Sprintf("项目虚拟环境 Python %s 已就绪", ver)
			default:
				st.Summary = fmt.Sprintf("系统 Python %s 环境已就绪", ver)
			}
			return st
		}
		if !isPythonAtLeast311(ver) && ver != "" {
			st.Summary = fmt.Sprintf("检测到 Python %s，版本低于要求的 3.11+，需要一键初始化独立环境", ver)
		} else if len(missing) > 0 {
			st.Summary = fmt.Sprintf("Python %s 缺少 %d 项核心依赖（%s），点击一键初始化自动补齐", ver, len(missing), strings.Join(missing, ", "))
		} else if probeErr != nil {
			st.Summary = fmt.Sprintf("Python 运行时自检未通过：%v", probeErr)
		}
		return st
	}

	if !hasSource {
		st.Summary = "未找到 server/pyproject.toml 引擎源码目录，请确认安装包解压完整"
		st.CanAutoBootstrap = false
	} else {
		st.Summary = "未检测到可用的 Python 3.11+ 环境，可点击「一键初始化」自动下载独立运行时并安装依赖"
	}
	return st
}

// Run executes the one-click environment bootstrap workflow.
func (m *Manager) Run(parentCtx context.Context, opts Options) (State, error) {
	m.mu.Lock()
	if m.running {
		st := m.cloneStateLocked()
		m.mu.Unlock()
		return st, nil
	}
	runCtx, cancel := context.WithCancel(parentCtx)
	m.running = true
	m.cancelFn = cancel
	m.state = State{
		Status:      StatusRunning,
		Step:        "inspect",
		ProgressPct: 5,
		Message:     "正在检测本地 Python 运行时与依赖状态...",
		Logs:        []string{"[bootstrap] 开始检测 NekoPilot 本地引擎环境..."},
		Env:         m.state.Env,
	}
	m.emitLocked()
	m.mu.Unlock()

	defer func() {
		cancel()
		m.mu.Lock()
		m.running = false
		m.cancelFn = nil
		m.mu.Unlock()
	}()

	env := InspectEnv(m.repoRoot, m.cacheDir)
	m.mu.Lock()
	m.state.Env = env
	m.mu.Unlock()

	if !env.HasServerSource {
		return m.fail(errors.New("未找到 server/pyproject.toml 引擎源码，无法执行初始化"))
	}
	if env.Ready && !opts.ForceReinstall {
		m.mu.Lock()
		m.state.Status = StatusDone
		m.state.Step = "done"
		m.state.ProgressPct = 100
		m.state.Message = env.Summary
		m.state.Env = env
		m.emitLocked()
		st := m.cloneStateLocked()
		m.mu.Unlock()
		return st, nil
	}

	serverDir := filepath.Join(m.repoRoot, "server")
	venvDir := filepath.Join(serverDir, ".venv")
	venvPy := filepath.Join(venvDir, "Scripts", "python.exe")
	portablePy := filepath.Join(m.repoRoot, "runtime", "python", "python.exe")

	extraEnv := m.buildIsolatedEnv()

	// Strategy 1: Portable embedded runtime exists (repair missing deps in-place)
	if env.HasPortableRuntime && fileExists(portablePy) {
		m.appendLog("[bootstrap] 检测到便携 Python 运行时，正在校验并补齐依赖...")
		m.setProgress("install_deps", 45, "正在为便携 Python 运行时安装缺失依赖...")
		args := []string{"-m", "pip", "install", "--no-warn-script-location"}
		if opts.UseChinaMirror {
			args = append(args, "-i", ChinaPyPIMirrorURL)
		}
		args = append(args, "-e", serverDir)
		if err := m.runStreamCmd(runCtx, m.repoRoot, extraEnv, portablePy, args...); err != nil {
			return m.fail(fmt.Errorf("便携运行时安装依赖失败: %w", err))
		}
	} else if env.HasSystemPython && env.SystemPythonExe != "" {
		// Strategy 2: System Python >= 3.11 is available -> create server/.venv + pip install -e server
		if !fileExists(venvPy) {
			m.appendLog(fmt.Sprintf("[bootstrap] 使用系统 Python (%s · %s) 创建隔离虚拟环境 server/.venv ...", env.SystemPythonVersion, env.SystemPythonExe))
			m.setProgress("create_venv", 25, "正在创建隔离虚拟环境 server/.venv...")
			if err := m.runStreamCmd(runCtx, m.repoRoot, extraEnv, env.SystemPythonExe, "-m", "venv", venvDir); err != nil {
				return m.fail(fmt.Errorf("创建虚拟环境失败: %w", err))
			}
		} else {
			m.appendLog("[bootstrap] 复用现有虚拟环境 server/.venv ...")
		}

		// Prefer uv if already installed for much faster dependency resolution
		if uvExe, ok := findUvExecutable(m.cacheDir); ok {
			m.appendLog("[bootstrap] 检测到 uv，使用高速模式安装 Python 依赖...")
			m.setProgress("install_deps", 50, "正在通过 uv 高速安装引擎依赖...")
			args := []string{"pip", "install", "--python", venvPy}
			if opts.UseChinaMirror {
				args = append(args, "--default-index", ChinaPyPIMirrorURL)
			}
			args = append(args, "-e", serverDir)
			if err := m.runStreamCmd(runCtx, m.repoRoot, extraEnv, uvExe, args...); err != nil {
				m.appendLog("[bootstrap] uv 安装失败，自动回退至标准 pip 安装...")
				if pipErr := m.pipInstallServer(runCtx, venvPy, serverDir, extraEnv, opts.UseChinaMirror); pipErr != nil {
					return m.fail(fmt.Errorf("安装引擎依赖失败: %w", pipErr))
				}
			}
		} else {
			m.setProgress("install_deps", 50, "正在通过 pip 安装 NekoPilot 引擎依赖（首次约需 1-2 分钟）...")
			if err := m.pipInstallServer(runCtx, venvPy, serverDir, extraEnv, opts.UseChinaMirror); err != nil {
				return m.fail(fmt.Errorf("安装引擎依赖失败: %w", err))
			}
		}
	} else {
		// Strategy 3: Zero-Python machine -> ensure standalone uv, let uv download managed Python 3.11 & build venv
		uvExe, ok := findUvExecutable(m.cacheDir)
		if !ok {
			m.setProgress("download_uv", 18, "本机未安装 Python 3.11+，正在下载轻量引导工具 uv...")
			m.appendLog("[bootstrap] 本机未检测到 Python 3.11+，正在获取独立引导器 uv...")
			dlPath, err := m.downloadStandaloneUv(runCtx)
			if err != nil {
				return m.fail(fmt.Errorf("下载 uv 引导工具失败（也可手动安装 Python 3.11+ 或下载便携完整包）: %w", err))
			}
			uvExe = dlPath
			m.appendLog("[bootstrap] uv 引导器已就绪: " + uvExe)
		}

		m.setProgress("create_venv", 38, "正在自动获取独立 Python 3.11 并创建虚拟环境...")
		if err := m.runStreamCmd(runCtx, m.repoRoot, extraEnv, uvExe, "venv", venvDir, "--python", "3.11", "--python-preference", "only-managed"); err != nil {
			// Retry without --python-preference in case uv can reuse another local interpreter
			if retryErr := m.runStreamCmd(runCtx, m.repoRoot, extraEnv, uvExe, "venv", venvDir, "--python", "3.11"); retryErr != nil {
				return m.fail(fmt.Errorf("自动创建 Python 3.11 虚拟环境失败: %w", retryErr))
			}
		}

		m.setProgress("install_deps", 65, "正在高速安装 NekoPilot 引擎依赖...")
		args := []string{"pip", "install", "--python", venvPy}
		if opts.UseChinaMirror {
			args = append(args, "--default-index", ChinaPyPIMirrorURL)
		}
		args = append(args, "-e", serverDir)
		if err := m.runStreamCmd(runCtx, m.repoRoot, extraEnv, uvExe, args...); err != nil {
			return m.fail(fmt.Errorf("uv 安装依赖失败: %w", err))
		}
	}

	m.setProgress("verify", 92, "正在校验 MCP 引擎核心依赖...")
	after := InspectEnv(m.repoRoot, m.cacheDir)
	if !after.Ready {
		return m.fail(fmt.Errorf("初始化完成但环境校验未通过：%s", after.Summary))
	}

	m.appendLog("[bootstrap] 环境初始化并校验通过: " + after.Summary)
	m.mu.Lock()
	m.state.Status = StatusDone
	m.state.Step = "done"
	m.state.ProgressPct = 100
	m.state.Message = "引擎环境已就绪，正在自动启动本地 MCP 服务..."
	m.state.Error = ""
	m.state.Env = after
	m.emitLocked()
	st := m.cloneStateLocked()
	m.mu.Unlock()
	return st, nil
}

func (m *Manager) Cancel() State {
	m.mu.Lock()
	if m.cancelFn != nil {
		m.cancelFn()
	}
	st := m.cloneStateLocked()
	m.mu.Unlock()
	return st
}

func (m *Manager) fail(err error) (State, error) {
	msg := err.Error()
	if errors.Is(err, context.Canceled) {
		msg = "已取消环境初始化"
	}
	m.appendLog("[bootstrap] 错误: " + msg)
	after := InspectEnv(m.repoRoot, m.cacheDir)
	m.mu.Lock()
	m.state.Status = StatusError
	m.state.Error = msg
	m.state.Message = "环境初始化未完成"
	m.state.Env = after
	m.emitLocked()
	st := m.cloneStateLocked()
	m.mu.Unlock()
	return st, err
}

func (m *Manager) pipInstallServer(ctx context.Context, pyExe, serverDir string, extraEnv []string, useMirror bool) error {
	args := []string{"-m", "pip", "install", "--disable-pip-version-check", "--no-warn-script-location"}
	if useMirror {
		args = append(args, "-i", ChinaPyPIMirrorURL)
	}
	args = append(args, "-e", serverDir)
	return m.runStreamCmd(ctx, m.repoRoot, extraEnv, pyExe, args...)
}

func (m *Manager) buildIsolatedEnv() []string {
	tmpDir := filepath.Join(m.cacheDir, "tmp")
	pipCache := filepath.Join(m.cacheDir, "pip")
	uvCache := filepath.Join(m.cacheDir, "uv")
	uvPyDir := filepath.Join(m.cacheDir, "uv-python")
	_ = os.MkdirAll(tmpDir, 0o755)
	_ = os.MkdirAll(pipCache, 0o755)
	_ = os.MkdirAll(uvCache, 0o755)
	_ = os.MkdirAll(uvPyDir, 0o755)

	return append(os.Environ(),
		"PYTHONUTF8=1",
		"PYTHONUNBUFFERED=1",
		"TEMP="+tmpDir,
		"TMP="+tmpDir,
		"PIP_CACHE_DIR="+pipCache,
		"UV_CACHE_DIR="+uvCache,
		"UV_PYTHON_INSTALL_DIR="+uvPyDir,
	)
}

func (m *Manager) runStreamCmd(ctx context.Context, dir string, env []string, name string, args ...string) error {
	cmd := exec.CommandContext(ctx, name, args...)
	cmd.Dir = dir
	cmd.Env = env
	cmd.SysProcAttr = &syscall.SysProcAttr{
		HideWindow:    true,
		CreationFlags: 0x08000000,
	}

	stdout, err := cmd.StdoutPipe()
	if err != nil {
		return err
	}
	stderr, err := cmd.StderrPipe()
	if err != nil {
		return err
	}
	if err := cmd.Start(); err != nil {
		return err
	}

	var wg sync.WaitGroup
	pipe := func(r io.Reader) {
		defer wg.Done()
		sc := bufio.NewScanner(r)
		sc.Buffer(make([]byte, 0, 16*1024), 256*1024)
		for sc.Scan() {
			m.appendLog(sc.Text())
		}
	}
	wg.Add(2)
	go pipe(stdout)
	go pipe(stderr)

	waitErr := cmd.Wait()
	wg.Wait()
	if ctx.Err() != nil {
		return ctx.Err()
	}
	return waitErr
}

func (m *Manager) downloadStandaloneUv(ctx context.Context) (string, error) {
	toolsDir := filepath.Join(m.cacheDir, "tools")
	if err := os.MkdirAll(toolsDir, 0o755); err != nil {
		return "", err
	}
	targetExe := filepath.Join(toolsDir, "uv.exe")
	if fileExists(targetExe) {
		return targetExe, nil
	}

	zipPath := filepath.Join(toolsDir, "uv-win64.zip.part")
	_ = os.Remove(zipPath)

	req, err := http.NewRequestWithContext(ctx, http.MethodGet, uvDownloadURL, nil)
	if err != nil {
		return "", err
	}
	req.Header.Set("User-Agent", "NekoPilot-Bootstrap/0.9.6")
	client := &http.Client{Timeout: 3 * time.Minute}
	resp, err := client.Do(req)
	if err != nil {
		return "", err
	}
	defer resp.Body.Close()
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return "", fmt.Errorf("HTTP %d", resp.StatusCode)
	}

	f, err := os.Create(zipPath)
	if err != nil {
		return "", err
	}
	if _, err := io.Copy(f, io.LimitReader(resp.Body, 80<<20)); err != nil {
		f.Close()
		_ = os.Remove(zipPath)
		return "", err
	}
	if err := f.Close(); err != nil {
		_ = os.Remove(zipPath)
		return "", err
	}
	defer os.Remove(zipPath)

	zr, err := zip.OpenReader(zipPath)
	if err != nil {
		return "", err
	}
	defer zr.Close()

	for _, zf := range zr.File {
		if strings.EqualFold(filepath.Base(zf.Name), "uv.exe") {
			rc, err := zf.Open()
			if err != nil {
				return "", err
			}
			out, err := os.OpenFile(targetExe, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o755)
			if err != nil {
				rc.Close()
				return "", err
			}
			_, cErr := io.Copy(out, io.LimitReader(rc, 80<<20))
			clErr := out.Close()
			rc.Close()
			if cErr != nil {
				return "", cErr
			}
			if clErr != nil {
				return "", clErr
			}
			return targetExe, nil
		}
	}
	return "", errors.New("压缩包中未找到 uv.exe")
}

func detectSystemPython() (string, string) {
	candidates := []string{}
	for _, name := range []string{"python", "python3"} {
		if p, err := exec.LookPath(name); err == nil {
			// Skip Windows Store app execution alias stub if it doesn't actually run Python
			if !strings.Contains(strings.ToLower(p), `\windowsapps\`) {
				candidates = append(candidates, p)
			}
		}
	}
	// Try Windows Python Launcher `py -3`
	if pyLauncher, err := exec.LookPath("py"); err == nil {
		if out, runErr := runHiddenQuick(4*time.Second, pyLauncher, "-3", "-c", "import sys; print(sys.executable)"); runErr == nil {
			p := strings.TrimSpace(out)
			if p != "" && fileExists(p) {
				candidates = append(candidates, p)
			}
		}
	}

	seen := map[string]bool{}
	var bestExe, bestVer string
	for _, c := range candidates {
		clean := filepath.Clean(c)
		key := strings.ToLower(clean)
		if seen[key] || !fileExists(clean) {
			continue
		}
		seen[key] = true
		ver := queryPythonVersion(clean)
		if ver == "" {
			continue
		}
		if bestExe == "" || (isPythonAtLeast311(ver) && !isPythonAtLeast311(bestVer)) {
			bestExe = clean
			bestVer = ver
		}
		if isPythonAtLeast311(bestVer) {
			break
		}
	}
	return bestExe, bestVer
}

func findUvExecutable(cacheDir string) (string, bool) {
	if cacheDir != "" {
		localUv := filepath.Join(cacheDir, "tools", "uv.exe")
		if fileExists(localUv) {
			return localUv, true
		}
	}
	if p, err := exec.LookPath("uv"); err == nil && fileExists(p) {
		return p, true
	}
	return "", false
}

func queryPythonVersion(pyExe string) string {
	out, err := runHiddenQuick(4*time.Second, pyExe, "-c", "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}.{sys.version_info[2]}')")
	if err != nil {
		return ""
	}
	return parseVersionString(out)
}

func probePythonRuntime(pyExe, pySrc string) (string, []string, error) {
	script := `import importlib.util, sys
mods = ["mcp", "starlette", "uvicorn", "pydantic", "yaml", "psutil", "PIL", "nekopilot"]
missing = [m for m in mods if importlib.util.find_spec(m) is None]
print(f"VER={sys.version_info[0]}.{sys.version_info[1]}.{sys.version_info[2]}")
print("MISSING=" + ",".join(missing))
`
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()

	cmd := exec.CommandContext(ctx, pyExe, "-c", script)
	cmd.SysProcAttr = &syscall.SysProcAttr{
		HideWindow:    true,
		CreationFlags: 0x08000000,
	}
	env := append(os.Environ(), "PYTHONUTF8=1")
	if dirExists(pySrc) {
		existing := os.Getenv("PYTHONPATH")
		if existing != "" {
			env = append(env, "PYTHONPATH="+pySrc+string(os.PathListSeparator)+existing)
		} else {
			env = append(env, "PYTHONPATH="+pySrc)
		}
	}
	cmd.Env = env

	out, err := cmd.CombinedOutput()
	if err != nil {
		return "", nil, fmt.Errorf("%v (%s)", err, strings.TrimSpace(string(out)))
	}

	var ver string
	var missing []string
	for _, ln := range strings.Split(strings.ReplaceAll(string(out), "\r\n", "\n"), "\n") {
		ln = strings.TrimSpace(ln)
		if strings.HasPrefix(ln, "VER=") {
			ver = parseVersionString(strings.TrimPrefix(ln, "VER="))
		} else if strings.HasPrefix(ln, "MISSING=") {
			rest := strings.TrimSpace(strings.TrimPrefix(ln, "MISSING="))
			if rest != "" {
				for _, part := range strings.Split(rest, ",") {
					p := strings.TrimSpace(part)
					if p != "" {
						missing = append(missing, p)
					}
				}
			}
		}
	}
	return ver, missing, nil
}

func parseVersionString(raw string) string {
	m := pyVersionRe.FindStringSubmatch(strings.TrimSpace(raw))
	if len(m) < 3 {
		return ""
	}
	if m[3] != "" {
		return fmt.Sprintf("%s.%s.%s", m[1], m[2], m[3])
	}
	return fmt.Sprintf("%s.%s.0", m[1], m[2])
}

func isPythonAtLeast311(ver string) bool {
	m := pyVersionRe.FindStringSubmatch(strings.TrimSpace(ver))
	if len(m) < 3 {
		return false
	}
	maj, _ := strconv.Atoi(m[1])
	min, _ := strconv.Atoi(m[2])
	return maj > 3 || (maj == 3 && min >= 11)
}

func runHiddenQuick(timeout time.Duration, name string, args ...string) (string, error) {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	cmd := exec.CommandContext(ctx, name, args...)
	cmd.SysProcAttr = &syscall.SysProcAttr{
		HideWindow:    true,
		CreationFlags: 0x08000000,
	}
	out, err := cmd.CombinedOutput()
	return string(out), err
}

func fileExists(path string) bool {
	fi, err := os.Stat(path)
	return err == nil && !fi.IsDir()
}

func dirExists(path string) bool {
	fi, err := os.Stat(path)
	return err == nil && fi.IsDir()
}
