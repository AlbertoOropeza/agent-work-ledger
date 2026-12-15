# Idempotent bootstrap for Windows. Run in PowerShell:
#   powershell -ExecutionPolicy Bypass -File scripts\bootstrap.ps1
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

$py = $null
foreach ($candidate in @("py", "python", "python3")) {
    $cmd = Get-Command $candidate -ErrorAction SilentlyContinue
    if ($cmd) { $py = $candidate; break }
}
if (-not $py) {
    throw "Python >= 3.11 not found. Install from https://www.python.org/downloads/ and re-run."
}
if ($py -eq "py") {
    & py -3 -c "import sys; assert sys.version_info >= (3, 11), sys.version; print('python', sys.version.split()[0], 'ok')"
    if ($LASTEXITCODE -ne 0) { throw "Python >= 3.11 required" }
    if (-not (Test-Path ".venv\Scripts\python.exe")) { & py -3 -m venv .venv }
} else {
    & $py -c "import sys; assert sys.version_info >= (3, 11), sys.version; print('python', sys.version.split()[0], 'ok')"
    if ($LASTEXITCODE -ne 0) { throw "Python >= 3.11 required" }
    if (-not (Test-Path ".venv\Scripts\python.exe")) { & $py -m venv .venv }
}
if ($LASTEXITCODE -ne 0) { throw "venv creation failed" }

& ".venv\Scripts\python.exe" -m pip install -q -e .
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }
& ".venv\Scripts\ledger.exe" init
if ($LASTEXITCODE -ne 0) { throw "ledger init failed" }
& ".venv\Scripts\ledger.exe" doctor
Write-Host "Next steps:"
Write-Host "  .venv\Scripts\ledger.exe task-create `"My task`""
Write-Host "  Or activate: .venv\Scripts\Activate.ps1  (then plain 'ledger' works)"
Write-Host "  Copy examples\claude-code-settings.json hooks into Claude Code settings"
Write-Host "  Read AGENTS.md and docs\windows-quickstart.md"
