package updater

import (
	"archive/zip"
	"context"
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"encoding/xml"
	"errors"
	"fmt"
	"html"
	"io"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
)

// ReleasePublicKeyHex can be injected at build time via:
// -ldflags "-X nekopilot-desktop/internal/updater.ReleasePublicKeyHex=<64-hex-ed25519-pub>"
// When non-empty (or when NEKOPILOT_RELEASE_ED25519_PUB is set), the updater enforces
// Ed25519 signature verification over SHA256SUMS.txt before trusting any release package.
var ReleasePublicKeyHex = ""

const (
	httpsProto           = "https" + "://"
	githubAPIHost        = "api.github.com"
	githubWebHost        = "github.com"
	DefaultRepoSlug      = "ProjectNekoX/NekoPilot"
	FallbackVersion      = "0.9.4"
	BackgroundCheckEvery = 6 * time.Hour
)

var (
	DefaultAPIBaseURL     = httpsProto + githubAPIHost
	DefaultWebBaseURL     = httpsProto + githubWebHost
	DefaultReleasePageURL = httpsProto + githubWebHost + "/" + DefaultRepoSlug + "/releases"
)

const (
	StatusIdle        = "idle"
	StatusChecking    = "checking"
	StatusUpToDate    = "up_to_date"
	StatusAvailable   = "available"
	StatusDownloading = "downloading"
	StatusVerifying   = "verifying"
	StatusBuilding    = "building"
	StatusReady       = "ready"
	StatusApplying    = "applying"
	StatusError       = "error"
)

const (
	InstallModeNone       = "none"
	InstallModeReleaseZip = "release_zip"
	InstallModeReleaseExe = "release_exe"
	InstallModeGitSource  = "git_source"
	InstallModeManualPage = "manual_page"
)

type Preferences struct {
	AutoCheckUpdates    bool   `json:"auto_check_updates"`
	AutoDownloadUpdates bool   `json:"auto_download_updates"`
	IncludePrerelease   bool   `json:"include_prerelease"`
	IgnoredVersion      string `json:"ignored_version"`
}

type State struct {
	CurrentVersion  string  `json:"current_version"`
	LatestVersion   string  `json:"latest_version"`
	HasUpdate       bool    `json:"has_update"`
	IsPrerelease    bool    `json:"is_prerelease"`
	IsIgnored       bool    `json:"is_ignored"`
	Status          string  `json:"status"`
	InstallMode     string  `json:"install_mode"`
	ReleaseName     string  `json:"release_name"`
	ReleaseNotes    string  `json:"release_notes"`
	ReleaseURL      string  `json:"release_url"`
	PublishedAt     string  `json:"published_at"`
	AssetName       string  `json:"asset_name"`
	AssetURL        string  `json:"asset_url"`
	AssetSize         int64   `json:"asset_size"`
	SHA256AssetURL    string  `json:"sha256_asset_url,omitempty"`
	SignatureAssetURL string  `json:"signature_asset_url,omitempty"`
	SHA256Expected    string  `json:"sha256_expected"`
	SHA256Verified    bool    `json:"sha256_verified"`
	SignatureVerified bool    `json:"signature_verified"`
	DownloadedBytes   int64   `json:"downloaded_bytes"`
	TotalBytes      int64   `json:"total_bytes"`
	ProgressPct     float64 `json:"progress_pct"`
	SpeedBps        int64   `json:"speed_bps"`
	DownloadedPath  string  `json:"downloaded_path"`
	StagedDir       string  `json:"staged_dir"`
	LastCheckedAt   string  `json:"last_checked_at"`
	StatusMessage   string  `json:"status_message"`
	Error           string  `json:"error"`
	IsGitRepo       bool    `json:"is_git_repo"`
	GitBranch       string  `json:"git_branch"`
	GitDirty        bool    `json:"git_dirty"`
	RepoSlug        string  `json:"repo_slug"`
}

type githubAsset struct {
	Name               string `json:"name"`
	BrowserDownloadURL string `json:"browser_download_url"`
	Size               int64  `json:"size"`
}

type githubRelease struct {
	TagName     string        `json:"tag_name"`
	Name        string        `json:"name"`
	Body        string        `json:"body"`
	HTMLURL     string        `json:"html_url"`
	Draft       bool          `json:"draft"`
	Prerelease  bool          `json:"prerelease"`
	PublishedAt string        `json:"published_at"`
	Assets      []githubAsset `json:"assets"`
}

type githubTag struct {
	Name string `json:"name"`
}

type cachedHTTPBody struct {
	etag string
	body []byte
}

type atomFeed struct {
	Entries []atomEntry `xml:"entry"`
}

type atomEntry struct {
	ID      string   `xml:"id"`
	Title   string   `xml:"title"`
	Updated string   `xml:"updated"`
	Link    atomLink `xml:"link"`
	Content string   `xml:"content"`
}

type atomLink struct {
	Href string `xml:"href,attr"`
}

type Manager struct {
	mu                  sync.Mutex
	repoRoot            string
	cacheDir            string
	repoSlug            string
	apiBaseURL          string
	webBaseURL          string
	releasePublicKeyHex string
	httpClient          *http.Client
	etagCache           map[string]cachedHTTPBody
	prefs               Preferences
	state               State
	onChange            func(State)
	dlCancel            context.CancelFunc
	checkRunning        bool
	dlRunning           bool
}

var (
	pyProjectVerRe   = regexp.MustCompile(`(?m)^\s*version\s*=\s*"([^"]+)"`)
	semverRe         = regexp.MustCompile(`^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$`)
	sha256HexRe      = regexp.MustCompile(`^[a-fA-F0-9]{64}$`)
	releaseHrefRe    = regexp.MustCompile(`href="([^"]+/releases/download/[^"]+)"`)
	htmlTagStripRe   = regexp.MustCompile(`<[^>]+>`)
)

func NewManager(repoRoot, cacheDir string, prefs Preferences, onChange func(State)) *Manager {
	curVer := DetectCurrentVersion(repoRoot)
	m := &Manager{
		repoRoot:   filepath.Clean(strings.TrimSpace(repoRoot)),
		cacheDir:   filepath.Clean(strings.TrimSpace(cacheDir)),
		repoSlug:   DefaultRepoSlug,
		apiBaseURL: DefaultAPIBaseURL,
		webBaseURL: DefaultWebBaseURL,
		httpClient: &http.Client{Timeout: 20 * time.Second},
		etagCache:  map[string]cachedHTTPBody{},
		prefs:      prefs,
		onChange:   onChange,
		state: State{
			CurrentVersion: curVer,
			Status:         StatusIdle,
			InstallMode:    InstallModeNone,
			ReleaseURL:     DefaultReleasePageURL,
			RepoSlug:       DefaultRepoSlug,
		},
	}
	m.refreshGitInfoLocked()
	return m
}

// DetectCurrentVersion reads the canonical version from server/pyproject.toml with fallback.
func DetectCurrentVersion(repoRoot string) string {
	if strings.TrimSpace(repoRoot) != "" {
		raw, err := os.ReadFile(filepath.Join(repoRoot, "server", "pyproject.toml"))
		if err == nil {
			if m := pyProjectVerRe.FindStringSubmatch(string(raw)); len(m) >= 2 {
				v := NormalizeVersion(m[1])
				if v != "" {
					return v
				}
			}
		}
	}
	return FallbackVersion
}

func NormalizeVersion(v string) string {
	s := strings.TrimSpace(v)
	s = strings.TrimPrefix(strings.TrimPrefix(s, "v"), "V")
	return s
}

type parsedSemver struct {
	major int
	minor int
	patch int
	pre   string
	valid bool
}

func parseSemver(v string) parsedSemver {
	m := semverRe.FindStringSubmatch(strings.TrimSpace(v))
	if len(m) == 0 {
		return parsedSemver{}
	}
	maj, _ := strconv.Atoi(m[1])
	min, _ := strconv.Atoi(m[2])
	pat, _ := strconv.Atoi(m[3])
	return parsedSemver{
		major: maj,
		minor: min,
		patch: pat,
		pre:   strings.TrimSpace(m[4]),
		valid: true,
	}
}

