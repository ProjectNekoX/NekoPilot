package bootstrap

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestIsPythonAtLeast311(t *testing.T) {
	cases := []struct {
		ver  string
		want bool
	}{
		{"3.11.0", true},
		{"3.11.9", true},
		{"3.12.4", true},
		{"3.13.1", true},
		{"4.0.0", true},
		{"3.10.14", false},
		{"3.9.13", false},
		{"2.7.18", false},
		{"", false},
		{"invalid", false},
	}
	for _, tc := range cases {
		if got := isPythonAtLeast311(tc.ver); got != tc.want {
			t.Errorf("isPythonAtLeast311(%q) = %v, want %v", tc.ver, got, tc.want)
		}
	}
}

func TestInspectEnvDetectsMissingServerSource(t *testing.T) {
	emptyDir := t.TempDir()
	st := InspectEnv(emptyDir, filepath.Join(emptyDir, ".cache"))
	if st.HasServerSource {
		t.Fatalf("expected HasServerSource=false in empty dir, got %+v", st)
	}
	if st.CanAutoBootstrap {
		t.Fatalf("expected CanAutoBootstrap=false without server source, got %+v", st)
	}
	if st.Ready {
		t.Fatalf("expected Ready=false in empty dir, got %+v", st)
	}
	if !strings.Contains(st.Summary, "server/pyproject.toml") {
		t.Fatalf("expected missing server source summary, got %q", st.Summary)
	}
}

func TestInspectEnvRecognizesCurrentRepoVenv(t *testing.T) {
	// Resolve repo root from desktop/internal/bootstrap
	wd, err := os.Getwd()
	if err != nil {
		t.Fatal(err)
	}
	repoRoot := filepath.Clean(filepath.Join(wd, "..", "..", ".."))
	if !fileExists(filepath.Join(repoRoot, "server", "pyproject.toml")) {
		t.Skip("repo server/pyproject.toml not present in this environment")
	}

	st := InspectEnv(repoRoot, filepath.Join(repoRoot, ".cache"))
	if !st.HasServerSource {
		t.Fatalf("expected HasServerSource=true, got %+v", st)
	}
	if !st.CanAutoBootstrap {
		t.Fatalf("expected CanAutoBootstrap=true, got %+v", st)
	}
	// On dev/CI machines with deps installed, Ready should be true
	if st.HasVenv || st.HasPortableRuntime {
		if !st.Ready {
			t.Fatalf("expected Ready=true when venv/portable runtime is present, got %+v", st)
		}
		if len(st.MissingDeps) != 0 {
			t.Fatalf("expected no missing deps, got %v", st.MissingDeps)
		}
	}
}
