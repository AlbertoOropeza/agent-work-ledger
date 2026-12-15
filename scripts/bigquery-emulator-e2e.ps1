# Optional emulator integration test (Windows). Skips cleanly when unavailable.
param([switch]$Require)
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
$py = if (Test-Path ".venv\Scripts\python.exe") { ".venv\Scripts\python.exe" } else { "python" }
if ($Require) { & $py scripts\bigquery_emulator_e2e.py --require } else { & $py scripts\bigquery_emulator_e2e.py }
exit $LASTEXITCODE
