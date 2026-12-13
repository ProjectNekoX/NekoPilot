//go:build windows

package winnative

import (
	"fmt"
	"os"
	"path/filepath"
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

func expectedAutoStartCommand(exePath string, startMinimized bool) string {
	cmd := fmt.Sprintf(`"%s"`, filepath.Clean(strings.TrimSpace(exePath)))
	if startMinimized {
		cmd += " --minimized"
	}
	return cmd
}

func parseAutoStartExePath(cmd string) string {
	trimmed := strings.TrimSpace(cmd)
	if trimmed == "" {
		return ""
	}
	if strings.HasPrefix(trimmed, `"`) {
		rest := trimmed[1:]
		if end := strings.IndexByte(rest, '"'); end >= 0 {
			return filepath.Clean(strings.TrimSpace(rest[:end]))
		}
		return filepath.Clean(strings.TrimSpace(rest))
	}
	fields := strings.Fields(trimmed)
	if len(fields) == 0 {
		return ""
	}
	return filepath.Clean(fields[0])
}

func sameWindowsPath(a, b string) bool {
	ca := strings.TrimSpace(a)
	cb := strings.TrimSpace(b)
	if ca == "" || cb == "" {
		return false
	}
	return strings.EqualFold(filepath.Clean(ca), filepath.Clean(cb))
}

// GetAutoStartCommand reads the raw HKCU Run command for NekoPilot if present.
func GetAutoStartCommand() (string, bool) {
	subKey, _ := syscall.UTF16PtrFromString(runSubKey)
	valName, _ := syscall.UTF16PtrFromString(appRunValueName)
	var hKey uintptr
	r1, _, _ := procRegOpenKeyExW.Call(hkeyCurrentUser, uintptr(unsafe.Pointer(subKey)), 0, keyQueryValue, uintptr(unsafe.Pointer(&hKey)))
	if r1 != 0 {
		return "", false
	}
	defer procRegCloseKey.Call(hKey)

	var valType uint32
	var dataLen uint32
	r2, _, _ := procRegQueryValueEx.Call(hKey, uintptr(unsafe.Pointer(valName)), 0, uintptr(unsafe.Pointer(&valType)), 0, uintptr(unsafe.Pointer(&dataLen)))
	if r2 != 0 || dataLen < 2 {
		return "", false
	}

	buf := make([]uint16, dataLen/2+1)
	r3, _, _ := procRegQueryValueEx.Call(hKey, uintptr(unsafe.Pointer(valName)), 0, uintptr(unsafe.Pointer(&valType)), uintptr(unsafe.Pointer(&buf[0])), uintptr(unsafe.Pointer(&dataLen)))
	if r3 != 0 {
		return "", false
	}
	cmd := strings.TrimSpace(syscall.UTF16ToString(buf))
	if cmd == "" {
		return "", false
	}
	return cmd, true
}

// IsAutoStartEnabled returns true if either the HKCU Run entry or the elevated Task Scheduler entry points to the current executable.
func IsAutoStartEnabled() bool {
	if IsElevatedAutoStartEnabled() {
		return true
	}
	cmd, ok := GetAutoStartCommand()
	if !ok {
		return false
	}
	regExe := parseAutoStartExePath(cmd)
	currExe, err := os.Executable()
	if err != nil {
		return false
	}
	return sameWindowsPath(regExe, currExe)
}

// ConfigureAutoStart reconciles normal HKCU Run and elevated Task Scheduler entries so they never duplicate.
func ConfigureAutoStart(enabled bool, startMinimized bool, runAsAdmin bool) error {
	if !enabled {
		regErr := SetAutoStart(false, startMinimized)
		taskErr := SetElevatedAutoStart(false, startMinimized)
		if taskErr != nil {
			return taskErr
		}
		return regErr
	}
	if runAsAdmin {
		if err := SetElevatedAutoStart(true, startMinimized); err != nil {
			return err
		}
		// Remove normal HKCU Run entry so Windows does not launch a second non-admin instance on logon
		_ = SetAutoStart(false, startMinimized)
		return nil
	}
	if err := SetAutoStart(true, startMinimized); err != nil {
		return err
	}
	// Best-effort cleanup of elevated task when switching back to standard user autostart
	if _, _, exists := QueryElevatedAutoStartTask(); exists {
		if err := SetElevatedAutoStart(false, startMinimized); err != nil {
			return err
		}
	}
	return nil
}

// SyncAutoStartIfEnabled heals stale Run or elevated task entries (e.g. after moving or renaming the install folder).
func SyncAutoStartIfEnabled(startMinimized bool, runAsAdmin bool) error {
	currExe, err := os.Executable()
	if err != nil {
		return err
	}
	if runAsAdmin {
		taskExe, taskArgs, exists := QueryElevatedAutoStartTask()
		if exists && IsRunningAsAdmin() {
			wantArgs := ""
			if startMinimized {
				wantArgs = "--minimized"
			}
			if !sameWindowsPath(taskExe, currExe) || !strings.EqualFold(taskArgs, wantArgs) {
				return SetElevatedAutoStart(true, startMinimized)
			}
		}
		return nil
	}

	cmd, ok := GetAutoStartCommand()
	if !ok {
		return nil
	}
	expected := expectedAutoStartCommand(currExe, startMinimized)
	if strings.EqualFold(strings.TrimSpace(cmd), expected) {
		return nil
	}
	return SetAutoStart(true, startMinimized)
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
	cmd := expectedAutoStartCommand(exePath, startMinimized)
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
