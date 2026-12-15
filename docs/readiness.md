# Readiness scorecard

An honest, evidence-graded answer to "can I depend on this yet?" — updated
as evidence lands, never as enthusiasm rises. Last assessed: **2026-12-15**,
after CI run 2 and the Windows TCP-writer endpoint fix. Scores did
not move: Ubuntu CI is observed green, but decisive real-world evidence
(pilot, live Claude Code, green Windows/macOS CI) still does not exist.

## Scores

| Dimension | Score | Meaning |
|---|---|---|
| Fit for the original problem | **≈ 8/10** | Directly targets agent-maintained-JSON token waste, memory left to the model, and next-day repetition: automatic capture, deterministic resume, interceptive guard, evidence-scoped claims. |
| Ready to depend on daily | **≈ 6.5/10** | Core is tested locally, but the decisive evidence — a real multi-day pilot, a live Claude Code hook session, a real Windows run, green CI — does not exist yet. |

These are judgment scores anchored to the evidence table below, not
percentages, benchmarks, or marketing. A score only moves when a row below
changes grade. **Target: 9/10 ready** — criteria at the bottom. Anything
not listed as validated is not claimed.

## Evidence grades

Three different claims are often conflated; this scorecard keeps them apart:

- **Implemented** — the mechanism exists in code. Says nothing about
  whether any caller reaches it.
- **Wired** — an end-to-end local test drives the real entry point
  (hook/adapter/CLI) through to the mechanism and asserts the effect,
  including no silent degraded-coverage fallback. `tests/test_wiring.py`
  covers claim transition, evidence identity/staleness, sync-config
  provenance, and metrics this way.
- **Observed** — exercised against the real external thing (real client,
  real emulator binary, real OS) with the result seen. Only observed
  evidence moves readiness scores.

Grades below: **Validated** = wired locally and, where an external
surface exists, observed against it; **Simulated** = wired against
fixtures/fakes modeled on public documentation; **Unvalidated** =
implemented at most, no external surface has confirmed it.

## Scorecard

