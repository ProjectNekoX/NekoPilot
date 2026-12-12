//go:build windows

package main

import (
	"context"
	_ "embed"
	"runtime"
	"sync"
	"sync/atomic"
	"syscall"
	"unsafe"

	"fyne.io/systray"
	wailsRuntime "github.com/wailsapp/wails/v2/pkg/runtime"
)

//go:embed build/nekopilot.ico
var trayIconBytes []byte

type trayController struct {
	ready     atomic.Bool
	quitting  atomic.Bool
	locked    atomic.Bool
	done      chan struct{}
	doneOnce  sync.Once
	panicItem *systray.MenuItem
}

func (a *App) startTray() {
	t := &a.tray
	t.done = make(chan struct{})

	go func() {
		runtime.LockOSThread()
		defer runtime.UnlockOSThread()

		systray.Run(func() {
			systray.SetIcon(trayIconBytes)
			systray.SetTooltip("NekoPilot · 本地 MCP 控制台")

			openItem := systray.AddMenuItem("打开 NekoPilot 主窗口", "显示主窗口")
			systray.AddSeparator()
			panicItem := systray.AddMenuItem("一键急停锁定", "立即阻断全部 MCP 请求")
			t.panicItem = panicItem
			restartItem := systray.AddMenuItem("重启 MCP 引擎", "重新启动 Python MCP 核心引擎")
			systray.AddSeparator()
			exitItem := systray.AddMenuItem("退出 NekoPilot", "停止服务并完全退出")

			t.ready.Store(true)

			for {
				select {
				case <-openItem.ClickedCh:
					a.showMainWindow()
				case <-panicItem.ClickedCh:
					if t.locked.Load() {
						_ = a.ResumeFromPanic()
					} else {
						_ = a.TriggerPanic("Triggered from System Tray")
					}
				case <-restartItem.ClickedCh:
					go func() { _ = a.RestartEngine() }()
				case <-exitItem.ClickedCh:
					t.quitting.Store(true)
					wailsRuntime.Quit(a.ctx)
					return
				case <-t.done:
					return
				}
			}
		}, nil)
	}()
}

func (a *App) updateTrayLockState(locked bool) {
	a.tray.locked.Store(locked)
	if !a.tray.ready.Load() || a.tray.panicItem == nil {
		return
	}
	if locked {
		a.tray.panicItem.SetTitle("解除急停锁定")
		systray.SetTooltip("NekoPilot · 急停锁定中")
	} else {
		a.tray.panicItem.SetTitle("一键急停锁定")
		systray.SetTooltip("NekoPilot · 本地 MCP 控制台")
	}
}

func (a *App) stopTray() {
	if a.tray.done != nil {
		a.tray.doneOnce.Do(func() { close(a.tray.done) })
	}
	if a.tray.ready.Swap(false) {
		systray.Quit()
	}
}

func (a *App) showMainWindow() {
	if a.ctx != nil {
		wailsRuntime.WindowShow(a.ctx)
	}
	revealNekoPilotWindow()
}

func (a *App) beforeClose(ctx context.Context) bool {
	if a.tray.quitting.Load() {
		return false
	}
	a.mu.Lock()
	closeAction := a.cfg.Desktop.CloseAction
	a.mu.Unlock()
	if closeAction == "tray" && a.tray.ready.Load() {
		wailsRuntime.WindowHide(ctx)
		return true
	}
	return false
}

func revealNekoPilotWindow() {
	name, _ := syscall.UTF16PtrFromString("NekoPilot")
	user := syscall.NewLazyDLL("user32.dll")
	hwnd, _, _ := user.NewProc("FindWindowW").Call(0, uintptr(unsafe.Pointer(name)))
	if hwnd == 0 {
		return
	}
	show := uintptr(5) // SW_SHOW
	if iconic, _, _ := user.NewProc("IsIconic").Call(hwnd); iconic != 0 {
		show = 9 // SW_RESTORE
	}
	user.NewProc("ShowWindowAsync").Call(hwnd, show)
	user.NewProc("SetForegroundWindow").Call(hwnd)
}
