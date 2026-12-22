# Open Home Hub - Windows One-Command Installer (PowerShell)
$ErrorActionPreference = "Stop"

$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $RootDir

Write-Host "======================================================"
Write-Host "  Open Home Hub - Smart Home Console (Windows)"
Write-Host "======================================================"

$PyCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $PyCmd) {
    $PyCmd = Get-Command py -ErrorAction SilentlyContinue
}
if (-not $PyCmd) {
    Write-Host "ERROR: Python 3.10+ not found. Please install Python from https://www.python.org/downloads/" -ForegroundColor Red
    exit 1
}

if (-not (Test-Path "$RootDir\.venv\Scripts\python.exe")) {
    Write-Host "Creating Python virtual environment (.venv)..."
    & $PyCmd.Source -m venv "$RootDir\.venv"
}

Write-Host "Installing dependencies..."
& "$RootDir\.venv\Scripts\python.exe" -m pip install --upgrade pip -q
& "$RootDir\.venv\Scripts\python.exe" -m pip install -r "$RootDir\requirements.txt" -q

$Port = if ($env:PORT) { $env:PORT } else { "5180" }
$Url = "http://127.0.0.1:$Port/"

Write-Host ""
Write-Host "Starting Open Home Hub at $Url ..." -ForegroundColor Green
Start-Process $Url

Set-Location "$RootDir\app"
& "$RootDir\.venv\Scripts\python.exe" -m uvicorn server:app --host 0.0.0.0 --port $Port
