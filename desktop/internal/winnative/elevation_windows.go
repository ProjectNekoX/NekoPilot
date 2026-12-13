//go:build windows

package winnative

import (
	"bytes"
	"encoding/binary"
	"encoding/xml"
	"fmt"
	"os"
	"os/exec"
	"os/user"
	"path/filepath"
	"strings"
	"syscall"
	"unicode/utf16"
	"unsafe"
)

var (
	shell32             = syscall.NewLazyDLL("shell32.dll")
	procIsUserAnAdmin   = shell32.NewProc("IsUserAnAdmin")
	procShellExecuteW   = shell32.NewProc("ShellExecuteW")
	procShellExecuteExW = shell32.NewProc("ShellExecuteExW")
)

const (
	elevatedTaskName   = "NekoPilotElevatedAutoStart"
	seeMaskNoCloseProc = 0x00000040
	swHide             = 0
	swShowNormal       = 1
	waitInfinite       = 0xFFFFFFFF
)

type shellExecuteInfoW struct {
	cbSize         uint32
	fMask          uint32
	hwnd           uintptr
	lpVerb         *uint16
	lpFile         *uint16
	lpParameters   *uint16
	lpDirectory    *uint16
	nShow          int32
	hInstApp       uintptr
	lpIDList       uintptr
	lpClass        *uint16
	hkeyClass      uintptr
	dwHotKey       uint32
	hIconOrMonitor uintptr
	hProcess       syscall.Handle
}

// IsRunningAsAdmin reports whether the current desktop process holds administrator privileges.
func IsRunningAsAdmin() bool {
	r1, _, _ := procIsUserAnAdmin.Call()
	return r1 != 0
}

// ShouldAutoElevate reports whether the app should automatically relaunch as administrator on cold startup.
func ShouldAutoElevate(runAsAdmin bool, isAdmin bool, args []string) bool {
	if !runAsAdmin || isAdmin {
		return false
	}
	for _, arg := range args {
		t := strings.TrimSpace(arg)
		if strings.EqualFold(t, "--auto-elevated") ||
			strings.EqualFold(t, "--elevated-relaunch") ||
			strings.EqualFold(t, "--no-auto-elevate") {
			return false
		}
	}
	return true
}

// BuildAutoElevateArgs prepends the loop-guard flag while preserving original startup arguments.
func BuildAutoElevateArgs(args []string) []string {
	out := make([]string, 0, len(args)+1)
	out = append(out, "--auto-elevated")
	out = append(out, args...)
	return out
}

func joinWindowsArgs(args []string) string {
	escaped := make([]string, 0, len(args))
	for _, a := range args {
		escaped = append(escaped, syscall.EscapeArg(a))
	}
	return strings.Join(escaped, " ")
}

// RelaunchAsAdmin triggers a single UAC prompt to start an elevated copy of the current executable.
func RelaunchAsAdmin(extraArgs ...string) error {
	exePath, err := os.Executable()
	if err != nil {
		return fmt.Errorf("无法定位当前可执行文件: %w", err)
	}
	exePath = filepath.Clean(strings.TrimSpace(exePath))
	verbPtr, err := syscall.UTF16PtrFromString("runas")
	if err != nil {
		return err
	}
	filePtr, err := syscall.UTF16PtrFromString(exePath)
	if err != nil {
		return err
	}
	dirPtr, err := syscall.UTF16PtrFromString(filepath.Dir(exePath))
	if err != nil {
		return err
	}
	var paramsPtr *uint16
	if len(extraArgs) > 0 {
		paramsPtr, err = syscall.UTF16PtrFromString(joinWindowsArgs(extraArgs))
		if err != nil {
			return err
		}
	}

	r1, _, _ := procShellExecuteW.Call(
		0,
		uintptr(unsafe.Pointer(verbPtr)),
		uintptr(unsafe.Pointer(filePtr)),
		uintptr(unsafe.Pointer(paramsPtr)),
		uintptr(unsafe.Pointer(dirPtr)),
		uintptr(swShowNormal),
	)
	if r1 <= 32 {
		return fmt.Errorf("管理员提权重启被取消或失败 (ShellExecuteW code %d)", r1)
	}
	return nil
}

func runElevatedAndWait(exe string, args []string) error {
	verbPtr, err := syscall.UTF16PtrFromString("runas")
	if err != nil {
		return err
	}
	filePtr, err := syscall.UTF16PtrFromString(exe)
	if err != nil {
		return err
	}
	paramsPtr, err := syscall.UTF16PtrFromString(joinWindowsArgs(args))
	if err != nil {
		return err
	}

	sei := shellExecuteInfoW{
		cbSize:       uint32(unsafe.Sizeof(shellExecuteInfoW{})),
		fMask:        seeMaskNoCloseProc,
		lpVerb:       verbPtr,
		lpFile:       filePtr,
		lpParameters: paramsPtr,
		nShow:        swHide,
	}
	r1, _, callErr := procShellExecuteExW.Call(uintptr(unsafe.Pointer(&sei)))
	if r1 == 0 {
		return fmt.Errorf("管理员授权被取消或失败: %v", callErr)
	}
	if sei.hProcess == 0 {
		return nil
	}
	defer syscall.CloseHandle(sei.hProcess)

	_, _ = syscall.WaitForSingleObject(sei.hProcess, waitInfinite)
	var exitCode uint32
	if err := syscall.GetExitCodeProcess(sei.hProcess, &exitCode); err == nil && exitCode != 0 {
		return fmt.Errorf("提权配置计划任务失败 (exit code %d)", exitCode)
	}
	return nil
}

