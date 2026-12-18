package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"time"

	wailsRuntime "github.com/wailsapp/wails/v2/pkg/runtime"

	"nekopilot-desktop/internal/adminclient"
	"nekopilot-desktop/internal/bootstrap"
	"nekopilot-desktop/internal/configstore"
	"nekopilot-desktop/internal/gitinfo"
	"nekopilot-desktop/internal/supervisor"
	"nekopilot-desktop/internal/tunnelmgr"
	"nekopilot-desktop/internal/updater"
	"nekopilot-desktop/internal/webquota"
	"nekopilot-desktop/internal/winnative"
)

type App struct {
	ctx         context.Context
	cancelBg    context.CancelFunc
	mu          sync.Mutex
	repoRoot    string
	configPath  string
	adminSecret string
	cfg         configstore.AppConfig
	sup         *supervisor.Supervisor
	admin       *adminclient.Client
	tunnel      *tunnelmgr.Manager
	quota       *webquota.Manager
	updater     *updater.Manager
	bootstrap   *bootstrap.Manager
	hotkey      *winnative.HotkeyListener
	tray        trayController
}

type DesktopSettings struct {
	CloseAction    string `json:"close_action"`
	StartMinimized bool   `json:"start_minimized"`
	AutoStart      bool   `json:"auto_start"`
	RunAsAdmin     bool   `json:"run_as_admin"`
	IsAdmin        bool   `json:"is_admin"`
	TrayReady      bool   `json:"tray_ready"`
	CacheDir       string `json:"cache_dir"`
	ConfigPath     string `json:"config_path"`
}

type CacheCategoryStat struct {
	Key      string `json:"key"`
	Label    string `json:"label"`
	Bytes    int64  `json:"bytes"`
	Files    int    `json:"files"`
	CanClear bool   `json:"can_clear"`
	Note     string `json:"note"`
}

type CacheStats struct {
	CacheDir   string              `json:"cache_dir"`
	TotalBytes int64               `json:"total_bytes"`
	TotalFiles int                 `json:"total_files"`
	Categories []CacheCategoryStat `json:"categories"`
}

type CacheCleanResult struct {
	FreedBytes   int64      `json:"freed_bytes"`
	RemovedFiles int        `json:"removed_files"`
	SkippedFiles int        `json:"skipped_files"`
	After        CacheStats `json:"after"`
}

func NewApp() *App {
	root := detectRepoRoot()
	cfgPath := filepath.Join(root, "config.yaml")
	cfg, _ := configstore.LoadOrCreate(cfgPath)
	secret := configstore.GenerateAdminSecret()

	return &App{
		repoRoot:    root,
		configPath:  cfgPath,
		adminSecret: secret,
		cfg:         cfg,
		quota:       webquota.New(filepath.Join(root, ".env")),
	}
}

// ShouldAutoElevateOnLaunch reports whether NekoPilot should elevate itself before initializing the UI/engine.
func (a *App) ShouldAutoElevateOnLaunch(args []string) bool {
	a.mu.Lock()
	runAsAdmin := a.cfg.Desktop.RunAsAdmin
	a.mu.Unlock()
	return winnative.ShouldAutoElevate(runAsAdmin, winnative.IsRunningAsAdmin(), args)
}

// cacheDirLocked resolves the unified root cache directory while the caller already holds a.mu.
func (a *App) cacheDirLocked() string {
	raw := a.cfg.Server.CacheDir
	if raw == "" {
		raw = "./.cache"
	}
	if filepath.IsAbs(raw) {
		return raw
	}
	return filepath.Join(a.repoRoot, raw)
}

// CacheDir resolves the unified root cache directory (defaulting to <repoRoot>/.cache, never C:\Users).
func (a *App) CacheDir() string {
	a.mu.Lock()
	defer a.mu.Unlock()
	return a.cacheDirLocked()
}

func (a *App) getAdmin() *adminclient.Client {
	a.mu.Lock()
	defer a.mu.Unlock()
	return a.admin
}

func detectRepoRoot() string {
	// Check current working directory and parent directories for server/pyproject.toml or config.example.yaml
	candidates := []string{}
	if wd, err := os.Getwd(); err == nil {
		candidates = append(candidates, wd, filepath.Dir(wd), filepath.Dir(filepath.Dir(wd)), filepath.Dir(filepath.Dir(filepath.Dir(wd))))
	}
	if exe, err := os.Executable(); err == nil {
		dir := filepath.Dir(exe)
		candidates = append(candidates, dir, filepath.Dir(dir), filepath.Dir(filepath.Dir(dir)), filepath.Dir(filepath.Dir(filepath.Dir(dir))))
	}
	for _, c := range candidates {
		if _, err := os.Stat(filepath.Join(c, "server", "pyproject.toml")); err == nil {
			return c
		}
		if _, err := os.Stat(filepath.Join(c, "config.example.yaml")); err == nil {
			return c
		}
	}
	wd, _ := os.Getwd()
	return wd
}

func (a *App) startup(ctx context.Context) {
	a.ctx = ctx
	bgCtx, cancel := context.WithCancel(ctx)
	a.cancelBg = cancel

	cfg, err := configstore.LoadOrCreate(a.configPath)
	if err == nil {
		a.cfg = cfg
	}

	// Self-heal stale autostart path (HKCU Run or elevated Task Scheduler) if the install folder was moved or renamed
	_ = winnative.SyncAutoStartIfEnabled(a.cfg.Desktop.StartMinimized, a.cfg.Desktop.RunAsAdmin)

	a.mu.Lock()
	a.admin = adminclient.New(a.cfg.Server.AdminHost, a.cfg.Server.AdminPort, a.adminSecret)
	a.mu.Unlock()
	a.sup = supervisor.New(
		a.repoRoot,
		a.configPath,
		a.adminSecret,
		func(line string) {
			wailsRuntime.EventsEmit(a.ctx, "engine:log", line)
		},
		func(state supervisor.EngineState) {
			wailsRuntime.EventsEmit(a.ctx, "engine:state", state)
		},
	)
	a.tunnel = tunnelmgr.New(
		func(host, fullURL string) {
			// Automatically register runtime tunnel hostname in Python Host allowlist
			if admin := a.getAdmin(); admin != nil {
				callCtx, c := context.WithTimeout(context.Background(), 4*time.Second)
				defer c()
				_ = admin.AddAllowedHost(callCtx, host)
			}
			wailsRuntime.EventsEmit(a.ctx, "tunnel:url", fullURL)
		},
		func(status tunnelmgr.TunnelStatus) {
			wailsRuntime.EventsEmit(a.ctx, "tunnel:status", status)
		},
	)

	// Register Windows native global Panic hotkey (Ctrl+Alt+Shift+K)
	a.hotkey = winnative.StartPanicHotkey(func() {
		_ = a.TriggerPanic("Global Hotkey Ctrl+Alt+Shift+K")
		wailsRuntime.EventsEmit(a.ctx, "panic:triggered", "Global Hotkey Ctrl+Alt+Shift+K")
	})

	// Start Windows System Tray
	a.startTray()

	// Auto-start Python MCP engine on desktop launch (delay briefly if replacing a non-admin instance so ports release cleanly)
	go func() {
		for _, arg := range os.Args[1:] {
			if strings.EqualFold(strings.TrimSpace(arg), "--elevated-relaunch") {
				time.Sleep(750 * time.Millisecond)
				break
			}
		}
		_ = a.sup.Start()
	}()

	// Background loop: subscribe to SSE audit stream & periodic health sync
	go a.auditStreamLoop(bgCtx)
	go a.healthPollLoop(bgCtx)

	// Initialize app updater and start delayed/periodic background check loop
	updMgr := a.ensureUpdater()
	updMgr.StartBackgroundLoop(bgCtx)

	// Configure persistent on-disk quota snapshot cache & silent Gemini Cookie keep-alive
	if a.quota != nil {
		a.quota.SetCachePath(filepath.Join(a.CacheDir(), "webquota_cache.json"))
		a.quota.StartKeepAlive(bgCtx)
	}
}

