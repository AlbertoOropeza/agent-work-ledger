# Optional emulator integration test. Skips cleanly when unavailable.
# Usage: powershell -ExecutionPolicy Bypass -File scripts\bigquery-emulator-e2e.ps1 [-Require]
# Or:    pwsh -File scripts/bigquery-emulator-e2e.ps1 [-Require]
param([switch]$Require)
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
$onWindows = ($env:OS -eq "Windows_NT")
$venvPython = if ($onWindows) { Join-Path ".venv" "Scripts\python.exe" } else { Join-Path ".venv" "bin/python" }
$py = if (Test-Path $venvPython) { $venvPython } elseif ($onWindows) { "python" } else { "python3" }
$script = Join-Path "scripts" "bigquery_emulator_e2e.py"
if ($Require) { & $py $script --require } else { & $py $script }
exit $LASTEXITCODE