// CompareVersions compares two semver strings. Returns -1 if a < b, 0 if equal, 1 if a > b.
func CompareVersions(a, b string) int {
	pa := parseSemver(a)
	pb := parseSemver(b)
	if !pa.valid || !pb.valid {
		na := NormalizeVersion(a)
		nb := NormalizeVersion(b)
		if na < nb {
			return -1
		}
		if na > nb {
			return 1
		}
		return 0
	}
	if pa.major != pb.major {
		if pa.major < pb.major {
			return -1
		}
		return 1
	}
	if pa.minor != pb.minor {
		if pa.minor < pb.minor {
			return -1
		}
		return 1
	}
	if pa.patch != pb.patch {
		if pa.patch < pb.patch {
			return -1
		}
		return 1
	}
	if pa.pre == "" && pb.pre == "" {
		return 0
	}
	if pa.pre == "" {
		return 1
	}
	if pb.pre == "" {
		return -1
	}
	aParts := strings.Split(pa.pre, ".")
	bParts := strings.Split(pb.pre, ".")
	n := len(aParts)
	if len(bParts) > n {
		n = len(bParts)
	}
	for i := 0; i < n; i++ {
		if i >= len(aParts) {
			return -1
		}
		if i >= len(bParts) {
			return 1
		}
		ai, aErr := strconv.Atoi(aParts[i])
		bi, bErr := strconv.Atoi(bParts[i])
		if aErr == nil && bErr == nil {
			if ai < bi {
				return -1
			}
			if ai > bi {
				return 1
			}
			continue
		}
		if aParts[i] < bParts[i] {
			return -1
		}
		if aParts[i] > bParts[i] {
			return 1
		}
	}
	return 0
}

func (m *Manager) GetState() State {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.state
}

func (m *Manager) GetPreferences() Preferences {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.prefs
}

func (m *Manager) SetPreferences(prefs Preferences) State {
	m.mu.Lock()
	prefs.IgnoredVersion = NormalizeVersion(prefs.IgnoredVersion)
	m.prefs = prefs
	if m.state.LatestVersion != "" {
		m.state.IsIgnored = prefs.IgnoredVersion != "" &&
			CompareVersions(m.state.LatestVersion, prefs.IgnoredVersion) == 0
	}
	st := m.state
	cb := m.onChange
	m.mu.Unlock()
	if cb != nil {
		cb(st)
	}
	return st
}

func (m *Manager) emitLocked() {
	st := m.state
	cb := m.onChange
	if cb != nil {
		go cb(st)
	}
}

func (m *Manager) refreshGitInfoLocked() {
	if m.repoRoot == "" {
		return
	}
	if _, err := os.Stat(filepath.Join(m.repoRoot, ".git")); err != nil {
		m.state.IsGitRepo = false
		m.state.GitBranch = ""
		m.state.GitDirty = false
		return
	}
	m.state.IsGitRepo = true
	if out, err := runHiddenCmd(m.repoRoot, 4*time.Second, "git", "rev-parse", "--abbrev-ref", "HEAD"); err == nil {
		m.state.GitBranch = strings.TrimSpace(out)
	}
	if out, err := runHiddenCmd(m.repoRoot, 4*time.Second, "git", "status", "--porcelain"); err == nil {
		m.state.GitDirty = strings.TrimSpace(out) != ""
	}
}

// StartBackgroundLoop performs an initial delayed check and periodic background checks.
func (m *Manager) StartBackgroundLoop(ctx context.Context) {
	go func() {
		select {
		case <-ctx.Done():
			return
		case <-time.After(8 * time.Second):
		}

		m.runAutoCycle(ctx)

		ticker := time.NewTicker(BackgroundCheckEvery)
		defer ticker.Stop()
		for {
			select {
			case <-ctx.Done():
				return
			case <-ticker.C:
				m.runAutoCycle(ctx)
			}
		}
	}()
}

func (m *Manager) runAutoCycle(ctx context.Context) {
	prefs := m.GetPreferences()
	if !prefs.AutoCheckUpdates {
		return
	}
	checkCtx, cancel := context.WithTimeout(ctx, 20*time.Second)
	st := m.Check(checkCtx, false)
	cancel()

	if prefs.AutoDownloadUpdates &&
		st.HasUpdate &&
		!st.IsIgnored &&
		st.Status == StatusAvailable &&
		(st.InstallMode == InstallModeReleaseZip || st.InstallMode == InstallModeReleaseExe) {
		dlCtx, dlCancel := context.WithTimeout(ctx, 10*time.Minute)
		defer dlCancel()
		_, _ = m.Download(dlCtx)
	}
}

// Check queries GitHub Releases (falling back to Tags) and updates internal state.
func (m *Manager) Check(ctx context.Context, manual bool) State {
	m.mu.Lock()
	if m.checkRunning || m.dlRunning {
		st := m.state
		m.mu.Unlock()
		return st
	}
	m.checkRunning = true
	includePre := m.prefs.IncludePrerelease
	ignoredVer := NormalizeVersion(m.prefs.IgnoredVersion)
	curVer := DetectCurrentVersion(m.repoRoot)
	prevReadyVer := ""
	prevReadyPath := ""
	prevReadyStage := ""
	prevReadyVerified := false
	prevReadySigVerified := false
	if m.state.Status == StatusReady {
		prevReadyVer = m.state.LatestVersion
		prevReadyPath = m.state.DownloadedPath
		prevReadyStage = m.state.StagedDir
		prevReadyVerified = m.state.SHA256Verified
		prevReadySigVerified = m.state.SignatureVerified
	}
	m.state.CurrentVersion = curVer
	m.state.Status = StatusChecking
	m.state.Error = ""
	m.state.StatusMessage = "正在检查最新版本..."
	m.refreshGitInfoLocked()
	m.emitLocked()
	apiBase := strings.TrimRight(m.apiBaseURL, "/")
	webBase := strings.TrimRight(m.webBaseURL, "/")
	slug := m.repoSlug
	isGitRepo := m.state.IsGitRepo
	m.mu.Unlock()

	defer func() {
		m.mu.Lock()
		m.checkRunning = false
		m.mu.Unlock()
	}()

	rel, err := m.fetchLatestRelease(ctx, apiBase, webBase, slug, includePre)
	nowStr := time.Now().Format(time.RFC3339)

	m.mu.Lock()
	defer m.mu.Unlock()
	m.state.LastCheckedAt = nowStr
	m.refreshGitInfoLocked()

	if err != nil {
		m.state.Status = StatusError
		m.state.Error = err.Error()
		m.state.StatusMessage = "检查更新失败"
		m.emitLocked()
		return m.state
	}

	latestVer := NormalizeVersion(rel.TagName)
	hasUpdate := latestVer != "" && CompareVersions(curVer, latestVer) < 0
	isIgnored := hasUpdate && ignoredVer != "" && CompareVersions(latestVer, ignoredVer) == 0

	primaryAsset, shaAsset, sigAsset := selectReleaseAsset(rel.Assets)
	installMode := InstallModeNone
	if hasUpdate {
		if primaryAsset != nil {
			if strings.HasSuffix(strings.ToLower(primaryAsset.Name), ".zip") {
				installMode = InstallModeReleaseZip
			} else {
				installMode = InstallModeReleaseExe
			}
		} else if isGitRepo {
			installMode = InstallModeGitSource
		} else {
			installMode = InstallModeManualPage
		}
	}

	m.state.LatestVersion = latestVer
	m.state.HasUpdate = hasUpdate
	m.state.IsPrerelease = rel.Prerelease
	m.state.IsIgnored = isIgnored
	m.state.InstallMode = installMode
	m.state.ReleaseName = strings.TrimSpace(rel.Name)
	if m.state.ReleaseName == "" && latestVer != "" {
		m.state.ReleaseName = "v" + latestVer
	}
	m.state.ReleaseNotes = strings.TrimSpace(rel.Body)
	if strings.TrimSpace(rel.HTMLURL) != "" {
		m.state.ReleaseURL = strings.TrimSpace(rel.HTMLURL)
	} else {
		m.state.ReleaseURL = fmt.Sprintf("%s%s/%s/releases", httpsProto, githubWebHost, slug)
	}
	m.state.PublishedAt = strings.TrimSpace(rel.PublishedAt)
	m.state.Error = ""

	if primaryAsset != nil {
		m.state.AssetName = primaryAsset.Name
		m.state.AssetURL = primaryAsset.BrowserDownloadURL
		m.state.AssetSize = primaryAsset.Size
	} else {
		m.state.AssetName = ""
		m.state.AssetURL = ""
		m.state.AssetSize = 0
	}
	if shaAsset != nil {
		m.state.SHA256AssetURL = shaAsset.BrowserDownloadURL
	} else {
		m.state.SHA256AssetURL = ""
	}
	if sigAsset != nil {
		m.state.SignatureAssetURL = sigAsset.BrowserDownloadURL
	} else {
		m.state.SignatureAssetURL = ""
	}

	if !hasUpdate {
		m.state.Status = StatusUpToDate
		if latestVer != "" {
			m.state.StatusMessage = fmt.Sprintf("当前 v%s 已是最新版本（远端最新 v%s）", curVer, latestVer)
		} else {
			m.state.StatusMessage = fmt.Sprintf("当前 v%s 已是最新版本", curVer)
		}
		m.state.DownloadedBytes = 0
		m.state.TotalBytes = 0
		m.state.ProgressPct = 0
		m.state.SpeedBps = 0
		m.state.DownloadedPath = ""
		m.state.StagedDir = ""
		m.state.SHA256Verified = false
		m.state.SignatureVerified = false
	} else if prevReadyVer != "" && CompareVersions(prevReadyVer, latestVer) == 0 && prevReadyPath != "" {
		if _, statErr := os.Stat(prevReadyPath); statErr == nil {
			m.state.Status = StatusReady
			m.state.DownloadedPath = prevReadyPath
			m.state.StagedDir = prevReadyStage
			m.state.SHA256Verified = prevReadyVerified
			m.state.SignatureVerified = prevReadySigVerified
			m.state.ProgressPct = 100
			m.state.StatusMessage = fmt.Sprintf("v%s 更新已就绪，点击即可安装并重启", latestVer)
		} else {
			m.state.Status = StatusAvailable
			m.state.StatusMessage = fmt.Sprintf("发现新版本 v%s", latestVer)
		}
	} else {
		m.state.Status = StatusAvailable
		m.state.DownloadedBytes = 0
		m.state.TotalBytes = m.state.AssetSize
		m.state.ProgressPct = 0
		m.state.SpeedBps = 0
		m.state.DownloadedPath = ""
		m.state.StagedDir = ""
		m.state.SHA256Verified = false
		m.state.SignatureVerified = false
		if manual {
			m.state.StatusMessage = fmt.Sprintf("发现新版本 v%s", latestVer)
		} else {
			m.state.StatusMessage = fmt.Sprintf("后台检测到新版本 v%s", latestVer)
		}
	}

	m.emitLocked()
	return m.state
}

