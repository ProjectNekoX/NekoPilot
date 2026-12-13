package gitinfo

import (
	"bytes"
	"context"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"
)

type DiffLine struct {
	Type    string `json:"type"` // hunk | add | del | ctx | meta
	OldLine *int   `json:"old_line"`
	NewLine *int   `json:"new_line"`
	Text    string `json:"text"`
}

type GitChangedFile struct {
	Path      string `json:"path"`
	Status    string `json:"status"` // M | A | D | R | ?
	Staged    bool   `json:"staged"`
	Unstaged  bool   `json:"unstaged"`
	Additions int    `json:"additions"`
	Deletions int    `json:"deletions"`
}

type GitRepoChanges struct {
	RepoDir   string           `json:"repo_dir"`
	IsGitRepo bool             `json:"is_git_repo"`
	Branch    string           `json:"branch"`
	HeadShort string           `json:"head_short"`
	Files     []GitChangedFile `json:"files"`
	Error     string           `json:"error,omitempty"`
}

type GitDiffResult struct {
	RepoDir   string     `json:"repo_dir"`
	Target    string     `json:"target"`
	Lines     []DiffLine `json:"lines"`
	Truncated bool       `json:"truncated"`
	Note      string     `json:"note,omitempty"`
}

type ReleaseEntry struct {
	Version    string   `json:"version"`
	Date       string   `json:"date"`
	Title      string   `json:"title"`
	Highlights []string `json:"highlights"`
}

type GitCommitSummary struct {
	Hash      string `json:"hash"`
	ShortHash string `json:"short_hash"`
	Date      string `json:"date"`
	Author    string `json:"author"`
	Subject   string `json:"subject"`
	Stat      string `json:"stat"`
}

type AppChangelog struct {
	CurrentVersion string             `json:"current_version"`
	RepoDir        string             `json:"repo_dir"`
	IsGitRepo      bool               `json:"is_git_repo"`
	Releases       []ReleaseEntry     `json:"releases"`
	Commits        []GitCommitSummary `json:"commits"`
}

const maxDiffLines = 1200

func runGit(dir string, args ...string) (string, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 6*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, "git", args...)
	cmd.Dir = dir
	cmd.SysProcAttr = &syscall.SysProcAttr{
		HideWindow:    true,
		CreationFlags: 0x08000000,
	}
	var stdout, stderr bytes.Buffer
	cmd.Stdout = &stdout
	cmd.Stderr = &stderr
	err := cmd.Run()
	if err != nil {
		msg := strings.TrimSpace(stderr.String())
		if msg == "" {
			msg = err.Error()
		}
		return stdout.String(), fmt.Errorf("%s", msg)
	}
	return stdout.String(), nil
}

// ParseUnifiedDiff converts raw unified diff output into structured DiffLines for UI display.
func ParseUnifiedDiff(raw string, limit int) ([]DiffLine, bool) {
	if limit <= 0 {
		limit = maxDiffLines
	}
	lines := strings.Split(strings.ReplaceAll(raw, "\r\n", "\n"), "\n")
	out := make([]DiffLine, 0, min(len(lines), limit))
	oldNo := 0
	newNo := 0
	inHunk := false
	truncated := false

	for _, line := range lines {
		if len(out) >= limit {
			truncated = true
			break
		}
		if strings.HasPrefix(line, "diff --git ") {
			inHunk = false
			out = append(out, DiffLine{Type: "meta", Text: line})
			continue
		}
		if strings.HasPrefix(line, "index ") ||
			strings.HasPrefix(line, "--- ") ||
			strings.HasPrefix(line, "+++ ") ||
			strings.HasPrefix(line, "new file mode") ||
			strings.HasPrefix(line, "deleted file mode") ||
			strings.HasPrefix(line, "Binary files ") {
			if strings.HasPrefix(line, "Binary files ") {
				out = append(out, DiffLine{Type: "meta", Text: line})
			}
			continue
		}
		if strings.HasPrefix(line, "@@") {
			inHunk = true
			oldNo, newNo = parseHunkHeader(line)
			out = append(out, DiffLine{Type: "hunk", Text: line})
			continue
		}
		if !inHunk {
			continue
		}
		if strings.HasPrefix(line, "+") {
			n := newNo
			out = append(out, DiffLine{Type: "add", NewLine: &n, Text: line[1:]})
			newNo++
		} else if strings.HasPrefix(line, "-") {
			o := oldNo
			out = append(out, DiffLine{Type: "del", OldLine: &o, Text: line[1:]})
			oldNo++
		} else if strings.HasPrefix(line, " ") {
			o := oldNo
			n := newNo
			out = append(out, DiffLine{Type: "ctx", OldLine: &o, NewLine: &n, Text: line[1:]})
			oldNo++
			newNo++
		} else if strings.HasPrefix(line, `\ No newline`) {
			out = append(out, DiffLine{Type: "meta", Text: line})
		}
	}
	return out, truncated
}

