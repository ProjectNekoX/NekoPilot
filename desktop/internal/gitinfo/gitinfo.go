package gitinfo

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/binary"
	"fmt"
	"image"
	_ "image/gif"
	_ "image/jpeg"
	_ "image/png"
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

type ImageDiffItem struct {
	Path          string `json:"path"`
	Status        string `json:"status"` // M | A | D
	Mime          string `json:"mime"`
	BeforeDataURL string `json:"before_data_url,omitempty"`
	AfterDataURL  string `json:"after_data_url,omitempty"`
	BeforeSize    int    `json:"before_size"`
	AfterSize     int    `json:"after_size"`
	BeforeWidth   int    `json:"before_width,omitempty"`
	BeforeHeight  int    `json:"before_height,omitempty"`
	AfterWidth    int    `json:"after_width,omitempty"`
	AfterHeight   int    `json:"after_height,omitempty"`
	Note          string `json:"note,omitempty"`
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
	RepoDir   string          `json:"repo_dir"`
	Target    string          `json:"target"`
	Lines     []DiffLine      `json:"lines"`
	Images    []ImageDiffItem `json:"images,omitempty"`
	Truncated bool            `json:"truncated"`
	Note      string          `json:"note,omitempty"`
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

type GitCommitFileItem struct {
	Path      string `json:"path"`
	OldPath   string `json:"old_path,omitempty"`
	Status    string `json:"status"` // M | A | D | R
	Additions int    `json:"additions"`
	Deletions int    `json:"deletions"`
	IsBinary  bool   `json:"is_binary"`
	IsImage   bool   `json:"is_image"`
}

type GitCommitFilesResult struct {
	RepoDir string              `json:"repo_dir"`
	Hash    string              `json:"hash"`
	Files   []GitCommitFileItem `json:"files"`
	Error   string              `json:"error,omitempty"`
}

type AppChangelog struct {
	CurrentVersion string             `json:"current_version"`
	RepoDir        string             `json:"repo_dir"`
	IsGitRepo      bool               `json:"is_git_repo"`
	Releases       []ReleaseEntry     `json:"releases"`
	Commits        []GitCommitSummary `json:"commits"`
}

const (
	maxDiffLines      = 20000
	maxImageDiffBytes = 8 * 1024 * 1024 // 8 MB per image side
)

func imageMimeForPath(relPath string) (string, string, bool) {
	ext := strings.ToLower(filepath.Ext(strings.TrimSpace(relPath)))
	switch ext {
	case ".png":
		return ext, "image/png", true
	case ".jpg", ".jpeg":
		return ext, "image/jpeg", true
	case ".webp":
		return ext, "image/webp", true
	case ".gif":
		return ext, "image/gif", true
	case ".svg":
		return ext, "image/svg+xml", true
	case ".ico":
		return ext, "image/x-icon", true
	case ".bmp":
		return ext, "image/bmp", true
	case ".avif":
		return ext, "image/avif", true
	default:
		return ext, "", false
	}
}

func detectImageDimensions(ext string, data []byte) (int, int) {
	if len(data) == 0 {
		return 0, 0
	}
	if cfg, _, err := image.DecodeConfig(bytes.NewReader(data)); err == nil && cfg.Width > 0 && cfg.Height > 0 {
		return cfg.Width, cfg.Height
	}
	switch ext {
	case ".ico":
		// ICO header: 2B reserved (0), 2B type (1=icon), 2B count, followed by 16B entries
		if len(data) >= 22 && binary.LittleEndian.Uint16(data[0:2]) == 0 && binary.LittleEndian.Uint16(data[2:4]) == 1 {
			count := int(binary.LittleEndian.Uint16(data[4:6]))
			maxW, maxH := 0, 0
			for i := 0; i < count && 6+(i+1)*16 <= len(data); i++ {
				off := 6 + i*16
				w := int(data[off])
				if w == 0 {
					w = 256
				}
				h := int(data[off+1])
				if h == 0 {
					h = 256
				}
				if w*h > maxW*maxH {
					maxW, maxH = w, h
				}
			}
			return maxW, maxH
		}
	case ".webp":
		if len(data) >= 30 && string(data[0:4]) == "RIFF" && string(data[8:12]) == "WEBP" {
			chunk := string(data[12:16])
			switch chunk {
			case "VP8X":
				w := 1 + int(data[24]) | (int(data[25]) << 8) | (int(data[26]) << 16)
				h := 1 + int(data[27]) | (int(data[28]) << 8) | (int(data[29]) << 16)
				return w, h
			case "VP8L":
				if len(data) >= 25 && data[20] == 0x2f {
					bits := binary.LittleEndian.Uint32(data[21:25])
					w := int(bits&0x3FFF) + 1
					h := int((bits>>14)&0x3FFF) + 1
					return w, h
				}
			case "VP8 ":
				if len(data) >= 30 && data[23] == 0x9d && data[24] == 0x01 && data[25] == 0x2a {
					w := int(binary.LittleEndian.Uint16(data[26:28]) & 0x3FFF)
					h := int(binary.LittleEndian.Uint16(data[28:30]) & 0x3FFF)
					return w, h
				}
			}
		}
	case ".bmp":
		if len(data) >= 26 && data[0] == 'B' && data[1] == 'M' {
			w := int(int32(binary.LittleEndian.Uint32(data[18:22])))
			h := int(int32(binary.LittleEndian.Uint32(data[22:26])))
			if h < 0 {
				h = -h
			}
			if w > 0 && h > 0 {
				return w, h
			}
		}
	}
	return 0, 0
}

func makeImageDiffItem(relPath string, status string, beforeBytes []byte, afterBytes []byte) ImageDiffItem {
	ext, mime, _ := imageMimeForPath(relPath)
	item := ImageDiffItem{
		Path:       relPath,
		Status:     status,
		Mime:       mime,
		BeforeSize: len(beforeBytes),
		AfterSize:  len(afterBytes),
	}
	if len(beforeBytes) > 0 {
		item.BeforeWidth, item.BeforeHeight = detectImageDimensions(ext, beforeBytes)
		if len(beforeBytes) <= maxImageDiffBytes {
			item.BeforeDataURL = "data:" + mime + ";base64," + base64.StdEncoding.EncodeToString(beforeBytes)
		} else {
			item.Note = "修改前图片体积超过 8 MB，跳过预览"
		}
	}
	if len(afterBytes) > 0 {
		item.AfterWidth, item.AfterHeight = detectImageDimensions(ext, afterBytes)
		if len(afterBytes) <= maxImageDiffBytes {
			item.AfterDataURL = "data:" + mime + ";base64," + base64.StdEncoding.EncodeToString(afterBytes)
		} else if item.Note == "" {
			item.Note = "修改后图片体积超过 8 MB，跳过预览"
		}
	}
	return item
}

func runGitBytes(dir string, args ...string) ([]byte, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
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
		return nil, fmt.Errorf("%s", msg)
	}
	return stdout.Bytes(), nil
}

