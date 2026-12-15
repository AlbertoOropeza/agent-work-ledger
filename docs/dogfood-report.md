# Dogfood report: Phase 1 → Phase 2/3 hardening

Date: 2026-12-14 (local simulation)
Base: published Phase 1 commit `fc66c2e`
Method: use the ledger as its own use case, simulating Alberto's
data-engineering debugging workflow in a fresh temp project. No real
Claude Code, Databricks, or ADF; every external boundary was faked with
documented JSON shapes.

## Scenario

Fake project `batch-planner` with `.ledger.yaml`, git repo, and a
late-partition watermark bug.

- Fresh venv install: `pip install -e .` succeeds with build isolation.
  With `--no-build-isolation` it fails in a bare venv because setuptools is
  absent; README install path assumes normal pip build isolation.
- Session 1 (fake Claude Code hooks): `SessionStart`, prompt with a synthetic
  Databricks token plus `/decision`, `/reject`, `/next`, failing pytest
  (`PreToolUse`/`PostToolUseFailure`), `Edit`, passing pytest,
  `PreCompact`/`PostCompact`, `SessionEnd`.
- Session 2 ("next day"): `SessionStart` resume pack, exact duplicate with
  flags reordered, `python3 -m pytest` alias, probable missing-path command,
  unknown shell loop/substitution, new test selector.
- Claims: MCP `ledger_create_claim`, MCP confirm attempt, non-TTY CLI
  confirm, env-token confirm, PTY interactive confirmation.
- MCP stdio: `tools/list`, status, search, experiment check,
  request-confirmation.
- Fake `databricks` and `az` CLIs in temp PATH: submit success and
  extraction-failure variants.
- Kill switch on/off, malformed hook JSON, secret sinks, performance smoke
  with 10,000 seeded events.

## What worked before fixes

- Resume pack prevented amnesia: objective, primary next action, rejected
  Spark-streaming rewrite, user decision, and exact experiments not to repeat
  were all present on day 2.
- Exact duplicate with flags reordered was blocked.
- Unknown shell loop/substitution allowed without claiming novelty.
- MCP had no confirm tool; non-TTY and env-token confirmation failed with no
  state change; PTY confirmation promoted evidence to `user_assertion` and
  created claim version 2.
- Fake Databricks `run_id` and ADF `runId` extracted; status stayed
  `submitted`, never completed. Extraction failures set
  `remote_state=unknown` and `run_id_extraction_failed=1`.
- Kill switch suppressed injection/blocking and restored blocking after off.
- Malformed hook payload failed open with exit 0 and `{}`.
- Synthetic secret was absent from DB, FTS, resume pack, and search results.

## Bugs / friction found and fixed

1. **PostToolUse duplicated experiments.** PreToolUse created an in-flight
   reservation and PostToolUse inserted a second completed experiment, so the
   resume pack showed stale in-flight copies of finished work.
   Fix: terminal/submitted recording completes the matching in-flight
   reservation and claims its pending record.
2. **`python3 -m pytest` ≠ `pytest`.** The alias produced a different
   identity and matched the old failed run instead of the passing run.
   Fix: canonicalize `python -m pytest`/`py.test` to `pytest`.
3. **Identity ignored code content.** Rerunning after an edit could be a false
   exact duplicate. Fix: identity includes hashes of existing argv files and
   `.ledger.yaml` `declared_paths` files (≤1 MB).
4. **check-config dropped matchers/claim_tests.** The Phase 1 YAML subset
   parser returned `matchers: []` for a valid config and there was no
   config-claim sync CLI. Fix: parser handles `matchers`,
   `experiment_matchers`, and `claim_tests` blocks; added `ledger sync-config`;
   check-config validates claim fields and changed files outside declared
   paths.
5. **Override advertised but not issuable.** Guard said
   `override_available: true` with no issuance/validation flow. Fix:
   one-time override tokens bound to identity+task, stored hashed, expiring,
   consumed once; `ledger override-issue` requires an interactive TTY so the
   agent cannot issue its own override; `LEDGER_OVERRIDE=<token>` in the
   command is consumed by the guard and excluded from identity.
