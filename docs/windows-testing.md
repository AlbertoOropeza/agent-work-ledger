# Windows testing without spending money

Ranked options, checked 2026-12-15. Zero spend, no cloud accounts,
no unlicensed Windows ISO.

## 1. GitHub Actions `windows-latest` — real Windows, best option

This is a real Windows runner with PowerShell, PATH, `.cmd` shims and
TTY semantics. The workflow already exists locally at
`.github/workflows/tests.yml` (ubuntu/macos/windows × Python
3.11/3.12/3.13, `verify.ps1` + `e2e.ps1` on Windows). It could not be
pushed by the GitHub integration (workflow-scope permission).

Owner adds it in under 2 minutes:

1. Open https://github.com/AlbertoOropeza/agent-work-ledger/actions
2. "New workflow" → "set up a workflow yourself".
3. Name the file `tests.yml`, paste the contents of the local
   `.github/workflows/tests.yml`, commit to `main`.
4. Open the Actions tab, confirm the `windows-latest` jobs go green.
5. If a job fails, copy the failing step log exactly; that log is the
   first real-Windows evidence.

Other free CI (GitLab/AppVeyor/Cirrus) would need a new account and
repo mirroring; not better than GitHub Actions for a GitHub repo.

## 2. User's own Windows machine — real, manual smoke checklist

```powershell
git clone https://github.com/AlbertoOropeza/agent-work-ledger
cd agent-work-ledger
powershell -ExecutionPolicy Bypass -File scripts\bootstrap.ps1
powershell -ExecutionPolicy Bypass -File scripts\verify.ps1
powershell -ExecutionPolicy Bypass -File scripts\e2e.ps1
.venv\Scripts\ledger.exe doctor --json
.venv\Scripts\ledger.exe status --json
.venv\Scripts\ledger.exe shim install --tools databricks,az,bq,pytest --json
# paste the printed path_hint, then run a shimmed tool, then:
.venv\Scripts\ledger.exe shim uninstall --json
```

Report exact command + stdout + stderr + exit code for any failure.
Likely failure points: execution policy, PATH order, `.cmd` quoting,
interactive TTY for confirm/override, TCP writer endpoint file.

## 3. Wine + Windows Python — tried in the test VM, crashed

Installed Wine 9.0 (`wine64` Ubuntu package, `/usr/lib/wine/wine64`)
and Python 3.12.8 embeddable amd64 zip. Both
`wine64 cmd /c ver` and `wine64 python.exe --version` aborted with
`free(): invalid pointer`, exit 134, before printing anything.
Conclusion: Wine in this VM cannot validate anything; on a normal
Linux desktop Wine could smoke-test `python.exe -m agent_work_ledger`,
but Wine is not Windows: no real PowerShell, no Windows PATH/PATHEXT
semantics, no conhost TTY. Treat any Wine pass as weak evidence.

## 4. QEMU / ReactOS — not trivial, weak evidence

QEMU was not installed in the VM. ReactOS is license-clean but is not
Windows; PowerShell/`.cmd`/PATHEXT behavior would not prove Windows
correctness. A real Windows VM needs a licensed ISO; do not download
or bypass licensing for this.

## 5. Browser-rendered Windows pages — not suitable

Web "Windows emulators" render a desktop look-alike in JavaScript.
They provide no real filesystem, no Python, no PATH, no `.cmd`
execution, no TTY, no subprocess exit codes. They cannot test this
CLI at all.

## Current evidence level

Windows branches are unit-simulated on Linux (transport selection,
`.cmd` shim generation, PATHEXT, case-insensitive paths, PowerShell
script syntax by inspection). No real Windows run yet. First real
evidence = GitHub Actions `windows-latest` green or the manual smoke
checklist above.
