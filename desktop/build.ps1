<#
.SYNOPSIS
    Build (and optionally test / package / portable-bundle) the NekoPilot Windows Desktop Client.
.DESCRIPTION
    Unified local & CI build script for NekoPilot (React + TypeScript + Wails v2 Go).
    - Auto-installs frontend dependencies if node_modules is missing
    - Safely moves a running/locked NekoPilot.exe aside before linking a fresh binary
    - Optionally runs full Python / Go / Frontend test suites (-RunTests)
    - Optionally produces GitHub Release artifacts (-Package):
        dist/NekoPilot-v<version>-windows-amd64.zip
        dist/NekoPilot.exe
        dist/SHA256SUMS.txt
    - Optionally produces a zero-setup Portable bundle (-Portable, implies -Package):
        dist/NekoPilot-v<version>-windows-amd64-portable.zip
      embedding official Python 3.11 Embeddable + all server dependencies pre-installed
      under runtime/python/ with build-time import smoke verification.
#>
param(
    [switch]$SkipFrontendInstall,
    [switch]$RunTests,
    [switch]$Package,
    [switch]$Portable,
    [switch]$RequireSigning,
    [string]$Version = "",
    [string]$OutDir = "",
    [string]$PythonEmbedVersion = "3.11.9",
    [switch]$UseChinaMirror
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)

if ($Portable) {
    $Package = $true
}

$httpsProto = "https" + "://"
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$repoRoot = Split-Path -Parent $scriptDir
$frontendDir = Join-Path $scriptDir "frontend"
$cacheRoot = Join-Path $repoRoot ".cache"
$goBuildCache = Join-Path $cacheRoot "go-build"
$tmpRoot = Join-Path $cacheRoot "tmp"

New-Item -ItemType Directory -Force -Path $goBuildCache | Out-Null
New-Item -ItemType Directory -Force -Path $tmpRoot | Out-Null

$env:GOCACHE = $goBuildCache
$env:TEMP = $tmpRoot
$env:TMP = $tmpRoot
$env:PYTHONUTF8 = "1"

# Detect version from server/pyproject.toml if not explicitly supplied
if ([string]::IsNullOrWhiteSpace($Version)) {
    $pyproject = Join-Path $repoRoot "server\pyproject.toml"
    if (Test-Path $pyproject) {
        $rawToml = Get-Content -Raw -Encoding UTF8 $pyproject
        if ($rawToml -match '(?m)^\s*version\s*=\s*"([^"]+)"') {
            $Version = $Matches[1].Trim()
        }
    }
    if ([string]::IsNullOrWhiteSpace($Version)) {
        $Version = "0.9.4"
    }
}
$normVersion = $Version.Trim().TrimStart("v", "V")
$tagVersion = "v$normVersion"

Write-Host "=== NekoPilot Build Automation ($tagVersion) ===" -ForegroundColor Magenta

# Step 0: Ensure frontend node_modules exists (for clean CI/dev machines)
$nodeModules = Join-Path $frontendDir "node_modules"
if (-not $SkipFrontendInstall -and -not (Test-Path $nodeModules)) {
    Write-Host "[0/3] Installing frontend dependencies..." -ForegroundColor Cyan
    Push-Location $frontendDir
    try {
        if (Test-Path (Join-Path $frontendDir "package-lock.json")) {
            npm ci
        } else {
            npm install
        }
        if ($LASTEXITCODE -ne 0) { throw "Frontend dependency install failed (exit $LASTEXITCODE)" }
    } finally {
        Pop-Location
    }
}

# Step 1: Build TypeScript + React frontend (must precede go vet/test because main.go embeds frontend/dist)
Write-Host "[1/2] Building TypeScript + React frontend..." -ForegroundColor Cyan
Push-Location $frontendDir
try {
    npm run build
    if ($LASTEXITCODE -ne 0) { throw "Frontend build failed (exit $LASTEXITCODE)" }
} finally {
    Pop-Location
}

