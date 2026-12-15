# Idempotent bootstrap. Windows:
#   powershell -ExecutionPolicy Bypass -File scripts\bootstrap.ps1
# Linux/macOS with PowerShell 7:
#   pwsh -File scripts/bootstrap.ps1
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
$onWindows = ($env:OS -eq "Windows_NT")
if ($onWindows) {
    $venvPython = Join-Path ".venv" "Scripts\python.exe"
    $venvLedger = Join-Path ".venv" "Scripts\ledger.exe"
    $candidates = @("py", "python", "python3")
} else {
    $venvPython = Join-Path ".venv" "bin/python"
    $venvLedger = Join-Path ".venv" "bin/ledger"
    $candidates = @("python3", "python")
}

$py = $null
foreach ($candidate in $candidates) {
    $cmd = Get-Command $candidate -ErrorAction SilentlyContinue
    if ($cmd) { $py = $candidate; break }
}
if (-not $py) {
    throw "Python >= 3.11 not found. Install from https://www.python.org/downloads/ and re-run."
}
if ($py -eq "py") {
    & py -3 -c "import sys; assert sys.version_info >= (3, 11), sys.version; print('python', sys.version.split()[0], 'ok')"
    if ($LASTEXITCODE -ne 0) { throw "Python >= 3.11 required" }
    if (-not (Test-Path $venvPython)) { & py -3 -m venv .venv }
} else {
    & $py -c "import sys; assert sys.version_info >= (3, 11), sys.version; print('python', sys.version.split()[0], 'ok')"
    if ($LASTEXITCODE -ne 0) { throw "Python >= 3.11 required" }
    if (-not (Test-Path $venvPython)) { & $py -m venv .venv }
}
if ($LASTEXITCODE -ne 0) { throw "venv creation failed" }

& $venvPython -m pip install -q -e .
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }
& $venvLedger init
if ($LASTEXITCODE -ne 0) { throw "ledger init failed" }
& $venvLedger doctor
Write-Host "Next steps:"
if ($onWindows) {
    Write-Host "  .venv\Scripts\ledger.exe task-create `"My task`""
    Write-Host "  Or activate: .venv\Scripts\Activate.ps1  (then plain 'ledger' works)"
    Write-Host "  Copy examples\claude-code-settings.json hooks into Claude Code settings"
    Write-Host "  Read AGENTS.md and docs\windows-quickstart.md"
} else {
    Write-Host "  .venv/bin/ledger task-create `"My task`""
    Write-Host "  Or activate: source .venv/bin/activate  (then plain 'ledger' works)"
    Write-Host "  Copy examples/claude-code-settings.json hooks into Claude Code settings"
    Write-Host "  Read AGENTS.md and docs/agent-quickstart.md"
}
