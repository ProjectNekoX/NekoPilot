package updater

import (
	"archive/zip"
	"bytes"
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestCompareVersions(t *testing.T) {
	cases := []struct {
		a, b string
		want int
	}{
		{"0.9.4", "0.9.4", 0},
		{"v0.9.4", "0.9.4", 0},
		{"0.9.4", "0.9.5", -1},
		{"0.9.4", "0.10.0", -1},
		{"0.10.0", "0.9.9", 1},
		{"1.0.0", "0.99.99", 1},
		{"0.9.5-beta.1", "0.9.5", -1},
		{"0.9.5", "0.9.5-beta.1", 1},
		{"0.9.4", "0.9.5-beta.1", -1},
		{"0.9.5-beta.2", "0.9.5-beta.10", -1},
	}
	for _, tc := range cases {
		if got := CompareVersions(tc.a, tc.b); got != tc.want {
			t.Errorf("CompareVersions(%q, %q) = %d, want %d", tc.a, tc.b, got, tc.want)
		}
	}
}

func makeZipBytes(t *testing.T, files map[string]string) []byte {
	t.Helper()
	var buf bytes.Buffer
	zw := zip.NewWriter(&buf)
	for name, body := range files {
		w, err := zw.Create(name)
		if err != nil {
			t.Fatalf("create zip entry %s: %v", name, err)
		}
		if _, err := w.Write([]byte(body)); err != nil {
			t.Fatalf("write zip entry %s: %v", name, err)
		}
	}
	if err := zw.Close(); err != nil {
		t.Fatalf("close zip: %v", err)
	}
	return buf.Bytes()
}

func TestCheckDownloadVerifyAndStageZipRelease(t *testing.T) {
	zipPayload := makeZipBytes(t, map[string]string{
		"NekoPilot-0.9.5/NekoPilot.exe": "fake-binary-bytes",
		"NekoPilot-0.9.5/README.md":     "hello v0.9.5",
	})
	sum := sha256.Sum256(zipPayload)
	sumHex := hex.EncodeToString(sum[:])

	var srvURL string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/repos/ProjectNekoX/NekoPilot/releases/latest":
			rel := githubRelease{
				TagName:     "v0.9.5",
				Name:        "NekoPilot v0.9.5",
				Body:        "- 自动更新功能上线",
				HTMLURL:     DefaultReleasePageURL + "/tag/v0.9.5",
				PublishedAt: "2026-12-16T12:00:00Z",
				Assets: []githubAsset{
					{
						Name:               "NekoPilot-0.9.5-windows-amd64.zip",
						BrowserDownloadURL: srvURL + "/download/NekoPilot-0.9.5-windows-amd64.zip",
						Size:               int64(len(zipPayload)),
					},
					{
						Name:               "SHA256SUMS.txt",
						BrowserDownloadURL: srvURL + "/download/SHA256SUMS.txt",
						Size:               128,
					},
				},
			}
			w.Header().Set("Content-Type", "application/json")
			_ = json.NewEncoder(w).Encode(rel)
		case "/download/NekoPilot-0.9.5-windows-amd64.zip":
			_, _ = w.Write(zipPayload)
		case "/download/SHA256SUMS.txt":
			_, _ = w.Write([]byte(sumHex + "  NekoPilot-0.9.5-windows-amd64.zip\n"))
		default:
			http.NotFound(w, r)
		}
	}))
	defer srv.Close()
	srvURL = srv.URL

	repoDir := t.TempDir()
	cacheDir := filepath.Join(repoDir, ".cache")
	if err := os.MkdirAll(filepath.Join(repoDir, "server"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(repoDir, "server", "pyproject.toml"), []byte("version = \"0.9.4\"\n"), 0o644); err != nil {
		t.Fatal(err)
	}

	mgr := NewManager(repoDir, cacheDir, Preferences{AutoCheckUpdates: true}, nil)
	mgr.apiBaseURL = srv.URL

	st := mgr.Check(context.Background(), true)
	if !st.HasUpdate || st.Status != StatusAvailable || st.LatestVersion != "0.9.5" {
		t.Fatalf("unexpected check state: %+v", st)
	}
	if st.InstallMode != InstallModeReleaseZip {
		t.Fatalf("expected release_zip mode, got %q", st.InstallMode)
	}

	st2, err := mgr.Download(context.Background())
	if err != nil {
		t.Fatalf("download failed: %v", err)
	}
	if st2.Status != StatusReady || !st2.SHA256Verified || st2.ProgressPct != 100 {
		t.Fatalf("expected ready & verified state, got %+v", st2)
	}
	if _, err := os.Stat(filepath.Join(st2.StagedDir, "NekoPilot.exe")); err != nil {
		t.Fatalf("expected unwrapped staged NekoPilot.exe: %v", err)
	}
}

