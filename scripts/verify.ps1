# Run: powershell -ExecutionPolicy Bypass -File scripts\verify.ps1
# Or:  pwsh -File scripts/verify.ps1
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
$onWindows = ($env:OS -eq "Windows_NT")
$venvPython = if ($onWindows) { Join-Path ".venv" "Scripts\python.exe" } else { Join-Path ".venv" "bin/python" }
$py = if (Test-Path $venvPython) { $venvPython } elseif ($onWindows) { "python" } else { "python3" }
$env:PYTHONPATH = "src"
& $py -m unittest discover -s tests
if ($LASTEXITCODE -ne 0) { throw "tests failed" }
& $py -m json.tool agent-manifest.json | Out-Null
if ($LASTEXITCODE -ne 0) { throw "manifest invalid" }
& $py -c "import glob, xml.etree.ElementTree as ET; [ET.parse(f) for f in glob.glob('docs/diagrams/*.drawio')]; print('manifest + diagrams valid')"
if ($LASTEXITCODE -ne 0) { throw "diagram validation failed" }
Write-Host "verify ok"