func (a *App) shutdown(ctx context.Context) {
	a.stopTray()
	if a.cancelBg != nil {
		a.cancelBg()
	}
	if a.hotkey != nil {
		a.hotkey.Stop()
	}
	if a.tunnel != nil {
		_ = a.tunnel.Stop()
	}
	if a.sup != nil {
		_ = a.sup.Stop()
	}
}

func (a *App) auditStreamLoop(ctx context.Context) {
	for {
		select {
		case <-ctx.Done():
			return
		default:
		}
		admin := a.getAdmin()
		if admin == nil {
			time.Sleep(time.Second)
			continue
		}
		_ = admin.StreamAudit(
			ctx,
			func(ev adminclient.AuditEvent) {
				wailsRuntime.EventsEmit(a.ctx, "audit:event", ev)
			},
			func(snap adminclient.HealthSnapshot) {
				wailsRuntime.EventsEmit(a.ctx, "health:update", snap)
			},
			func(devEv adminclient.DeviceApprovalEvent) {
				wailsRuntime.EventsEmit(a.ctx, "device:approval", devEv)
				if devEv.Action == "new_pending" {
					a.showMainWindow()
				}
			},
		)
		select {
		case <-ctx.Done():
			return
		case <-time.After(2 * time.Second):
		}
	}
}

func (a *App) healthPollLoop(ctx context.Context) {
	ticker := time.NewTicker(1 * time.Second)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			admin := a.getAdmin()
			if admin == nil {
				continue
			}
			c, cancel := context.WithTimeout(ctx, 2*time.Second)
			snap, err := admin.Health(c)
			cancel()
			if err == nil {
				wailsRuntime.EventsEmit(a.ctx, "health:update", snap)
			}
		}
	}
}

// --- Exposed Wails Bindings ---

func (a *App) WindowMinimize() {
	if a.ctx != nil {
		wailsRuntime.WindowMinimise(a.ctx)
	}
}

func (a *App) WindowToggleMaximize() bool {
	if a.ctx == nil {
		return false
	}
	wailsRuntime.WindowToggleMaximise(a.ctx)
	return wailsRuntime.WindowIsMaximised(a.ctx)
}

func (a *App) WindowIsMaximised() bool {
	if a.ctx == nil {
		return false
	}
	return wailsRuntime.WindowIsMaximised(a.ctx)
}

func (a *App) WindowClose() {
	if a.ctx == nil {
		return
	}
	a.mu.Lock()
	closeAction := a.cfg.Desktop.CloseAction
	a.mu.Unlock()
	if closeAction == "tray" && a.tray.ready.Load() {
		wailsRuntime.WindowHide(a.ctx)
		return
	}
	a.tray.quitting.Store(true)
	wailsRuntime.Quit(a.ctx)
}

func (a *App) GetDesktopSettings() DesktopSettings {
	a.mu.Lock()
	cfg := a.cfg
	a.mu.Unlock()
	closeAction := cfg.Desktop.CloseAction
	if closeAction != "tray" && closeAction != "exit" {
		closeAction = "tray"
	}
	return DesktopSettings{
		CloseAction:    closeAction,
		StartMinimized: cfg.Desktop.StartMinimized,
		AutoStart:      winnative.IsAutoStartEnabled(),
		RunAsAdmin:     cfg.Desktop.RunAsAdmin || winnative.IsElevatedAutoStartEnabled(),
		IsAdmin:        winnative.IsRunningAsAdmin(),
		TrayReady:      a.tray.ready.Load(),
		CacheDir:       a.CacheDir(),
		ConfigPath:     a.configPath,
	}
}

func (a *App) SaveDesktopSettings(closeAction string, startMinimized bool, autoStart bool, runAsAdmin bool) (DesktopSettings, error) {
	if closeAction != "tray" && closeAction != "exit" {
		return a.GetDesktopSettings(), fmt.Errorf("无效的窗口关闭行为: %s", closeAction)
	}
	if err := winnative.ConfigureAutoStart(autoStart, startMinimized, runAsAdmin); err != nil {
		return a.GetDesktopSettings(), err
	}

	a.mu.Lock()
	a.cfg.Desktop.CloseAction = closeAction
	a.cfg.Desktop.StartMinimized = startMinimized
	a.cfg.Desktop.RunAsAdmin = runAsAdmin
	cfgCopy := a.cfg
	a.mu.Unlock()

	if err := configstore.Save(a.configPath, cfgCopy); err != nil {
		return a.GetDesktopSettings(), err
	}
	return a.GetDesktopSettings(), nil
}

func (a *App) RelaunchAsAdmin() error {
	if winnative.IsRunningAsAdmin() {
		return nil
	}
	if err := winnative.RelaunchAsAdmin("--elevated-relaunch"); err != nil {
		return err
	}
	// Release ports and exit current non-admin instance asynchronously so the frontend call returns cleanly
	go func() {
		time.Sleep(120 * time.Millisecond)
		if a.tunnel != nil {
			_ = a.tunnel.Stop()
		}
		if a.sup != nil {
			_ = a.sup.Stop()
		}
		a.tray.quitting.Store(true)
		if a.ctx != nil {
			wailsRuntime.Quit(a.ctx)
		}
	}()
	return nil
}

func (a *App) OpenCacheFolder() {
	dir := a.CacheDir()
	_ = os.MkdirAll(dir, 0o755)
	_ = exec.Command("explorer.exe", dir).Start()
}

func (a *App) OpenConfigFolder() {
	_ = exec.Command("explorer.exe", a.repoRoot).Start()
}

// SetUITheme persists the active desktop theme ('light' or 'dark') for the on-screen GUI indicator
// and forwards it immediately to the running Python engine over the local Admin API.
func (a *App) SetUITheme(theme string) error {
	norm := "light"
	if strings.EqualFold(strings.TrimSpace(theme), "dark") {
		norm = "dark"
	}
	cacheDir := a.CacheDir()
	_ = os.MkdirAll(cacheDir, 0o755)
	_ = os.WriteFile(filepath.Join(cacheDir, "ui_theme.txt"), []byte(norm), 0o644)

	if admin := a.getAdmin(); admin != nil {
		ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
		defer cancel()
		_ = admin.SetUITheme(ctx, norm)
	}
	return nil
}

func dirSizeAndCount(root string) (int64, int) {
	var total int64
	var files int
	_ = filepath.WalkDir(root, func(path string, d os.DirEntry, err error) error {
		if err != nil || d.IsDir() {
			return nil
		}
		if info, statErr := d.Info(); statErr == nil {
			total += info.Size()
			files++
		}
		return nil
	})
	return total, files
}

func removeDirContentsBestEffort(root string, removeSelf bool) (freed int64, removed int, skipped int) {
	info, err := os.Stat(root)
	if err != nil {
		return 0, 0, 0
	}
	if !info.IsDir() {
		sz := info.Size()
		if os.Remove(root) == nil {
			return sz, 1, 0
		}
		return 0, 0, 1
	}

	var dirs []string
	_ = filepath.WalkDir(root, func(path string, d os.DirEntry, walkErr error) error {
		if walkErr != nil {
			return nil
		}
		if d.IsDir() {
			if path != root || removeSelf {
				dirs = append(dirs, path)
			}
			return nil
		}
		var sz int64
		if fi, e := d.Info(); e == nil {
			sz = fi.Size()
		}
		if os.Remove(path) == nil {
			freed += sz
			removed++
		} else {
			skipped++
		}
		return nil
	})
	// Remove empty directories deepest-first
	for i := len(dirs) - 1; i >= 0; i-- {
		_ = os.Remove(dirs[i])
	}
	return freed, removed, skipped
}

