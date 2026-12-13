//go:build windows

package winnative

import (
	"strings"
	"testing"
)

func TestBuildAndParseElevatedTaskXML(t *testing.T) {
	exe := `E:\Xairlepl\com\NekoPilot\desktop\build\bin\NekoPilot.exe`
	xmlText := buildElevatedTaskXML(exe, true, `DESKTOP-TEST\User&One`)

	if !strings.Contains(xmlText, `<RunLevel>HighestAvailable</RunLevel>`) {
		t.Fatalf("expected HighestAvailable RunLevel in XML")
	}
	if !strings.Contains(xmlText, `<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>`) {
		t.Fatalf("expected battery start allowed in XML")
	}
	if !strings.Contains(xmlText, `<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>`) {
		t.Fatalf("expected unlimited execution time limit in XML")
	}
	if !strings.Contains(xmlText, `DESKTOP-TEST\User&amp;One`) {
		t.Fatalf("expected XML-escaped user id, got:\n%s", xmlText)
	}

	parsedExe, parsedArgs := parseTaskXMLCommand(xmlText)
	if !sameWindowsPath(parsedExe, exe) {
		t.Fatalf("parsed exe mismatch: got %q want %q", parsedExe, exe)
	}
	if parsedArgs != "--minimized" {
		t.Fatalf("parsed args mismatch: got %q want --minimized", parsedArgs)
	}

	xmlNoMin := buildElevatedTaskXML(exe, false, "")
	_, argsNoMin := parseTaskXMLCommand(xmlNoMin)
	if argsNoMin != "" {
		t.Fatalf("expected empty args when startMinimized=false, got %q", argsNoMin)
	}
}

func TestShouldAutoElevateAndArgs(t *testing.T) {
	if ShouldAutoElevate(false, false, nil) {
		t.Fatalf("should not auto-elevate when runAsAdmin is false")
	}
	if ShouldAutoElevate(true, true, nil) {
		t.Fatalf("should not auto-elevate when already running as admin")
	}
	if !ShouldAutoElevate(true, false, nil) {
		t.Fatalf("should auto-elevate when runAsAdmin=true and not admin")
	}
	if !ShouldAutoElevate(true, false, []string{"--minimized"}) {
		t.Fatalf("should auto-elevate when runAsAdmin=true with --minimized")
	}
	for _, guard := range []string{"--auto-elevated", "--AUTO-ELEVATED", "--elevated-relaunch", "--no-auto-elevate"} {
		if ShouldAutoElevate(true, false, []string{guard}) {
			t.Fatalf("should not auto-elevate when guard flag %q is present", guard)
		}
	}

	gotArgs := BuildAutoElevateArgs([]string{"--minimized"})
	if len(gotArgs) != 2 || gotArgs[0] != "--auto-elevated" || gotArgs[1] != "--minimized" {
		t.Fatalf("unexpected auto-elevate args: %#v", gotArgs)
	}
}
