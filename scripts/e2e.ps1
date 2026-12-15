# Run: powershell -ExecutionPolicy Bypass -File scripts\e2e.ps1
# No network, no real credentials. PTY-only steps are skipped on Windows;
# confirmation/override still require an interactive terminal manually.
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
$py = "python"
if (Test-Path ".venv\Scripts\python.exe") { $py = ".venv\Scripts\python.exe" }
$env:PYTHONPATH = "src"
& $py -m unittest tests.test_e2e -v
if ($LASTEXITCODE -ne 0) { throw "e2e failed" }
