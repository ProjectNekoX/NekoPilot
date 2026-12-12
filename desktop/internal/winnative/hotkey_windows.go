//go:build windows

package winnative

import (
	"runtime"
	"syscall"
	"unsafe"
)

var (
	user32               = syscall.NewLazyDLL("user32.dll")
	procRegisterHotKey   = user32.NewProc("RegisterHotKey")
	procUnregisterHotKey = user32.NewProc("UnregisterHotKey")
	procGetMessageW      = user32.NewProc("GetMessageW")
	procPostThreadMsgW   = user32.NewProc("PostThreadMessageW")
	kernel32             = syscall.NewLazyDLL("kernel32.dll")
	procGetCurrentThread = kernel32.NewProc("GetCurrentThreadId")
)

const (
	modAlt      = 0x0001
	modControl  = 0x0002
	modShift    = 0x0004
	modNoRepeat = 0x4000
	wmHotkey    = 0x0312
	wmQuit      = 0x0012
	vkK         = 0x4B
)

type winMSG struct {
	HWND    uintptr
	Message uint32
	WParam  uintptr
	LParam  uintptr
	Time    uint32
	Pt      struct{ X, Y int32 }
}

type HotkeyListener struct {
	threadID uint32
	stopCh   chan struct{}
}

// StartPanicHotkey registers Ctrl+Alt+Shift+K globally on Windows via user32.dll without CGO.
func StartPanicHotkey(onTrigger func()) *HotkeyListener {
	h := &HotkeyListener{stopCh: make(chan struct{})}
	go func() {
		runtime.LockOSThread()
		defer runtime.UnlockOSThread()

		tid, _, _ := procGetCurrentThread.Call()
		h.threadID = uint32(tid)

		const hotkeyID = 1
		mods := uintptr(modControl | modAlt | modShift | modNoRepeat)
		r1, _, _ := procRegisterHotKey.Call(0, hotkeyID, mods, vkK)
		if r1 == 0 {
			return
		}
		defer procUnregisterHotKey.Call(0, hotkeyID)

		var msg winMSG
		for {
			ret, _, _ := procGetMessageW.Call(uintptr(unsafe.Pointer(&msg)), 0, 0, 0)
			if int32(ret) <= 0 {
				break
			}
			if msg.Message == wmHotkey && msg.WParam == hotkeyID {
				if onTrigger != nil {
					go onTrigger()
				}
			}
		}
	}()
	return h
}

func (h *HotkeyListener) Stop() {
	if h == nil || h.threadID == 0 {
		return
	}
	_, _, _ = procPostThreadMsgW.Call(uintptr(h.threadID), wmQuit, 0, 0)
}
