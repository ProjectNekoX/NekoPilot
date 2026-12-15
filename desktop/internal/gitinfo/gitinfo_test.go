package gitinfo

import (
	"bytes"
	"image"
	"image/png"
	"os"
	"os/exec"
	"path/filepath"
	"testing"
)

func TestParseUnifiedDiff(t *testing.T) {
	raw := `diff --git a/foo.txt b/foo.txt
index 1234567..89abcdef 100644
--- a/foo.txt
+++ b/foo.txt
@@ -1,3 +1,4 @@
 line1
-old line
+new line
+added line
 line3
`
	lines, truncated := ParseUnifiedDiff(raw, 100)
	if truncated {
		t.Fatalf("expected not truncated")
	}
	if len(lines) != 7 {
		t.Fatalf("expected 7 lines (meta+hunk+5 diff lines), got %d: %#v", len(lines), lines)
	}
	if lines[0].Type != "meta" || lines[1].Type != "hunk" {
		t.Fatalf("unexpected header types: %#v", lines[:2])
	}
	if lines[3].Type != "del" || lines[3].Text != "old line" || lines[3].OldLine == nil || *lines[3].OldLine != 2 {
		t.Fatalf("unexpected del line: %#v", lines[3])
	}
	if lines[4].Type != "add" || lines[4].Text != "new line" || lines[4].NewLine == nil || *lines[4].NewLine != 2 {
		t.Fatalf("unexpected add line: %#v", lines[4])
	}
}

