# Windows quickstart

Agent Work Ledger runs on Windows (Python >= 3.11, standard library
only). Differences from Linux/macOS are handled automatically:

| Area | Linux/macOS | Windows |
|---|---|---|
| Bootstrap | `bash scripts/bootstrap.sh` | `powershell -ExecutionPolicy Bypass -File scripts\bootstrap.ps1` |
| venv ledger | `.venv/bin/ledger` | `.venv\Scripts\ledger.exe` |
| Writer daemon | Unix socket `writer.sock` | TCP loopback `127.0.0.1`, endpoint + token in `writer.endpoint.json` |
| PATH shims | `~/.agent-work-ledger/shims/<tool>` | `%LOCALAPPDATA%\agent-work-ledger\shims\<tool>.cmd` |
| PATH hint | `export PATH="...:$PATH"` | `$env:Path = "...;$env:Path"` |
| Confirmation | interactive terminal | interactive PowerShell / Windows Terminal |

## Install

```powershell
git clone <repo-url> agent-work-ledger
cd agent-work-ledger
powershell -ExecutionPolicy Bypass -File scripts\bootstrap.ps1
.venv\Scripts\ledger.exe doctor --json
.venv\Scripts\Activate.ps1   # optional; then plain `ledger` works
ledger status --json
```

`ledger doctor --json` includes a `platform` check naming the detected
platform, writer transport, shim directory, and PATH hint.

## Daily use

Same commands as POSIX. Notes:

- `ledger writer start --json` starts the TCP-loopback writer. The
  endpoint file contains a random token; requests without it are
  rejected. The writer is optional — direct SQLite is the fallback.
- `ledger shim install --json` writes `.cmd` shims and prints a
  PowerShell `path_hint`. Run that line, then the shim directory must
  come before the real tools on `Path`. Real `.cmd`/`.bat` tools (for
  example Azure CLI's `az.cmd`) are launched through `cmd.exe /c`;
  `.ps1` tools through PowerShell. Exit codes are preserved.
- `ledger confirm-claim <id>` and `ledger override-issue ...` require
  an interactive PowerShell/Windows Terminal window and the typed code.
  Piped or agent-shell invocation fails with exit code `2`, by design.
- Experiment identity treats `python.exe -m pytest`, `pytest.exe`, and
  `pytest` as the same tool, and unwraps `cmd /c "..."` /
  `powershell -Command "..."`.
- Paths with spaces and backslashes are supported; quote paths in
  PowerShell as usual.

## Verify

```powershell
powershell -ExecutionPolicy Bypass -File scripts\verify.ps1
powershell -ExecutionPolicy Bypass -File scripts\e2e.ps1
```

The e2e test skips PTY-only steps on Windows (no `pty` module);
everything else, including writer TCP transport and `.cmd` shim
generation, is covered. CI runs `windows-latest` with Python
3.11/3.12/3.13 (see `.github/workflows/tests.yml`).

## Phase 4 consolidator on Windows

Disabled by default on every platform. Why: the deterministic core
needs no LLM, network, or extra cost; the external command receives
task context, so enabling it is an explicit user trust decision; LLM
output is probabilistic and is stored only as proposals, never facts.

```powershell
ledger consolidate status --json
ledger consolidate enable --command "python C:\tools\my-consolidator.py"
ledger consolidate --task <task_id> --json
ledger consolidate disable --json
```