func parseHunkHeader(line string) (int, int) {
	parts := strings.Split(line, " ")
	if len(parts) < 3 {
		return 1, 1
	}
	oldPart := strings.TrimPrefix(parts[1], "-")
	newPart := strings.TrimPrefix(parts[2], "+")
	o, err1 := strconv.Atoi(strings.Split(oldPart, ",")[0])
	n, err2 := strconv.Atoi(strings.Split(newPart, ",")[0])
	if err1 != nil {
		o = 1
	}
	if err2 != nil {
		n = 1
	}
	return o, n
}

func parseNumstat(raw string) map[string][2]int {
	stats := make(map[string][2]int)
	for _, line := range strings.Split(strings.ReplaceAll(raw, "\r\n", "\n"), "\n") {
		if strings.TrimSpace(line) == "" {
			continue
		}
		parts := strings.Split(line, "\t")
		if len(parts) < 3 {
			continue
		}
		add, _ := strconv.Atoi(parts[0])
		del, _ := strconv.Atoi(parts[1])
		p := strings.TrimSpace(parts[2])
		cur := stats[p]
		stats[p] = [2]int{cur[0] + add, cur[1] + del}
	}
	return stats
}

// GetRepoStatus inspects a directory's Git working tree status and per-file line stats.
func GetRepoStatus(dir string) GitRepoChanges {
	cleanDir := filepath.Clean(strings.TrimSpace(dir))
	res := GitRepoChanges{
		RepoDir: cleanDir,
		Files:   []GitChangedFile{},
	}
	if cleanDir == "" {
		res.Error = "未指定目录"
		return res
	}
	top, err := runGit(cleanDir, "rev-parse", "--show-toplevel")
	if err != nil {
		res.IsGitRepo = false
		res.Error = "该目录不是 Git 仓库（或未安装 git）"
		return res
	}
	repoRoot := filepath.Clean(strings.TrimSpace(top))
	res.RepoDir = repoRoot
	res.IsGitRepo = true

	if b, err := runGit(repoRoot, "rev-parse", "--abbrev-ref", "HEAD"); err == nil {
		res.Branch = strings.TrimSpace(b)
	}
	if h, err := runGit(repoRoot, "rev-parse", "--short", "HEAD"); err == nil {
		res.HeadShort = strings.TrimSpace(h)
	}

	unstagedStatRaw, _ := runGit(repoRoot, "diff", "--numstat")
	stagedStatRaw, _ := runGit(repoRoot, "diff", "--cached", "--numstat")
	stats := parseNumstat(unstagedStatRaw)
	for k, v := range parseNumstat(stagedStatRaw) {
		cur := stats[k]
		stats[k] = [2]int{cur[0] + v[0], cur[1] + v[1]}
	}

	porcelain, err := runGit(repoRoot, "status", "--porcelain=v1", "-uall")
	if err != nil {
		res.Error = err.Error()
		return res
	}
	for _, line := range strings.Split(strings.ReplaceAll(porcelain, "\r\n", "\n"), "\n") {
		if len(line) < 4 {
			continue
		}
		x := line[0]
		y := line[1]
		pathPart := strings.TrimSpace(line[3:])
		if idx := strings.Index(pathPart, " -> "); idx >= 0 {
			pathPart = strings.TrimSpace(pathPart[idx+4:])
		}
		pathPart = strings.Trim(pathPart, `"`)

		status := "M"
		staged := x != ' ' && x != '?'
		unstaged := y != ' ' && y != '?'
		switch {
		case x == '?' && y == '?':
			status = "?"
			unstaged = true
		case x == 'A' || y == 'A':
			status = "A"
		case x == 'D' || y == 'D':
			status = "D"
		case x == 'R' || y == 'R':
			status = "R"
		default:
			status = "M"
		}

		st := stats[pathPart]
		res.Files = append(res.Files, GitChangedFile{
			Path:      pathPart,
			Status:    status,
			Staged:    staged,
			Unstaged:  unstaged,
			Additions: st[0],
			Deletions: st[1],
		})
	}
	return res
}

