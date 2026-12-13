package main

import (
	"embed"
	"log"
	"os"
	"path/filepath"
	"strings"

	"github.com/wailsapp/wails/v2"
	"github.com/wailsapp/wails/v2/pkg/options"
	"github.com/wailsapp/wails/v2/pkg/options/assetserver"
	"github.com/wailsapp/wails/v2/pkg/options/windows"

	"local-pc-mcp-desktop/internal/winnative"
)

//go:embed all:frontend/dist
var assets embed.FS

func hasFlag(flag string) bool {
	for _, arg := range os.Args[1:] {
		if strings.EqualFold(strings.TrimSpace(arg), flag) {
			return true
		}
	}
	return false
}

func main() {
	app := NewApp()
	if app.ShouldAutoElevateOnLaunch(os.Args[1:]) {
		elevArgs := winnative.BuildAutoElevateArgs(os.Args[1:])
		if err := winnative.RelaunchAsAdmin(elevArgs...); err == nil {
			return
		}
	}
	webviewCacheDir := filepath.Join(app.CacheDir(), "webview2")
	_ = os.MkdirAll(webviewCacheDir, 0o755)
	startHidden := hasFlag("--minimized")

	err := wails.Run(&options.App{
		Title:       "NekoPilot",
		Frameless:   true,
		StartHidden: startHidden,
		Width:       1160,
		Height:      680,
		MinWidth:    920,
		MinHeight:   620,
		AssetServer: &assetserver.Options{
			Assets: assets,
		},
		BackgroundColour: options.NewRGB(243, 241, 252),
		OnStartup:        app.startup,
		OnBeforeClose:    app.beforeClose,
		OnShutdown:       app.shutdown,
		Bind: []interface{}{
			app,
		},
		Windows: &windows.Options{
			WebviewIsTransparent: false,
			WindowIsTranslucent:  false,
			Theme:                windows.SystemDefault,
			WebviewUserDataPath:  webviewCacheDir,
		},
	})
	if err != nil {
		log.Fatal(err)
	}
}
