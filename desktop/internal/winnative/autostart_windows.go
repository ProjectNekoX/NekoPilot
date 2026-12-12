//go:build windows

package winnative

import (
	"fmt"
	"os"
	"strings"
	"syscall"
	"unsafe"
)

var (
	advapi32            = syscall.NewLazyDLL("advapi32.dll")
	procRegOpenKeyExW   = advapi32.NewProc("RegOpenKeyExW")
	procRegQueryValueEx = advapi32.NewProc("RegQueryValueExW")
	procRegSetValueExW  = advapi32.NewProc("RegSetValueExW")
	procRegDeleteValueW = advapi32.NewProc("RegDeleteValueW")
	procRegCloseKey     = advapi32.NewProc("RegCloseKey")
)

const (
	hkeyCurrentUser = uintptr(0x80000001)
	keyQueryValue   = uintptr(0x0001)
	keySetValue     = uintptr(0x0002)
	regSZ           = uintptr(1)
	runSubKey       = `Software\Microsoft\Windows\CurrentVersion\Run`
	appRunValueName = "NekoPilot"
)

func IsAutoStartEnabled() bool {
	subKey, _ := syscall.UTF16PtrFromString(runSubKey)
	valName, _ := syscall.UTF16PtrFromString(appRunValueName)
	var hKey uintptr
	r1, _, _ := procRegOpenKeyExW.Call(hkeyCurrentUser, uintptr(unsafe.Pointer(subKey)), 0, keyQueryValue, uintptr(unsafe.Pointer(&hKey)))
	if r1 != 0 {
		return false
	}
	defer procRegCloseKey.Call(hKey)

	var valType uint32
	var dataLen uint32
	r2, _, _ := procRegQueryValueEx.Call(hKey, uintptr(unsafe.Pointer(valName)), 0, uintptr(unsafe.Pointer(&valType)), 0, uintptr(unsafe.Pointer(&dataLen)))
	return r2 == 0 && dataLen > 2
}

func SetAutoStart(enabled bool, startMinimized bool) error {
	subKey, _ := syscall.UTF16PtrFromString(runSubKey)
	valName, _ := syscall.UTF16PtrFromString(appRunValueName)
	var hKey uintptr
	r1, _, _ := procRegOpenKeyExW.Call(hkeyCurrentUser, uintptr(unsafe.Pointer(subKey)), 0, keySetValue, uintptr(unsafe.Pointer(&hKey)))
	if r1 != 0 {
		return fmt.Errorf("无法打开 Windows 启动项注册表 (code %d)", r1)
	}
	defer procRegCloseKey.Call(hKey)

	if !enabled {
		r2, _, _ := procRegDeleteValueW.Call(hKey, uintptr(unsafe.Pointer(valName)))
		// ERROR_FILE_NOT_FOUND (2) is fine when already disabled
		if r2 != 0 && r2 != 2 {
			return fmt.Errorf("移除开机自启失败 (code %d)", r2)
		}
		return nil
	}

	exePath, err := os.Executable()
	if err != nil {
		return err
	}
	cmd := fmt.Sprintf(`"%s"`, strings.TrimSpace(exePath))
	if startMinimized {
		cmd += " --minimized"
	}
	utf16Cmd, err := syscall.UTF16FromString(cmd)
	if err != nil {
		return err
	}
	byteLen := uintptr(len(utf16Cmd) * 2)
	r3, _, _ := procRegSetValueExW.Call(
		hKey,
		uintptr(unsafe.Pointer(valName)),
		0,
		regSZ,
		uintptr(unsafe.Pointer(&utf16Cmd[0])),
		byteLen,
	)
	if r3 != 0 {
		return fmt.Errorf("写入开机自启失败 (code %d)", r3)
	}
	return nil
}
