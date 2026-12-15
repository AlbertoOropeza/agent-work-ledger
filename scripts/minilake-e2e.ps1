# Optional MiniLake integration test (Windows). Skips cleanly when
# MiniLake or the Databricks CLI is unavailable.
# Usage: powershell -ExecutionPolicy Bypass -File scripts\minilake-e2e.ps1 [-Require]
param([switch]$Require)
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
$py = if (Test-Path ".venv\Scripts\python.exe") { ".venv\Scripts\python.exe" } else { "python" }
if ($Require) { & $py scripts\minilake_e2e.py --require } else { & $py scripts\minilake_e2e.py }
exit $LASTEXITCODE