// protectedCacheEntries lists persistent runtime state stored inside .cache that
// ClearCache must NEVER count as clearable junk or delete.
var protectedCacheEntries = map[string]bool{
	"workflows.db":         true,
	"workflows.db-wal":     true,
	"workflows.db-shm":     true,
	"workflows.db-journal": true,
	"snapshots":            true,
	"trash":                true,
	"uv-python":            true,
	"tools":                true,
	"updates":              true,
	"browser_profile":      true,
	"pip":                  true,
	"ui_theme.txt":         true,
	"webquota_cache.json":  true,
	"oauth_store.json":     true,
	"device_trust.json":    true,
	"trusted_devices.json": true,
}

func isProtectedCacheEntry(name string) bool {
	lower := strings.ToLower(strings.TrimSpace(name))
	if protectedCacheEntries[lower] {
		return true
	}
	if strings.HasSuffix(lower, ".db") ||
		strings.HasSuffix(lower, ".db-wal") ||
		strings.HasSuffix(lower, ".db-shm") ||
		strings.HasSuffix(lower, ".db-journal") {
		return true
	}
	return false
}

func (a *App) GetCacheStats() CacheStats {
	base := a.CacheDir()
	_ = os.MkdirAll(base, 0o755)

	tmpB, tmpF := dirSizeAndCount(filepath.Join(base, "tmp"))
	pycB, pycF := dirSizeAndCount(filepath.Join(base, "pycache"))

	var buildB int64
	var buildF int
	for _, sub := range []string{"go-build", "vite", "pytest"} {
		b, f := dirSizeAndCount(filepath.Join(base, sub))
		buildB += b
		buildF += f
	}

	wvB, wvF := dirSizeAndCount(filepath.Join(base, "webview2"))

	// Count only non-protected remaining top-level entries inside .cache
	known := map[string]bool{
		"tmp": true, "pycache": true, "go-build": true, "vite": true, "pytest": true, "webview2": true,
	}
	var otherB int64
	var otherF int
	if entries, err := os.ReadDir(base); err == nil {
		for _, e := range entries {
			if known[strings.ToLower(e.Name())] || isProtectedCacheEntry(e.Name()) {
				continue
			}
			p := filepath.Join(base, e.Name())
			if e.IsDir() {
				b, f := dirSizeAndCount(p)
				otherB += b
				otherF += f
			} else if fi, statErr := e.Info(); statErr == nil {
				otherB += fi.Size()
				otherF++
			}
		}
	}

	cats := []CacheCategoryStat{
		{
			Key:      "tmp",
			Label:    "运行临时文件",
			Bytes:    tmpB,
			Files:    tmpF,
			CanClear: true,
			Note:     ".cache/tmp（Python / 进程临时缓冲）",
		},
		{
			Key:      "pycache",
			Label:    "Python 字节码缓存",
			Bytes:    pycB,
			Files:    pycF,
			CanClear: true,
			Note:     ".cache/pycache（下次启动自动按需重建）",
		},
		{
			Key:      "build",
			Label:    "构建与测试缓存",
			Bytes:    buildB,
			Files:    buildF,
			CanClear: true,
			Note:     ".cache/go-build · vite · pytest",
		},
		{
			Key:      "webview2",
			Label:    "WebView2 渲染缓存",
			Bytes:    wvB,
			Files:    wvF,
			CanClear: true,
			Note:     "仅清理渲染与代码缓存，保留主题偏好并跳过运行中锁定文件",
		},
	}
	if otherF > 0 || otherB > 0 {
		cats = append(cats, CacheCategoryStat{
			Key:      "other",
			Label:    "其他缓存文件",
			Bytes:    otherB,
			Files:    otherF,
			CanClear: true,
			Note:     ".cache 下其他杂项缓存",
		})
	}

	totalB := tmpB + pycB + buildB + wvB + otherB
	totalF := tmpF + pycF + buildF + wvF + otherF
	return CacheStats{
		CacheDir:   base,
		TotalBytes: totalB,
		TotalFiles: totalF,
		Categories: cats,
	}
}

func (a *App) ClearCache(scope string) (CacheCleanResult, error) {
	base := filepath.Clean(a.CacheDir())
	if base == "" || base == "." || base == string(os.PathSeparator) {
		return CacheCleanResult{}, fmt.Errorf("无效的缓存目录路径")
	}

	var freed int64
	var removed, skipped int
	addRes := func(f int64, r, s int) {
		freed += f
		removed += r
		skipped += s
	}

	clearTmp := func() {
		addRes(removeDirContentsBestEffort(filepath.Join(base, "tmp"), false))
		_ = os.MkdirAll(filepath.Join(base, "tmp"), 0o755)
	}
	clearPycache := func() {
		addRes(removeDirContentsBestEffort(filepath.Join(base, "pycache"), false))
		_ = os.MkdirAll(filepath.Join(base, "pycache"), 0o755)
	}
	clearBuild := func() {
		for _, sub := range []string{"go-build", "vite", "pytest"} {
			addRes(removeDirContentsBestEffort(filepath.Join(base, sub), true))
		}
	}
	clearWebview2 := func() {
		// Clean volatile WebView2 caches while keeping Local Storage (theme preferences) intact
		eb := filepath.Join(base, "webview2", "EBWebView")
		volatileDirs := []string{
			filepath.Join(eb, "Default", "Cache"),
			filepath.Join(eb, "Default", "Code Cache"),
			filepath.Join(eb, "Default", "GPUCache"),
			filepath.Join(eb, "Default", "DawnGraphiteCache"),
			filepath.Join(eb, "Default", "DawnWebGPUCache"),
			filepath.Join(eb, "Default", "Service Worker", "CacheStorage"),
			filepath.Join(eb, "GrShaderCache"),
			filepath.Join(eb, "GraphiteDawnCache"),
			filepath.Join(eb, "ShaderCache"),
			filepath.Join(eb, "Crashpad"),
		}
		for _, d := range volatileDirs {
			addRes(removeDirContentsBestEffort(d, false))
		}
	}
	clearOther := func() {
		known := map[string]bool{
			"tmp": true, "pycache": true, "go-build": true, "vite": true, "pytest": true, "webview2": true,
		}
		if entries, err := os.ReadDir(base); err == nil {
			for _, e := range entries {
				if known[strings.ToLower(e.Name())] || isProtectedCacheEntry(e.Name()) {
					continue
				}
				addRes(removeDirContentsBestEffort(filepath.Join(base, e.Name()), true))
			}
		}
	}

	switch scope {
	case "", "all":
		clearTmp()
		clearPycache()
		clearBuild()
		clearWebview2()
		clearOther()
	case "tmp":
		clearTmp()
	case "pycache":
		clearPycache()
	case "build":
		clearBuild()
	case "webview2":
		clearWebview2()
	case "other":
		clearOther()
	default:
		return CacheCleanResult{}, fmt.Errorf("未知的缓存清理范围: %s", scope)
	}

	return CacheCleanResult{
		FreedBytes:   freed,
		RemovedFiles: removed,
		SkippedFiles: skipped,
		After:        a.GetCacheStats(),
	}, nil
}

func (a *App) GetConfig() configstore.AppConfig {
	a.mu.Lock()
	defer a.mu.Unlock()
	return a.cfg
}

func (a *App) GetConfigPath() string {
	return a.configPath
}