6. **Resume pack duplicated decisions** in both hypotheses and user
   decisions. Fix: marker decisions with scope=none render only as decisions.
7. **Ambiguous task resolution guessed.** Multiple active tasks in one repo
   silently picked the newest. Fix: SessionStart injects a task index and
   asks for explicit `LEDGER_TASK_ID`/task_id instead of guessing.
8. **PostCompact reinjected the full pack.** Fix: reduced ledger index after
   compaction; PreCompact checkpoint records next action.
9. **In-flight/unknown remote had no aging.** Fix: resume/reduced/overflow
   label age, stale-unknown thresholds (4h/24h/7d), and extraction failures.
10. **Reservations never expired; cross-family local jobs only warned.**
    Fix: TTL expiry to `abandoned`, heartbeat command, same-user/task
    cross-family in-flight/submitted blocks, subagent parent→root family
    resolution.
11. **No guard metrics/latency.** Fix: status metrics for blocks, warnings,
    overrides, degraded coverage, in-flight, unknown remote; guard decisions
    carry `latency_ms`; normalization cache; simulated guard delay over the
    150 ms budget fails open and records degraded coverage.
12. **MCP responses were text-only JSON.** Fix: `structuredContent` added
    alongside capped text content.

## Phase 2/3 additions

Phase 2 (resume hardening): task-resolution ambiguity index, provisional
task archival/promotion, overflow brief with unknown-remote and guard
metrics, in-flight aging, quotas/omissions retained, compaction checkpoint +
reduced index, `sync-config`, check-config improvements, retention run
(old raw events removed for unpinned tasks; claims/experiments retained).

Phase 3 (guard hardening): override issuance/validation, reservation
TTL/heartbeat, cross-family same-user/task blocking, subagent family
handling, guard latency/cache, fail-open timeout simulation,
warning/block/override metrics, completed-unclassified policy retained and
tested, linked claim proposed→testing in the reservation path.

Schema migrated to v2 (`overrides.token_hash`); v0/v1 migration tests pass.
Normalizer version bumped to 2 (identities from Phase 1 will not match new
identities; acceptable pre-1.0, noted as a limitation).

## Metrics from final rerun

- Experiments recorded: 10; events before seeding: 17; claims: 3
  (4 claim versions after PTY confirmation).
- Guard blocks in scenario: 4 (exact reordered, python alias, kill-switch-off
  recheck, plus one repeat check). Warnings: 0 in this scenario; probable and
  unknown commands were allowed because they had no prior matching experiment.
- Resume usefulness: day-2 pack contained objective, next action, rejected
  approach, decision, and both exact experiments; no stale in-flight section
  after the reservation-completion fix.
- Latency (this VM, CLI includes Python process startup):
  - guard CLI median ≈96 ms, p95 ≈102 ms (n=20)
  - resume with 10k seeded events median ≈102 ms
  - search with 10k seeded events median ≈105 ms
  - in-process guard median ≈0.06 ms, p95 ≈0.08 ms (n=100, warm cache)
  Interpretation: the guard logic is far under the 150 ms budget; process
  startup dominates hook latency. A daemon/shim would matter more than
  micro-optimizing normalization.
- Tests: 44 passing (28 Phase 1 + 16 Phase 2/3/dogfood regression tests).

## Remaining limitations

- No single-writer daemon, PATH shims, or Databricks/ADF poller yet
  (Phase 3.5, experimental). Async submit parsing is still unvalidated
  against real workspaces.
- Identity file hashing covers argv files and declared paths only; transitive
  imports outside declared paths can still produce false exact duplicates.
  Declare relevant paths in `.ledger.yaml`.
- Override issuance is TTY-gated friction, not a cryptographic boundary
  against a malicious same-OS-user process (same threat model as claim
  confirmation).
- Retention deletes old raw events; it does not compress/archive transcripts.
- Windows remains out of scope for v1.
- Normalizer v2 changes identity hashes versus Phase 1; old exact-duplicate
  history will not match new commands until re-recorded.

## Verdict

Ready to push as Phase 2/3 hardening. Next empirical step is a real
personal-project day: clone on the Mac Studio, install hooks, and measure
false blocks, warnings acted on, and resume-pack usefulness in a live
Claude Code session.
