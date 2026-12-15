# Windows testing without spending money

Checked 2026-12-15. Zero spend, no cloud accounts, no unlicensed
Windows ISO, no card. Goal: prove PowerShell bootstrap, `.cmd` shims,
PATH/PATHEXT, TCP writer, TTY confirm/override, and exit codes on real
Windows semantics — not just render a desktop.

## Decision table

| Rank | Option | Fidelity | Cost | Setup | What it proves |
|---:|---|---|---|---|---|
| 1 | GitHub Actions `windows-latest` | Real Windows Server VM | $0 public repo, standard runner | Add workflow once via web UI | Full CI: PowerShell, PATH, `.cmd`, Python, exit codes |
| 2 | Owner's Windows PC smoke test | Real Windows 10/11 | $0 | Clone + run scripts | The exact user machine, incl. execution policy/TTY |
| 3 | CircleCI / AppVeyor free Windows CI | Real Windows VM | $0 tier, account required | New account + config/mirror | Same as Actions, more friction |
| 4 | Microsoft evaluation ISO in VM on owner's Mac/Windows | Real Windows, 90-day eval | $0 eval, registration | VirtualBox/UTM/Parallels/Hyper-V, ~8 GB RAM, ~70 GB disk | Real Windows locally; license scope must be checked |
| 5 | WinBoat / dockur-windows container VM | Real Windows in QEMU/KVM | $0 software, Windows license/eval still applies | Linux host with `/dev/kvm`, Docker/Podman | Real Windows apps; impossible in current agent VM |
| 6 | Wine / Bottles / Proton / CrossOver | Compatibility layer, not Windows | $0 except CrossOver paid | Linux/macOS prefix | Weak smoke only; no PowerShell/PATHEXT/conhost proof |
| 7 | ReactOS | Alpha NT-like OS, Server 2003 target | $0 | VM | Almost nothing about Windows 10/11 behavior |
| 8 | Browser Windows emulators / exe openers | Win98/old 32-bit apps in WASM | $0 | Browser tab | Nothing for this CLI |
| 9 | Windows containers on Linux | Not possible | — | Needs Windows host | Nothing; wrong host kernel |

## 1. GitHub Actions `windows-latest` — best option

GitHub states standard GitHub-hosted runners are free and unlimited
for public repositories, and `windows-latest` is a Windows runner
label. Source:
https://docs.github.com/en/enterprise-cloud@latest/actions/reference/runners/github-hosted-runners

The workflow already exists locally at `.github/workflows/tests.yml`
(ubuntu/macos/windows × Python 3.11/3.12/3.13, `verify.ps1` +
`e2e.ps1` on Windows). It could not be pushed by the GitHub
integration because workflow files need workflow-scope permission.

Owner adds it in under 2 minutes:

1. Open https://github.com/AlbertoOropeza/agent-work-ledger/actions
2. "New workflow" → "set up a workflow yourself".
3. Name the file `tests.yml`, paste the contents of the local
   `.github/workflows/tests.yml`, commit to `main`.
4. Open the Actions tab, confirm the `windows-latest` jobs go green.
5. If a job fails, copy the failing step log exactly; that log is the
   first real-Windows evidence.

Caveat: `windows-latest` is Windows Server, not Windows 11 desktop.
It proves PowerShell/PATH/`.cmd`/Python semantics well; desktop-only
issues still need the owner's PC smoke test.

## 2. Owner's Windows PC — manual smoke checklist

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

## 3. Other free Windows CI — real, but account friction

- CircleCI open-source plan advertises free credits including a
  macOS/Windows pool: https://circleci.com/open-source/
- AppVeyor has a free open-source plan for public projects with
  Windows images and one concurrent job; see pricing summary at
  https://freetier.co/alternatives/appveyor

Both require creating an account and duplicating CI config. They are
fallbacks if GitHub Actions workflow permission stays blocked, not
better first choices for a GitHub-hosted public repo.

## 4. Microsoft evaluation VM — real Windows, license care

Microsoft Evaluation Center offers Windows 11 Enterprise evaluation
for 90 days; registration is required and the terms are aimed at IT
professionals evaluating Windows for an organization. Availability of
an eval ISO is not by itself proof that every development use is
licensed, so read the eval terms before using it as a dev box.
Background:
https://learn.microsoft.com/en-us/answers/questions/6043064/applicable-license-and-iso-provenance-windows-11-e

Practical setup on the owner's machine: VirtualBox, UTM, Parallels,
or Hyper-V; allocate about 8 GB RAM and 70 GB disk for comfort
(Windows 11 minimums are lower, but Python + repo + updates need
headroom), enable TPM/Secure Boot options if the hypervisor asks.

Not feasible in the current agent VM: checked 2026-12-15, there is no
`/dev/kvm` and total RAM is about 7.8 GiB. QEMU without KVM uses TCG
software emulation; Windows install/boot under TCG on this VM would
be impractically slow and memory-starved. Do not attempt it here.

## 5. WinBoat / dockur-windows — real Windows, needs KVM + license