| Area | Grade | Evidence | Gap |
|---|---|---|---|
| Core capture / resume / guard / claims | Validated (local) + Ubuntu CI | Unit + e2e suite green locally (188 tests incl. wiring/CI regressions, verify + e2e green 2026-12-15), Ubuntu CI matrix green in run 2, simulated multi-day scenarios, dogfood + stability reports; claim transition/evidence/sync-config/metrics wired end-to-end in tests | No real multi-day pilot yet |
| Secret redaction, kill switch, fail-open guard | Validated (local) | Hardening tests; degraded-coverage events recorded | Adversarial review welcome |
| Confirmation / override TTY gates | Validated (local) | Non-TTY, piped, and env-token paths fail closed in tests | Not a same-OS-user security boundary (by design, documented) |
| OpenCode MCP | Validated | Real client connected (opencode 1.19.6, `mcp list` OK) | OpenCode plugin hooks/resume injection still best-effort; V2 plugin API not ported |
| Claude Code config / MCP | Partially validated | Real CLI 2.1.347 doctor OK | MCP pending user approval; live hook session needs auth — hooks firing in a real session unobserved |
| Cline adapter | Simulated | Payload fixtures from public docs; defensive, fail-open | Real Cline run unvalidated; field names may drift |
| PowerShell scripts | Observed (CI, partial) | pwsh 7.4.6 on Linux parse + run; windows-latest CI runs executed verify/e2e scripts on real Windows | Run 2 Windows verify still failed one test (see CI row); green Windows run pending rerun. PATHEXT/TTY/execution policy on a user machine unproven |
| Writer daemon / PATH shims / poller | Simulated + local + CI-observed failures | Local tests, fail-open import paths, priority lanes; CI exposed Windows shim streaming, macOS AF_UNIX path-length, writer start race, and stale TCP endpoint misclassified as busy — root-cause fixes landed locally with regressions (188 tests) | Experimental; latest Windows fix not yet observed green in CI; real-tool behavior unproven |
| Databricks shapes | Emulator-validated | MiniLake 1.9.3 + Databricks CLI/SDK submit/run/get/cancel shapes | Real Databricks unvalidated; emulator ≠ cloud |
| BigQuery shapes | Emulator-validated | goccy/bigquery-emulator v0.6.1 query/jobs insert/get/cancel | Real BigQuery unvalidated |
| ADF | Simulated | cloudemu factory create/read only; pipeline-run sub-resources unavailable | ADF pipeline-run lifecycle unvalidated anywhere |
| Azure Storage | Emulator smoke | Azurite blob smoke green | Not a ledger surface; context only |
| CI | Ubuntu green; Windows red; macOS unobserved in run 2 | [Run 1](https://github.com/AlbertoOropeza/agent-work-ledger/actions/runs/49571272742) (2026-12-15): Windows/macOS verify failed, Ubuntu 3.12 e2e flaked. Run 2 after fixes: Ubuntu matrix all green; macOS jobs cancelled while queued (no evidence either way); Windows verify ran 185 tests with 1 failure and 3 skipped — `test_tcp_writer_lifecycle_and_token` kept a stale endpoint (`port: 1`, token `"x"`) because a Windows connect timeout was classified as a busy writer. Endpoint schema/token/port validation, refused-vs-busy probe separation, and authenticated-ping-only `running` status landed locally with regressions (188 tests, verify + e2e green) | Windows/macOS not observed green yet; next push must rerun all matrix jobs |
| Packaging / distribution | Wired (local) | `pyproject.toml` metadata, changelog, templates, release checklist; version 0.2.0 unified across manifest/`__init__`/pyproject | No published release, no PyPI package |
| Lifecycle tooling (setup profiles, uninstall, doctor --fix, import/export, completion, backup/restore, integrity, privacy) | Validated (local) | 15 product tests + 34 maintenance tests; fresh-copy bootstrap/setup/doctor/integrity/backup/export drill green | Real Windows and live-client lifecycle still unproven |

Detail: [emulator-testing.md](emulator-testing.md) (validated-vs-simulated
matrix), [windows-testing.md](windows-testing.md),
[dogfood-report.md](dogfood-report.md), [stability-report.md](stability-report.md),
[adapters.md](adapters.md).

## Remaining blockers (in order of decisiveness)

1. **7-day personal pilot** against [pilot.md](pilot.md) criteria — the
   only evidence that answers "does this solve the original problem for a
   real user?" Safe profile only; personal project only.
2. **One live Claude Code session** with hooks firing end-to-end
   (SessionStart injection, PreToolUse block, PostToolUse capture,
   compaction resume) — needs an authenticated session.
3. **Real Windows first run** — bootstrap, setup, doctor, one blocked
   duplicate, kill switch; PATHEXT/`.cmd`/TTY/execution-policy realities.
4. **Green CI observed** on the pushed workflow, all three OSes (Ubuntu green in run 2; Windows fix and macOS rerun pending).
5. **Real Cline run** (and OpenCode plugin hooks) to retire simulated
   payloads.
6. **Lifecycle drills** — uninstall leaves a clean tree, backup → restore
   → integrity-check round-trips, import/export round-trips.
7. **Real cloud validation** (Databricks, then ADF pipeline-run) — only
   with explicit budget approval; zero-spend until then. Emulator success
   must never be quoted as cloud success.
8. **Work-laptop use** — not a technical blocker at all: needs IT/security
   approval for local capture under approved-software/retention/monitoring
   policy. Do not pilot there without it.

## Pilot criteria (summary)

Full protocol: [pilot.md](pilot.md). Keep it only if most pass:

| Criterion | Pass |
|---|---|
| Exact identity coverage | ≥ 70% of experiments |
| False-block proxy (overrides / blocks) | ≤ 20% |
| Manual markers | ≤ 10 in the week |
| Resume pack | ≤ 6,000 chars (~1,500 tokens) |
| Degraded coverage events | 0 |
| Next-day resume | Start from the pack without re-exploring |
| Ritual time | < 5 min/day average |
| Repeated experiments | ≥ 1 real duplicate blocked or visibly avoided |

Fail honestly if packs are correct but useless, blocks annoy more than
repeats cost, or you drift back to manual JSON. A failed pilot is a
successful experiment.

## What 9/10 requires

All of the following, with evidence linked from this file:

- [ ] Pilot passes most criteria above, on a personal project, safe profile
- [ ] Live Claude Code hook session observed end-to-end
- [ ] Real Windows smoke checklist passed on physical/VM Windows
- [ ] CI green on Linux/macOS/Windows × supported Pythons, badge earned (Ubuntu green in run 2; Windows/macOS rerun pending)
- [ ] Cline validated against a real run, or explicitly de-scoped
- [x] Uninstall + backup/restore/integrity drills pass from a clean copy (local Linux)
- [ ] One tagged release cut via [release-checklist.md](release-checklist.md),
      version strings unified, changelog entry finalized
- [ ] No row in the scorecard above still graded "simulated" for a surface
      the README presents as supported

Explicitly **not** required for 9/10: real-cloud validation (poller stays
experimental and labeled), the LLM consolidator (stays opt-in), or
work-laptop approval (an organizational decision, not readiness).

## What we do not claim

- Emulator-validated ≠ cloud-validated. Simulated ≠ live. Local-green ≠ CI-green.
- The guard stops identifiable repetition, not creative forgetting.
- TTY confirmation stops routine self-confirmation, not a same-user attacker.
- Unknown identity means unknown — absence of a block proves nothing.