func TestRepoStatusAndChangelogInTempRepo(t *testing.T) {
	if _, err := exec.LookPath("git"); err != nil {
		t.Skip("git not installed")
	}
	dir := t.TempDir()
	run := func(args ...string) {
		t.Helper()
		cmd := exec.Command("git", args...)
		cmd.Dir = dir
		if out, err := cmd.CombinedOutput(); err != nil {
			t.Fatalf("git %v failed: %v\n%s", args, err, string(out))
		}
	}

	run("init")
	run("config", "user.name", "Test User")
	run("config", "user.email", "test@example.com")

	f1 := filepath.Join(dir, "hello.txt")
	if err := os.WriteFile(f1, []byte("one\ntwo\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	run("add", ".")
	run("commit", "-m", "initial commit")

	// Modify tracked file and add untracked file
	if err := os.WriteFile(f1, []byte("one\nTWO\nthree\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "newfile.txt"), []byte("fresh\n"), 0o644); err != nil {
		t.Fatal(err)
	}

	st := GetRepoStatus(dir)
	if !st.IsGitRepo {
		t.Fatalf("expected IsGitRepo=true, err=%s", st.Error)
	}
	if len(st.Files) != 2 {
		t.Fatalf("expected 2 changed files, got %d: %#v", len(st.Files), st.Files)
	}

	diffRes := GetWorkingFileDiff(dir, "hello.txt")
	if len(diffRes.Lines) == 0 {
		t.Fatalf("expected diff lines for hello.txt, got note=%q", diffRes.Note)
	}

	untrackedDiff := GetWorkingFileDiff(dir, "newfile.txt")
	if len(untrackedDiff.Lines) == 0 {
		t.Fatalf("expected diff lines for untracked newfile.txt")
	}

	cl := GetAppChangelog(dir, 10)
	if !cl.IsGitRepo || len(cl.Commits) != 1 || cl.Commits[0].Subject != "initial commit" {
		t.Fatalf("unexpected changelog: %#v", cl)
	}

	commits := GetRepoCommits(dir, 10)
	if len(commits) != 1 || commits[0].Hash != cl.Commits[0].Hash {
		t.Fatalf("unexpected GetRepoCommits result: %#v", commits)
	}

	cDiff := GetCommitDiff(dir, cl.Commits[0].Hash)
	if len(cDiff.Lines) == 0 {
		t.Fatalf("expected commit diff lines, got note=%q", cDiff.Note)
	}

	// Add and commit a real PNG image, then modify it in working tree to verify image preview diff
	makePNG := func(w, h int) []byte {
		var buf bytes.Buffer
		if err := png.Encode(&buf, image.NewRGBA(image.Rect(0, 0, w, h))); err != nil {
			t.Fatal(err)
		}
		return buf.Bytes()
	}
	imgPath := filepath.Join(dir, "logo.png")
	if err := os.WriteFile(imgPath, makePNG(2, 3), 0o644); err != nil {
		t.Fatal(err)
	}
	run("add", "logo.png")
	run("commit", "-m", "add logo")

	if err := os.WriteFile(imgPath, makePNG(4, 5), 0o644); err != nil {
		t.Fatal(err)
	}
	imgDiff := GetWorkingFileDiff(dir, "logo.png")
	if len(imgDiff.Images) != 1 {
		t.Fatalf("expected 1 image preview item, got %d (note=%q)", len(imgDiff.Images), imgDiff.Note)
	}
	im := imgDiff.Images[0]
	if im.Mime != "image/png" || im.BeforeWidth != 2 || im.BeforeHeight != 3 || im.AfterWidth != 4 || im.AfterHeight != 5 {
		t.Fatalf("unexpected image metadata: %#v", im)
	}
	if im.BeforeDataURL == "" || im.AfterDataURL == "" {
		t.Fatalf("expected non-empty before and after data URLs")
	}
	// Also verify commit diff returns image preview for the added logo commit
	commitsAfter := GetRepoCommits(dir, 5)
	if len(commitsAfter) < 2 {
		t.Fatalf("expected at least 2 commits, got %d", len(commitsAfter))
	}
	imgCommitDiff := GetCommitDiff(dir, commitsAfter[0].Hash)
	if len(imgCommitDiff.Images) != 1 || imgCommitDiff.Images[0].Status != "A" || imgCommitDiff.Images[0].AfterWidth != 2 || imgCommitDiff.Images[0].AfterHeight != 3 {
		t.Fatalf("unexpected commit image diff: %#v", imgCommitDiff.Images)
	}
}

func TestGetCommitFilesAndLazyFileDiff(t *testing.T) {
	if _, err := exec.LookPath("git"); err != nil {
		t.Skip("git not installed")
	}
	dir := t.TempDir()
	run := func(args ...string) {
		t.Helper()
		cmd := exec.Command("git", args...)
		cmd.Dir = dir
		if out, err := cmd.CombinedOutput(); err != nil {
			t.Fatalf("git %v failed: %v\n%s", args, err, string(out))
		}
	}

	run("init")
	run("config", "user.name", "Test User")
	run("config", "user.email", "test@example.com")

	makePNG := func(w, h int) []byte {
		var buf bytes.Buffer
		if err := png.Encode(&buf, image.NewRGBA(image.Rect(0, 0, w, h))); err != nil {
			t.Fatal(err)
		}
		return buf.Bytes()
	}

	if err := os.WriteFile(filepath.Join(dir, "alpha.txt"), []byte("line1\nline2\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "beta.txt"), []byte("hello\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	run("add", ".")
	run("commit", "-m", "base commit")

	// Second commit modifies alpha.txt, adds icon.png, and adds a Chinese-named file
	if err := os.WriteFile(filepath.Join(dir, "alpha.txt"), []byte("line1\nline2-mod\nline3\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "icon.png"), makePNG(3, 4), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "说明.md"), []byte("# 标题\n内容\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	run("add", ".")
	run("commit", "-m", "multi-file commit")

	commits := GetRepoCommits(dir, 5)
	if len(commits) < 2 {
		t.Fatalf("expected 2 commits, got %d", len(commits))
	}
	headHash := commits[0].Hash

	filesRes := GetCommitFiles(dir, headHash)
	if filesRes.Error != "" {
		t.Fatalf("GetCommitFiles failed: %s", filesRes.Error)
	}
	if len(filesRes.Files) != 3 {
		t.Fatalf("expected 3 changed files, got %d: %#v", len(filesRes.Files), filesRes.Files)
	}
	byPath := map[string]GitCommitFileItem{}
	for _, f := range filesRes.Files {
		byPath[f.Path] = f
	}
	if alpha, ok := byPath["alpha.txt"]; !ok || alpha.Status != "M" || alpha.Additions != 2 || alpha.Deletions != 1 {
		t.Fatalf("unexpected alpha.txt meta: %#v", alpha)
	}
	if icon, ok := byPath["icon.png"]; !ok || icon.Status != "A" || !icon.IsImage || !icon.IsBinary {
		t.Fatalf("unexpected icon.png meta: %#v", icon)
	}
	if cn, ok := byPath["说明.md"]; !ok || cn.Status != "A" || cn.Additions != 2 {
		t.Fatalf("unexpected 说明.md meta: %#v", cn)
	}

	// Lazy fetch single text file diff
	alphaDiff := GetCommitFileDiff(dir, headHash, "alpha.txt", "")
	if len(alphaDiff.Lines) == 0 {
		t.Fatalf("expected diff lines for alpha.txt, note=%q", alphaDiff.Note)
	}
	// Verify only alpha.txt is included (not 说明.md)
	for _, ln := range alphaDiff.Lines {
		if ln.Type == "meta" && bytes.Contains([]byte(ln.Text), []byte("说明.md")) {
			t.Fatalf("single-file diff unexpectedly contained another file: %s", ln.Text)
		}
	}

	// Lazy fetch single image diff
	iconDiff := GetCommitFileDiff(dir, headHash, "icon.png", "")
	if len(iconDiff.Images) != 1 || iconDiff.Images[0].AfterWidth != 3 || iconDiff.Images[0].AfterHeight != 4 {
		t.Fatalf("unexpected lazy image diff: %#v", iconDiff)
	}
}