func runSchtasks(args []string) error {
	if IsRunningAsAdmin() {
		cmd := exec.Command("schtasks.exe", args...)
		cmd.SysProcAttr = &syscall.SysProcAttr{
			HideWindow:    true,
			CreationFlags: 0x08000000,
		}
		out, err := cmd.CombinedOutput()
		if err != nil {
			msg := strings.TrimSpace(string(out))
			if msg != "" {
				return fmt.Errorf("计划任务配置失败: %s", msg)
			}
			return fmt.Errorf("计划任务配置失败: %w", err)
		}
		return nil
	}
	return runElevatedAndWait("schtasks.exe", args)
}

func xmlEscape(s string) string {
	var buf bytes.Buffer
	_ = xml.EscapeText(&buf, []byte(s))
	return buf.String()
}

func currentWindowsUserID() string {
	if u, err := user.Current(); err == nil && strings.TrimSpace(u.Username) != "" {
		return strings.TrimSpace(u.Username)
	}
	domain := strings.TrimSpace(os.Getenv("USERDOMAIN"))
	name := strings.TrimSpace(os.Getenv("USERNAME"))
	if domain != "" && name != "" {
		return domain + `\` + name
	}
	return name
}

func buildElevatedTaskXML(exePath string, startMinimized bool, userID string) string {
	cleanExe := filepath.Clean(strings.TrimSpace(exePath))
	workDir := filepath.Dir(cleanExe)
	argsXML := ""
	if startMinimized {
		argsXML = "\n      <Arguments>--minimized</Arguments>"
	}
	userTriggerXML := ""
	principalUserXML := ""
	if strings.TrimSpace(userID) != "" {
		escUser := xmlEscape(strings.TrimSpace(userID))
		userTriggerXML = fmt.Sprintf("\n      <UserId>%s</UserId>", escUser)
		principalUserXML = fmt.Sprintf("\n      <UserId>%s</UserId>", escUser)
	}

	return fmt.Sprintf(`<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>NekoPilot elevated autostart task (silent administrator launch without UAC prompt)</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>%s
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">%s
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>HighestAvailable</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>false</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>%s</Command>%s
      <WorkingDirectory>%s</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
`, userTriggerXML, principalUserXML, xmlEscape(cleanExe), argsXML, xmlEscape(workDir))
}

func encodeUTF16LEWithBOM(s string) []byte {
	s = strings.ReplaceAll(s, "\r\n", "\n")
	s = strings.ReplaceAll(s, "\n", "\r\n")
	u16 := utf16.Encode([]rune(s))
	buf := make([]byte, 2+len(u16)*2)
	buf[0] = 0xFF
	buf[1] = 0xFE
	for i, v := range u16 {
		binary.LittleEndian.PutUint16(buf[2+i*2:], v)
	}
	return buf
}

type taskExecQuery struct {
	Command   string `xml:"Actions>Exec>Command"`
	Arguments string `xml:"Actions>Exec>Arguments"`
}

func parseTaskXMLCommand(rawXML string) (exePath string, args string) {
	trimmed := strings.TrimSpace(rawXML)
	if trimmed == "" {
		return "", ""
	}
	// Strip UTF-8 BOM or XML declaration encoding="UTF-16" which stdlib xml decoder rejects on UTF-8 strings
	trimmed = strings.TrimPrefix(trimmed, "\uFEFF")
	if idx := strings.Index(trimmed, "<Task"); idx > 0 {
		trimmed = trimmed[idx:]
	}
	var q taskExecQuery
	if err := xml.Unmarshal([]byte(trimmed), &q); err != nil {
		return "", ""
	}
	cmd := strings.TrimSpace(q.Command)
	cmd = strings.Trim(cmd, `"`)
	if cmd == "" {
		return "", ""
	}
	return filepath.Clean(cmd), strings.TrimSpace(q.Arguments)
}

// QueryElevatedAutoStartTask queries the NekoPilot elevated Task Scheduler entry if it exists.
func QueryElevatedAutoStartTask() (exePath string, args string, exists bool) {
	cmd := exec.Command("schtasks.exe", "/Query", "/TN", elevatedTaskName, "/XML")
	cmd.SysProcAttr = &syscall.SysProcAttr{
		HideWindow:    true,
		CreationFlags: 0x08000000,
	}
	out, err := cmd.Output()
	if err != nil {
		return "", "", false
	}
	exe, a := parseTaskXMLCommand(string(out))
	return exe, a, true
}

// IsElevatedAutoStartEnabled returns true when the elevated Task Scheduler entry exists and matches the current exe.
func IsElevatedAutoStartEnabled() bool {
	taskExe, _, exists := QueryElevatedAutoStartTask()
	if !exists || taskExe == "" {
		return false
	}
	currExe, err := os.Executable()
	if err != nil {
		return false
	}
	return sameWindowsPath(taskExe, currExe)
}

// SetElevatedAutoStart creates or deletes the HighestAvailable Task Scheduler logon entry.
func SetElevatedAutoStart(enabled bool, startMinimized bool) error {
	if !enabled {
		_, _, exists := QueryElevatedAutoStartTask()
		if !exists {
			return nil
		}
		return runSchtasks([]string{"/Delete", "/TN", elevatedTaskName, "/F"})
	}

	exePath, err := os.Executable()
	if err != nil {
		return err
	}
	xmlText := buildElevatedTaskXML(exePath, startMinimized, currentWindowsUserID())
	tmp, err := os.CreateTemp("", "nekopilot_task_*.xml")
	if err != nil {
		return err
	}
	tmpPath := tmp.Name()
	defer os.Remove(tmpPath)

	if _, err := tmp.Write(encodeUTF16LEWithBOM(xmlText)); err != nil {
		_ = tmp.Close()
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}

	if err := runSchtasks([]string{"/Create", "/F", "/TN", elevatedTaskName, "/XML", tmpPath}); err != nil {
		return err
	}
	return nil
}