func isRateLimitStatus(status int, err error) bool {
	if status == http.StatusForbidden || status == http.StatusTooManyRequests {
		return true
	}
	if err != nil && strings.Contains(err.Error(), "频率受限") {
		return true
	}
	return false
}

func resolveOptionalGitHubToken() string {
	for _, key := range []string{"NEKOPILOT_GITHUB_TOKEN", "GITHUB_TOKEN", "GH_TOKEN"} {
		if v := strings.TrimSpace(os.Getenv(key)); v != "" {
			return v
		}
	}
	return ""
}

func (m *Manager) fetchLatestRelease(ctx context.Context, apiBase, webBase, slug string, includePrerelease bool) (githubRelease, error) {
	if includePrerelease {
		endpoint := fmt.Sprintf("%s/repos/%s/releases?per_page=10", apiBase, slug)
		var list []githubRelease
		status, err := m.getJSON(ctx, endpoint, &list)
		if err == nil {
			for _, rel := range list {
				if rel.Draft || strings.TrimSpace(rel.TagName) == "" {
					continue
				}
				return rel, nil
			}
			return m.fetchLatestFromTags(ctx, apiBase, webBase, slug)
		}
		if status == http.StatusNotFound {
			return m.fetchLatestFromTags(ctx, apiBase, webBase, slug)
		}
		if isRateLimitStatus(status, err) {
			if webRel, webErr := m.fetchLatestFromWeb(ctx, webBase, slug, true); webErr == nil {
				return webRel, nil
			}
		}
		return githubRelease{}, err
	}

	endpoint := fmt.Sprintf("%s/repos/%s/releases/latest", apiBase, slug)
	var rel githubRelease
	status, err := m.getJSON(ctx, endpoint, &rel)
	if err == nil && strings.TrimSpace(rel.TagName) != "" {
		return rel, nil
	}
	if status == http.StatusNotFound {
		return m.fetchLatestFromTags(ctx, apiBase, webBase, slug)
	}
	if isRateLimitStatus(status, err) {
		if webRel, webErr := m.fetchLatestFromWeb(ctx, webBase, slug, false); webErr == nil {
			return webRel, nil
		}
	}
	if err != nil {
		return githubRelease{}, err
	}
	return m.fetchLatestFromTags(ctx, apiBase, webBase, slug)
}

func (m *Manager) fetchLatestFromTags(ctx context.Context, apiBase, webBase, slug string) (githubRelease, error) {
	endpoint := fmt.Sprintf("%s/repos/%s/tags?per_page=20", apiBase, slug)
	var tags []githubTag
	status, err := m.getJSON(ctx, endpoint, &tags)
	if err != nil {
		if isRateLimitStatus(status, err) {
			if webRel, webErr := m.fetchLatestFromTagsAtom(ctx, webBase, slug); webErr == nil {
				return webRel, nil
			}
		}
		return githubRelease{}, err
	}
	best := ""
	for _, t := range tags {
		name := strings.TrimSpace(t.Name)
		if !parseSemver(name).valid {
			continue
		}
		if best == "" || CompareVersions(best, name) < 0 {
			best = name
		}
	}
	if best == "" {
		return githubRelease{
			TagName: "v" + m.state.CurrentVersion,
			Name:    "v" + m.state.CurrentVersion,
			HTMLURL: fmt.Sprintf("%s/%s/releases", webBase, slug),
		}, nil
	}
	ver := NormalizeVersion(best)
	return githubRelease{
		TagName: best,
		Name:    "v" + ver,
		Body:    "当前仓库尚未上传预编译 Release 安装包，可通过源码拉取构建或前往 GitHub 查看该版本。",
		HTMLURL: fmt.Sprintf("%s/%s/releases/tag/%s", webBase, slug, best),
	}, nil
}

// fetchLatestFromWeb bypasses GitHub REST API 60/hr unauthenticated rate limits using
// public GitHub Web endpoints (/releases/latest redirect, /releases/expanded_assets/<tag>, and Atom feeds).
func (m *Manager) fetchLatestFromWeb(ctx context.Context, webBase, slug string, includePrerelease bool) (githubRelease, error) {
	if strings.TrimSpace(webBase) == "" {
		return githubRelease{}, errors.New("未配置 Web 回退地址")
	}

	if includePrerelease {
		if rel, err := m.fetchLatestFromReleasesAtom(ctx, webBase, slug); err == nil && strings.TrimSpace(rel.TagName) != "" {
			if assets, aErr := m.fetchWebExpandedAssets(ctx, webBase, slug, rel.TagName); aErr == nil && len(assets) > 0 {
				rel.Assets = assets
			}
			return rel, nil
		}
		return m.fetchLatestFromTagsAtom(ctx, webBase, slug)
	}

	// Probe /releases/latest without following redirects to inspect Location -> /releases/tag/<tag>
	latestURL := fmt.Sprintf("%s/%s/releases/latest", webBase, slug)
	if err := validateDownloadURL(latestURL); err != nil {
		return githubRelease{}, err
	}
	noRedirectClient := &http.Client{
		Timeout: m.httpClient.Timeout,
		CheckRedirect: func(req *http.Request, via []*http.Request) error {
			return http.ErrUseLastResponse
		},
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, latestURL, nil)
	if err != nil {
		return githubRelease{}, err
	}
	req.Header.Set("User-Agent", "NekoPilot-Updater/"+m.state.CurrentVersion)
	resp, err := noRedirectClient.Do(req)
	if err != nil {
		return githubRelease{}, err
	}
	resp.Body.Close()

	loc := strings.TrimSpace(resp.Header.Get("Location"))
	if loc != "" {
		if idx := strings.Index(loc, "/releases/tag/"); idx >= 0 {
			tag := strings.TrimSpace(loc[idx+len("/releases/tag/"):])
			if q := strings.IndexAny(tag, "?#/"); q >= 0 {
				tag = tag[:q]
			}
			if decoded, decErr := url.PathUnescape(tag); decErr == nil {
				tag = decoded
			}
			if tag != "" {
				ver := NormalizeVersion(tag)
				rel := githubRelease{
					TagName: tag,
					Name:    "v" + ver,
					HTMLURL: fmt.Sprintf("%s/%s/releases/tag/%s", webBase, slug, tag),
				}
				if assets, aErr := m.fetchWebExpandedAssets(ctx, webBase, slug, tag); aErr == nil && len(assets) > 0 {
					rel.Assets = assets
				}
				if atomRel, atomErr := m.fetchLatestFromReleasesAtom(ctx, webBase, slug); atomErr == nil && strings.EqualFold(atomRel.TagName, tag) {
					if atomRel.Name != "" {
						rel.Name = atomRel.Name
					}
					if atomRel.Body != "" {
						rel.Body = atomRel.Body
					}
					if atomRel.PublishedAt != "" {
						rel.PublishedAt = atomRel.PublishedAt
					}
				}
				return rel, nil
			}
		}
	}

	// No formal release published yet (or redirected to /releases): fall back to tags.atom
	return m.fetchLatestFromTagsAtom(ctx, webBase, slug)
}

