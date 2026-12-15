# Parse every .ps1 with the PowerShell parser, then run verify + e2e
# under the current PowerShell. Works in Windows PowerShell 5.1,
# PowerShell 7 on Windows, and pwsh on Linux/macOS.
# Usage: pwsh -File scripts/powershell-check.ps1 [-ParseOnly]
param([switch]$ParseOnly)
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
$fail = 0
Get-ChildItem (Join-Path "scripts" "*.ps1") | ForEach-Object {
    $tokens = $null
    $errors = $null
    [void][System.Management.Automation.Language.Parser]::ParseFile($_.FullName, [ref]$tokens, [ref]$errors)
    if ($errors.Count) {
        $script:fail = 1
        Write-Host "$($_.Name): $($errors.Count) parse errors"
        $errors | ForEach-Object { Write-Host "  $($_.Message)" }
    } else {
        Write-Host "$($_.Name): parse OK"
    }
}
if ($fail -ne 0) { throw "PowerShell parse failed" }
if ($ParseOnly) { Write-Host "powershell-check parse-only ok"; exit 0 }
& (Join-Path "scripts" "verify.ps1")
& (Join-Path "scripts" "e2e.ps1")
Write-Host "powershell-check ok"