func (a *App) SaveConfigAndRestart(cfg configstore.AppConfig) error {
	// Read latest on-disk config best-effort so fields managed outside this dialog
	// (such as Python-persisted game_acceleration toggles) are never silently clobbered.
	diskCfg, diskErr := configstore.LoadOrCreate(a.configPath)

	a.mu.Lock()
	// Desktop preferences (close action, autostart, admin elevation, updater prefs)
	// are exclusively managed by SaveDesktopSettings / SaveUpdatePreferences / SetAutoStart,
	// never by SandboxConfig / Tunnel SaveConfigAndRestart. Always preserve the live Desktop config.
	cfg.Desktop = a.cfg.Desktop

	// Preserve game_acceleration flags managed via GameAddonsCard / Python Admin API.
	if diskErr == nil {
		cfg.Modules.Gui.GameAcceleration = diskCfg.Modules.Gui.GameAcceleration
	} else {
		cfg.Modules.Gui.GameAcceleration = a.cfg.Modules.Gui.GameAcceleration
	}
	a.mu.Unlock()

	// Persist to disk BEFORE mutating in-memory a.cfg / a.admin so failed writes never desync memory.
	if err := configstore.Save(a.configPath, cfg); err != nil {
		return err
	}

	a.mu.Lock()
	a.cfg = cfg
	a.admin = adminclient.New(cfg.Server.AdminHost, cfg.Server.AdminPort, a.adminSecret)
	a.mu.Unlock()

	if a.sup != nil {
		return a.sup.Restart()
	}
	return nil
}

func (a *App) RotatePrimaryToken() (string, error) {
	a.mu.Lock()
	newTok := configstore.GenerateToken()
	if len(a.cfg.Auth.Tokens) == 0 {
		a.cfg.Auth.Tokens = []configstore.TokenEntry{
			{
				ID:             "default-web-agent",
				TokenEnv:       configstore.DefaultTokenEnvVar,
				Token:          newTok,
				AllowedModules: []string{"filesystem", "terminal", "gui", "system"},
			},
		}
	} else {
		a.cfg.Auth.Tokens[0].Token = newTok
	}
	cfgCopy := a.cfg
	a.mu.Unlock()

	if err := configstore.Save(a.configPath, cfgCopy); err != nil {
		return "", err
	}
	if a.sup != nil {
		_ = a.sup.Restart()
	}
	return newTok, nil
}

func (a *App) PickWorkspaceDirectory() (string, error) {
	return wailsRuntime.OpenDirectoryDialog(a.ctx, wailsRuntime.OpenDialogOptions{
		Title: "选择沙箱工作区目录",
	})
}

func (a *App) PickExecutableFile() (string, error) {
	return wailsRuntime.OpenFileDialog(a.ctx, wailsRuntime.OpenDialogOptions{
		Title: "选择允许启动的可执行程序 (.exe)",
		Filters: []wailsRuntime.FileFilter{
			{DisplayName: "Windows 可执行文件 (*.exe)", Pattern: "*.exe"},
			{DisplayName: "所有文件 (*.*)", Pattern: "*.*"},
		},
	})
}

func (a *App) GetEngineState() supervisor.EngineState {
	if a.sup == nil {
		return supervisor.EngineState{}
	}
	return a.sup.State()
}

func (a *App) GetEngineLogs() []string {
	if a.sup == nil {
		return []string{}
	}
	return a.sup.Logs()
}

func (a *App) StartEngine() error {
	if a.sup == nil {
		return fmt.Errorf("supervisor not initialized")
	}
	return a.sup.Start()
}

func (a *App) StopEngine() error {
	if a.sup == nil {
		return nil
	}
	return a.sup.Stop()
}

func (a *App) RestartEngine() error {
	if a.sup == nil {
		return fmt.Errorf("supervisor not initialized")
	}
	return a.sup.Restart()
}

