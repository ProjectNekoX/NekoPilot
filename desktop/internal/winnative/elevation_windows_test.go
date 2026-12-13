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