// GetWorkingFileDiff returns structured unified diff lines for a file in the Git working tree.
func GetWorkingFileDiff(dir string, relPath string) GitDiffResult {
	cleanDir := filepath.Clean(strings.TrimSpace(dir))
	res := GitDiffResult{
		RepoDir: cleanDir,
		Target:  relPath,
		Lines:   []DiffLine{},
	}
	top, err := runGit(cleanDir, "rev-parse", "--show-toplevel")
	if err != nil {
		res.Note = "该目录不是 Git 仓库"
		return res
	}
	repoRoot := filepath.Clean(strings.TrimSpace(top))
	res.RepoDir = repoRoot

	// Combine staged + unstaged diff against HEAD when HEAD exists, fallback to working tree diff
	raw, err := runGit(repoRoot, "diff", "HEAD", "--", relPath)
	if err != nil || strings.TrimSpace(raw) == "" {
		raw, _ = runGit(repoRoot, "diff", "--", relPath)
	}
	if strings.TrimSpace(raw) == "" {
		// Might be an untracked new file: read file content and render as all-added lines
		fullPath := filepath.Join(repoRoot, filepath.FromSlash(relPath))
		if info, statErr := os.Stat(fullPath); statErr == nil && !info.IsDir() {
			if info.Size() > 256*1024 {
				res.Note = "新增未跟踪文件体积超过 256 KB，跳过文本预览"
				return res
			}
			content, readErr := os.ReadFile(fullPath)
			if readErr == nil {
				if bytes.IndexByte(content[:min(len(content), 4096)], 0) >= 0 {
					res.Note = "新增未跟踪二进制文件，暂不支持文本 Diff"
					return res
				}
				textLines := strings.Split(strings.ReplaceAll(string(content), "\r\n", "\n"), "\n")
				res.Lines = append(res.Lines, DiffLine{Type: "hunk", Text: fmt.Sprintf("@@ -0,0 +1,%d @@ (untracked file)", len(textLines))})
				for i, tl := range textLines {
					if len(res.Lines) >= maxDiffLines {
						res.Truncated = true
						break
					}
					n := i + 1
					res.Lines = append(res.Lines, DiffLine{Type: "add", NewLine: &n, Text: tl})
				}
				return res
			}
		}
		res.Note = "该文件当前无文本行级差异"
		return res
	}

	res.Lines, res.Truncated = ParseUnifiedDiff(raw, maxDiffLines)
	if len(res.Lines) == 0 {
		res.Note = "该文件无文本行级差异（可能是权限或二进制变更）"
	}
	return res
}

// CuratedReleases returns structured release notes for NekoPilot.
func CuratedReleases() []ReleaseEntry {
	return []ReleaseEntry{
		{
			Version: "0.9.1",
			Date:    "2026-12",
			Title:   "安全自治增强、后台静默操控与改动追踪",
			Highlights: []string{
				"实时审计新增「文件改动 Diff / 一键回滚」、「回收站还原」与「Git 改动（含提交记录与 Diff）」视图，支持点击版本号查看版本更新日志",
				"GUI 操控新增后台静默模式（Win32 PostMessageW + PrintWindow，自动定位焦点/可编辑子控件并校验投递结果），不抢焦点、不占主机光标",
				"浏览器授权确认码支持定时自动刷新（默认 60s）、15s 宽限期、用后即焚、连续 5 次输错防爆破锁定与免重启热刷新",
				"新增默认管理员权限模式与 Windows 任务计划程序静默提权自启，以及全局/单应用双层提权开关",
				"新增新设备本地 2FA 弹窗确认与信任设备名单、桌面端首次使用引导与一键缓存清理",
			},
		},
		{
			Version: "0.9.0",
			Date:    "2026-12",
			Title:   "NekoPilot 桌面控制端与严格沙箱双端口架构",
			Highlights: []string{
				"基于 Wails v2 + React 打造原生 Windows 桌面控制端，集成系统托盘、全局急停热键 (Ctrl+Alt+Shift+K) 与主题切换",
				"Python MCP 引擎支持严格沙箱与 Turbo 模式双轨切换、OAuth 2.1 (PKCE S256) 自动发现及 Cloudflare/FRP 公网隧道托管",
				"内置文件系统、受限终端、Windows UIA/WinRT OCR GUI 自动化与受管进程追踪四大模块",
			},
		},
	}
}