func (m *Manager) fetchWebExpandedAssets(ctx context.Context, webBase, slug, tag string) ([]githubAsset, error) {
	endpoint := fmt.Sprintf("%s/%s/releases/expanded_assets/%s", webBase, slug, url.PathEscape(tag))
	if err := validateDownloadURL(endpoint); err != nil {
		return nil, err
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, endpoint, nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("User-Agent", "NekoPilot-Updater/"+m.state.CurrentVersion)
	resp, err := m.httpClient.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return nil, fmt.Errorf("HTTP %d", resp.StatusCode)
	}
	raw, err := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if err != nil {
		return nil, err
	}

	matches := releaseHrefRe.FindAllStringSubmatch(string(raw), -1)
	seen := map[string]bool{}
	var assets []githubAsset
	for _, m := range matches {
		if len(m) < 2 {
			continue
		}
		href := strings.TrimSpace(html.UnescapeString(m[1]))
		fullURL := href
		if strings.HasPrefix(href, "/") {
			fullURL = webBase + href
		}
		if seen[fullURL] {
			continue
		}
		seen[fullURL] = true
		u, err := url.Parse(fullURL)
		if err != nil {
			continue
		}
		name := filepath.Base(u.Path)
		if name == "" || name == "." || name == "/" {
			continue
		}
		assets = append(assets, githubAsset{
			Name:               name,
			BrowserDownloadURL: fullURL,
		})
	}
	return assets, nil
}

func (m *Manager) fetchLatestFromReleasesAtom(ctx context.Context, webBase, slug string) (githubRelease, error) {
	endpoint := fmt.Sprintf("%s/%s/releases.atom", webBase, slug)
	feed, err := m.getAtomFeed(ctx, endpoint)
	if err != nil {
		return githubRelease{}, err
	}
	for _, e := range feed.Entries {
		tag := extractTagFromAtomEntry(e)
		if tag == "" || !parseSemver(tag).valid {
			continue
		}
		body := strings.TrimSpace(html.UnescapeString(htmlTagStripRe.ReplaceAllString(e.Content, " ")))
		if len(body) > 1200 {
			body = body[:1200] + "..."
		}
		htmlURL := strings.TrimSpace(e.Link.Href)
		if htmlURL == "" {
			htmlURL = fmt.Sprintf("%s/%s/releases/tag/%s", webBase, slug, tag)
		}
		return githubRelease{
			TagName:     tag,
			Name:        strings.TrimSpace(e.Title),
			Body:        body,
			HTMLURL:     htmlURL,
			PublishedAt: strings.TrimSpace(e.Updated),
			Prerelease:  parseSemver(tag).pre != "",
		}, nil
	}
	return githubRelease{}, errors.New("未在 releases.atom 中找到有效版本")
}

func (m *Manager) fetchLatestFromTagsAtom(ctx context.Context, webBase, slug string) (githubRelease, error) {
	endpoint := fmt.Sprintf("%s/%s/tags.atom", webBase, slug)
	feed, err := m.getAtomFeed(ctx, endpoint)
	if err != nil {
		return githubRelease{}, err
	}
	best := ""
	bestUpdated := ""
	for _, e := range feed.Entries {
		tag := extractTagFromAtomEntry(e)
		if tag == "" || !parseSemver(tag).valid {
			continue
		}
		if best == "" || CompareVersions(best, tag) < 0 {
			best = tag
			bestUpdated = strings.TrimSpace(e.Updated)
		}
	}
	if best == "" {
		return githubRelease{
			TagName: "v" + m.state.CurrentVersion,
			Name:    "v" + m.state.CurrentVersion,
			HTMLURL: fmt.Sprintf("%s/%s/releases", webBase, slug),
		}, nil
	}
	ver := NormalizeVersion(best)
	return githubRelease{
		TagName:     best,
		Name:        "v" + ver,
		Body:        "当前仓库尚未上传预编译 Release 安装包，可通过源码拉取构建或前往 GitHub 查看该版本。",
		HTMLURL:     fmt.Sprintf("%s/%s/releases/tag/%s", webBase, slug, best),
		PublishedAt: bestUpdated,
	}, nil
}

func (m *Manager) getAtomFeed(ctx context.Context, endpoint string) (atomFeed, error) {
	if err := validateDownloadURL(endpoint); err != nil {
		return atomFeed{}, err
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, endpoint, nil)
	if err != nil {
		return atomFeed{}, err
	}
	req.Header.Set("Accept", "application/atom+xml, application/xml, text/xml")
	req.Header.Set("User-Agent", "NekoPilot-Updater/"+m.state.CurrentVersion)
	resp, err := m.httpClient.Do(req)
	if err != nil {
		return atomFeed{}, err
	}
	defer resp.Body.Close()
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return atomFeed{}, fmt.Errorf("Atom feed 返回 HTTP %d", resp.StatusCode)
	}
	var feed atomFeed
	if err := xml.NewDecoder(io.LimitReader(resp.Body, 2<<20)).Decode(&feed); err != nil {
		return atomFeed{}, err
	}
	return feed, nil
}

func extractTagFromAtomEntry(e atomEntry) string {
	href := strings.TrimSpace(e.Link.Href)
	if idx := strings.Index(href, "/releases/tag/"); idx >= 0 {
		tag := href[idx+len("/releases/tag/"):]
		if q := strings.IndexAny(tag, "?#/"); q >= 0 {
			tag = tag[:q]
		}
		if decoded, err := url.PathUnescape(tag); err == nil && decoded != "" {
			return strings.TrimSpace(decoded)
		}
		if tag != "" {
			return strings.TrimSpace(tag)
		}
	}
	if parts := strings.Split(strings.TrimSpace(e.ID), "/"); len(parts) > 0 {
		cand := strings.TrimSpace(parts[len(parts)-1])
		if parseSemver(cand).valid {
			return cand
		}
	}
	title := strings.TrimSpace(e.Title)
	if parseSemver(title).valid {
		return title
	}
	return ""
}

func (m *Manager) getJSON(ctx context.Context, endpoint string, out any) (int, error) {
	if err := validateDownloadURL(endpoint); err != nil {
		return 0, err
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, endpoint, nil)
	if err != nil {
		return 0, err
	}
	req.Header.Set("Accept", "application/vnd.github+json")
	req.Header.Set("User-Agent", "NekoPilot-Updater/"+m.state.CurrentVersion)
	if tok := resolveOptionalGitHubToken(); tok != "" {
		req.Header.Set("Authorization", "Bearer "+tok)
	}

	m.mu.Lock()
	cached, hasCached := m.etagCache[endpoint]
	m.mu.Unlock()
	if hasCached && cached.etag != "" {
		req.Header.Set("If-None-Match", cached.etag)
	}

	resp, err := m.httpClient.Do(req)
	if err != nil {
		return 0, fmt.Errorf("网络请求失败: %w", err)
	}
	defer resp.Body.Close()

	if resp.StatusCode == http.StatusNotModified && hasCached && len(cached.body) > 0 {
		if err := json.Unmarshal(cached.body, out); err != nil {
			return resp.StatusCode, fmt.Errorf("解析缓存更新响应失败: %w", err)
		}
		return http.StatusOK, nil
	}

	if (resp.StatusCode == http.StatusForbidden && resp.Header.Get("X-RateLimit-Remaining") == "0") ||
		resp.StatusCode == http.StatusTooManyRequests {
		return resp.StatusCode, errors.New("GitHub API 请求频率受限，请稍后再试")
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return resp.StatusCode, fmt.Errorf("更新服务器返回 HTTP %d", resp.StatusCode)
	}
	rawBody, err := io.ReadAll(io.LimitReader(resp.Body, 2<<20))
	if err != nil {
		return resp.StatusCode, fmt.Errorf("读取更新响应失败: %w", err)
	}
	if err := json.Unmarshal(rawBody, out); err != nil {
		return resp.StatusCode, fmt.Errorf("解析更新响应失败: %w", err)
	}
	if etag := strings.TrimSpace(resp.Header.Get("ETag")); etag != "" {
		m.mu.Lock()
		if m.etagCache == nil {
			m.etagCache = map[string]cachedHTTPBody{}
		}
		m.etagCache[endpoint] = cachedHTTPBody{etag: etag, body: rawBody}
		m.mu.Unlock()
	}
	return resp.StatusCode, nil
}

