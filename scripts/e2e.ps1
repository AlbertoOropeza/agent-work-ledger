# Run: powershell -ExecutionPolicy Bypass -File scripts\e2e.ps1
# Or:  pwsh -File scripts/e2e.ps1
# No network, no real credentials. PTY-only steps are skipped on Windows;
# confirmation/override still require an interactive terminal manually.
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
$onWindows = ($env:OS -eq "Windows_NT")
$venvPython = if ($onWindows) { Join-Path ".venv" "Scripts\python.exe" } else { Join-Path ".venv" "bin/python" }
$py = if (Test-Path $venvPython) { $venvPython } elseif ($onWindows) { "python" } else { "python3" }
$env:PYTHONPATH = "src"
& $py -m unittest tests.test_e2e -v
if ($LASTEXITCODE -ne 0) { throw "e2e failed" }