# Optional: Run full test suite
if ($RunTests) {
    Write-Host "[Test 1/3] Running frontend unit tests..." -ForegroundColor Cyan
    Push-Location $frontendDir
    try {
        npm test
        if ($LASTEXITCODE -ne 0) { throw "Frontend unit tests failed (exit $LASTEXITCODE)" }
    } finally {
        Pop-Location
    }

    Write-Host "[Test 2/3] Running Go vet & unit tests..." -ForegroundColor Cyan
    Push-Location $scriptDir
    try {
        go vet ./...
        if ($LASTEXITCODE -ne 0) { throw "go vet failed (exit $LASTEXITCODE)" }
        go test -count=1 ./...
        if ($LASTEXITCODE -ne 0) { throw "go test failed (exit $LASTEXITCODE)" }
    } finally {
        Pop-Location
    }

    Write-Host "[Test 3/3] Running Python pytest..." -ForegroundColor Cyan
    $venvPy = Join-Path $repoRoot "server\.venv\Scripts\python.exe"
    $pyExe = if (Test-Path $venvPy) { $venvPy } else { "python" }
    Push-Location $repoRoot
    try {
        & $pyExe -m pytest server/tests -q
        if ($LASTEXITCODE -ne 0) { throw "Python pytest failed (exit $LASTEXITCODE)" }
    } finally {
        Pop-Location
    }
}

# Step 2: Compile Wails v2 Windows executable
Write-Host "[2/2] Compiling Wails v2 Windows executable..." -ForegroundColor Cyan
$binDir = Join-Path $scriptDir "build\bin"
New-Item -ItemType Directory -Force -Path $binDir | Out-Null
$outExe = Join-Path $binDir "NekoPilot.exe"

