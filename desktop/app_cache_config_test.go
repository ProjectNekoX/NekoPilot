package main

import (
	"os"
	"path/filepath"
	"testing"

	"nekopilot-desktop/internal/configstore"
)

func TestClearCacheProtectsPersistentRuntimeState(t *testing.T) {
	root := t.TempDir()
	cacheDir := filepath.Join(root, ".cache")

	// Create protected persistent files and directories
	protectedFiles := []string{
		filepath.Join(cacheDir, "workflows.db"),
		filepath.Join(cacheDir, "workflows.db-wal"),
		filepath.Join(cacheDir, "workflows.db-shm"),
		filepath.Join(cacheDir, "ui_theme.txt"),
		filepath.Join(cacheDir, "webquota_cache.json"),
		filepath.Join(cacheDir, "snapshots", "snap1.txt"),
		filepath.Join(cacheDir, "trash", "item1.meta.json"),
		filepath.Join(cacheDir, "uv-python", "python.exe"),
		filepath.Join(cacheDir, "tools", "cloudflared.exe"),
		filepath.Join(cacheDir, "updates", "release.zip"),
		filepath.Join(cacheDir, "browser_profile", "Preferences"),
		filepath.Join(cacheDir, "pip", "wheel.whl"),
	}
	for _, p := range protectedFiles {
		if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
			t.Fatalf("mkdir %s: %v", p, err)
		}
		if err := os.WriteFile(p, []byte("keep-me"), 0o644); err != nil {
			t.Fatalf("write %s: %v", p, err)
		}
	}

	// Create volatile cache files that SHOULD be cleared
	volatileFiles := []string{
		filepath.Join(cacheDir, "tmp", "scratch.tmp"),
		filepath.Join(cacheDir, "pycache", "mod.pyc"),
		filepath.Join(cacheDir, "pytest", "lastfailed"),
		filepath.Join(cacheDir, "random_junk.tmp"),
	}
	for _, p := range volatileFiles {
		if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
			t.Fatalf("mkdir %s: %v", p, err)
		}
		if err := os.WriteFile(p, []byte("delete-me"), 0o644); err != nil {
			t.Fatalf("write %s: %v", p, err)
		}
	}

	app := &App{
		repoRoot: root,
		cfg: configstore.AppConfig{
			Server: configstore.ServerConfig{CacheDir: "./.cache"},
		},
	}

	// Verify GetCacheStats only counts volatile + junk, not protected entries
	stats := app.GetCacheStats()
	if stats.TotalFiles != len(volatileFiles) {
		t.Fatalf("expected %d clearable files, got %d (categories=%+v)", len(volatileFiles), stats.TotalFiles, stats.Categories)
	}

	res, err := app.ClearCache("all")
	if err != nil {
		t.Fatalf("ClearCache(all) failed: %v", err)
	}
	if res.RemovedFiles != len(volatileFiles) {
		t.Fatalf("expected %d removed files, got %d", len(volatileFiles), res.RemovedFiles)
	}

	// Every protected file must still exist untouched
	for _, p := range protectedFiles {
		if _, err := os.Stat(p); err != nil {
			t.Fatalf("protected file was deleted or missing: %s (%v)", p, err)
		}
	}
	// Every volatile file must be gone
	for _, p := range volatileFiles {
		if _, err := os.Stat(p); !os.IsNotExist(err) {
			t.Fatalf("volatile file should have been removed: %s", p)
		}
	}
}

func TestSaveConfigAndRestartPreservesDesktopAndGameAccel(t *testing.T) {
	root := t.TempDir()
	cfgPath := filepath.Join(root, "config.yaml")

	autoCheck := false
	initial := configstore.DefaultConfig(root)
	initial.Desktop = configstore.DesktopConfig{
		CloseAction:         "exit",
		StartMinimized:      true,
		RunAsAdmin:          true,
		AutoCheckUpdates:    &autoCheck,
		AutoDownloadUpdates: true,
		IncludePrerelease:   true,
		IgnoredVersion:      "0.9.9",
	}
	initial.Modules.Gui.GameAcceleration = configstore.GameAccelerationConfig{
		EnableDXGI:        true,
		EnableOpenCV:      true,
		EnableONNXRuntime: false,
	}
	if err := configstore.Save(cfgPath, initial); err != nil {
		t.Fatalf("save initial config: %v", err)
	}

	app := &App{
		repoRoot:    root,
		configPath:  cfgPath,
		adminSecret: "test-secret",
		cfg:         initial,
	}

	// Simulate Python Admin API toggling EnableONNXRuntime directly on disk
	diskUpdated := initial
	diskUpdated.Modules.Gui.GameAcceleration.EnableONNXRuntime = true
	if err := configstore.Save(cfgPath, diskUpdated); err != nil {
		t.Fatalf("save diskUpdated config: %v", err)
	}

	// Simulate frontend sending config without desktop or game_acceleration fields
	incoming := configstore.DefaultConfig(root)
	incoming.Server.TurboMode = true
	incoming.Desktop = configstore.DesktopConfig{} // omitted by frontend
	incoming.Modules.Gui.GameAcceleration = configstore.GameAccelerationConfig{}

	if err := app.SaveConfigAndRestart(incoming); err != nil {
		t.Fatalf("SaveConfigAndRestart failed: %v", err)
	}

	saved, err := configstore.LoadOrCreate(cfgPath)
	if err != nil {
		t.Fatalf("reload saved config: %v", err)
	}
	if !saved.Server.TurboMode {
		t.Fatalf("expected TurboMode=true to be persisted")
	}
	if saved.Desktop.CloseAction != "exit" || !saved.Desktop.StartMinimized || !saved.Desktop.RunAsAdmin {
		t.Fatalf("Desktop settings were clobbered: %+v", saved.Desktop)
	}
	if saved.Desktop.AutoCheckUpdates == nil || *saved.Desktop.AutoCheckUpdates != false || !saved.Desktop.AutoDownloadUpdates || saved.Desktop.IgnoredVersion != "0.9.9" {
		t.Fatalf("Desktop updater preferences were clobbered: %+v", saved.Desktop)
	}
	if !saved.Modules.Gui.GameAcceleration.EnableDXGI || !saved.Modules.Gui.GameAcceleration.EnableOpenCV || !saved.Modules.Gui.GameAcceleration.EnableONNXRuntime {
		t.Fatalf("GameAcceleration settings were clobbered: %+v", saved.Modules.Gui.GameAcceleration)
	}
}
