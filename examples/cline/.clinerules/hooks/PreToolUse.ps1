# Agent Work Ledger Cline hook for Windows (fail-open).
$ledger = if ($env:LEDGER_BIN) { $env:LEDGER_BIN } else { "ledger" }
$input | & $ledger hook --format cline
if ($LASTEXITCODE -ne 0) { '{"cancel":false,"contextModification":null,"errorMessage":null}' }
