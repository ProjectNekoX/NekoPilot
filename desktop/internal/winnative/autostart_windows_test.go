//go:build windows

package winnative

import "testing"

func TestParseAndMatchAutoStartCommand(t *testing.T) {
	cmd := expectedAutoStartCommand(`E:\Xairlepl\com\NekoPilot\desktop\build\bin\NekoPilot.exe`, true)
	if cmd != `"E:\Xairlepl\com\NekoPilot\desktop\build\bin\NekoPilot.exe" --minimized` {
		t.Fatalf("unexpected formatted cmd: %q", cmd)
	}

	got := parseAutoStartExePath(cmd)
	if !sameWindowsPath(got, `e:\xairlepl\com\nekopilot\desktop\build\bin\nekopilot.exe`) {
		t.Fatalf("expected case-insensitive path match, got %q", got)
	}

	staleCmd := `"E:\Xairlepl\com\MCP Server\desktop\build\bin\NekoPilot.exe" --minimized`
	if sameWindowsPath(parseAutoStartExePath(staleCmd), got) {
		t.Fatalf("stale moved path must not match current executable path")
	}

	unquoted := parseAutoStartExePath(`C:\Tools\NekoPilot.exe --minimized`)
	if !sameWindowsPath(unquoted, `C:\Tools\NekoPilot.exe`) {
		t.Fatalf("failed to parse unquoted path: %q", unquoted)
	}
}