func TestDownloadRejectsTamperedSHA256(t *testing.T) {
	payload := []byte("corrupted-exe-payload")
	badHash := strings.Repeat("a", 64)

	var srvURL string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/repos/ProjectNekoX/NekoPilot/releases/latest":
			_ = json.NewEncoder(w).Encode(githubRelease{
				TagName: "v9.9.9",
				Assets: []githubAsset{
					{
						Name:               "NekoPilot.exe",
						BrowserDownloadURL: srvURL + "/download/NekoPilot.exe",
						Size:               int64(len(payload)),
					},
					{
						Name:               "NekoPilot.exe.sha256",
						BrowserDownloadURL: srvURL + "/download/NekoPilot.exe.sha256",
						Size:               64,
					},
				},
			})
		case "/download/NekoPilot.exe":
			_, _ = w.Write(payload)
		case "/download/NekoPilot.exe.sha256":
			_, _ = w.Write([]byte(badHash + "\n"))
		default:
			http.NotFound(w, r)
		}
	}))
	defer srv.Close()
	srvURL = srv.URL

	repoDir := t.TempDir()
	mgr := NewManager(repoDir, filepath.Join(repoDir, ".cache"), Preferences{}, nil)
	mgr.apiBaseURL = srv.URL

	st := mgr.Check(context.Background(), true)
	if !st.HasUpdate || st.InstallMode != InstallModeReleaseExe {
		t.Fatalf("unexpected check state: %+v", st)
	}
	st2, err := mgr.Download(context.Background())
	if err == nil {
		t.Fatalf("expected SHA256 mismatch error, got nil (state=%+v)", st2)
	}
	if st2.Status != StatusError || !strings.Contains(err.Error(), "SHA256") {
		t.Fatalf("expected SHA256 error state, got err=%v state=%+v", err, st2)
	}
}

func TestCheckFallbackToTagsWhenNoReleasesExist(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/repos/ProjectNekoX/NekoPilot/releases/latest":
			http.NotFound(w, r)
		case "/repos/ProjectNekoX/NekoPilot/tags":
			_ = json.NewEncoder(w).Encode([]githubTag{
				{Name: "v0.9.2"},
				{Name: "v0.9.8"},
				{Name: "v0.9.4"},
			})
		default:
			http.NotFound(w, r)
		}
	}))
	defer srv.Close()

	repoDir := t.TempDir()
	mgr := NewManager(repoDir, filepath.Join(repoDir, ".cache"), Preferences{}, nil)
	mgr.apiBaseURL = srv.URL

	st := mgr.Check(context.Background(), true)
	if !st.HasUpdate || st.LatestVersion != "0.9.8" || st.InstallMode != InstallModeManualPage {
		t.Fatalf("expected fallback tag update v0.9.8 (manual_page), got %+v", st)
	}
}

func TestSafeExtractZipBlocksZipSlip(t *testing.T) {
	evilZip := makeZipBytes(t, map[string]string{
		"../../evil.txt": "pwned",
	})
	dir := t.TempDir()
	zipPath := filepath.Join(dir, "evil.zip")
	if err := os.WriteFile(zipPath, evilZip, 0o644); err != nil {
		t.Fatal(err)
	}
	if err := safeExtractZip(zipPath, filepath.Join(dir, "out")); err == nil {
		t.Fatal("expected Zip Slip error, got nil")
	}
}

