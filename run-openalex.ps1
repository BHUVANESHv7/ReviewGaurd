# ReviewGuard on real OpenAlex data (data/openalex.db) at http://127.0.0.1:8001
# Build the data once with (OPENALEX_API_KEY in .env):
#   .venv\Scripts\python.exe -m data.ingest_openalex --search "graph neural networks" --search "federated learning"
# Uses 127.0.0.1 rather than localhost, so its sign-in cookie stays apart from the synthetic server on port 8000.
param([switch]$Demo)  # -Demo: one-click demo sign-in, role switcher, demo clock
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
if (-not (Test-Path 'data/openalex.db')) {
    Write-Host 'data/openalex.db not found. Import it first: .venv\Scripts\python.exe -m data.ingest_openalex --search "<topic>"'
    exit 1
}
$env:RG_DB_PATH = 'data/openalex.db'
$env:RG_DEMO_MODE = $(if ($Demo) { '1' } else { '' })
$env:RG_OUTBOX_DIR = 'data/outbox-openalex'
Write-Host 'ReviewGuard (OpenAlex data): http://127.0.0.1:8001'
& .venv\Scripts\python.exe -m uvicorn app.api:app --host 127.0.0.1 --port 8001
