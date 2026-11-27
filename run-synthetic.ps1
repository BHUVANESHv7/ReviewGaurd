# ReviewGuard on the synthetic dataset (data/reviewguard.db) at http://localhost:8000
# Build the data once with: .venv\Scripts\python.exe -m data.generate_sample
# Every path is set here, so a previous run of run-openalex.ps1 in the same window can't leak in.
param([switch]$Demo)  # -Demo: one-click demo sign-in, role switcher, demo clock
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
if (-not (Test-Path 'data/reviewguard.db')) {
    Write-Host 'data/reviewguard.db not found. Build it first: .venv\Scripts\python.exe -m data.generate_sample'
    exit 1
}
$env:RG_DB_PATH = 'data/reviewguard.db'
$env:RG_DEMO_MODE = $(if ($Demo) { '1' } else { '' })
$env:RG_OUTBOX_DIR = 'data/outbox'
Write-Host 'ReviewGuard (synthetic data): http://localhost:8000'
& .venv\Scripts\python.exe -m uvicorn app.api:app --port 8000
