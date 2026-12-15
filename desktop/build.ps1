# Build NekoPilot Windows Desktop Client (React + TypeScript + Wails v2 Go)
$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$repoRoot = Split-Path -Parent $scriptDir
$cacheRoot = Join-Path $repoRoot ".cache"
$goBuildCache = Join-Path $cacheRoot "go-build"
New-Item -ItemType Directory -Force -Path $goBuildCache | Out-Null
$env:GOCACHE = $goBuildCache
$env:TEMP = Join-Path $cacheRoot "tmp"
$env:TMP = Join-Path $cacheRoot "tmp"
New-Item -ItemType Directory -Force -Path $env:TEMP | Out-Null

Write-Host "[1/2] Building TypeScript + React frontend..." -ForegroundColor Cyan
Push-Location (Join-Path $scriptDir "frontend")
npm run build
if ($LASTEXITCODE -ne 0) { Pop-Location; throw "Frontend build failed (exit $LASTEXITCODE)" }
Pop-Location

Write-Host "[2/2] Compiling Wails v2 Windows executable..." -ForegroundColor Cyan
Push-Location $scriptDir
New-Item -ItemType Directory -Force -Path "build\bin" | Out-Null
go build -tags "desktop,production" -ldflags "-w -s -H windowsgui" -o "build\bin\NekoPilot.exe" .
if ($LASTEXITCODE -ne 0) { Pop-Location; throw "Go build failed (exit $LASTEXITCODE)" }
Pop-Location

$out = Join-Path $scriptDir "build\bin\NekoPilot.exe"
$sizeMB = [math]::Round((Get-Item $out).Length / 1MB, 2)
Write-Host "Build succeeded: $out ($sizeMB MB)" -ForegroundColor Green