func TestRateLimitFallsBackToWebReleaseAndExpandedAssets(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/repos/ProjectNekoX/NekoPilot/releases/latest":
			w.Header().Set("X-RateLimit-Remaining", "0")
			http.Error(w, "API rate limit exceeded", http.StatusForbidden)
		case "/ProjectNekoX/NekoPilot/releases/latest":
			w.Header().Set("Location", "/ProjectNekoX/NekoPilot/releases/tag/v0.9.9")
			w.WriteHeader(http.StatusFound)
		case "/ProjectNekoX/NekoPilot/releases/expanded_assets/v0.9.9":
			_, _ = w.Write([]byte(`<ul>
				<li><a href="/ProjectNekoX/NekoPilot/releases/download/v0.9.9/NekoPilot-v0.9.9-windows-amd64.zip">zip</a></li>
				<li><a href="/ProjectNekoX/NekoPilot/releases/download/v0.9.9/SHA256SUMS.txt">sha</a></li>
			</ul>`))
		case "/ProjectNekoX/NekoPilot/releases.atom":
			_, _ = w.Write([]byte(`<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>tag:github.com,2008:Repository/1/v0.9.9</id>
    <title>NekoPilot v0.9.9</title>
    <updated>2026-12-18T10:00:00Z</updated>
    <link rel="alternate" href="/ProjectNekoX/NekoPilot/releases/tag/v0.9.9"/>
    <content type="html">&lt;p&gt;Web fallback release notes&lt;/p&gt;</content>
  </entry>
</feed>`))
		default:
			http.NotFound(w, r)
		}
	}))
	defer srv.Close()

	repoDir := t.TempDir()
	mgr := NewManager(repoDir, filepath.Join(repoDir, ".cache"), Preferences{}, nil)
	mgr.apiBaseURL = srv.URL
	mgr.webBaseURL = srv.URL

	st := mgr.Check(context.Background(), true)
	if !st.HasUpdate || st.Status != StatusAvailable || st.LatestVersion != "0.9.9" {
		t.Fatalf("expected web fallback update v0.9.9, got %+v", st)
	}
	if st.InstallMode != InstallModeReleaseZip || st.AssetName != "NekoPilot-v0.9.9-windows-amd64.zip" {
		t.Fatalf("expected zip asset from expanded_assets, got mode=%q asset=%q", st.InstallMode, st.AssetName)
	}
	if st.SHA256AssetURL == "" || !strings.Contains(st.ReleaseNotes, "Web fallback release notes") {
		t.Fatalf("expected sha url & release notes, got sha=%q notes=%q", st.SHA256AssetURL, st.ReleaseNotes)
	}
}

func TestRateLimitFallsBackToTagsAtomAndETag304(t *testing.T) {
	calls := 0
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/repos/ProjectNekoX/NekoPilot/releases/latest":
			calls++
			if calls == 1 {
				w.Header().Set("ETag", `"etag-v094"`)
				_ = json.NewEncoder(w).Encode(githubRelease{TagName: "v0.9.4", Name: "v0.9.4"})
				return
			}
			if r.Header.Get("If-None-Match") == `"etag-v094"` && calls == 2 {
				w.WriteHeader(http.StatusNotModified)
				return
			}
			w.Header().Set("X-RateLimit-Remaining", "0")
			http.Error(w, "rate limit", http.StatusForbidden)
		case "/ProjectNekoX/NekoPilot/releases/latest":
			w.Header().Set("Location", "/ProjectNekoX/NekoPilot/releases")
			w.WriteHeader(http.StatusFound)
		case "/ProjectNekoX/NekoPilot/tags.atom":
			_, _ = w.Write([]byte(`<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry><id>tag:github.com,2008:Repository/1/v0.9.2</id><title>v0.9.2</title><link href="/ProjectNekoX/NekoPilot/releases/tag/v0.9.2"/></entry>
  <entry><id>tag:github.com,2008:Repository/1/v0.9.7</id><title>v0.9.7</title><link href="/ProjectNekoX/NekoPilot/releases/tag/v0.9.7"/></entry>
</feed>`))
		default:
			http.NotFound(w, r)
		}
	}))
	defer srv.Close()

	repoDir := t.TempDir()
	mgr := NewManager(repoDir, filepath.Join(repoDir, ".cache"), Preferences{}, nil)
	mgr.apiBaseURL = srv.URL
	mgr.webBaseURL = srv.URL

	// 1st call caches ETag
	st1 := mgr.Check(context.Background(), true)
	if st1.Status != StatusUpToDate {
		t.Fatalf("expected up_to_date on call 1, got %+v", st1)
	}
	// 2nd call hits 304 Not Modified
	st2 := mgr.Check(context.Background(), true)
	if st2.Status != StatusUpToDate {
		t.Fatalf("expected up_to_date on 304 call 2, got %+v", st2)
	}
	// 3rd call hits 403 rate limit -> falls back to tags.atom -> v0.9.7
	st3 := mgr.Check(context.Background(), true)
	if !st3.HasUpdate || st3.LatestVersion != "0.9.7" {
		t.Fatalf("expected tags.atom fallback v0.9.7 on call 3, got %+v", st3)
	}
}

