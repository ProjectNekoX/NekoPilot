package main

import (
	"path/filepath"
	"testing"

	"nekopilot-desktop/internal/adminclient"
	"nekopilot-desktop/internal/configstore"
)

func TestProtectedCacheEntriesIncludesTrustedDevices(t *testing.T) {
	for _, name := range []string{
		"trusted_devices.json",
		"device_trust.json",
		"oauth_store.json",
		"workflows.db",
		"workflows.db-wal",
	} {
		if !isProtectedCacheEntry(name) {
			t.Fatalf("expected %q to be protected from ClearCache", name)
		}
	}
}

func TestSaveConfigAndRestartPreservesDesktopPrefsAndRollsBackOnError(t *testing.T) {
	dir := t.TempDir()
	cfgPath := filepath.Join(dir, "config.yaml")

	initialCfg, err := configstore.LoadOrCreate(cfgPath)
	if err != nil {
		t.Fatalf("LoadOrCreate failed: %v", err)
	}
	autoCheckFalse := false
	initialCfg.Desktop.CloseAction = "exit"
	initialCfg.Desktop.StartMinimized = true
	initialCfg.Desktop.RunAsAdmin = true
	initialCfg.Desktop.AutoCheckUpdates = &autoCheckFalse
	initialCfg.Desktop.IgnoredVersion = "v9.9.9"
	if err := configstore.Save(cfgPath, initialCfg); err != nil {
		t.Fatalf("Save initial failed: %v", err)
	}

	app := &App{
		configPath:  cfgPath,
		cfg:         initialCfg,
		admin:       adminclient.New(initialCfg.Server.AdminHost, initialCfg.Server.AdminPort, "sec"),
		adminSecret: "sec",
	}

	// Simulate SandboxConfig sending a stale clone with different Desktop prefs
	stale := initialCfg
	autoCheckTrue := true
	stale.Desktop.CloseAction = "tray"
	stale.Desktop.StartMinimized = false
	stale.Desktop.RunAsAdmin = false
	stale.Desktop.AutoCheckUpdates = &autoCheckTrue
	stale.Desktop.IgnoredVersion = ""
	stale.Server.TurboMode = true

	if err := app.SaveConfigAndRestart(stale); err != nil {
		t.Fatalf("SaveConfigAndRestart failed: %v", err)
	}

	got := app.GetConfig()
	if !got.Server.TurboMode {
		t.Fatalf("expected TurboMode=true to be saved")
	}
	if got.Desktop.CloseAction != "exit" || !got.Desktop.StartMinimized || !got.Desktop.RunAsAdmin || got.Desktop.IgnoredVersion != "v9.9.9" {
		t.Fatalf("SaveConfigAndRestart clobbered Desktop prefs: %+v", got.Desktop)
	}
	if got.Desktop.AutoCheckUpdates == nil || *got.Desktop.AutoCheckUpdates != false {
		t.Fatalf("SaveConfigAndRestart clobbered AutoCheckUpdates: %+v", got.Desktop.AutoCheckUpdates)
	}

	// If configstore.Save fails (e.g. configPath points to a directory), in-memory a.cfg MUST NOT change
	app.configPath = dir
	badCfg := got
	badCfg.Server.Port = 19999
	if err := app.SaveConfigAndRestart(badCfg); err == nil {
		t.Fatalf("expected error saving to directory path")
	}
	if app.GetConfig().Server.Port != got.Server.Port {
		t.Fatalf("in-memory a.cfg was mutated even though Save failed: got port %d", app.GetConfig().Server.Port)
	}
}
