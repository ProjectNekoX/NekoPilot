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
			checkUpdateItem := systray.AddMenuItem("检查更新", "检查 NekoPilot 最新版本")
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
				case <-checkUpdateItem.ClickedCh:
					a.showMainWindow()
					if a.ctx != nil {
						wailsRuntime.EventsEmit(a.ctx, "updater:open", true)
					}
					go func() { _ = a.CheckForUpdates(true) }()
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
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()

	name, _ := syscall.UTF16PtrFromString("NekoPilot")
	user := syscall.NewLazyDLL("user32.dll")
	kernel := syscall.NewLazyDLL("kernel32.dll")

	hwnd, _, _ := user.NewProc("FindWindowW").Call(0, uintptr(unsafe.Pointer(name)))
	if hwnd == 0 {
		return
	}

	const (
		swShow       = 5
		swRestore    = 9
		swpNoSize    = 0x0001
		swpNoMove    = 0x0002
		swpShowWin   = 0x0040
		hwndTopmost  = ^uintptr(0)     // -1
		hwndNoTop    = ^uintptr(1)     // -2
		asfwAny      = ^uintptr(0)     // 0xFFFFFFFF
	)

	show := uintptr(swShow)
	if iconic, _, _ := user.NewProc("IsIconic").Call(hwnd); iconic != 0 {
		show = uintptr(swRestore)
	}
	user.NewProc("ShowWindow").Call(hwnd, show)

	fgHwnd, _, _ := user.NewProc("GetForegroundWindow").Call()
	curTid, _, _ := kernel.NewProc("GetCurrentThreadId").Call()
	var fgTid, winTid uintptr
	if fgHwnd != 0 {
		fgTid, _, _ = user.NewProc("GetWindowThreadProcessId").Call(fgHwnd, 0)
	}
	winTid, _, _ = user.NewProc("GetWindowThreadProcessId").Call(hwnd, 0)

	attachProc := user.NewProc("AttachThreadInput")
	attachedFg := false
	attachedWin := false
	if fgTid != 0 && fgTid != curTid {
		if r, _, _ := attachProc.Call(curTid, fgTid, 1); r != 0 {
			attachedFg = true
			defer attachProc.Call(curTid, fgTid, 0)
		}
	}
	if winTid != 0 && winTid != curTid && winTid != fgTid {
		if r, _, _ := attachProc.Call(curTid, winTid, 1); r != 0 {
			attachedWin = true
			defer attachProc.Call(curTid, winTid, 0)
		}
	}
	_ = attachedFg
	_ = attachedWin

	user.NewProc("AllowSetForegroundWindow").Call(asfwAny)
	// Temporarily raise to topmost then immediately restore normal z-order so the
	// window reliably surfaces above the active browser without staying pinned.
	setPos := user.NewProc("SetWindowPos")
	flags := uintptr(swpNoMove | swpNoSize | swpShowWin)
	setPos.Call(hwnd, hwndTopmost, 0, 0, 0, 0, flags)
	setPos.Call(hwnd, hwndNoTop, 0, 0, 0, 0, flags)
	user.NewProc("BringWindowToTop").Call(hwnd)
	user.NewProc("SetForegroundWindow").Call(hwnd)
	user.NewProc("SetActiveWindow").Call(hwnd)
}