func (a *App) GetHealth() (adminclient.HealthSnapshot, error) {
	admin := a.getAdmin()
	if admin == nil {
		return adminclient.HealthSnapshot{}, fmt.Errorf("admin client not ready")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	return admin.Health(ctx)
}

func (a *App) TriggerPanic(reason string) error {
	admin := a.getAdmin()
	if admin == nil {
		return fmt.Errorf("admin client not ready")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	if err := admin.TriggerPanic(ctx, reason); err != nil {
		return err
	}
	a.updateTrayLockState(true)
	if snap, err := admin.Health(ctx); err == nil {
		wailsRuntime.EventsEmit(a.ctx, "health:update", snap)
	}
	return nil
}

func (a *App) ResumeFromPanic() error {
	admin := a.getAdmin()
	if admin == nil {
		return fmt.Errorf("admin client not ready")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	if err := admin.Resume(ctx); err != nil {
		return err
	}
	a.updateTrayLockState(false)
	if snap, err := admin.Health(ctx); err == nil {
		wailsRuntime.EventsEmit(a.ctx, "health:update", snap)
	}
	return nil
}

func (a *App) GetRecentAudit(limit int, module, decision string) ([]adminclient.AuditEvent, error) {
	admin := a.getAdmin()
	if admin == nil {
		return []adminclient.AuditEvent{}, nil
	}
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	return admin.RecentAudit(ctx, limit, module, decision)
}

func (a *App) GetAuditDates() (adminclient.AuditDatesResponse, error) {
	admin := a.getAdmin()
	if admin == nil {
		return adminclient.AuditDatesResponse{
			Today: time.Now().Format("2006-01-02"),
			Dates: []adminclient.AuditDateEntry{},
		}, nil
	}
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	return admin.GetAuditDates(ctx)
}

func (a *App) GetAuditByDate(date string, limit int, module, decision string) ([]adminclient.AuditEvent, error) {
	admin := a.getAdmin()
	if admin == nil {
		return []adminclient.AuditEvent{}, nil
	}
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	return admin.RecentAuditByDate(ctx, date, limit, module, decision)
}

func (a *App) DiscoverWindows() ([]adminclient.DiscoveredWindow, error) {
	admin := a.getAdmin()
	if admin == nil {
		return []adminclient.DiscoveredWindow{}, fmt.Errorf("engine not running")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
	defer cancel()
	return admin.DiscoverWindows(ctx)
}

func (a *App) GetOAuthState() (adminclient.OAuthState, error) {
	admin := a.getAdmin()
	if admin == nil {
		return adminclient.OAuthState{Sessions: []adminclient.OAuthSession{}}, fmt.Errorf("engine not running")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	return admin.GetOAuthState(ctx)
}

func (a *App) RevokeOAuthSession(tokenID string) error {
	admin := a.getAdmin()
	if admin == nil {
		return fmt.Errorf("engine not running")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	return admin.RevokeOAuthSession(ctx, tokenID)
}

func (a *App) GetDeviceTrustState() (adminclient.DeviceTrustState, error) {
	admin := a.getAdmin()
	if admin == nil {
		return adminclient.DeviceTrustState{
			Pending: []adminclient.PendingApproval{},
			Trusted: []adminclient.TrustedDevice{},
		}, fmt.Errorf("engine not running")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	return admin.GetDeviceTrustState(ctx)
}

func (a *App) ApproveDevice(approvalID string) (adminclient.DeviceTrustState, error) {
	admin := a.getAdmin()
	if admin == nil {
		return adminclient.DeviceTrustState{
			Pending: []adminclient.PendingApproval{},
			Trusted: []adminclient.TrustedDevice{},
		}, fmt.Errorf("engine not running")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	return admin.ApproveDevice(ctx, approvalID)
}

func (a *App) DenyDevice(approvalID string) (adminclient.DeviceTrustState, error) {
	admin := a.getAdmin()
	if admin == nil {
		return adminclient.DeviceTrustState{
			Pending: []adminclient.PendingApproval{},
			Trusted: []adminclient.TrustedDevice{},
		}, fmt.Errorf("engine not running")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	return admin.DenyDevice(ctx, approvalID)
}

func (a *App) RemoveTrustedDevice(deviceKey string) (adminclient.DeviceTrustState, error) {
	admin := a.getAdmin()
	if admin == nil {
		return adminclient.DeviceTrustState{
			Pending: []adminclient.PendingApproval{},
			Trusted: []adminclient.TrustedDevice{},
		}, fmt.Errorf("engine not running")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	return admin.RemoveTrustedDevice(ctx, deviceKey)
}

func (a *App) RenameTrustedDevice(deviceKey, alias string) (adminclient.DeviceTrustState, error) {
	admin := a.getAdmin()
	if admin == nil {
		return adminclient.DeviceTrustState{
			Pending: []adminclient.PendingApproval{},
			Trusted: []adminclient.TrustedDevice{},
		}, fmt.Errorf("engine not running")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	return admin.RenameTrustedDevice(ctx, deviceKey, alias)
}

func (a *App) RotateOAuthPasscode() (string, error) {
	admin := a.getAdmin()
	if admin != nil && a.sup != nil && a.sup.State().Running {
		ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
		defer cancel()
		if st, err := admin.RotateOAuthPasscode(ctx); err == nil && strings.TrimSpace(st.ApprovalPasscode) != "" {
			a.mu.Lock()
			a.cfg.Auth.OAuth.ApprovalPasscode = st.ApprovalPasscode
			a.mu.Unlock()
			return st.ApprovalPasscode, nil
		}
	}

	a.mu.Lock()
	code := configstore.GeneratePasscode()
	a.cfg.Auth.OAuth.ApprovalPasscode = code
	cfgCopy := a.cfg
	a.mu.Unlock()

	if err := configstore.Save(a.configPath, cfgCopy); err != nil {
		return "", err
	}
	if a.sup != nil {
		_ = a.sup.Restart()
	}
	return code, nil
}

func (a *App) StartTunnel() error {
	a.mu.Lock()
	tcfg := a.cfg.Tunnel
	port := a.cfg.Server.Port
	a.mu.Unlock()
	if a.tunnel == nil {
		return fmt.Errorf("tunnel manager not ready")
	}
	return a.tunnel.Start(tcfg, port)
}

func (a *App) StopTunnel() error {
	if a.tunnel == nil {
		return nil
	}
	return a.tunnel.Stop()
}

func (a *App) GetTunnelStatus() tunnelmgr.TunnelStatus {
	if a.tunnel == nil {
		return tunnelmgr.TunnelStatus{}
	}
	return a.tunnel.Status()
}

func (a *App) ClearTunnelLogs() tunnelmgr.TunnelStatus {
	if a.tunnel == nil {
		return tunnelmgr.TunnelStatus{}
	}
	return a.tunnel.ClearLogs()
}

func (a *App) DiscoverExternalTunnels() tunnelmgr.TunnelDiscoveryResult {
	a.mu.Lock()
	port := a.cfg.Server.Port
	frpCfg := a.cfg.Tunnel.Frp.ConfigPath
	a.mu.Unlock()

	var excludePIDs []int
	var builtinStatus tunnelmgr.TunnelStatus
	if a.tunnel != nil {
		builtinStatus = a.tunnel.Status()
		if pid := a.tunnel.PID(); pid > 0 {
			excludePIDs = append(excludePIDs, pid)
		}
	}

	res := tunnelmgr.DiscoverLocalTunnels(port, a.repoRoot, frpCfg, excludePIDs...)
	items := append([]tunnelmgr.DiscoveredTunnel(nil), res.Items...)

	// Include active built-in managed tunnel if running
	if builtinStatus.Running {
		if pub := strings.TrimSpace(builtinStatus.PublicURL); pub != "" {
			items = append(items, tunnelmgr.DiscoveredTunnel{
				Provider:    "builtin",
				Name:        fmt.Sprintf("NekoPilot 内置隧道 (%s)", builtinStatus.Provider),
				PublicURL:   pub,
				TargetAddr:  fmt.Sprintf("127.0.0.1:%d", port),
				MatchesPort: true,
				Source:      "builtin",
				Status:      "ready",
				Detail:      "由 NekoPilot 内置托管的活跃公网隧道",
			})
		} else {
			items = append(items, tunnelmgr.DiscoveredTunnel{
				Provider:    "builtin",
				Name:        fmt.Sprintf("NekoPilot 内置隧道 (%s)", builtinStatus.Provider),
				TargetAddr:  fmt.Sprintf("127.0.0.1:%d", port),
				MatchesPort: true,
				Source:      "builtin",
				Status:      "running_no_url",
				Detail:      "由 NekoPilot 内置托管，正在建立连接并等待分配公网地址",
			})
		}
	}

	// Include passively captured external public URLs observed by the MCP server
	if admin := a.getAdmin(); admin != nil {
		ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
		snap, err := admin.Health(ctx)
		cancel()
		if err == nil {
			for _, obs := range snap.ObservedPublicURLs {
				if strings.TrimSpace(obs.URL) == "" {
					continue
				}
				srcLabel := "Host 请求头"
				if obs.Source == "forwarded_header" {
					srcLabel = "反向代理转发头"
				}
				ipRecs := make([]tunnelmgr.DiscoveredIPRecord, 0, len(obs.IPRecords))
				for _, rec := range obs.IPRecords {
					ipRecs = append(ipRecs, tunnelmgr.DiscoveredIPRecord{
						IP:            rec.IP,
						IsLocal:       rec.IsLocal,
						LocalKind:     rec.LocalKind,
						Subnet:        rec.Subnet,
						Hits:          rec.Hits,
						LastSeenAt:    rec.LastSeenAt,
						Clients:       append([]string(nil), rec.Clients...),
						Authenticated: rec.Authenticated,
					})
				}
				cliSums := make([]tunnelmgr.DiscoveredClientSummary, 0, len(obs.ClientSummaries))
				for _, cs := range obs.ClientSummaries {
					cliSums = append(cliSums, tunnelmgr.DiscoveredClientSummary{
						ClientID:      cs.ClientID,
						Label:         cs.Label,
						Hits:          cs.Hits,
						UniqueIPs:     cs.UniqueIPs,
						LastSeenAt:    cs.LastSeenAt,
						Authenticated: cs.Authenticated,
						HasLocalIP:    cs.HasLocalIP,
					})
				}
				items = append(items, tunnelmgr.DiscoveredTunnel{
					Provider:              "observed",
					Name:                  fmt.Sprintf("已捕获外部入口 (%s)", obs.Host),
					PublicURL:             obs.URL,
					TargetAddr:            fmt.Sprintf("127.0.0.1:%d", port),
					MatchesPort:           true,
					Source:                obs.Source,
					Status:                "ready",
					Detail:                fmt.Sprintf("通过近期外部访问请求的 %s 自动捕获（累计 %d 次请求），可直接一键回填", srcLabel, obs.Hits),
					LastClientIP:          obs.LastClientIP,
					LastClientIPIsLocal:   obs.LastClientIPIsLocal,
					LastClientIPLocalKind: obs.LastClientIPLocalKind,
					RecentIPs:             append([]string(nil), obs.RecentIPs...),
					IPRecords:             ipRecs,
					ClientSummaries:       cliSums,
					HasLocalIP:            obs.HasLocalIP,
					UnauthenticatedHits:   obs.UnauthenticatedHits,
				})
			}
		}
	}

	res.Items = tunnelmgr.MergeAndSortDiscovered(items)
	return res
}

func (a *App) OpenExternalURL(rawURL string) error {
	cleaned := strings.TrimSpace(rawURL)
	u, err := url.Parse(cleaned)
	if err != nil {
		return fmt.Errorf("invalid url: %w", err)
	}
	scheme := strings.ToLower(u.Scheme)
	host := strings.ToLower(u.Hostname())
	allowed := scheme == "https" || (scheme == "http" && (host == "127.0.0.1" || host == "localhost"))
	if !allowed {
		return fmt.Errorf("only https:// or local 127.0.0.1/localhost URLs can be opened")
	}
	if a.ctx != nil {
		wailsRuntime.BrowserOpenURL(a.ctx, cleaned)
		return nil
	}
	return fmt.Errorf("desktop runtime not ready")
}

func (a *App) GetConnectionSnippets() map[string]string {
	a.mu.Lock()
	cfg := a.cfg
	a.mu.Unlock()

	baseURL := fmt.Sprintf("http://%s:%d", cfg.Server.Host, cfg.Server.Port)
	if cfg.Server.PublicBaseURL != "" {
		baseURL = cfg.Server.PublicBaseURL
		for len(baseURL) > 0 && baseURL[len(baseURL)-1] == '/' {
			baseURL = baseURL[:len(baseURL)-1]
		}
	}
	if a.tunnel != nil {
		if st := a.tunnel.Status(); st.Running && st.PublicURL != "" {
			baseURL = st.PublicURL
		}
	}
	token := "<YOUR_TOKEN>"
	if len(cfg.Auth.Tokens) > 0 && cfg.Auth.Tokens[0].Token != "" {
		token = cfg.Auth.Tokens[0].Token
	}

	mcpConfig := map[string]interface{}{
		"mcpServers": map[string]interface{}{
			"nekopilot": map[string]interface{}{
				"type": "streamable-http",
				"url":  baseURL + "/mcp",
				"headers": map[string]string{
					"Authorization": "Bearer " + token,
				},
			},
		},
	}
	mcpJSON, _ := json.MarshalIndent(mcpConfig, "", "  ")

	sseConfig := map[string]interface{}{
		"mcpServers": map[string]interface{}{
			"nekopilot-sse": map[string]interface{}{
				"type": "sse",
				"url":  baseURL + "/sse",
				"headers": map[string]string{
					"Authorization": "Bearer " + token,
				},
			},
		},
	}
	sseJSON, _ := json.MarshalIndent(sseConfig, "", "  ")

	return map[string]string{
		"streamable_http_url": baseURL + "/mcp",
		"legacy_sse_url":      baseURL + "/sse",
		"oauth_discovery_url": baseURL + "/.well-known/oauth-authorization-server",
		"oauth_authorize_url": baseURL + "/oauth/authorize",
		"oauth_token_url":     baseURL + "/oauth/token",
		"mcp_json":            string(mcpJSON),
		"sse_json":            string(sseJSON),
	}
}

func (a *App) GetRecentFileChanges(limit int) ([]adminclient.FileChangeRecord, error) {
	admin := a.getAdmin()
	if admin == nil {
		return []adminclient.FileChangeRecord{}, nil
	}
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	return admin.RecentChanges(ctx, limit)
}

func (a *App) GetFileChangeDiff(changeID string) (adminclient.FileChangeDiff, error) {
	admin := a.getAdmin()
	if admin == nil {
		return adminclient.FileChangeDiff{Lines: []adminclient.DiffLine{}}, fmt.Errorf("engine not running")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
	defer cancel()
	return admin.GetChangeDiff(ctx, changeID)
}

func (a *App) RollbackFileChange(changeID string) (adminclient.RollbackResult, error) {
	admin := a.getAdmin()
	if admin == nil {
		return adminclient.RollbackResult{}, fmt.Errorf("engine not running")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	return admin.RollbackChange(ctx, changeID)
}

func (a *App) ReviewFileChange(changeID string, reviewed bool) (adminclient.ReviewResult, error) {
	admin := a.getAdmin()
	if admin == nil {
		return adminclient.ReviewResult{}, fmt.Errorf("engine not running")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
	defer cancel()
	return admin.ReviewChange(ctx, changeID, reviewed)
}

func (a *App) ReviewAllFileChanges() (adminclient.ReviewAllResult, error) {
	admin := a.getAdmin()
	if admin == nil {
		return adminclient.ReviewAllResult{}, fmt.Errorf("engine not running")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	return admin.ReviewAllChanges(ctx)
}

func (a *App) ListTrashItems() ([]adminclient.TrashItem, error) {
	admin := a.getAdmin()
	if admin == nil {
		return []adminclient.TrashItem{}, nil
	}
	ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
	defer cancel()
	return admin.ListTrash(ctx)
}

func (a *App) RestoreTrashItem(trashPath string) (adminclient.TrashRestoreResult, error) {
	admin := a.getAdmin()
	if admin == nil {
		return adminclient.TrashRestoreResult{}, fmt.Errorf("engine not running")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	return admin.RestoreTrash(ctx, trashPath)
}

func (a *App) DeleteTrashItem(trashPath string) (adminclient.TrashDeleteResult, error) {
	admin := a.getAdmin()
	if admin == nil {
		return adminclient.TrashDeleteResult{}, fmt.Errorf("engine not running")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 6*time.Second)
	defer cancel()
	return admin.DeleteTrash(ctx, trashPath)
}

func (a *App) EmptyTrash() (adminclient.TrashEmptyResult, error) {
	admin := a.getAdmin()
	if admin == nil {
		return adminclient.TrashEmptyResult{}, fmt.Errorf("engine not running")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	return admin.EmptyTrash(ctx)
}

func (a *App) GetRepoRoot() string {
	return a.repoRoot
}

func (a *App) resolveGitDir(dirPath string) string {
	target := strings.TrimSpace(dirPath)
	if target == "" {
		return a.repoRoot
	}
	if !filepath.IsAbs(target) {
		return filepath.Join(a.repoRoot, target)
	}
	return target
}

func (a *App) GetWorkspaceGitChanges(dirPath string) gitinfo.GitRepoChanges {
	return gitinfo.GetRepoStatus(a.resolveGitDir(dirPath))
}

func (a *App) GetWorkspaceGitFileDiff(dirPath string, filePath string) gitinfo.GitDiffResult {
	return gitinfo.GetWorkingFileDiff(a.resolveGitDir(dirPath), filePath)
}

func (a *App) GetWorkspaceGitCommits(dirPath string, limit int) []gitinfo.GitCommitSummary {
	return gitinfo.GetRepoCommits(a.resolveGitDir(dirPath), limit)
}

func (a *App) GetWorkspaceGitCommitDiff(dirPath string, commitHash string) gitinfo.GitDiffResult {
	return gitinfo.GetCommitDiff(a.resolveGitDir(dirPath), commitHash)
}

func (a *App) GetWorkspaceGitCommitFiles(dirPath string, commitHash string) gitinfo.GitCommitFilesResult {
	return gitinfo.GetCommitFiles(a.resolveGitDir(dirPath), commitHash)
}

func (a *App) GetWorkspaceGitCommitFileDiff(dirPath string, commitHash string, filePath string, oldPath string) gitinfo.GitDiffResult {
	return gitinfo.GetCommitFileDiff(a.resolveGitDir(dirPath), commitHash, filePath, oldPath)
}

func (a *App) GetAppChangelog(limit int) gitinfo.AppChangelog {
	return gitinfo.GetAppChangelog(a.repoRoot, limit)
}

func (a *App) GetCommitDiff(commitHash string) gitinfo.GitDiffResult {
	return gitinfo.GetCommitDiff(a.repoRoot, commitHash)
}

func (a *App) ensureQuotaMgr() *webquota.Manager {
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.quota == nil {
		a.quota = webquota.New(filepath.Join(a.repoRoot, ".env"))
	}
	return a.quota
}

func (a *App) GetWebQuota(force bool) webquota.QuotaSnapshot {
	ctx, cancel := context.WithTimeout(context.Background(), 18*time.Second)
	defer cancel()
	return a.ensureQuotaMgr().FetchAll(ctx, force)
}

func (a *App) GetWebQuotaCredentialStatus() webquota.CredentialStatus {
	return a.ensureQuotaMgr().GetCredentialStatus()
}

func (a *App) SaveWebQuotaCredentials(upd webquota.CredentialsUpdate) (webquota.CredentialStatus, error) {
	return a.ensureQuotaMgr().SaveCredentials(upd)
}

func (a *App) ClearWebQuotaCredentials(provider string) (webquota.CredentialStatus, error) {
	return a.ensureQuotaMgr().ClearProviderCredentials(provider)
}

func (a *App) StartWebQuotaBrowserAuth(provider string) (webquota.BrowserAuthResult, error) {
	ctx := a.ctx
	if ctx == nil {
		ctx = context.Background()
	}
	res, err := a.ensureQuotaMgr().StartBrowserAuth(ctx, provider, a.OpenExternalURL)
	if err == nil && res.OK {
		a.showMainWindow()
	}
	return res, err
}

func (a *App) CancelWebQuotaBrowserAuth() {
	a.ensureQuotaMgr().CancelBrowserAuth()
}

func (a *App) visionEnvPath() string {
	a.mu.Lock()
	cfgPath := a.configPath
	root := a.repoRoot
	a.mu.Unlock()
	if strings.TrimSpace(cfgPath) != "" {
		return filepath.Join(filepath.Dir(cfgPath), ".env")
	}
	return filepath.Join(root, ".env")
}

func (a *App) GetVisionBridgeSettings() (configstore.VisionBridgeSettings, error) {
	return configstore.LoadVisionBridgeSettings(a.visionEnvPath())
}

func (a *App) SaveVisionBridgeSettings(upd configstore.VisionBridgeUpdate) (configstore.VisionBridgeSettings, error) {
	st, err := configstore.SaveVisionBridgeSettings(a.visionEnvPath(), upd)
	if err != nil {
		return st, err
	}
	if admin := a.getAdmin(); admin != nil {
		ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
		_, _ = admin.ReloadVisionBridge(ctx)
		cancel()
	}
	return st, nil
}

func (a *App) ClearVisionBridgeSettings() (configstore.VisionBridgeSettings, error) {
	st, err := configstore.ClearVisionBridgeSettings(a.visionEnvPath())
	if err != nil {
		return st, err
	}
	if admin := a.getAdmin(); admin != nil {
		ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
		_, _ = admin.ReloadVisionBridge(ctx)
		cancel()
	}
	return st, nil
}

func (a *App) TestVisionBridge(upd configstore.VisionBridgeUpdate) (adminclient.VisionTestResult, error) {
	admin := a.getAdmin()
	if admin == nil {
		return adminclient.VisionTestResult{}, fmt.Errorf("本地 MCP 引擎未运行，请先启动引擎后再测试连通性")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 25*time.Second)
	defer cancel()
	return admin.TestVisionBridge(ctx, adminclient.VisionTestRequest{
		Provider: strings.TrimSpace(upd.Provider),
		BaseURL:  strings.TrimSpace(upd.BaseURL),
		APIKey:   strings.TrimSpace(upd.APIKey),
		Model:    strings.TrimSpace(upd.Model),
	})
}

func (a *App) ListVisionBridgeModels(upd configstore.VisionBridgeUpdate) (adminclient.VisionModelsResult, error) {
	admin := a.getAdmin()
	if admin == nil {
		return adminclient.VisionModelsResult{Models: []adminclient.VisionModelItem{}}, fmt.Errorf("本地 MCP 引擎未运行，请先启动引擎后再获取模型列表")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 18*time.Second)
	defer cancel()
	return admin.ListVisionModels(ctx, adminclient.VisionTestRequest{
		Provider: strings.TrimSpace(upd.Provider),
		BaseURL:  strings.TrimSpace(upd.BaseURL),
		APIKey:   strings.TrimSpace(upd.APIKey),
		Model:    strings.TrimSpace(upd.Model),
	})
}

func (a *App) readUpdatePrefsLocked() updater.Preferences {
	autoCheck := true
	if a.cfg.Desktop.AutoCheckUpdates != nil {
		autoCheck = *a.cfg.Desktop.AutoCheckUpdates
	}
	return updater.Preferences{
		AutoCheckUpdates:    autoCheck,
		AutoDownloadUpdates: a.cfg.Desktop.AutoDownloadUpdates,
		IncludePrerelease:   a.cfg.Desktop.IncludePrerelease,
		IgnoredVersion:      strings.TrimSpace(a.cfg.Desktop.IgnoredVersion),
	}
}

func (a *App) ensureUpdater() *updater.Manager {
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.updater == nil {
		prefs := a.readUpdatePrefsLocked()
		cacheDir := a.cacheDirLocked()
		a.updater = updater.NewManager(a.repoRoot, cacheDir, prefs, func(st updater.State) {
			if a.ctx != nil {
				wailsRuntime.EventsEmit(a.ctx, "updater:status", st)
			}
		})
	}
	return a.updater
}

func (a *App) GetUpdateState() updater.State {
	return a.ensureUpdater().GetState()
}

func (a *App) GetUpdatePreferences() updater.Preferences {
	return a.ensureUpdater().GetPreferences()
}

func (a *App) SaveUpdatePreferences(prefs updater.Preferences) (updater.Preferences, error) {
	prefs.IgnoredVersion = updater.NormalizeVersion(prefs.IgnoredVersion)
	autoCheck := prefs.AutoCheckUpdates

	a.mu.Lock()
	a.cfg.Desktop.AutoCheckUpdates = &autoCheck
	a.cfg.Desktop.AutoDownloadUpdates = prefs.AutoDownloadUpdates
	a.cfg.Desktop.IncludePrerelease = prefs.IncludePrerelease
	a.cfg.Desktop.IgnoredVersion = prefs.IgnoredVersion
	cfgCopy := a.cfg
	a.mu.Unlock()

	if err := configstore.Save(a.configPath, cfgCopy); err != nil {
		return a.ensureUpdater().GetPreferences(), err
	}
	a.ensureUpdater().SetPreferences(prefs)
	return prefs, nil
}

func (a *App) CheckForUpdates(manual bool) updater.State {
	ctx, cancel := context.WithTimeout(context.Background(), 22*time.Second)
	defer cancel()
	return a.ensureUpdater().Check(ctx, manual)
}

func (a *App) DownloadUpdate() (updater.State, error) {
	ctx := context.Background()
	if a.ctx != nil {
		ctx = a.ctx
	}
	dlCtx, cancel := context.WithTimeout(ctx, 15*time.Minute)
	defer cancel()
	return a.ensureUpdater().Download(dlCtx)
}

func (a *App) CancelUpdateDownload() updater.State {
	return a.ensureUpdater().CancelDownload()
}

func (a *App) IgnoreUpdateVersion(version string) (updater.State, error) {
	prefs := a.ensureUpdater().GetPreferences()
	prefs.IgnoredVersion = updater.NormalizeVersion(version)
	if _, err := a.SaveUpdatePreferences(prefs); err != nil {
		return a.ensureUpdater().GetState(), err
	}
	return a.ensureUpdater().GetState(), nil
}

func (a *App) InstallUpdateAndRestart() error {
	mgr := a.ensureUpdater()
	exePath, err := os.Executable()
	if err != nil {
		return fmt.Errorf("无法定位当前可执行文件路径: %w", err)
	}
	if err := mgr.PrepareApplyAndLaunch(os.Getpid(), exePath); err != nil {
		return err
	}
	// Gracefully stop tunnel & engine and quit so the detached updater script can swap files and relaunch
	go func() {
		time.Sleep(180 * time.Millisecond)
		if a.tunnel != nil {
			_ = a.tunnel.Stop()
		}
		if a.sup != nil {
			_ = a.sup.Stop()
		}
		a.tray.quitting.Store(true)
		if a.ctx != nil {
			wailsRuntime.Quit(a.ctx)
		}
	}()
	return nil
}

func (a *App) ensureBootstrap() *bootstrap.Manager {
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.bootstrap == nil {
		a.bootstrap = bootstrap.NewManager(a.repoRoot, a.cacheDirLocked(), func(st bootstrap.State) {
			if a.ctx != nil {
				wailsRuntime.EventsEmit(a.ctx, "bootstrap:status", st)
			}
		})
	}
	return a.bootstrap
}

func (a *App) GetRuntimeEnvStatus() bootstrap.EnvStatus {
	return a.ensureBootstrap().Inspect()
}

func (a *App) GetBootstrapState() bootstrap.State {
	return a.ensureBootstrap().GetState()
}

func (a *App) StartEnvBootstrap(opts bootstrap.Options) (bootstrap.State, error) {
	ctx := context.Background()
	if a.ctx != nil {
		ctx = a.ctx
	}
	runCtx, cancel := context.WithTimeout(ctx, 15*time.Minute)
	defer cancel()

	st, err := a.ensureBootstrap().Run(runCtx, opts)
	if err == nil && st.Env.Ready && a.sup != nil {
		_ = a.sup.Restart()
	}
	return st, err
}

func (a *App) CancelEnvBootstrap() bootstrap.State {
	return a.ensureBootstrap().Cancel()
}


// --- M2 Automation Workflow Tasks (Wails Bindings) ---

func (a *App) GetAutomationTasks(status string, limit int) (adminclient.AutomationTasksResponse, error) {
	empty := adminclient.AutomationTasksResponse{
		Tasks:     []adminclient.WorkflowTask{},
		Workflows: []adminclient.WorkflowTemplate{},
		Automation: adminclient.AutomationSafetySnapshot{
			InputState: adminclient.AutomationInputState{
				HeldKeys:         []string{},
				HeldMouseButtons: []string{},
			},
		},
	}
	admin := a.getAdmin()
	if admin == nil {
		return empty, nil
	}
	ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
	defer cancel()
	res, err := admin.ListAutomationTasks(ctx, status, limit)
	if err != nil {
		return empty, err
	}
	return res, nil
}

func (a *App) GetAutomationTaskDetail(taskID string, includeEvents bool) (adminclient.WorkflowTask, error) {
	admin := a.getAdmin()
	if admin == nil {
		return adminclient.WorkflowTask{
			Steps:  []adminclient.WorkflowStep{},
			Events: []adminclient.WorkflowTaskEvent{},
		}, fmt.Errorf("engine not running")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
	defer cancel()
	return admin.GetAutomationTaskDetail(ctx, taskID, includeEvents)
}

func (a *App) CancelAutomationTask(taskID, reason string) (adminclient.WorkflowTask, error) {
	admin := a.getAdmin()
	if admin == nil {
		return adminclient.WorkflowTask{}, fmt.Errorf("engine not running")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	return admin.CancelAutomationTask(ctx, taskID, reason)
}

func (a *App) ResumeAutomationTask(taskID string, confirmIrreversible bool) (adminclient.WorkflowTask, error) {
	admin := a.getAdmin()
	if admin == nil {
		return adminclient.WorkflowTask{}, fmt.Errorf("engine not running")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	return admin.ResumeAutomationTask(ctx, taskID, confirmIrreversible)
}

func (a *App) RunAutomationWorkflow(workflowID string, params map[string]interface{}) (adminclient.WorkflowTask, error) {
	admin := a.getAdmin()
	if admin == nil {
		return adminclient.WorkflowTask{}, fmt.Errorf("engine not running")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	return admin.RunAutomationWorkflow(ctx, workflowID, params)
}

func (a *App) GetAutomationTaskTrace(taskID string, limit int, phase string) (adminclient.AgentTaskTrace, error) {
	admin := a.getAdmin()
	if admin == nil {
		return adminclient.AgentTaskTrace{
			Plans:  []adminclient.AgentPlanRecord{},
			Events: []adminclient.WorkflowTaskEvent{},
		}, fmt.Errorf("engine not running")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
	defer cancel()
	return admin.GetAutomationTaskTrace(ctx, taskID, limit, phase)
}

func (a *App) ConfirmAutomationAction(taskID, stepID string, approve bool, reason string) (adminclient.WorkflowTask, error) {
	admin := a.getAdmin()
	if admin == nil {
		return adminclient.WorkflowTask{}, fmt.Errorf("engine not running")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	return admin.ConfirmAutomationAction(ctx, taskID, stepID, approve, reason)
}

// --- Optional Game Acceleration Add-ons (DXGI / OpenCV / ONNX Runtime) ---

func (a *App) syncGameAccelConfigFromStatus(st adminclient.GameAddonsStatus) {
	a.mu.Lock()
	defer a.mu.Unlock()
	for _, item := range st.Addons {
		switch item.ID {
		case "dxgi":
			a.cfg.Modules.Gui.GameAcceleration.EnableDXGI = item.Enabled
		case "opencv":
			a.cfg.Modules.Gui.GameAcceleration.EnableOpenCV = item.Enabled
		case "onnxruntime":
			a.cfg.Modules.Gui.GameAcceleration.EnableONNXRuntime = item.Enabled
		}
	}
}

func (a *App) GetGameAddonsStatus() (adminclient.GameAddonsStatus, error) {
	empty := adminclient.GameAddonsStatus{Addons: []adminclient.GameAddonItem{}}
	admin := a.getAdmin()
	if admin == nil {
		return empty, fmt.Errorf("本地 MCP 引擎未运行，请先启动引擎后再查看或安装加速组件")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	st, err := admin.GetGameAddonsStatus(ctx)
	if err == nil {
		a.syncGameAccelConfigFromStatus(st)
	}
	return st, err
}

func (a *App) InstallGameAddon(addonID string, enableAfter bool, useChinaMirror bool) (adminclient.GameAddonActionResult, error) {
	empty := adminclient.GameAddonActionResult{
		Status: adminclient.GameAddonsStatus{Addons: []adminclient.GameAddonItem{}},
	}
	admin := a.getAdmin()
	if admin == nil {
		return empty, fmt.Errorf("本地 MCP 引擎未运行，请先启动引擎后再下载加速组件")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	res, err := admin.InstallGameAddon(ctx, addonID, enableAfter, useChinaMirror)
	if err == nil {
		a.syncGameAccelConfigFromStatus(res.Status)
	}
	return res, err
}

func (a *App) ToggleGameAddon(addonID string, enabled bool) (adminclient.GameAddonActionResult, error) {
	empty := adminclient.GameAddonActionResult{
		Status: adminclient.GameAddonsStatus{Addons: []adminclient.GameAddonItem{}},
	}
	admin := a.getAdmin()
	if admin == nil {
		return empty, fmt.Errorf("本地 MCP 引擎未运行，请先启动引擎后再切换加速开关")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	res, err := admin.ToggleGameAddon(ctx, addonID, enabled)
	if err == nil {
		a.syncGameAccelConfigFromStatus(res.Status)
	}
	return res, err
}

func (a *App) CancelGameAddon(addonID string) (adminclient.GameAddonActionResult, error) {
	empty := adminclient.GameAddonActionResult{
		Status: adminclient.GameAddonsStatus{Addons: []adminclient.GameAddonItem{}},
	}
	admin := a.getAdmin()
	if admin == nil {
		return empty, fmt.Errorf("本地 MCP 引擎未运行")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	res, err := admin.CancelGameAddon(ctx, addonID)
	if err == nil {
		a.syncGameAccelConfigFromStatus(res.Status)
	}
	return res, err
}