func TestDownloadRejectsMissingSHA256Asset(t *testing.T) {
	payload := []byte("unsigned-exe-payload")
	var srvURL string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/repos/ProjectNekoX/NekoPilot/releases/latest":
			_ = json.NewEncoder(w).Encode(githubRelease{
				TagName: "v9.9.9",
				Assets: []githubAsset{
					{
						Name:               "NekoPilot.exe",
						BrowserDownloadURL: srvURL + "/download/NekoPilot.exe",
						Size:               int64(len(payload)),
					},
				},
			})
		case "/download/NekoPilot.exe":
			_, _ = w.Write(payload)
		default:
			http.NotFound(w, r)
		}
	}))
	defer srv.Close()
	srvURL = srv.URL

	repoDir := t.TempDir()
	mgr := NewManager(repoDir, filepath.Join(repoDir, ".cache"), Preferences{}, nil)
	mgr.apiBaseURL = srv.URL

	st := mgr.Check(context.Background(), true)
	if !st.HasUpdate || st.InstallMode != InstallModeReleaseExe {
		t.Fatalf("unexpected check state: %+v", st)
	}
	st2, err := mgr.Download(context.Background())
	if err == nil {
		t.Fatalf("expected missing SHA256 rejection error, got nil (state=%+v)", st2)
	}
	if st2.Status != StatusError || !strings.Contains(err.Error(), "SHA256") {
		t.Fatalf("expected SHA256 error state, got err=%v state=%+v", err, st2)
	}
}

func TestSafeExtractZipEnforcesResourceLimitsAndBlocksSymlinks(t *testing.T) {
	dir := t.TempDir()

	// 1. Symlink entry must be blocked
	var symBuf bytes.Buffer
	zw := zip.NewWriter(&symBuf)
	hdr := &zip.FileHeader{Name: "link.txt", Method: zip.Deflate}
	hdr.SetMode(os.ModeSymlink | 0o777)
	w, err := zw.CreateHeader(hdr)
	if err != nil {
		t.Fatal(err)
	}
	_, _ = w.Write([]byte("C:\\Windows\\System32\\cmd.exe"))
	_ = zw.Close()
	symZip := filepath.Join(dir, "sym.zip")
	_ = os.WriteFile(symZip, symBuf.Bytes(), 0o644)
	if err := safeExtractZip(symZip, filepath.Join(dir, "out_sym")); err == nil || !strings.Contains(err.Error(), "符号链接") {
		t.Fatalf("expected symlink block error, got %v", err)
	}

	// 2. Max file count limit
	manyZip := filepath.Join(dir, "many.zip")
	_ = os.WriteFile(manyZip, makeZipBytes(t, map[string]string{
		"a.txt": "1",
		"b.txt": "2",
		"c.txt": "3",
	}), 0o644)
	err = safeExtractZipWithLimits(manyZip, filepath.Join(dir, "out_many"), zipExtractLimits{
		maxFiles:           2,
		maxTotalBytes:      1024,
		maxSingleFileBytes: 1024,
	})
	if err == nil || !strings.Contains(err.Error(), "上限") {
		t.Fatalf("expected maxFiles error, got %v", err)
	}

	// 3. Total size limit across multiple files
	totZip := filepath.Join(dir, "tot.zip")
	_ = os.WriteFile(totZip, makeZipBytes(t, map[string]string{
		"f1.bin": strings.Repeat("A", 60),
		"f2.bin": strings.Repeat("B", 60),
	}), 0o644)
	err = safeExtractZipWithLimits(totZip, filepath.Join(dir, "out_tot"), zipExtractLimits{
		maxFiles:           10,
		maxTotalBytes:      100,
		maxSingleFileBytes: 80,
	})
	if err == nil || !strings.Contains(err.Error(), "总大小") {
		t.Fatalf("expected maxTotalBytes error, got %v", err)
	}

	// 4. Compression ratio (Zip Bomb) guard
	bombZip := filepath.Join(dir, "bomb.zip")
	_ = os.WriteFile(bombZip, makeZipBytes(t, map[string]string{
		"zeros.bin": strings.Repeat("0", 128*1024),
	}), 0o644)
	err = safeExtractZipWithLimits(bombZip, filepath.Join(dir, "out_bomb"), zipExtractLimits{
		maxFiles:            10,
		maxTotalBytes:       10 << 20,
		maxSingleFileBytes:  10 << 20,
		maxCompressionRatio: 20,
		ratioCheckMinBytes:  16 * 1024,
	})
	if err == nil || !strings.Contains(err.Error(), "Zip Bomb") {
		t.Fatalf("expected Zip Bomb compression ratio error, got %v", err)
	}
}

