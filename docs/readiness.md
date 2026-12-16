# Readiness scorecard

An honest, evidence-graded answer to "can I depend on this yet?" — updated
as evidence lands, never as enthusiasm rises. Last assessed: **2026-12-15**,
after CI run 8. Ready-to-depend moved **7.0 → 7.5**: the full 7-job CI
matrix is now observed green in one run ([run 8](https://github.com/AlbertoOropeza/agent-work-ledger/actions/runs/49618651402),
head `11dfea9`). Fit stayed at 8. The decisive remaining evidence is
still missing: a real pilot, a live Claude Code hook session, and a
first run on a user's own Windows machine.

## Scores

| Dimension | Score | Meaning |
|---|---|---|
| Fit for the original problem | **≈ 8/10** | Directly targets agent-maintained-JSON token waste, memory left to the model, and next-day repetition: automatic capture, deterministic resume, interceptive guard, evidence-scoped claims. |
| Ready to depend on daily | **≈ 7.5/10** | Core is tested locally and the full 7-job CI matrix (Ubuntu + Windows × Python 3.11/3.12/3.13, macOS × Python 3.12) is observed green in run 8, but the decisive evidence — a real multi-day pilot, a live Claude Code hook session, and a first run on a user's own Windows machine — does not exist yet. |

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
| Core capture / resume / guard / claims | Validated (local) + Ubuntu CI | Unit + e2e suite green locally (192 tests incl. wiring/CI regressions, verify + e2e green 2026-12-15), full 7-job CI matrix green in run 8 (Ubuntu + Windows × 3.11/3.12/3.13, macOS × 3.12; macOS 3.11 also green in earlier runs), simulated multi-day scenarios, dogfood + stability reports; claim transition/evidence/sync-config/metrics wired end-to-end in tests | No real multi-day pilot yet |
| Secret redaction, kill switch, fail-open guard | Validated (local) | Hardening tests; degraded-coverage events recorded | Adversarial review welcome |
| Confirmation / override TTY gates | Validated (local) | Non-TTY, piped, and env-token paths fail closed in tests | Not a same-OS-user security boundary (by design, documented) |
| OpenCode MCP | Validated | Real client connected (opencode 1.19.6, `mcp list` OK) | OpenCode plugin hooks/resume injection still best-effort; V2 plugin API not ported |
| Claude Code config / MCP | Partially validated | Real CLI 2.1.347 doctor OK | MCP pending user approval; live hook session needs auth — hooks firing in a real session unobserved |
| Cline adapter | Simulated | Payload fixtures from public docs; defensive, fail-open | Real Cline run unvalidated; field names may drift |
| PowerShell scripts | Observed (CI) | pwsh 7.4.6 on Linux parse + run; [CI run 3](https://github.com/AlbertoOropeza/agent-work-ledger/actions/runs/49586698809) windows-latest Python 3.11/3.12/3.13 all passed PowerShell parse, `verify (Windows)`, and `e2e (Windows)` on real Windows runners | PATHEXT/TTY/execution policy on a user's own machine still unproven |
| Writer daemon / PATH shims / poller | Simulated + local + CI-observed | Local tests, fail-open import paths, priority lanes; CI exposed Windows shim streaming, macOS AF_UNIX path-length, writer start race, and stale TCP endpoint misclassified as busy — root-cause fixes with regressions (192 tests) are now observed green across the full CI matrix in run 8 | Experimental; real-tool (Databricks/ADF/BigQuery CLI) behavior unproven |
| Databricks shapes | Emulator-validated | MiniLake 1.9.3 + Databricks CLI/SDK submit/run/get/cancel shapes | Real Databricks unvalidated; emulator ≠ cloud |
| BigQuery shapes | Emulator-validated | goccy/bigquery-emulator v0.6.1 query/jobs insert/get/cancel | Real BigQuery unvalidated |
| ADF | Simulated | cloudemu factory create/read only; pipeline-run sub-resources unavailable | ADF pipeline-run lifecycle unvalidated anywhere |
| Azure Storage | Emulator smoke | Azurite blob smoke green | Not a ledger surface; context only |
| CI | Full 7-job matrix green (run 8) | [Run 1](https://github.com/AlbertoOropeza/agent-work-ledger/actions/runs/49571272742) (2026-12-15): Windows/macOS verify failed, Ubuntu 3.12 e2e flaked. Run 2 after fixes: Ubuntu matrix all green; macOS cancelled while queued; Windows verify 185 tests, 1 failure (stale TCP endpoint misclassified as busy), 3 skipped. [Run 3](https://github.com/AlbertoOropeza/agent-work-ledger/actions/runs/49586698809) at head `d5acc3b`: **Windows 3.11/3.12/3.13 all success** including PowerShell parse, verify, and e2e; **Ubuntu 3.11/3.12/3.13 all success**; **macOS 3.11 success**; macOS 3.12/3.13 **cancelled while queued with no steps run and no runner assigned** — infrastructure cancellation, no evidence either way | Subsequent runs: Run 4: Ubuntu 3.13 `e2e` flaked again with `JSONDecodeError` on empty stdout (~1s), same symptom as run 1 Ubuntu 3.12 — a real flake, not infrastructure. Root-cause fix landed locally after run 4: e2e parses every subprocess JSON with command/rc/stdout/stderr diagnostics, CLI internal errors emit the JSON error contract instead of empty stdout, `writer stop` no longer reports stopped while the daemon may still hold the DB, and writer start polls through busy startup jitter; e2e stress 30/30 locally. Run 5: macOS 3.13 `verify` failed in `test_override_double_spend_and_pending_race` (191 tests, 1 failure; worker exit codes `[1,0,0,0,0,0,0,0]`), a concurrency flake under spawn contention. Local root-cause fix: override consumption, pending claim, event insert, and reservation expiry now take `BEGIN IMMEDIATE` before reading (deferred WAL SELECT-then-UPDATE can die with `SQLITE_BUSY_SNAPSHOT`, which busy_timeout does not retry), with bounded jittered retry on lock errors and exactly-one-winner conditional updates unchanged; guard checks no longer take a write lock when no reservation has expired; concurrency workers report tracebacks through the queue instead of dying silently. Local stress: 30/30 parallel runs plus 10/10 spawn-context runs. Run 6: Ubuntu 3.12 `e2e` failed when a generated override token began with `-` and was passed as `--override-token -GSr...`, which argparse reads as a missing argument; macOS 3.13 `test_locked_db_hook_fails_open_fast` took 4.116 s against its 4.0 s bound, because hook/guard atomic writes inherited the 3 s exactly-one-winner retry. Local fixes: generated override tokens carry an `ovr_` prefix and can never start with `-`, e2e passes the token in `--override-token=<value>` form, and a regression test proves legacy dash-leading tokens work via the equals form; `_atomic_write` budgets are now caller-specific — hook/guard maintenance (event writes, reservation expiry, override audit event) uses a 0.25 s fast deadline with a capped busy_timeout so a locked DB fails open in ~0.55 s locally, while override consumption and pending claim keep the 3 s exactly-one-winner budget. Local stress: 30/30 parallel concurrency + locked-hook runs. Run 7: every executed job green (Ubuntu + Windows full matrix); all three macOS jobs cancelled while queued (GitHub macOS arm64 capacity), including a re-run attempt. The matrix was then reduced to macOS × Python 3.12 only — pure-Python version coverage remains complete on Ubuntu + Windows, and macOS 3.11 had already been observed green in earlier runs. [Run 8](https://github.com/AlbertoOropeza/agent-work-ledger/actions/runs/49618651402) at head `11dfea9`: **full 7-job matrix green in one run** — Ubuntu 3.11/3.12/3.13, Windows 3.11/3.12/3.13, macOS 3.12, all success including verify + e2e | macOS × Python 3.13 has no green CI run (failed in runs 5–6 before fixes, then removed from the matrix for capacity); macOS coverage is one Python version per run plus prior 3.11 evidence |
| Semantic layer (JEPA+TF-IDF, experimental) | Validated offline, unproven in deployment | Held-out test (123 issues, identical v2–v4 split, 2 seeds): hybrid AUC 0.981, P/R 0.937; precision 0.913–0.952 at 5% prevalence / recall 0.51–0.55; warning-only integration + no-op tests | Below 0.9 precision at 1% prevalence; test easier than validation; supervised labels a deployed ledger lacks; domain transfer unproven; weights not yet published as release asset. See [semantic-layer.md](semantic-layer.md) |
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
3. **First run on a user's own Windows machine** — CI runners are now
   observed green (run 3), but bootstrap, setup, doctor, one blocked
   duplicate, and kill switch on a real user profile, with its
   PATHEXT/`.cmd`/TTY/execution-policy realities, remain unproven.
4. **Real Cline run** (and OpenCode plugin hooks) to retire simulated
   payloads.
5. **Lifecycle drills** — uninstall leaves a clean tree, backup → restore
   → integrity-check round-trips, import/export round-trips.
6. **Real cloud validation** (Databricks, then ADF pipeline-run) — only
   with explicit budget approval; zero-spend until then. Emulator success
   must never be quoted as cloud success.
7. **Work-laptop use** — not a technical blocker at all: needs IT/security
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
- [ ] Windows smoke checklist passed on a user's physical/VM Windows (CI windows-latest green is necessary, not sufficient)
- [x] CI green on Linux/macOS/Windows in one run (run 8: full 7-job matrix green; macOS reduced to Python 3.12 for GitHub runner capacity, macOS 3.11 green in earlier runs)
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
