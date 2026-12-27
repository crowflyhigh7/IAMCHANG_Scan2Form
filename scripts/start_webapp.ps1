$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

Write-Host "Starting Scan2Form Web App (CPU-only) on http://127.0.0.1:8000 ..." -ForegroundColor Cyan
& "$ProjectRoot\.venv\Scripts\python.exe" -m uvicorn scan2form.web.app:app --host 127.0.0.1 --port 8000
