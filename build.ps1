<#
Build PDF Editor into a standalone app, using a CLEAN virtual environment so that
only the real dependencies (PySide6 + PyMuPDF) get bundled — this avoids the huge
bloat you get when PyInstaller runs in a global environment full of other packages.

Usage (run from a PowerShell prompt in the project folder):
  .\build.ps1            # build an app folder in dist\  (faster startup)
  .\build.ps1 -OneFile   # build a single .exe in dist\ (easier to share, slower start)
  .\build.ps1 -Clean     # recreate the .venv from scratch, then build
#>
param(
    [switch]$OneFile,
    [switch]$Clean
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$venv = Join-Path $PSScriptRoot ".venv"
$py   = Join-Path $venv "Scripts\python.exe"

if ($Clean -and (Test-Path $venv)) {
    Write-Host "Removing existing .venv ..." -ForegroundColor Yellow
    Remove-Item -Recurse -Force $venv
}

if (-not (Test-Path $py)) {
    Write-Host "Creating virtual environment in .venv ..." -ForegroundColor Cyan
    python -m venv $venv
}

Write-Host "Installing dependencies (PySide6, PyMuPDF, PyInstaller) ..." -ForegroundColor Cyan
& $py -m pip install --upgrade pip
& $py -m pip install -r requirements.txt pyinstaller

# Regenerate assets/icon.* from assets/icon.png using the GLOBAL Python (keep the build
# venv clean - Pillow there would make PyInstaller bundle PIL/numpy via PyMuPDF). Non-fatal.
Write-Host "Generating icons from assets/icon.png ..." -ForegroundColor Cyan
try {
    python tools\make_icons.py
} catch {
    Write-Host "Icon generation skipped (install Pillow in your global Python to enable): $_" -ForegroundColor Yellow
}

# Download the OCR language data (stdlib only). Non-fatal: without it OCR is just disabled.
Write-Host "Fetching OCR language data ..." -ForegroundColor Cyan
try {
    & $py tools\get_tessdata.py
} catch {
    Write-Host "OCR data download failed - building without OCR: $_" -ForegroundColor Yellow
}
$extra = @()
if (Test-Path (Join-Path $PSScriptRoot 'tessdata\*.traineddata')) { $extra += @('--add-data', 'tessdata;tessdata') }

$mode = if ($OneFile) { "--onefile" } else { "--onedir" }

Write-Host "Building with PyInstaller ($mode) ..." -ForegroundColor Cyan
& $py -m PyInstaller --noconfirm --clean --windowed $mode `
    --name "PDF Editor" `
    --icon assets\icon.ico `
    --add-data "assets;assets" `
    @extra `
    --exclude-module PIL --exclude-module numpy `
    main.py

if ($LASTEXITCODE -ne 0) {
    Write-Host "Build failed (exit $LASTEXITCODE)." -ForegroundColor Red
    exit $LASTEXITCODE
}

Write-Host ""
Write-Host "Done. Output in: $(Join-Path $PSScriptRoot 'dist')" -ForegroundColor Green
if ($OneFile) {
    Write-Host '  Single file : dist\PDF Editor.exe'
} else {
    Write-Host '  App folder  : dist\PDF Editor\  (ship the WHOLE folder, keep .exe next to _internal)'
}