func TestDownloadEd25519SignatureVerification(t *testing.T) {
	pub, priv, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	pubHex := hex.EncodeToString(pub)

	zipPayload := makeZipBytes(t, map[string]string{
		"NekoPilot-9.9.9/NekoPilot.exe": "signed-binary-bytes",
	})
	sum := sha256.Sum256(zipPayload)
	sumsBody := []byte(hex.EncodeToString(sum[:]) + "  NekoPilot-9.9.9-windows-amd64.zip\n")
	validSigHex := hex.EncodeToString(ed25519.Sign(priv, sumsBody))
	badSigHex := strings.Repeat("b", 128)

	mode := "valid"
	var srvURL string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/repos/ProjectNekoX/NekoPilot/releases/latest":
			assets := []githubAsset{
				{
					Name:               "NekoPilot-9.9.9-windows-amd64.zip",
					BrowserDownloadURL: srvURL + "/download/NekoPilot-9.9.9-windows-amd64.zip",
					Size:               int64(len(zipPayload)),
				},
				{
					Name:               "SHA256SUMS.txt",
					BrowserDownloadURL: srvURL + "/download/SHA256SUMS.txt",
					Size:               int64(len(sumsBody)),
				},
			}
			if mode != "missing_sig" {
				assets = append(assets, githubAsset{
					Name:               "SHA256SUMS.txt.sig",
					BrowserDownloadURL: srvURL + "/download/SHA256SUMS.txt.sig",
					Size:               129,
				})
			}
			_ = json.NewEncoder(w).Encode(githubRelease{
				TagName: "v9.9.9",
				Assets:  assets,
			})
		case "/download/NekoPilot-9.9.9-windows-amd64.zip":
			_, _ = w.Write(zipPayload)
		case "/download/SHA256SUMS.txt":
			_, _ = w.Write(sumsBody)
		case "/download/SHA256SUMS.txt.sig":
			if mode == "tampered_sig" {
				_, _ = w.Write([]byte(badSigHex + "\n"))
			} else {
				_, _ = w.Write([]byte(validSigHex + "\n"))
			}
		default:
			http.NotFound(w, r)
		}
	}))
	defer srv.Close()
	srvURL = srv.URL

	// 1. Valid Ed25519 signature succeeds and sets SignatureVerified = true
	repoDir := t.TempDir()
	mgr := NewManager(repoDir, filepath.Join(repoDir, ".cache"), Preferences{}, nil)
	mgr.apiBaseURL = srv.URL
	mgr.releasePublicKeyHex = pubHex

	st := mgr.Check(context.Background(), true)
	if !st.HasUpdate || st.SignatureAssetURL == "" {
		t.Fatalf("expected signature asset discovered, got %+v", st)
	}
	st2, err := mgr.Download(context.Background())
	if err != nil {
		t.Fatalf("expected valid signed download to pass, got err=%v", err)
	}
	if st2.Status != StatusReady || !st2.SHA256Verified || !st2.SignatureVerified {
		t.Fatalf("expected StatusReady + SHA256Verified + SignatureVerified, got %+v", st2)
	}

	// 2. Tampered signature is rejected and discarded
	mode = "tampered_sig"
	mgrTamper := NewManager(t.TempDir(), filepath.Join(t.TempDir(), ".cache"), Preferences{}, nil)
	mgrTamper.apiBaseURL = srv.URL
	mgrTamper.releasePublicKeyHex = pubHex
	mgrTamper.Check(context.Background(), true)
	stBad, err := mgrTamper.Download(context.Background())
	if err == nil || stBad.Status != StatusError || !strings.Contains(err.Error(), "Ed25519") {
		t.Fatalf("expected Ed25519 rejection on tampered sig, got err=%v state=%+v", err, stBad)
	}

	// 3. Missing .sig asset when public key is embedded MUST be rejected
	mode = "missing_sig"
	mgrMissing := NewManager(t.TempDir(), filepath.Join(t.TempDir(), ".cache"), Preferences{}, nil)
	mgrMissing.apiBaseURL = srv.URL
	mgrMissing.releasePublicKeyHex = pubHex
	mgrMissing.Check(context.Background(), true)
	stMiss, err := mgrMissing.Download(context.Background())
	if err == nil || stMiss.Status != StatusError || !strings.Contains(err.Error(), "Ed25519") {
		t.Fatalf("expected Ed25519 missing signature rejection, got err=%v state=%+v", err, stMiss)
	}
}