func runGit(dir string, args ...string) (string, error) {
	out, err := runGitBytes(dir, args...)
	return string(out), err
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

func buildWorkingImageDiff(repoRoot string, relPath string) (ImageDiffItem, bool) {
	_, _, isImg := imageMimeForPath(relPath)
	if !isImg {
		return ImageDiffItem{}, false
	}
	gitSlashPath := filepath.ToSlash(strings.TrimSpace(relPath))
	beforeBytes, headErr := runGitBytes(repoRoot, "show", "HEAD:"+gitSlashPath)
	if headErr != nil {
		beforeBytes = nil
	}

	fullPath := filepath.Join(repoRoot, filepath.FromSlash(gitSlashPath))
	afterBytes, diskErr := os.ReadFile(fullPath)
	if diskErr != nil {
		afterBytes = nil
	}

	status := "M"
	if len(beforeBytes) == 0 && len(afterBytes) > 0 {
		status = "A"
	} else if len(beforeBytes) > 0 && len(afterBytes) == 0 {
		status = "D"
	}
	return makeImageDiffItem(gitSlashPath, status, beforeBytes, afterBytes), true
}

// GetWorkingFileDiff returns structured unified diff lines (and image previews when applicable) for a file in the Git working tree.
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

	if imgItem, ok := buildWorkingImageDiff(repoRoot, relPath); ok {
		res.Images = []ImageDiffItem{imgItem}
		if imgItem.BeforeDataURL == "" && imgItem.AfterDataURL == "" {
			res.Note = imgItem.Note
			if res.Note == "" {
				res.Note = "无法读取图片文件内容"
			}
		}
		return res
	}

	// Combine staged + unstaged diff against HEAD when HEAD exists, fallback to working tree diff
	raw, err := runGit(repoRoot, "diff", "HEAD", "--", relPath)
	if err != nil || strings.TrimSpace(raw) == "" {
		raw, _ = runGit(repoRoot, "diff", "--", relPath)
	}
	if strings.TrimSpace(raw) == "" {
		// Might be an untracked new file: read file content and render as all-added lines
		fullPath := filepath.Join(repoRoot, filepath.FromSlash(relPath))
		if info, statErr := os.Stat(fullPath); statErr == nil && !info.IsDir() {
			if info.Size() > 2*1024*1024 {
				res.Note = "新增未跟踪文件体积超过 2 MB，跳过文本预览"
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
			Version: "0.9.6",
			Date:    "2026-12",
			Title:   "GUI Agent 1.0、Game Automation 1.0、零拷贝 DXGI 加速与全系统安全纵深加固",
			Highlights: []string{
				"上线 GUI Agent 1.0（任务中心、SQLite 持久化工作流、规划/多源元素解析/执行后核验/异常弹窗恢复与不可逆操作人工二次确认防重放）",
				"上线 Game Automation 1.0：支持独立子进程零拷贝 SharedMemory DXGI 高速捕获（~25ms）、帧序列与去抖状态机、结构化 HUD/场景感知、Win32 ScanCode 硬件按键与前台焦点安全校验，并完成《原神》大世界实测验证",
				"设置页新增游戏感知加速组件管理（DXGI / OpenCV / ONNX Runtime 一键下载、独立开关、超时与取消回收），内置 Windows System32 VC++ 运行时预加载彻底修复 Anaconda 环境下 ONNX Runtime 崩溃",
				"完成全模块两轮安全与稳定性深度审查与加固：OAuth 2.1 强制 PKCE S256、限权 Token 确认码防提权、待审批状态设备 Proof 校验、Legacy SSE 会话归属绑定、跨模块文件权限与 SSRF 环回/3xx 重定向防护、子进程密钥脱敏与 CmdGuard/PathGuard 边界收口",
				"桌面端与工程优化：全量 Go Admin Client 并发加锁与配置保存防覆盖、Supervisor 1MB 日志缓冲与隐藏 taskkill 黑窗、任务中心/实时审计/Diff 视图满高与窄屏响应式布局优化",
			},
		},
		{
			Version: "0.9.5",
			Date:    "2026-12",
			Title:   "一键引擎初始化、便携完整包、双配色四主题、Ed25519 发布签名与安全性能加固",
			Highlights: []string{
				"新增本地 Python 引擎一键初始化向导（internal/bootstrap + EnvBootstrapModal），支持便携内置运行时、uv/pip 创建 .venv 与独立受管 Python 3.11 三策略，内置国内镜像加速与 .cache 统一缓存目录；桌面构建脚本与 CI 新增 -Portable 便携完整包，并补充 MIT 开源协议",
				"新增「海盐天青」全新配色方案（浅色海盐青 / 深色星海夜）与专属图标立绘资源，与「樱花暮玫」（浅色樱花粉 / 深色暮玫夜）组成双配色四主题体系，支持顶栏与设置页一键切换，README 同步新增脱敏双主题控制端预览图",
				"升级 v2 时间受限 HMAC-SHA256 签名设备凭据（默认 30 天滑动续期，支持 X-Device-Proof 与 HttpOnly Cookie 及明文 X-Device-Id 防伪造隔离）；新增 desktop/cmd/nekosign 与自动更新器 SHA256SUMS.txt Ed25519 强制验签及前端验签徽标",
				"安全与性能深度加固：自动更新器强制校验 SHA256 与 ZIP 解压防爆护栏（文件数/体积/压缩比/符号链接限制）；filesystem 模块引入句柄真实路径校验、有界读写、路径锁与外部修改检测防御 TOCTOU；前端路由弹窗全面 React.lazy 懒加载与 Vite manualChunks 分包（主包体积 504 kB → 95 kB）",
				"网页端额度监控升级 Gemini 逐跳重定向 Cookie 合并、SNlM0e/bl 缓存直连 batchexecute RPC 快路径、8 分钟后台 RotateCookies 保活及 .cache/webquota_cache.json 持久化降级快照",
			},
		},
		{
			Version: "0.9.4",
			Date:    "2026-12",
			Title:   "原生浏览器自动化、深色 OCR 自适应、批量 GUI 操控与大提交懒加载",
			Highlights: []string{
				"新增原生 CDP 浏览器自动化模块（browser_tabs / browser_navigate / browser_snapshot / browser_click / browser_type / browser_screenshot 等），支持 @eN 语义快照与严格管理面隔离",
				"新增软件自动更新与更新检查体系：支持启动/定时巡检 GitHub Releases（及 Tags 降级）、可选静默后台下载、SHA256 完整性校验、Zip Slip 防护与一键热替重启（全程保护 config.yaml 与 .env）",
				"设置页新增「视觉桥接模型 (Vision Bridge)」可视化配置、5 套快捷预设、自动拉取支持模型、在线连通性测试与 .env 免重启热生效",
				"GUI 引擎升级：gui_ocr_window 内置深色界面 2× 放大反色增强，新增全链路 Windows 锁屏 [DESKTOP_LOCKED] 前置拦截、gui_action_batch 单次微动作批处理与像素变化响应检测",
				"重构本地 Git 提交记录查看为双层懒加载架构：先秒级拉取提交文件清单，点击单个文件再按需加载 Diff 与图片对比，DiffViewer 同步支持分片滚动渲染，彻底消除多文件大提交卡顿",
				"总览页已启用能力模块计数同步至 5 模块，OAuth 已授权会话自动识别缺失的新启用模块并给出重新授权提醒",
				"全站加载动画统一对齐与下拉框滚动修复：审计/回收站满高骨架屏、网页端额度同步动效全覆盖，并修复自定义下拉框滚轮滚动回顶问题",
			},
		},
		{
			Version: "0.9.3",
			Date:    "2026-12",
			Title:   "MCP 自省规范、回收站清空管理、交互式引导与流光操控提醒",
			Highlights: []string{
				"新增只读自省工具 sys_get_capabilities 与预置 Prompt nekopilot_usage_guide，向云端与本地智能体统一输出能力快照、服务端本地日期及 5 条核心调用规范（当日工作区子目录、临时终端生命周期隔离、Web 视觉回退等）",
				"实时审计「回收站」新增「清空回收站」与单项「彻底删除」管理能力（支持递归体积统计与防越权校验），并重排回收站与 Git 改动空态为满高视图及最近提交速览",
				"新增只读交互式功能引导（InteractiveTour），升级全局异常未读提醒徽标、毛玻璃流光屏幕操控边框提醒，以及免确认码一键拒绝 OAuth 授权",
				"网页端额度监控前端自动轮询提速至 30 秒（保持后端 5 分钟缓存 TTL）；修复主动重启引擎时的进程清理竞态误报，并将 Turbo 启动提醒移出异常计数",
			},
		},
		{
			Version: "0.9.2",
			Date:    "2026-12",
			Title:   "网页端额度监控、本地图片视觉桥接与结构化日志控制台",
			Highlights: []string{
				"总览页新增「网页端额度监控」，支持 Claude / ChatGPT Codex / Gemini 动态多窗口额度解析、默认浏览器网页获取 + 剪贴板智能捕获并自动切回聚焦，以及 Gemini Cookie 自动续期",
				"新增本地图片读取工具 fs_read_image、纯文本视觉桥接工具 gui_analyze_image（支持 Gemini / OpenAI 兼容 / 本地 Ollama VLM 及 OCR 自动回退）与截图/图片一键写入系统图像剪贴板",
				"取消 gui_clipboard 纯文本剪贴板字符长度限制，并优化工具调用错误的可操作提示信息",
				"重构隧道进程日志与引擎运行日志为统一结构化控制台（时间列、等级徽标、工具/HTTP 标签、异常筛选、单行复制与 QUIC+TUN 诊断），并修复扫描本机隧道重复识别内置进程的问题",
				"新增全局毛玻璃悬停提示（NekoTooltipLayer）与统一确认弹窗，升级应用图标与二次元视觉资产并精简各模块功能说明",
			},
		},
		{
			Version: "0.9.1",
			Date:    "2026-12",
			Title:   "安全自治增强、后台静默操控与改动追踪",
			Highlights: []string{
				"实时审计新增「文件改动 Diff / 一键回滚」、「回收站还原」与「Git 改动（含图片预览对比、提交记录与 Diff）」视图",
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
		CurrentVersion: "0.9.6",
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

// parseZNumstat parses `git diff-tree --numstat -z` output into map[newPath] -> (add, del, isBinary).
func parseZNumstat(raw []byte) map[string]struct {
	add    int
	del    int
	binary bool
} {
	out := make(map[string]struct {
		add    int
		del    int
		binary bool
	})
	tokens := bytes.Split(raw, []byte{0})
	for i := 0; i < len(tokens); i++ {
		tok := string(tokens[i])
		if tok == "" {
			continue
		}
		parts := strings.SplitN(tok, "\t", 3)
		if len(parts) < 3 {
			continue
		}
		addStr, delStr, pathField := parts[0], parts[1], parts[2]
		isBin := addStr == "-" || delStr == "-"
		addN, _ := strconv.Atoi(addStr)
		delN, _ := strconv.Atoi(delStr)
		// For renames/copies in -z --numstat, pathField is empty and next two NUL tokens are oldPath and newPath.
		targetPath := pathField
		if pathField == "" && i+2 < len(tokens) {
			targetPath = string(tokens[i+2])
			i += 2
		}
		targetPath = filepath.ToSlash(strings.TrimSpace(targetPath))
		if targetPath == "" {
			continue
		}
		out[targetPath] = struct {
			add    int
			del    int
			binary bool
		}{add: addN, del: delN, binary: isBin}
	}
	return out
}

// GetCommitFiles returns lightweight per-file metadata (status, additions, deletions, binary/image flags)
// for a single commit so the UI can lazy-load individual file diffs on demand without stalling on large commits.
func GetCommitFiles(repoDir string, commitHash string) GitCommitFilesResult {
	cleanDir := filepath.Clean(strings.TrimSpace(repoDir))
	hash := strings.TrimSpace(commitHash)
	res := GitCommitFilesResult{
		RepoDir: cleanDir,
		Hash:    hash,
		Files:   []GitCommitFileItem{},
	}
	if hash == "" || strings.HasPrefix(hash, "-") {
		res.Error = "无效的提交哈希"
		return res
	}
	top, err := runGit(cleanDir, "rev-parse", "--show-toplevel")
	if err != nil {
		res.Error = "当前目录不是 Git 仓库"
		return res
	}
	repoRoot := filepath.Clean(strings.TrimSpace(top))
	res.RepoDir = repoRoot

	nameStatusRaw, err := runGitBytes(repoRoot, "-c", "core.quotepath=false", "diff-tree", "--no-commit-id", "--name-status", "-r", "--root", "-M", "-z", hash)
	if err != nil {
		res.Error = fmt.Sprintf("读取提交文件列表失败: %v", err)
		return res
	}
	numstatRaw, _ := runGitBytes(repoRoot, "-c", "core.quotepath=false", "diff-tree", "--no-commit-id", "--numstat", "-r", "--root", "-M", "-z", hash)
	stats := parseZNumstat(numstatRaw)

	tokens := bytes.Split(nameStatusRaw, []byte{0})
	for i := 0; i < len(tokens); {
		stCode := strings.TrimSpace(string(tokens[i]))
		i++
		if stCode == "" {
			continue
		}
		var oldPath, newPath string
		if strings.HasPrefix(stCode, "R") || strings.HasPrefix(stCode, "C") {
			if i+1 >= len(tokens) {
				break
			}
			oldPath = filepath.ToSlash(strings.TrimSpace(string(tokens[i])))
			newPath = filepath.ToSlash(strings.TrimSpace(string(tokens[i+1])))
			i += 2
		} else {
			if i >= len(tokens) {
				break
			}
			newPath = filepath.ToSlash(strings.TrimSpace(string(tokens[i])))
			i++
		}
		if newPath == "" {
			continue
		}
		status := "M"
		switch {
		case strings.HasPrefix(stCode, "A"):
			status = "A"
		case strings.HasPrefix(stCode, "D"):
			status = "D"
		case strings.HasPrefix(stCode, "R"), strings.HasPrefix(stCode, "C"):
			status = "R"
		default:
			status = "M"
		}
		st := stats[newPath]
		_, _, isImg := imageMimeForPath(newPath)
		res.Files = append(res.Files, GitCommitFileItem{
			Path:      newPath,
			OldPath:   oldPath,
			Status:    status,
			Additions: st.add,
			Deletions: st.del,
			IsBinary:  st.binary,
			IsImage:   isImg,
		})
	}
	return res
}

// GetCommitFileDiff returns the structured unified diff (or image preview) for a SINGLE file in a commit.
func GetCommitFileDiff(repoDir string, commitHash string, filePath string, oldPath string) GitDiffResult {
	cleanDir := filepath.Clean(strings.TrimSpace(repoDir))
	hash := strings.TrimSpace(commitHash)
	relPath := filepath.ToSlash(strings.TrimSpace(filePath))
	prevPath := filepath.ToSlash(strings.TrimSpace(oldPath))
	if prevPath == "" {
		prevPath = relPath
	}
	res := GitDiffResult{
		RepoDir: cleanDir,
		Target:  relPath,
		Lines:   []DiffLine{},
	}
	if hash == "" || strings.HasPrefix(hash, "-") || relPath == "" {
		res.Note = "无效的提交哈希或文件路径"
		return res
	}
	top, err := runGit(cleanDir, "rev-parse", "--show-toplevel")
	if err != nil {
		res.Note = "当前目录不是 Git 仓库"
		return res
	}
	repoRoot := filepath.Clean(strings.TrimSpace(top))
	res.RepoDir = repoRoot

	// Image file: load only this single file's before/after blobs
	if _, _, isImg := imageMimeForPath(relPath); isImg {
		var beforeBytes, afterBytes []byte
		if b, err := runGitBytes(repoRoot, "show", hash+"^:"+prevPath); err == nil {
			beforeBytes = b
		}
		if b, err := runGitBytes(repoRoot, "show", hash+":"+relPath); err == nil {
			afterBytes = b
		}
		status := "M"
		if len(beforeBytes) == 0 && len(afterBytes) > 0 {
			status = "A"
		} else if len(beforeBytes) > 0 && len(afterBytes) == 0 {
			status = "D"
		}
		imgItem := makeImageDiffItem(relPath, status, beforeBytes, afterBytes)
		res.Images = []ImageDiffItem{imgItem}
		if imgItem.BeforeDataURL == "" && imgItem.AfterDataURL == "" {
			res.Note = imgItem.Note
			if res.Note == "" {
				res.Note = "无法读取该提交中的图片内容"
			}
		}
		return res
	}

	args := []string{"-c", "core.quotepath=false", "show", "--format=", "--unified=3", "-M", hash, "--", relPath}
	if prevPath != "" && prevPath != relPath {
		args = append(args, prevPath)
	}
	raw, err := runGit(repoRoot, args...)
	if err != nil {
		res.Note = fmt.Sprintf("读取文件提交 Diff 失败: %v", err)
		return res
	}
	res.Lines, res.Truncated = ParseUnifiedDiff(raw, maxDiffLines)
	if len(res.Lines) == 0 {
		res.Note = "该文件在此次提交中无文本行级差异（可能是二进制、空文件或仅权限变更）"
	}
	return res
}

// GetCommitDiff returns the structured unified diff (plus image previews) for a specific Git commit hash.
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

	// Collect changed image previews in this commit (up to 24 images)
	if nameStatus, err := runGit(repoRoot, "diff-tree", "--no-commit-id", "--name-status", "-r", "--root", hash); err == nil {
		for _, line := range strings.Split(strings.ReplaceAll(nameStatus, "\r\n", "\n"), "\n") {
			if len(res.Images) >= 24 {
				break
			}
			line = strings.TrimSpace(line)
			if line == "" {
				continue
			}
			parts := strings.Split(line, "\t")
			if len(parts) < 2 {
				continue
			}
			stCode := strings.TrimSpace(parts[0])
			oldPath := strings.TrimSpace(parts[1])
			newPath := oldPath
			if len(parts) >= 3 {
				newPath = strings.TrimSpace(parts[2])
			}
			if _, _, isImg := imageMimeForPath(newPath); !isImg {
				continue
			}
			status := "M"
			if strings.HasPrefix(stCode, "A") {
				status = "A"
			} else if strings.HasPrefix(stCode, "D") {
				status = "D"
			}
			var beforeBytes, afterBytes []byte
			if status != "A" {
				if b, err := runGitBytes(repoRoot, "show", hash+"^:"+filepath.ToSlash(oldPath)); err == nil {
					beforeBytes = b
				}
			}
			if status != "D" {
				if b, err := runGitBytes(repoRoot, "show", hash+":"+filepath.ToSlash(newPath)); err == nil {
					afterBytes = b
				}
			}
			res.Images = append(res.Images, makeImageDiffItem(filepath.ToSlash(newPath), status, beforeBytes, afterBytes))
		}
	}

	if len(res.Lines) == 0 && len(res.Images) == 0 {
		res.Note = "该提交无文本行级差异"
	}
	return res
}