func selectReleaseAsset(assets []githubAsset) (*githubAsset, *githubAsset, *githubAsset) {
	var bestZip *githubAsset
	var bestExe *githubAsset
	var shaAsset *githubAsset
	var sigAsset *githubAsset

	for i := range assets {
		a := &assets[i]
		low := strings.ToLower(strings.TrimSpace(a.Name))
		if low == "" || strings.TrimSpace(a.BrowserDownloadURL) == "" {
			continue
		}
		if strings.HasSuffix(low, ".sig") {
			if strings.Contains(low, "sha256") || strings.Contains(low, "sums") {
				if sigAsset == nil || strings.Contains(low, "sums") {
					sigAsset = a
				}
			}
			continue
		}
		if strings.Contains(low, "sha256") || strings.HasSuffix(low, ".sha256") || strings.HasSuffix(low, ".sha256sum") {
			if shaAsset == nil || strings.Contains(low, "sums") {
				shaAsset = a
			}
			continue
		}
		if strings.HasSuffix(low, ".zip") {
			isWin := strings.Contains(low, "win") || strings.Contains(low, "amd64") || strings.Contains(low, "x64") || strings.Contains(low, "nekopilot")
			isPortable := strings.Contains(low, "portable")
			if bestZip == nil {
				bestZip = a
			} else {
				bestLow := strings.ToLower(bestZip.Name)
				bestIsPortable := strings.Contains(bestLow, "portable")
				// Prefer lightweight standard zip over portable zip for in-place incremental updates
				if (bestIsPortable && !isPortable && isWin) || (isWin && !strings.Contains(bestLow, "win") && !isPortable) {
					bestZip = a
				}
			}
		} else if strings.HasSuffix(low, ".exe") && strings.Contains(low, "nekopilot") {
			if bestExe == nil {
				bestExe = a
			}
		}
	}

	var primary *githubAsset
	if bestZip != nil {
		primary = bestZip
	} else if bestExe != nil {
		primary = bestExe
	}

	if primary != nil {
		wantExact := strings.ToLower(primary.Name) + ".sha256"
		for i := range assets {
			if strings.ToLower(assets[i].Name) == wantExact {
				shaAsset = &assets[i]
				break
			}
		}
	}
	if shaAsset != nil {
		wantExactSig := strings.ToLower(shaAsset.Name) + ".sig"
		for i := range assets {
			if strings.ToLower(assets[i].Name) == wantExactSig {
				sigAsset = &assets[i]
				break
			}
		}
	}
	return primary, shaAsset, sigAsset
}

func validateDownloadURL(raw string) error {
	u, err := url.Parse(strings.TrimSpace(raw))
	if err != nil || u.Host == "" {
		return errors.New("无效的更新下载地址")
	}
	scheme := strings.ToLower(u.Scheme)
	host := strings.ToLower(u.Hostname())
	if scheme == "https" {
		return nil
	}
	if scheme == "http" && (host == "127.0.0.1" || host == "localhost" || host == "::1") {
		return nil
	}
	return fmt.Errorf("拒绝使用不安全的更新协议: %s", u.Scheme)
}

// Download fetches the release asset (with SHA256 verification & ZIP staging) or runs git source pull + rebuild.
func (m *Manager) Download(parentCtx context.Context) (State, error) {
	m.mu.Lock()
	if m.dlRunning {
		st := m.state
		m.mu.Unlock()
		return st, nil
	}
	if !m.state.HasUpdate {
		st := m.state
		m.mu.Unlock()
		return st, errors.New("当前没有可安装的更新")
	}
	mode := m.state.InstallMode
	if mode == InstallModeManualPage || mode == InstallModeNone {
		st := m.state
		m.mu.Unlock()
		return st, errors.New("当前版本无自动更新包，请前往 Release 页面手动下载")
	}

	dlCtx, cancel := context.WithCancel(parentCtx)
	m.dlCancel = cancel
	m.dlRunning = true
	m.state.Error = ""
	m.mu.Unlock()

	defer func() {
		cancel()
		m.mu.Lock()
		m.dlRunning = false
		m.dlCancel = nil
		m.mu.Unlock()
	}()

	if mode == InstallModeGitSource {
		return m.downloadAndBuildFromGit(dlCtx)
	}
	return m.downloadReleaseAsset(dlCtx)
}

func (m *Manager) CancelDownload() State {
	m.mu.Lock()
	cancel := m.dlCancel
	if cancel != nil {
		cancel()
	}
	st := m.state
	m.mu.Unlock()
	return st
}

func (m *Manager) downloadReleaseAsset(ctx context.Context) (State, error) {
	m.mu.Lock()
	assetURL := m.state.AssetURL
	assetName := filepath.Base(strings.TrimSpace(m.state.AssetName))
	shaURL := m.state.SHA256AssetURL
	sigURL := m.state.SignatureAssetURL
	ver := m.state.LatestVersion
	mode := m.state.InstallMode
	expectedSize := m.state.AssetSize
	m.state.Status = StatusDownloading
	m.state.DownloadedBytes = 0
	m.state.TotalBytes = expectedSize
	m.state.ProgressPct = 0
	m.state.SpeedBps = 0
	m.state.SHA256Verified = false
	m.state.SignatureVerified = false
	m.state.SHA256Expected = ""
	m.state.StatusMessage = fmt.Sprintf("正在下载 %s...", assetName)
	m.emitLocked()
	m.mu.Unlock()

	if err := validateDownloadURL(assetURL); err != nil {
		return m.failState(err)
	}
	if strings.TrimSpace(shaURL) == "" {
		return m.failState(errors.New("该版本缺少 SHA256 校验文件（如 SHA256SUMS.txt），为防止更新包被篡改已拒绝自动下载；请等待校验文件发布或前往发布页手动核验"))
	}
	if err := validateDownloadURL(shaURL); err != nil {
		return m.failState(fmt.Errorf("SHA256 校验文件地址不合法: %w", err))
	}
	releasePubKey, pubErr := m.resolveReleasePublicKey()
	if pubErr != nil {
		return m.failState(fmt.Errorf("内置发布公钥配置异常: %w", pubErr))
	}
	if len(releasePubKey) > 0 {
		if strings.TrimSpace(sigURL) == "" {
			return m.failState(errors.New("该版本缺少 Ed25519 数字签名文件（SHA256SUMS.txt.sig），已拒绝未经签名的更新"))
		}
		if err := validateDownloadURL(sigURL); err != nil {
			return m.failState(fmt.Errorf("签名文件地址不合法: %w", err))
		}
	}

	updatesDir := filepath.Join(m.cacheDir, "updates", "v"+ver)
	if err := os.MkdirAll(updatesDir, 0o755); err != nil {
		return m.failState(fmt.Errorf("创建更新缓存目录失败: %w", err))
	}
	targetPath := filepath.Join(updatesDir, assetName)
	partPath := targetPath + ".part"
	_ = os.Remove(partPath)

	dlClient := &http.Client{Timeout: 0}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, assetURL, nil)
	if err != nil {
		return m.failState(err)
	}
	req.Header.Set("User-Agent", "NekoPilot-Updater/"+m.state.CurrentVersion)

	resp, err := dlClient.Do(req)
	if err != nil {
		if errors.Is(err, context.Canceled) {
			return m.resetToAvailable("已取消下载")
		}
		return m.failState(fmt.Errorf("下载更新失败: %w", err))
	}
	defer resp.Body.Close()

	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return m.failState(fmt.Errorf("下载更新返回 HTTP %d", resp.StatusCode))
	}

	totalBytes := resp.ContentLength
	if totalBytes <= 0 {
		totalBytes = expectedSize
	}

	outFile, err := os.Create(partPath)
	if err != nil {
		return m.failState(fmt.Errorf("创建临时更新文件失败: %w", err))
	}

	hasher := sha256.New()
	buf := make([]byte, 64*1024)
	var downloaded int64
	started := time.Now()
	lastEmit := time.Now()

	for {
		n, readErr := resp.Body.Read(buf)
		if n > 0 {
			if _, wErr := outFile.Write(buf[:n]); wErr != nil {
				outFile.Close()
				_ = os.Remove(partPath)
				return m.failState(fmt.Errorf("写入更新文件失败: %w", wErr))
			}
			_, _ = hasher.Write(buf[:n])
			downloaded += int64(n)

			if time.Since(lastEmit) >= 150*time.Millisecond {
				elapsed := time.Since(started).Seconds()
				var speed int64
				if elapsed > 0.05 {
					speed = int64(float64(downloaded) / elapsed)
				}
				pct := 0.0
				if totalBytes > 0 {
					pct = float64(downloaded) * 100.0 / float64(totalBytes)
					if pct > 99.5 {
						pct = 99.5
					}
				}
				m.mu.Lock()
				m.state.DownloadedBytes = downloaded
				m.state.TotalBytes = totalBytes
				m.state.ProgressPct = pct
				m.state.SpeedBps = speed
				m.state.StatusMessage = fmt.Sprintf("正在下载 %s (%.1f%%)", assetName, pct)
				m.emitLocked()
				m.mu.Unlock()
				lastEmit = time.Now()
			}
		}
		if readErr != nil {
			if errors.Is(readErr, io.EOF) {
				break
			}
			outFile.Close()
			_ = os.Remove(partPath)
			if errors.Is(readErr, context.Canceled) || ctx.Err() != nil {
				return m.resetToAvailable("已取消下载")
			}
			return m.failState(fmt.Errorf("下载中断: %w", readErr))
		}
	}
	if err := outFile.Close(); err != nil {
		_ = os.Remove(partPath)
		return m.failState(err)
	}

	actualHash := hex.EncodeToString(hasher.Sum(nil))
	if err := os.Rename(partPath, targetPath); err != nil {
		_ = os.Remove(partPath)
		return m.failState(fmt.Errorf("保存更新文件失败: %w", err))
	}

	m.mu.Lock()
	m.state.Status = StatusVerifying
	m.state.DownloadedBytes = downloaded
	m.state.TotalBytes = maxInt64(totalBytes, downloaded)
	m.state.ProgressPct = 99.6
	m.state.StatusMessage = "正在校验更新包完整性..."
	m.emitLocked()
	m.mu.Unlock()

	shaBody, shaFetchErr := m.fetchSmallAssetBytes(ctx, shaURL, 256*1024)
	if shaFetchErr != nil {
		_ = os.Remove(targetPath)
		return m.failState(fmt.Errorf("获取 SHA256 校验文件失败: %w", shaFetchErr))
	}

	sigVerified := false
	if len(releasePubKey) > 0 {
		sigRaw, sigFetchErr := m.fetchSmallAssetBytes(ctx, sigURL, 16*1024)
		if sigFetchErr != nil {
			_ = os.Remove(targetPath)
			return m.failState(fmt.Errorf("获取 Ed25519 签名文件失败: %w", sigFetchErr))
		}
		if err := verifyEd25519Signature(releasePubKey, shaBody, string(sigRaw)); err != nil {
			_ = os.Remove(targetPath)
			return m.failState(fmt.Errorf("更新包 Ed25519 数字签名验签失败（已自动丢弃）: %w", err))
		}
		sigVerified = true
	}

	expectedHash, parseErr := parseSHA256ForAsset(string(shaBody), assetName)
	if parseErr != nil {
		_ = os.Remove(targetPath)
		return m.failState(fmt.Errorf("解析 SHA256 校验文件失败: %w", parseErr))
	}
	if !strings.EqualFold(actualHash, expectedHash) {
		_ = os.Remove(targetPath)
		return m.failState(fmt.Errorf("更新包 SHA256 校验失败（期望 %s，实际 %s），已自动丢弃", expectedHash[:12], actualHash[:12]))
	}
	verified := true

	stagedDir := ""
	if mode == InstallModeReleaseZip {
		stage := filepath.Join(m.cacheDir, "updates", "staging", "v"+ver)
		_ = os.RemoveAll(stage)
		if err := safeExtractZip(targetPath, stage); err != nil {
			_ = os.RemoveAll(stage)
			return m.failState(fmt.Errorf("解压更新包失败: %w", err))
		}
		stagedDir = unwrapSingleRootDir(stage)
	}

	m.mu.Lock()
	m.state.Status = StatusReady
	m.state.DownloadedBytes = downloaded
	m.state.TotalBytes = maxInt64(totalBytes, downloaded)
	m.state.ProgressPct = 100
	m.state.SpeedBps = 0
	m.state.DownloadedPath = targetPath
	m.state.StagedDir = stagedDir
	m.state.SHA256Expected = expectedHash
	m.state.SHA256Verified = verified
	m.state.SignatureVerified = sigVerified
	if sigVerified {
		m.state.StatusMessage = fmt.Sprintf("v%s 已通过 Ed25519 签名与 SHA256 校验，点击「立即安装并重启」完成升级", ver)
	} else {
		m.state.StatusMessage = fmt.Sprintf("v%s 已下载并通过 SHA256 校验，点击「立即安装并重启」完成升级", ver)
	}
	m.emitLocked()
	st := m.state
	m.mu.Unlock()
	return st, nil
}