WinBoat and dockur/windows run a real Windows VM inside a container
using QEMU/KVM and expose apps/desktop integration. Requirements
include a Linux host with KVM (`/dev/kvm`), Docker or Podman, at
least 32 GB free disk, and a Windows image/license or evaluation
terms still apply. Sources:
https://hub.docker.com/r/dockurr/windows and
https://dtptips.com/how-to-run-windows-apps-on-linux-with-winboat/

Current agent VM has no `/dev/kvm`, so this cannot run here. On a
Linux desktop with virtualization enabled it is a legitimate real-
Windows route; on macOS, Docker Desktop does not provide KVM access
to containers, so use UTM/Parallels/VirtualBox instead.

## 6. Wine family — compatibility layer, already failed here

Wine, Bottles, Proton, and CrossOver reimplement Windows APIs on
POSIX systems. Wine is not an emulator and does not run a Windows
kernel, real PowerShell, Windows PATH/PATHEXT resolution, or conhost
TTY semantics. PowerShell on Linux (`pwsh`) is also not Windows
PowerShell 5.1 and does not prove `.cmd` shim behavior.

Tried in the agent VM: Wine 9.0 + Python 3.12.8 embeddable amd64.
Both `wine64 cmd /c ver` and `wine64 python.exe --version` aborted
with `free(): invalid pointer`, exit 134, before printing anything.
Conclusion: Wine here validates nothing. On a normal Linux desktop a
Wine pass would still be weak evidence only.

## 7. ReactOS — alpha, wrong target

ReactOS is a free NT-like OS still classified alpha, historically
targeting Windows Server 2003 / NT 5.2 compatibility. Even a clean
ReactOS run would not prove Windows 10/11 PowerShell, PATHEXT, TCP
loopback writer, or TTY behavior. Source:
https://en.wikipedia.org/wiki/ReactOS

## 8. Browser emulators — fun, not test infrastructure

Browser projects can run real old Windows binaries: Berrry Wine runs
Windows 98 apps via an x86 interpreter and Win32 layer in
WebAssembly, and exe-opener sites run mainly 32-bit Windows software
from roughly 1995-2008 in a tab. Sources:
https://github.com/vgrichina/berrry-wine and
https://www.exebrowser.com/

They provide no modern Python, no PowerShell, no real filesystem for
the repo, no PATH/PATHEXT, no subprocess exit-code contract, and no
interactive TTY for confirm/override. Cloud browser-testing services
do use real Windows VMs, but they are browser-focused, account-based,
and not a general CLI test shell. None of these can validate this
tool.

## 9. Windows containers — require a Windows host

Windows containers share a Windows kernel and require a Windows host
or Hyper-V isolation on Windows; they do not run on a Linux host.
Docker Desktop on Linux/macOS runs Linux containers. Source:
https://learn.microsoft.com/virtualization/windowscontainers/quick-start/set-up-environment

So `docker run mcr.microsoft.com/windows/servercore` is not a
zero-spend Windows emulator on this Linux VM.

## Current evidence level

Windows branches are unit-simulated on Linux (transport selection,
`.cmd` shim generation, PATHEXT, case-insensitive paths). Wine crashed
in the agent VM. No real Windows run yet.

## PowerShell-only testing (pwsh on Linux/macOS)

We do not need to emulate Windows to test the PowerShell scripts
themselves. PowerShell 7 (`pwsh`) runs on Linux/macOS, and the
`.ps1` scripts are cross-platform: on Windows they use
`.venv\Scripts\python.exe` / `ledger.exe`; under pwsh on Linux/macOS
they use `.venv/bin/python` / `.venv/bin/ledger`.

```bash
pwsh -File scripts/powershell-check.ps1            # parse all + verify + e2e
pwsh -File scripts/powershell-check.ps1 -ParseOnly # parser only
pwsh -File scripts/verify.ps1
pwsh -File scripts/e2e.ps1
pwsh -File scripts/bootstrap.ps1   # in a fresh clone/temp copy
```

Checked 2026-12-15 with PowerShell 7.4.6 (official linux-x64 tarball)
on Ubuntu 24.04: all `scripts/*.ps1` parse, `verify.ps1` and
`e2e.ps1` pass, and `bootstrap.ps1` works in a temp copy. CI also
runs `powershell-check.ps1 -ParseOnly` on every OS.

What pwsh-on-Linux proves: script syntax, control flow, exit-code
handling, venv/python selection logic, and that the test suite passes
when launched from PowerShell.

What it does NOT prove: Windows PATHEXT resolution, `.cmd` shim
quoting, conhost/Windows Terminal TTY behavior for confirm/override,
execution policy, registry, or Windows PowerShell 5.1 quirks. Those
still need GitHub Actions `windows-latest` or the owner's PC.

First real evidence, in order of preference:

1. GitHub Actions `windows-latest` green.
2. Owner Windows PC smoke checklist green.
3. Evaluation VM on owner's Mac/Windows, after checking eval terms.
