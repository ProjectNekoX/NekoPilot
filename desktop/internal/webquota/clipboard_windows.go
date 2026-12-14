//go:build windows

package webquota

import (
	"syscall"
	"unicode/utf16"
	"unsafe"
)

const cfUnicodeText = 13

var (
	user32DLL                  = syscall.NewLazyDLL("user32.dll")
	kernel32DLL                = syscall.NewLazyDLL("kernel32.dll")
	procOpenClipboard          = user32DLL.NewProc("OpenClipboard")
	procCloseClipboard         = user32DLL.NewProc("CloseClipboard")
	procGetClipboardData       = user32DLL.NewProc("GetClipboardData")
	procGetClipboardSeqNum     = user32DLL.NewProc("GetClipboardSequenceNumber")
	procGlobalLock             = kernel32DLL.NewProc("GlobalLock")
	procGlobalUnlock           = kernel32DLL.NewProc("GlobalUnlock")
	procGlobalSize             = kernel32DLL.NewProc("GlobalSize")
	procRtlMoveMemory          = kernel32DLL.NewProc("RtlMoveMemory")
)

func getClipboardSeq() uint32 {
	r, _, _ := procGetClipboardSeqNum.Call()
	return uint32(r)
}

func readClipboardText() (string, bool) {
	r, _, _ := procOpenClipboard.Call(0)
	if r == 0 {
		return "", false
	}
	defer procCloseClipboard.Call()

	h, _, _ := procGetClipboardData.Call(cfUnicodeText)
	if h == 0 {
		return "", false
	}
	sizeBytes, _, _ := procGlobalSize.Call(h)
	ptr, _, _ := procGlobalLock.Call(h)
	if ptr == 0 {
		return "", false
	}
	defer procGlobalUnlock.Call(h)

	maxUnits := int(sizeBytes / 2)
	if maxUnits <= 0 {
		return "", false
	}

	buf := make([]uint16, maxUnits)
	procRtlMoveMemory.Call(
		uintptr(unsafe.Pointer(&buf[0])),
		ptr,
		uintptr(maxUnits*2),
	)
	n := 0
	for n < len(buf) && buf[n] != 0 {
		n++
	}
	return string(utf16.Decode(buf[:n])), true
}