func (m *Manager) downloadAndBuildFromGit(ctx context.Context) (State, error) {
	m.mu.Lock()
	m.refreshGitInfoLocked()
	if !m.state.IsGitRepo {
		m.mu.Unlock()
		return m.failState(errors.New("当前目录不是 Git 仓库，无法执行源码更新"))
	}
	if m.state.GitDirty {
		m.mu.Unlock()
		return m.failState(errors.New("检测到本地仓库存在未提交改动，为避免冲突已停止自动拉取；请先提交或暂存本地变更"))
	}
	ver := m.state.LatestVersion
	m.state.Status = StatusDownloading
	m.state.ProgressPct = 15
	m.state.StatusMessage = "正在从 Git 远端拉取最新源码..."
	m.emitLocked()
	m.mu.Unlock()

	if out, err := runHiddenCmdCtx(ctx, m.repoRoot, "git", "fetch", "--tags", "origin"); err != nil {
		if ctx.Err() != nil {
			return m.resetToAvailable("已取消源码更新")
		}
		return m.failState(fmt.Errorf("git fetch 失败: %s", strings.TrimSpace(out)))
	}
	if out, err := runHiddenCmdCtx(ctx, m.repoRoot, "git", "pull", "--ff-only"); err != nil {
		if ctx.Err() != nil {
			return m.resetToAvailable("已取消源码更新")
		}
		return m.failState(fmt.Errorf("git pull --ff-only 失败（可能存在分叉提交）: %s", strings.TrimSpace(out)))
	}

	m.mu.Lock()
	m.state.Status = StatusBuilding
	m.state.ProgressPct = 55
	m.state.StatusMessage = "源码已同步，正在重新构建桌面端与前端资源..."
	m.emitLocked()
	m.mu.Unlock()

	exeTarget := filepath.Join(m.repoRoot, "desktop", "build", "bin", "NekoPilot.exe")
	tmpDir := filepath.Join(m.cacheDir, "tmp")
	_ = os.MkdirAll(tmpDir, 0o755)
	if _, err := os.Stat(exeTarget); err == nil {
		bakPath := filepath.Join(tmpDir, fmt.Sprintf("NekoPilot_running_%s.exe", time.Now().Format("20060102_150405")))
		_ = os.Rename(exeTarget, bakPath)
	}

	buildScript := filepath.Join(m.repoRoot, "desktop", "build.ps1")
	if out, err := runHiddenCmdCtx(ctx, m.repoRoot, "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", buildScript); err != nil {
		if ctx.Err() != nil {
			return m.resetToAvailable("已取消构建")
		}
		tail := strings.TrimSpace(out)
		if len(tail) > 260 {
			tail = tail[len(tail)-260:]
		}
		return m.failState(fmt.Errorf("重新构建桌面端失败: %s", tail))
	}

	m.mu.Lock()
	m.state.Status = StatusReady
	m.state.ProgressPct = 100
	m.state.DownloadedPath = exeTarget
	m.state.StagedDir = ""
	m.state.StatusMessage = fmt.Sprintf("源码已同步至 v%s 并完成构建，点击「立即安装并重启」切换到新版", ver)
	m.emitLocked()
	st := m.state
	m.mu.Unlock()
	return st, nil
}

func (m *Manager) resolveReleasePublicKey() (ed25519.PublicKey, error) {
	m.mu.Lock()
	raw := strings.TrimSpace(m.releasePublicKeyHex)
	m.mu.Unlock()
	if raw == "" {
		raw = strings.TrimSpace(ReleasePublicKeyHex)
	}
	if raw == "" {
		raw = strings.TrimSpace(os.Getenv("NEKOPILOT_RELEASE_ED25519_PUB"))
	}
	if raw == "" {
		return nil, nil
	}
	return decodeEd25519PublicKey(raw)
}

func decodeEd25519PublicKey(raw string) (ed25519.PublicKey, error) {
	s := strings.TrimSpace(raw)
	if b, err := hex.DecodeString(s); err == nil && len(b) == ed25519.PublicKeySize {
		return ed25519.PublicKey(b), nil
	}
	if b, err := base64.StdEncoding.DecodeString(s); err == nil && len(b) == ed25519.PublicKeySize {
		return ed25519.PublicKey(b), nil
	}
	return nil, errors.New("无效的 Ed25519 公钥格式（需 32 字节 hex 或 base64）")
}

func verifyEd25519Signature(pub ed25519.PublicKey, payload []byte, sigText string) error {
	s := strings.TrimSpace(sigText)
	if s == "" {
		return errors.New("签名文件为空")
	}
	// Accept hex or base64 encoded 64-byte Ed25519 signature (first non-comment token)
	var token string
	for _, line := range strings.Split(strings.ReplaceAll(s, "\r\n", "\n"), "\n") {
		ln := strings.TrimSpace(line)
		if ln == "" || strings.HasPrefix(ln, "#") {
			continue
		}
		token = strings.Fields(ln)[0]
		break
	}
	var sig []byte
	if b, err := hex.DecodeString(token); err == nil && len(b) == ed25519.SignatureSize {
		sig = b
	} else if b, err := base64.StdEncoding.DecodeString(token); err == nil && len(b) == ed25519.SignatureSize {
		sig = b
	} else {
		return errors.New("签名格式无效（需 64 字节 Ed25519 hex 或 base64）")
	}
	if !ed25519.Verify(pub, payload, sig) {
		return errors.New("签名与校验文件内容不匹配")
	}
	return nil
}