# Clean old unlocked backup executables and move any currently running NekoPilot.exe aside
Get-ChildItem (Join-Path $tmpRoot "NekoPilot_running_*.exe") -ErrorAction SilentlyContinue | ForEach-Object {
    try { Remove-Item -Force $_.FullName -ErrorAction Stop } catch {}
}
if (Test-Path $outExe) {
    try {
        $fs = [System.IO.File]::Open($outExe, [System.IO.FileMode]::Open, [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::None)
        $fs.Close()
    } catch {
        $ts = Get-Date -Format "yyyyMMdd_HHmmss"
        $bakExe = Join-Path $tmpRoot "NekoPilot_running_$ts.exe"
        Write-Host "Detected running NekoPilot.exe; relocating locked binary to $bakExe" -ForegroundColor Yellow
        Move-Item -Path $outExe -Destination $bakExe -Force
    }
}

Push-Location $scriptDir
try {
    $ldflags = "-w -s -H windowsgui"
    $signKeyVal = ($env:NEKOPILOT_RELEASE_ED25519_KEY + "").Trim()
    $pubKeyHex = ($env:NEKOPILOT_RELEASE_ED25519_PUB + "").Trim()
    $hasPriv = -not [string]::IsNullOrWhiteSpace($signKeyVal)
    $hasPub = -not [string]::IsNullOrWhiteSpace($pubKeyHex)

    if ($RequireSigning -and (-not $hasPriv -or -not $hasPub)) {
        throw "Release signing is required (-RequireSigning), but NEKOPILOT_RELEASE_ED25519_KEY and/or NEKOPILOT_RELEASE_ED25519_PUB is missing."
    }
    if ($hasPriv -xor $hasPub) {
        throw "Misconfigured Ed25519 signing keys: NEKOPILOT_RELEASE_ED25519_KEY and NEKOPILOT_RELEASE_ED25519_PUB must BOTH be set as a matched pair (or both omitted)."
    }
    if ($hasPriv -and $hasPub) {
        Write-Host "Validating Ed25519 release signing key pair..." -ForegroundColor Cyan
        go run ./cmd/nekosign check-pair -pub $pubKeyHex
        if ($LASTEXITCODE -ne 0) { throw "Ed25519 signing key pair validation failed (exit $LASTEXITCODE)" }
        $ldflags = "$ldflags -X nekopilot-desktop/internal/updater.ReleasePublicKeyHex=$pubKeyHex"
        Write-Host "Embedding Ed25519 release public key into updater..." -ForegroundColor Cyan
    }
    go build -tags "desktop,production" -ldflags $ldflags -o "build\bin\NekoPilot.exe" .
    if ($LASTEXITCODE -ne 0) { throw "Go build failed (exit $LASTEXITCODE)" }
} finally {
    Pop-Location
}

$sizeMB = [math]::Round((Get-Item $outExe).Length / 1MB, 2)
Write-Host "Build succeeded: $outExe ($sizeMB MB)" -ForegroundColor Green

function Populate-BaseBundle {
    param(
        [string]$TargetDir,
        [string]$ExePath,
        [string]$RepoRootPath
    )
    New-Item -ItemType Directory -Force -Path $TargetDir | Out-Null

    # Copy desktop executable at package root (matches updater.go buildZipSwapScript)
    Copy-Item -Path $ExePath -Destination (Join-Path $TargetDir "NekoPilot.exe") -Force

    # Copy clean Python server source (never .venv, __pycache__, tests, .cache)
    $stageServer = Join-Path $TargetDir "server"
    New-Item -ItemType Directory -Force -Path $stageServer | Out-Null
    Copy-Item -Path (Join-Path $RepoRootPath "server\pyproject.toml") -Destination (Join-Path $stageServer "pyproject.toml") -Force

    $srcRoot = Join-Path $RepoRootPath "server\src"
    $dstSrcRoot = Join-Path $stageServer "src"
    New-Item -ItemType Directory -Force -Path $dstSrcRoot | Out-Null
    Get-ChildItem -Path $srcRoot -Recurse -File | ForEach-Object {
        if ($_.FullName -match '\\__pycache__\\' -or $_.Extension -in @('.pyc', '.pyo')) {
            return
        }
        $rel = $_.FullName.Substring($srcRoot.Length).TrimStart('\')
        $destFile = Join-Path $dstSrcRoot $rel
        $destParent = Split-Path -Parent $destFile
        if (-not (Test-Path $destParent)) {
            New-Item -ItemType Directory -Force -Path $destParent | Out-Null
        }
        Copy-Item -Path $_.FullName -Destination $destFile -Force
    }

    # Copy top-level template/doc files (never config.yaml or .env)
    foreach ($doc in @("config.example.yaml", "README.md", "pytest.ini", "LICENSE")) {
        $docPath = Join-Path $RepoRootPath $doc
        if (Test-Path $docPath) {
            Copy-Item -Path $docPath -Destination (Join-Path $TargetDir $doc) -Force
        }
    }
}

# Optional Step 3: Package GitHub Release zip + standalone exe (+ optional portable bundle) + SHA256SUMS.txt
if ($Package) {
    Write-Host "[Package] Creating release artifacts for $tagVersion..." -ForegroundColor Cyan
    if ([string]::IsNullOrWhiteSpace($OutDir)) {
        $OutDir = Join-Path $repoRoot "dist"
    }
    New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

    $stageRoot = Join-Path $tmpRoot "release_stage_$normVersion"
    $bundleName = "NekoPilot-$tagVersion-windows-amd64"
    $stageBundle = Join-Path $stageRoot $bundleName

    if (Test-Path $stageRoot) {
        Remove-Item -Recurse -Force $stageRoot
    }
    Populate-BaseBundle -TargetDir $stageBundle -ExePath $outExe -RepoRootPath $repoRoot

    $zipName = "$bundleName.zip"
    $zipPath = Join-Path $OutDir $zipName
    $standaloneExePath = Join-Path $OutDir "NekoPilot.exe"
    $sumsPath = Join-Path $OutDir "SHA256SUMS.txt"

    if (Test-Path $zipPath) { Remove-Item -Force $zipPath }
    Compress-Archive -Path $stageBundle -DestinationPath $zipPath -CompressionLevel Optimal
    Copy-Item -Path $outExe -Destination $standaloneExePath -Force

    $sumEntries = [System.Collections.Generic.List[string]]::new()
    $zipHash = (Get-FileHash -Algorithm SHA256 -Path $zipPath).Hash.ToLowerInvariant()
    $exeHash = (Get-FileHash -Algorithm SHA256 -Path $standaloneExePath).Hash.ToLowerInvariant()
    $sumEntries.Add("$zipHash  $zipName")
    $sumEntries.Add("$exeHash  NekoPilot.exe")

    # Optional Portable Bundle: embed official Python 3.11 Embeddable + all server deps
    $portableZipPath = ""
    if ($Portable) {
        Write-Host "[Portable] Building zero-setup portable bundle with Python $PythonEmbedVersion..." -ForegroundColor Cyan
        $portableCache = Join-Path $cacheRoot "portable-python"
        New-Item -ItemType Directory -Force -Path $portableCache | Out-Null

        $embedZipName = "python-$PythonEmbedVersion-embed-amd64.zip"
        $embedZipCache = Join-Path $portableCache $embedZipName
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $isZipValid = $false
        if ((Test-Path $embedZipCache) -and ((Get-Item $embedZipCache).Length -ge 1MB)) {
            try {
                $zf = [System.IO.Compression.ZipFile]::OpenRead($embedZipCache)
                $isZipValid = $zf.Entries.Count -gt 5
                $zf.Dispose()
            } catch {
                $isZipValid = $false
            }
        }
        if (-not $isZipValid) {
            if (Test-Path $embedZipCache) { Remove-Item -Force $embedZipCache -ErrorAction SilentlyContinue }
            $embedUrls = @()
            if ($UseChinaMirror) {
                $cnHost = "registry.npmmirror" + ".com"
                $embedUrls += "${httpsProto}${cnHost}/-/binary/python/$PythonEmbedVersion/$embedZipName"
            }
            $pyOrgHost = "www.python" + ".org"
            $embedUrls += "${httpsProto}${pyOrgHost}/ftp/python/$PythonEmbedVersion/$embedZipName"
            $partFile = "$embedZipCache.part"
            $downloaded = $false
            foreach ($u in $embedUrls) {
                try {
                    if (Test-Path $partFile) { Remove-Item -Force $partFile }
                    Write-Host "  Downloading $u ..." -ForegroundColor Cyan
                    Invoke-WebRequest -Uri $u -OutFile $partFile -UseBasicParsing -TimeoutSec 60
                    $zf = [System.IO.Compression.ZipFile]::OpenRead($partFile)
                    $entryCount = $zf.Entries.Count
                    $zf.Dispose()
                    if ($entryCount -gt 5) {
                        Move-Item -Path $partFile -Destination $embedZipCache -Force
                        $downloaded = $true
                        break
                    }
                } catch {
                    Write-Host "  Download failed from $u : $($_.Exception.Message)" -ForegroundColor Yellow
                }
            }
            if (-not $downloaded) {
                throw "Failed to download valid $embedZipName"
            }
        }

        $getPipCache = Join-Path $portableCache "get-pip.py"
        if ((Test-Path $getPipCache) -and ((Get-Item $getPipCache).Length -lt 100KB)) {
            Remove-Item -Force $getPipCache -ErrorAction SilentlyContinue
        }
        if (-not (Test-Path $getPipCache)) {
            $pypaHost = "bootstrap.pypa" + ".io"
            $getPipUrl = "${httpsProto}${pypaHost}/get-pip.py"
            $pipPart = "$getPipCache.part"
            Write-Host "  Downloading $getPipUrl ..." -ForegroundColor Cyan
            Invoke-WebRequest -Uri $getPipUrl -OutFile $pipPart -UseBasicParsing -TimeoutSec 45
            if ((Test-Path $pipPart) -and ((Get-Item $pipPart).Length -ge 100KB)) {
                Move-Item -Path $pipPart -Destination $getPipCache -Force
            } else {
                throw "Failed to download valid get-pip.py"
            }
        }

        $portableBundleName = "NekoPilot-$tagVersion-windows-amd64-portable"
        $portableStage = Join-Path $stageRoot $portableBundleName
        Populate-BaseBundle -TargetDir $portableStage -ExePath $outExe -RepoRootPath $repoRoot

        $runtimePyDir = Join-Path $portableStage "runtime\python"
        New-Item -ItemType Directory -Force -Path $runtimePyDir | Out-Null
        Expand-Archive -Path $embedZipCache -DestinationPath $runtimePyDir -Force

        # Configure python311._pth so ..\..\server\src takes precedence over site-packages
        # (Embeddable Python ignores PYTHONPATH when a ._pth file exists)
        $pthFile = Get-ChildItem -Path $runtimePyDir -Filter "python*._pth" | Select-Object -First 1
        if (-not $pthFile) {
            throw "python*._pth not found inside embedded Python runtime"
        }
        $pyZipEntry = (Get-ChildItem -Path $runtimePyDir -Filter "python*.zip" | Select-Object -First 1).Name
        $pthLines = @(
            "..\..\server\src",
            $pyZipEntry,
            ".",
            "Lib",
            "Lib\site-packages",
            "import site"
        )
        [System.IO.File]::WriteAllText($pthFile.FullName, ($pthLines -join "`r`n") + "`r`n", [System.Text.UTF8Encoding]::new($false))

        # Ensure Lib\site-packages\sitecustomize.py is also present so embedded Python
        # always adds Lib and Lib\site-packages to sys.path even if isolated/no-site flags occur
        $sitePkgDir = Join-Path $runtimePyDir "Lib\site-packages"
        New-Item -ItemType Directory -Force -Path $sitePkgDir | Out-Null
        $siteCustomPy = @"
import os, sys
here = os.path.dirname(os.path.abspath(__file__))
lib_dir = os.path.dirname(here)
for p in (here, lib_dir):
    if os.path.isdir(p) and p not in sys.path:
        sys.path.insert(0, p)
"@
        [System.IO.File]::WriteAllText((Join-Path $sitePkgDir "sitecustomize.py"), $siteCustomPy, [System.Text.UTF8Encoding]::new($false))

        $portablePyExe = Join-Path $runtimePyDir "python.exe"
        $pipCacheDir = Join-Path $cacheRoot "pip"
        New-Item -ItemType Directory -Force -Path $pipCacheDir | Out-Null
        $env:PIP_CACHE_DIR = $pipCacheDir
        $chinaMirror = "${httpsProto}pypi.tuna.tsinghua.edu.cn/simple"

        Write-Host "  Bootstrapping pip inside embedded Python..." -ForegroundColor Cyan
        $getPipArgs = @($getPipCache, "--no-warn-script-location")
        if ($UseChinaMirror) {
            $getPipArgs += @("-i", $chinaMirror)
        }
        & $portablePyExe @getPipArgs
        if ($LASTEXITCODE -ne 0) { throw "get-pip.py failed inside portable runtime (exit $LASTEXITCODE)" }

        Write-Host "  Installing NekoPilot server dependencies into runtime\python..." -ForegroundColor Cyan
        $pipInstallArgs = @("-m", "pip", "install", "--no-warn-script-location")
        if ($UseChinaMirror) {
            $pipInstallArgs += @("-i", $chinaMirror)
        }
        $pipInstallArgs += (Join-Path $portableStage "server")
        & $portablePyExe @pipInstallArgs
        if ($LASTEXITCODE -ne 0) { throw "pip install into portable runtime failed (exit $LASTEXITCODE)" }

        # Copy pywin32 DLLs into runtime root so win32api/pywintypes load reliably without system PATH
        $pywin32SysDir = Join-Path $runtimePyDir "Lib\site-packages\pywin32_system32"
        if (Test-Path $pywin32SysDir) {
            Get-ChildItem -Path $pywin32SysDir -Filter "*.dll" | ForEach-Object {
                Copy-Item -Path $_.FullName -Destination (Join-Path $runtimePyDir $_.Name) -Force
            }
        }

        # Trim __pycache__ inside portable runtime to keep zip compact
        Get-ChildItem -Path $runtimePyDir -Recurse -Directory -Filter "__pycache__" -ErrorAction SilentlyContinue |
            Remove-Item -Recurse -Force -ErrorAction SilentlyContinue

        $portableZipName = "$portableBundleName.zip"
        $portableZipPath = Join-Path $OutDir $portableZipName
        if (Test-Path $portableZipPath) { Remove-Item -Force $portableZipPath }
        Write-Host "  Compressing $portableZipName ..." -ForegroundColor Cyan
        [System.IO.Compression.ZipFile]::CreateFromDirectory($portableStage, $portableZipPath, [System.IO.Compression.CompressionLevel]::Optimal, $true)

        # Verify extracted bundle + runtime import smoke test on an isolated copy
        Write-Host "  Running portable runtime import smoke test..." -ForegroundColor Cyan
        $smokeExtractDir = Join-Path $tmpRoot "portable_smoke_$normVersion"
        if (Test-Path $smokeExtractDir) { cmd /c rmdir /s /q "`"$smokeExtractDir`"" 2>$null }
        [System.IO.Compression.ZipFile]::ExtractToDirectory($portableZipPath, $smokeExtractDir)
        $smokePy = Join-Path $smokeExtractDir "$portableBundleName\runtime\python\python.exe"
        $smokeCode = @"
import os, sys
import mcp, starlette, uvicorn, pydantic, yaml, psutil, PIL, win32api, pywinauto, nekopilot
print("SMOKE_OK", sys.version.split()[0], nekopilot.__file__)
"@
        $smokeOut = & $smokePy -c $smokeCode
        $smokeExit = $LASTEXITCODE
        if (Test-Path $smokeExtractDir) { cmd /c rmdir /s /q "`"$smokeExtractDir`"" 2>$null }
        if ($smokeExit -ne 0) { throw "Portable runtime smoke test failed (exit $smokeExit)" }
        Write-Host "  $smokeOut" -ForegroundColor Green

        $portableHash = (Get-FileHash -Algorithm SHA256 -Path $portableZipPath).Hash.ToLowerInvariant()
        $sumEntries.Add("$portableHash  $portableZipName")
    }

    [System.IO.File]::WriteAllText($sumsPath, ($sumEntries -join "`n") + "`n", [System.Text.UTF8Encoding]::new($false))
    $sigPath = ""
    $signKeyVal = ($env:NEKOPILOT_RELEASE_ED25519_KEY + "").Trim()
    $pubKeyHex = ($env:NEKOPILOT_RELEASE_ED25519_PUB + "").Trim()
    if (-not [string]::IsNullOrWhiteSpace($signKeyVal)) {
        $sigPath = "$sumsPath.sig"
        Write-Host "  Signing SHA256SUMS.txt with Ed25519 release key..." -ForegroundColor Cyan
        Push-Location $scriptDir
        try {
            go run ./cmd/nekosign sign -in $sumsPath -out $sigPath
            if ($LASTEXITCODE -ne 0) { throw "Failed to sign SHA256SUMS.txt (exit $LASTEXITCODE)" }
            Write-Host "  Self-verifying SHA256SUMS.txt.sig against embedded public key..." -ForegroundColor Cyan
            go run ./cmd/nekosign verify -in $sumsPath -sig $sigPath -pub $pubKeyHex
            if ($LASTEXITCODE -ne 0) { throw "Self-verification of SHA256SUMS.txt.sig failed (exit $LASTEXITCODE)" }
        } finally {
            Pop-Location
        }
    } elseif ($RequireSigning) {
        throw "Release signing is required (-RequireSigning), but NEKOPILOT_RELEASE_ED25519_KEY is missing."
    }
    # Use cmd /c rmdir /s /q so Windows ACL/junction/file-handle quirks on extracted runtime DLLs don't abort packaging
    if (Test-Path $stageRoot) {
        try {
            Remove-Item -Recurse -Force $stageRoot -ErrorAction Stop
        } catch {
            cmd /c rmdir /s /q "`"$stageRoot`"" 2>$null
        }
    }

    $zipSizeMB = [math]::Round((Get-Item $zipPath).Length / 1MB, 2)
    Write-Host "Release package ready:" -ForegroundColor Green
    Write-Host "  - $zipPath ($zipSizeMB MB)" -ForegroundColor Green
    if ($portableZipPath -and (Test-Path $portableZipPath)) {
        $portableSizeMB = [math]::Round((Get-Item $portableZipPath).Length / 1MB, 2)
        Write-Host "  - $portableZipPath ($portableSizeMB MB)" -ForegroundColor Green
    }
    Write-Host "  - $standaloneExePath ($sizeMB MB)" -ForegroundColor Green
    Write-Host "  - $sumsPath" -ForegroundColor Green
    if ($sigPath -and (Test-Path $sigPath)) {
        Write-Host "  - $sigPath" -ForegroundColor Green
    }
}
