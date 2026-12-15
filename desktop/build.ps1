<#
.SYNOPSIS
    Build (and optionally test / package) the NekoPilot Windows Desktop Client.
.DESCRIPTION
    Unified local & CI build script for NekoPilot (React + TypeScript + Wails v2 Go).
    - Auto-installs frontend dependencies if node_modules is missing
    - Safely moves a running/locked NekoPilot.exe aside before linking a fresh binary
    - Optionally runs full Python / Go / Frontend test suites (-RunTests)
    - Optionally produces GitHub Release artifacts (-Package):
        dist/NekoPilot-v<version>-windows-amd64.zip
        dist/NekoPilot.exe
        dist/SHA256SUMS.txt
#>
param(
    [switch]$SkipFrontendInstall,
    [switch]$RunTests,
    [switch]$Package,
    [string]$Version = "",
    [string]$OutDir = ""
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)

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
    go build -tags "desktop,production" -ldflags "-w -s -H windowsgui" -o "build\bin\NekoPilot.exe" .
    if ($LASTEXITCODE -ne 0) { throw "Go build failed (exit $LASTEXITCODE)" }
} finally {
    Pop-Location
}

$sizeMB = [math]::Round((Get-Item $outExe).Length / 1MB, 2)
Write-Host "Build succeeded: $outExe ($sizeMB MB)" -ForegroundColor Green

# Optional Step 3: Package GitHub Release zip + standalone exe + SHA256SUMS.txt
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
    New-Item -ItemType Directory -Force -Path $stageBundle | Out-Null

    # Copy desktop executable at package root (matches updater.go buildZipSwapScript)
    Copy-Item -Path $outExe -Destination (Join-Path $stageBundle "NekoPilot.exe") -Force

    # Copy clean Python server source (never .venv, __pycache__, tests, .cache)
    $stageServer = Join-Path $stageBundle "server"
    New-Item -ItemType Directory -Force -Path $stageServer | Out-Null
    Copy-Item -Path (Join-Path $repoRoot "server\pyproject.toml") -Destination (Join-Path $stageServer "pyproject.toml") -Force

    $srcRoot = Join-Path $repoRoot "server\src"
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
        $docPath = Join-Path $repoRoot $doc
        if (Test-Path $docPath) {
            Copy-Item -Path $docPath -Destination (Join-Path $stageBundle $doc) -Force
        }
    }

    $zipName = "$bundleName.zip"
    $zipPath = Join-Path $OutDir $zipName
    $standaloneExePath = Join-Path $OutDir "NekoPilot.exe"
    $sumsPath = Join-Path $OutDir "SHA256SUMS.txt"

    if (Test-Path $zipPath) { Remove-Item -Force $zipPath }
    Compress-Archive -Path $stageBundle -DestinationPath $zipPath -CompressionLevel Optimal
    Copy-Item -Path $outExe -Destination $standaloneExePath -Force

    $zipHash = (Get-FileHash -Algorithm SHA256 -Path $zipPath).Hash.ToLowerInvariant()
    $exeHash = (Get-FileHash -Algorithm SHA256 -Path $standaloneExePath).Hash.ToLowerInvariant()
    $sumsContent = @(
        "$zipHash  $zipName"
        "$exeHash  NekoPilot.exe"
    ) -join "`n"
    [System.IO.File]::WriteAllText($sumsPath, $sumsContent + "`n", [System.Text.UTF8Encoding]::new($false))

    Remove-Item -Recurse -Force $stageRoot

    $zipSizeMB = [math]::Round((Get-Item $zipPath).Length / 1MB, 2)
    Write-Host "Release package ready:" -ForegroundColor Green
    Write-Host "  - $zipPath ($zipSizeMB MB)" -ForegroundColor Green
    Write-Host "  - $standaloneExePath ($sizeMB MB)" -ForegroundColor Green
    Write-Host "  - $sumsPath" -ForegroundColor Green
}