// GetRepoCommits returns recent Git commits for the given repository directory.
func GetRepoCommits(dir string, limit int) []GitCommitSummary {
	if limit <= 0 || limit > 100 {
		limit = 30
	}
	cleanDir := filepath.Clean(strings.TrimSpace(dir))
	commits := []GitCommitSummary{}
	if cleanDir == "" {
		return commits
	}
	top, err := runGit(cleanDir, "rev-parse", "--show-toplevel")
	if err != nil {
		return commits
	}
	repoRoot := filepath.Clean(strings.TrimSpace(top))

	// Format: hash|short|date|author|subject + shortstat
	raw, err := runGit(
		repoRoot,
		"log",
		fmt.Sprintf("-n%d", limit),
		"--date=format:%Y-%m-%d %H:%M",
		"--pretty=format:__COMMIT__%H%x1f%h%x1f%ad%x1f%an%x1f%s",
		"--shortstat",
	)
	if err != nil {
		return commits
	}

	blocks := strings.Split(strings.ReplaceAll(raw, "\r\n", "\n"), "__COMMIT__")
	for _, blk := range blocks {
		blk = strings.TrimSpace(blk)
		if blk == "" {
			continue
		}
		lines := strings.Split(blk, "\n")
		fields := strings.Split(lines[0], "\x1f")
		if len(fields) < 5 {
			continue
		}
		stat := ""
		for _, extra := range lines[1:] {
			t := strings.TrimSpace(extra)
			if t != "" {
				stat = t
				break
			}
		}
		commits = append(commits, GitCommitSummary{
			Hash:      fields[0],
			ShortHash: fields[1],
			Date:      fields[2],
			Author:    fields[3],
			Subject:   fields[4],
			Stat:      stat,
		})
	}
	return commits
}

// GetAppChangelog returns curated release notes plus recent local Git commits for the NekoPilot repository.
func GetAppChangelog(repoDir string, limit int) AppChangelog {
	cleanDir := filepath.Clean(strings.TrimSpace(repoDir))
	res := AppChangelog{
		CurrentVersion: "0.9.1",
		RepoDir:        cleanDir,
		Releases:       CuratedReleases(),
		Commits:        []GitCommitSummary{},
	}

	top, err := runGit(cleanDir, "rev-parse", "--show-toplevel")
	if err != nil {
		return res
	}
	repoRoot := filepath.Clean(strings.TrimSpace(top))
	res.RepoDir = repoRoot
	res.IsGitRepo = true
	res.Commits = GetRepoCommits(repoRoot, limit)
	return res
}

// GetCommitDiff returns the structured unified diff for a specific Git commit hash.
func GetCommitDiff(repoDir string, commitHash string) GitDiffResult {
	cleanDir := filepath.Clean(strings.TrimSpace(repoDir))
	hash := strings.TrimSpace(commitHash)
	res := GitDiffResult{
		RepoDir: cleanDir,
		Target:  hash,
		Lines:   []DiffLine{},
	}
	if hash == "" || strings.HasPrefix(hash, "-") {
		res.Note = "无效的提交哈希"
		return res
	}
	top, err := runGit(cleanDir, "rev-parse", "--show-toplevel")
	if err != nil {
		res.Note = "当前目录不是 Git 仓库"
		return res
	}
	repoRoot := filepath.Clean(strings.TrimSpace(top))
	res.RepoDir = repoRoot

	raw, err := runGit(repoRoot, "show", "--format=", "--unified=3", hash)
	if err != nil {
		res.Note = fmt.Sprintf("读取提交 Diff 失败: %v", err)
		return res
	}
	res.Lines, res.Truncated = ParseUnifiedDiff(raw, maxDiffLines)
	if len(res.Lines) == 0 {
		res.Note = "该提交无文本行级差异"
	}
	return res
}
