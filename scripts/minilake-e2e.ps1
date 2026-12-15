# Optional MiniLake integration test. Skips cleanly when MiniLake or the Databricks CLI is unavailable.
# Usage: powershell -ExecutionPolicy Bypass -File scripts\minilake-e2e.ps1 [-Require]
# Or:    pwsh -File scripts/minilake-e2e.ps1 [-Require]
param([switch]$Require)
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
$onWindows = ($env:OS -eq "Windows_NT")
$venvPython = if ($onWindows) { Join-Path ".venv" "Scripts\python.exe" } else { Join-Path ".venv" "bin/python" }
$py = if (Test-Path $venvPython) { $venvPython } elseif ($onWindows) { "python" } else { "python3" }
$script = Join-Path "scripts" "minilake_e2e.py"
if ($Require) { & $py $script --require } else { & $py $script }
exit $LASTEXITCODE