func (m *Manager) fetchSmallAssetBytes(ctx context.Context, assetURL string, maxBytes int64) ([]byte, error) {
	if err := validateDownloadURL(assetURL); err != nil {
		return nil, err
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, assetURL, nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("User-Agent", "NekoPilot-Updater/"+m.state.CurrentVersion)
	resp, err := m.httpClient.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return nil, fmt.Errorf("HTTP %d", resp.StatusCode)
	}
	return io.ReadAll(io.LimitReader(resp.Body, maxBytes))
}

func (m *Manager) fetchExpectedSHA256(ctx context.Context, shaURL, assetName string) (string, error) {
	body, err := m.fetchSmallAssetBytes(ctx, shaURL, 256*1024)
	if err != nil {
		return "", err
	}
	return parseSHA256ForAsset(string(body), assetName)
}

func parseSHA256ForAsset(content, assetName string) (string, error) {
	wantBase := strings.ToLower(filepath.Base(strings.TrimSpace(assetName)))
	lines := strings.Split(strings.ReplaceAll(content, "\r\n", "\n"), "\n")
	var singleHash string
	validHashLines := 0
	for _, raw := range lines {
		ln := strings.TrimSpace(raw)
		if ln == "" || strings.HasPrefix(ln, "#") {
			continue
		}
		fields := strings.Fields(ln)
		if len(fields) == 0 || !sha256HexRe.MatchString(fields[0]) {
			continue
		}
		validHashLines++
		singleHash = strings.ToLower(fields[0])
		if len(fields) >= 2 {
			fileRef := strings.TrimPrefix(strings.TrimSpace(fields[len(fields)-1]), "*")
			if strings.ToLower(filepath.Base(fileRef)) == wantBase {
				return singleHash, nil
			}
		}
	}
	if validHashLines == 1 && singleHash != "" {
		return singleHash, nil
	}
	return "", fmt.Errorf("校验文件中未找到 %s 对应的 SHA256 记录", assetName)
}

type zipExtractLimits struct {
	maxFiles            int
	maxTotalBytes       int64
	maxSingleFileBytes  int64
	maxCompressionRatio int64
	ratioCheckMinBytes  int64
}

var defaultZipExtractLimits = zipExtractLimits{
	maxFiles:            2000,
	maxTotalBytes:       512 << 20, // 512 MiB total extracted size
	maxSingleFileBytes:  128 << 20, // 128 MiB per file
	maxCompressionRatio: 100,       // Block >100:1 zip bombs on files >= 1 MiB
	ratioCheckMinBytes:  1 << 20,   // 1 MiB threshold for compression ratio guard
}

func safeExtractZip(zipPath, destDir string) error {
	return safeExtractZipWithLimits(zipPath, destDir, defaultZipExtractLimits)
}

func safeExtractZipWithLimits(zipPath, destDir string, limits zipExtractLimits) error {
	r, err := zip.OpenReader(zipPath)
	if err != nil {
		return err
	}
	defer r.Close()

	if limits.maxFiles > 0 && len(r.File) > limits.maxFiles {
		return fmt.Errorf("更新压缩包条目数 (%d) 超出安全上限 (%d)", len(r.File), limits.maxFiles)
	}

	cleanDest := filepath.Clean(destDir)
	if err := os.MkdirAll(cleanDest, 0o755); err != nil {
		return err
	}
	destPrefix := cleanDest + string(os.PathSeparator)

	var extractedFiles int
	var totalBytes int64
	for _, f := range r.File {
		if f.Mode()&os.ModeSymlink != 0 {
			return fmt.Errorf("更新压缩包包含禁止的符号链接: %s", f.Name)
		}
		rel := strings.TrimLeft(filepath.ToSlash(f.Name), "/")
		if rel == "" || strings.Contains(rel, "..") {
			return fmt.Errorf("更新压缩包包含非法路径: %s", f.Name)
		}
		target := filepath.Clean(filepath.Join(cleanDest, filepath.FromSlash(rel)))
		if target != cleanDest && !strings.HasPrefix(target, destPrefix) {
			return fmt.Errorf("更新压缩包路径越界: %s", f.Name)
		}
		if f.FileInfo().IsDir() {
			if err := os.MkdirAll(target, 0o755); err != nil {
				return err
			}
			continue
		}
		if limits.maxFiles > 0 && extractedFiles+1 > limits.maxFiles {
			return fmt.Errorf("更新压缩包文件数超出安全上限 (%d)", limits.maxFiles)
		}
		if limits.maxSingleFileBytes > 0 && f.UncompressedSize64 > uint64(limits.maxSingleFileBytes) {
			return fmt.Errorf("更新压缩包内文件 %s 体积超出单文件上限", f.Name)
		}
		if limits.maxTotalBytes > 0 && f.UncompressedSize64 > uint64(limits.maxTotalBytes-totalBytes) {
			return fmt.Errorf("更新压缩包解压总大小超出安全上限 (%d MB)", limits.maxTotalBytes>>20)
		}

		if err := os.MkdirAll(filepath.Dir(target), 0o755); err != nil {
			return err
		}
		rc, err := f.Open()
		if err != nil {
			return err
		}
		out, err := os.OpenFile(target, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o644)
		if err != nil {
			rc.Close()
			return err
		}

		// Compute effective per-file copy cap so spoofed ZIP headers cannot bypass limits.
		capBytes := limits.maxSingleFileBytes
		if limits.maxTotalBytes > 0 {
			remain := limits.maxTotalBytes - totalBytes
			if capBytes <= 0 || remain < capBytes {
				capBytes = remain
			}
		}
		var written int64
		var copyErr error
		if capBytes > 0 {
			written, copyErr = io.Copy(out, io.LimitReader(rc, capBytes+1))
		} else {
			written, copyErr = io.Copy(out, rc)
		}
		closeErr := out.Close()
		rc.Close()
		if copyErr != nil {
			_ = os.Remove(target)
			return copyErr
		}
		if closeErr != nil {
			_ = os.Remove(target)
			return closeErr
		}
		if limits.maxSingleFileBytes > 0 && written > limits.maxSingleFileBytes {
			_ = os.Remove(target)
			return fmt.Errorf("更新压缩包内文件 %s 实际解压体积超出单文件上限", f.Name)
		}
		totalBytes += written
		if limits.maxTotalBytes > 0 && totalBytes > limits.maxTotalBytes {
			_ = os.Remove(target)
			return fmt.Errorf("更新压缩包实际解压总大小超出安全上限 (%d MB)", limits.maxTotalBytes>>20)
		}
		if limits.maxCompressionRatio > 0 && written >= limits.ratioCheckMinBytes {
			if f.CompressedSize64 == 0 || written/int64(f.CompressedSize64) > limits.maxCompressionRatio {
				_ = os.Remove(target)
				return fmt.Errorf("更新压缩包内文件 %s 压缩比异常（疑似 Zip Bomb），已拦截", f.Name)
			}
		}
		extractedFiles++
	}
	if extractedFiles == 0 {
		return errors.New("更新压缩包为空")
	}
	return nil
}

func unwrapSingleRootDir(dir string) string {
	entries, err := os.ReadDir(dir)
	if err != nil || len(entries) != 1 || !entries[0].IsDir() {
		return dir
	}
	return filepath.Join(dir, entries[0].Name())
}

