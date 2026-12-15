# Contributing

Thanks for helping make agent work survive the night. This project is alpha
and unusually honest about it — contributions that move a row in
[docs/readiness.md](docs/readiness.md) from *simulated* to *validated* are
the most valuable kind.

## Ground rules (the invariants)

These are design commitments, not preferences. A PR that breaks one needs a
spec discussion first ([docs/spec.md](docs/spec.md),
[docs/architecture.md](docs/architecture.md)):

1. **Deterministic core, no LLM required.** Capture, resume, guard, and
   claims must work with the standard library only and no network.
2. **Fail open.** A broken hook/guard/shim must never break the user's work;
   it records degraded coverage instead.
3. **Who confirms cannot be who proposes.** No MCP confirm/override tool, no
   bearer token; confirmation and override issuance stay CLI-only and
   interactive.
4. **Safe profile by default.** Anything networked, daemonized, or
   probabilistic is opt-in and labeled experimental.
5. **Honest evidence.** Emulator ≠ cloud, simulated ≠ live, local-green ≠
   CI-green. Docs and changelog must grade claims accordingly.
6. **Unknown means unknown.** Never guess a task, an identity, or a remote
   outcome to make output look complete.
7. **Zero spend by default.** Tests and scripts must not create billable
   cloud resources. Real-cloud validation needs explicit maintainer
   approval and a cleanup plan.

## Development setup

```bash
git clone https://github.com/AlbertoOropeza/agent-work-ledger
cd agent-work-ledger
bash scripts/bootstrap.sh        # .venv + editable install + init + doctor
source .venv/bin/activate
bash scripts/verify.sh           # unit tests + manifest/diagram validation
bash scripts/e2e.sh              # end-to-end, no network, no credentials
```

Windows: `powershell -ExecutionPolicy Bypass -File scripts\bootstrap.ps1`,
then `scripts\verify.ps1` / `scripts\e2e.ps1` — see
[docs/windows-quickstart.md](docs/windows-quickstart.md). Real-Windows test
reports are especially welcome; follow
[docs/windows-testing.md](docs/windows-testing.md) and say exactly what you
ran, on what build.

Python ≥ 3.11, standard library only at runtime. Please don't add runtime
dependencies without an issue discussion first.

## Making a change

1. Open an issue first for features, behavior changes, or anything touching
   the invariants above. Bug fixes with a failing test can go straight to a
   PR.
2. Branch from the default branch; keep the PR to one concern.
3. Add or update tests. Guard/claim/confirmation changes need negative
   tests (the path that must *fail*), not only happy paths.
4. Update the surfaces your change touches:
   - CLI commands/flags → `agent-manifest.json`, `AGENTS.md`, README command
     mentions, `docs/user-guide.md`;
   - behavior/evidence → `docs/readiness.md` grade, `CHANGELOG.md`
     `[Unreleased]`;
   - config → `examples/.ledger.yaml` and `ledger check-config` coverage.
5. Run `bash scripts/verify.sh` and `bash scripts/e2e.sh`; paste results in
   the PR. If you touched PowerShell, run the pwsh checks too and say
   whether they ran on real Windows or pwsh-on-Linux/macOS.
6. Fill in the PR template honestly — especially "evidence grade" and
   "what is still simulated/unvalidated".

## Reporting bugs

Use the bug-report form. The most useful reports include: OS + Python
version, agent + version (Claude Code / Cline / OpenCode), the exact
command, `ledger doctor --json` output (redact anything private — the
ledger redacts known secret shapes, but check before pasting), expected vs
actual, and whether the kill switch changes anything.

**Security issues do not go in public issues** — see
[SECURITY.md](SECURITY.md).

## Validation contributions (high value)

- A live Claude Code session with hooks firing (redacted transcript).
- A real Windows smoke run.
- A real Cline run against the adapter fixtures.
- A 7-day pilot report using [docs/pilot.md](docs/pilot.md) — failures
  included; a failed pilot is a successful experiment.
- Green CI confirmation once the workflow file lands upstream.

Report what you observed, not what you expected. "It worked" plus versions
and commands beats a long narrative.

## Style

- Match the surrounding code; small, boring, standard-library Python.
- Errors a user can act on; JSON output stays structured and capped.
- Docs in English, plain and specific; grade every readiness claim.
- Commit messages: imperative summary, body explaining *why* when it isn't
  obvious.

## Code of conduct

Participation is governed by [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).

## License

By contributing, you agree your contributions are licensed under the MIT
License ([LICENSE](LICENSE)).