// PrepareApplyAndLaunch writes a detached PowerShell updater script that waits for the current
// process to exit, safely swaps updated binaries/files (never touching user secrets/config), and relaunches NekoPilot.
func (m *Manager) PrepareApplyAndLaunch(currentPID int, exePath string) error {
	m.mu.Lock()
	st := m.state
	if st.Status != StatusReady {
		m.mu.Unlock()
		return errors.New("更新尚未就绪，请先下载或构建更新")
	}
	if (st.InstallMode == InstallModeReleaseExe || st.InstallMode == InstallModeReleaseZip) && !st.SHA256Verified {
		m.mu.Unlock()
		return errors.New("更新包未通过 SHA256 完整性校验，拒绝安装")
	}
	hasPubKey := strings.TrimSpace(m.releasePublicKeyHex) != "" ||
		strings.TrimSpace(ReleasePublicKeyHex) != "" ||
		strings.TrimSpace(os.Getenv("NEKOPILOT_RELEASE_ED25519_PUB")) != ""
	if (st.InstallMode == InstallModeReleaseExe || st.InstallMode == InstallModeReleaseZip) && hasPubKey && !st.SignatureVerified {
		m.mu.Unlock()
		return errors.New("更新包未通过 Ed25519 数字签名校验，拒绝安装")
	}
	m.state.Status = StatusApplying
	m.state.StatusMessage = "正在退出旧版本并应用更新，稍后自动重启..."
	m.emitLocked()
	m.mu.Unlock()

	if strings.TrimSpace(exePath) == "" {
		exe, err := os.Executable()
		if err != nil {
			return err
		}
		exePath = exe
	}
	exePath = filepath.Clean(exePath)

	scriptDir := filepath.Join(m.cacheDir, "updates")
	if err := os.MkdirAll(scriptDir, 0o755); err != nil {
		return err
	}
	scriptPath := filepath.Join(scriptDir, "apply_update.ps1")
	backupDir := filepath.Join(scriptDir, "backup", "v"+st.CurrentVersion)
	logPath := filepath.Join(scriptDir, "apply_update.log")

	var script string
	switch st.InstallMode {
	case InstallModeGitSource:
		launchExe := st.DownloadedPath
		if strings.TrimSpace(launchExe) == "" {
			launchExe = exePath
		}
		script = buildRelaunchScript(currentPID, launchExe, logPath)
	case InstallModeReleaseExe:
		script = buildExeSwapScript(currentPID, st.DownloadedPath, exePath, backupDir, logPath)
	case InstallModeReleaseZip:
		script = buildZipSwapScript(currentPID, st.StagedDir, m.repoRoot, exePath, backupDir, logPath)
	default:
		return fmt.Errorf("不支持自动安装的更新模式: %s", st.InstallMode)
	}

	bom := []byte{0xEF, 0xBB, 0xBF}
	if err := os.WriteFile(scriptPath, append(bom, []byte(script)...), 0o644); err != nil {
		return fmt.Errorf("生成更新安装脚本失败: %w", err)
	}

	cmd := exec.Command(
		"powershell.exe",
		"-NoProfile",
		"-NonInteractive",
		"-WindowStyle", "Hidden",
		"-ExecutionPolicy", "Bypass",
		"-File", scriptPath,
	)
	const (
		detachedProcess       = 0x00000008
		createNewProcessGroup = 0x00000200
		createNoWindow        = 0x08000000
	)
	cmd.SysProcAttr = &syscall.SysProcAttr{
		HideWindow:    true,
		CreationFlags: detachedProcess | createNewProcessGroup | createNoWindow,
	}
	if err := cmd.Start(); err != nil {
		return fmt.Errorf("启动更新安装进程失败: %w", err)
	}
	return nil
}

func psQuote(s string) string {
	return "'" + strings.ReplaceAll(s, "'", "''") + "'"
}

func buildRelaunchScript(pid int, launchExe, logPath string) string {
	return fmt.Sprintf(`$ErrorActionPreference = 'Continue'
$logFile = %s
"[$(Get-Date -Format 's')] Waiting for old PID %d to exit..." | Out-File -FilePath $logFile -Encoding utf8
for ($i = 0; $i -lt 40; $i++) {
    if (-not (Get-Process -Id %d -ErrorAction SilentlyContinue)) { break }
    Start-Sleep -Milliseconds 500
}
Start-Sleep -Milliseconds 350
"[$(Get-Date -Format 's')] Relaunching updated NekoPilot: %s" | Out-File -FilePath $logFile -Append -Encoding utf8
Start-Process -FilePath %s -WorkingDirectory (Split-Path -Parent %s)
`, psQuote(logPath), pid, pid, strings.ReplaceAll(launchExe, "'", ""), psQuote(launchExe), psQuote(launchExe))
}

func buildExeSwapScript(pid int, newExe, targetExe, backupDir, logPath string) string {
	return fmt.Sprintf(`$ErrorActionPreference = 'Stop'
$logFile = %s
"[$(Get-Date -Format 's')] Applying single-exe update for PID %d" | Out-File -FilePath $logFile -Encoding utf8
for ($i = 0; $i -lt 40; $i++) {
    if (-not (Get-Process -Id %d -ErrorAction SilentlyContinue)) { break }
    Start-Sleep -Milliseconds 500
}
Start-Sleep -Milliseconds 400
New-Item -ItemType Directory -Force -Path %s | Out-Null
if (Test-Path %s) {
    Copy-Item -Path %s -Destination (Join-Path %s 'NekoPilot.exe') -Force
}
Copy-Item -Path %s -Destination %s -Force
"[$(Get-Date -Format 's')] Replaced executable, launching updated NekoPilot..." | Out-File -FilePath $logFile -Append -Encoding utf8
Start-Process -FilePath %s -WorkingDirectory (Split-Path -Parent %s)
`, psQuote(logPath), pid, pid, psQuote(backupDir), psQuote(targetExe), psQuote(targetExe), psQuote(backupDir), psQuote(newExe), psQuote(targetExe), psQuote(targetExe), psQuote(targetExe))
}

func buildZipSwapScript(pid int, stagedDir, targetRoot, targetExe, backupDir, logPath string) string {
	return fmt.Sprintf(`$ErrorActionPreference = 'Stop'
$logFile = %s
"[$(Get-Date -Format 's')] Applying zip release update for PID %d" | Out-File -FilePath $logFile -Encoding utf8
for ($i = 0; $i -lt 40; $i++) {
    if (-not (Get-Process -Id %d -ErrorAction SilentlyContinue)) { break }
    Start-Sleep -Milliseconds 500
}
Start-Sleep -Milliseconds 400
New-Item -ItemType Directory -Force -Path %s | Out-Null
if (Test-Path %s) {
    Copy-Item -Path %s -Destination (Join-Path %s 'NekoPilot.exe') -Force
}
$protected = @('config.yaml', '.env', 'frpc.toml', 'logs', '.cache', 'sandbox_workspace', '.git', '.mcp_trash', 'runtime')
$srcRoot = %s
$dstRoot = %s
Get-ChildItem -Path $srcRoot -Force | ForEach-Object {
    $name = $_.Name
    if ($protected -contains $name -or $name -like '.env.*') {
        return
    }
    $dest = Join-Path $dstRoot $name
    if ($_.PSIsContainer) {
        Copy-Item -Path $_.FullName -Destination $dstRoot -Recurse -Force
    } else {
        if ($name -ieq 'NekoPilot.exe') {
            Copy-Item -Path $_.FullName -Destination %s -Force
        } else {
            Copy-Item -Path $_.FullName -Destination $dest -Force
        }
    }
}
$venvPip = Join-Path $dstRoot 'server\.venv\Scripts\pip.exe'
$serverDir = Join-Path $dstRoot 'server'
if ((Test-Path $venvPip) -and (Test-Path (Join-Path $serverDir 'pyproject.toml'))) {
    try {
        & $venvPip install --no-deps --no-build-isolation -e $serverDir *>> $logFile
    } catch {}
}
"[$(Get-Date -Format 's')] Update applied, launching NekoPilot..." | Out-File -FilePath $logFile -Append -Encoding utf8
Start-Process -FilePath %s -WorkingDirectory (Split-Path -Parent %s)
`, psQuote(logPath), pid, pid, psQuote(backupDir), psQuote(targetExe), psQuote(targetExe), psQuote(backupDir), psQuote(stagedDir), psQuote(targetRoot), psQuote(targetExe), psQuote(targetExe), psQuote(targetExe))
}

func (m *Manager) failState(err error) (State, error) {
	m.mu.Lock()
	m.state.Status = StatusError
	m.state.Error = err.Error()
	m.state.StatusMessage = "更新操作失败"
	m.state.SpeedBps = 0
	m.emitLocked()
	st := m.state
	m.mu.Unlock()
	return st, err
}

func (m *Manager) resetToAvailable(msg string) (State, error) {
	m.mu.Lock()
	m.state.Status = StatusAvailable
	m.state.DownloadedBytes = 0
	m.state.ProgressPct = 0
	m.state.SpeedBps = 0
	m.state.Error = ""
	m.state.StatusMessage = msg
	m.emitLocked()
	st := m.state
	m.mu.Unlock()
	return st, nil
}

func maxInt64(a, b int64) int64 {
	if a > b {
		return a
	}
	return b
}

func runHiddenCmd(dir string, timeout time.Duration, name string, args ...string) (string, error) {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	return runHiddenCmdCtx(ctx, dir, name, args...)
}

func runHiddenCmdCtx(ctx context.Context, dir string, name string, args ...string) (string, error) {
	cmd := exec.CommandContext(ctx, name, args...)
	cmd.Dir = dir
	cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true}
	out, err := cmd.CombinedOutput()
	return string(out), err
}
