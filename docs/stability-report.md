# Stability report

Date: 2026-12-14. Baseline: commit `83e03a6`, 44 tests.
Result: **64 tests passing** (`bash scripts/verify.sh`), including the
end-to-end lifecycle test (`bash scripts/e2e.sh`, ~4s, no network).

## Verdict criteria

Stable for local use when all hold:

1. Full test suite green, including e2e, on a fresh copy.
2. Final adversarial rounds find no new failures.
3. Hooks fail open on malformed input, locked DB, and corrupt DB.
4. No secret from the test corpus reaches DB/FTS/resume/search.
5. Duplicate experiments block; code edits unblock (no false blocks).
6. AI-friendly path works literally: fresh copy → `bash
   scripts/bootstrap.sh` → `ledger doctor` → task → status JSON → e2e.

All six hold. **Verdict: stable for local/personal use, ready to push.**
Not production-validated against real Databricks/ADF/Claude Code (below).

## Campaign methods

- Fuzz: normalization flag shuffles (idempotence, ledger vars excluded,
  unknown never exact), statement normalization, secret embeddings,
  FTS special chars/unicode/long queries, classifier exit/output matrix,
  hook payloads (wrong types, huge, unknown events), MCP JSON-RPC fuzz.
- Concurrency: multi-process override double-spend, pending-claim race,
  simultaneous hooks, confirm race, SQLite locked, kill -9 mid-write
  (integrity + events/FTS counts matched in all trials).
- Long simulation: 30 days, multiple tasks/sessions, code edits every
  3 days, remote submitted aging, retention, resume quotas. After fixes:
  blocked=80, allowed=10 (code-change days), resume max ~2.2k chars.
- Install/upgrade: fresh venv `pip install -e .`, paths with
  spaces/unicode, symlinks, schema v0/v1→v2 migration with data,
  corrupted DB, missing/invalid `.ledger.yaml`, path traversal config.
- Performance: 100k events — search p50 ~266ms (bm25; acceptable,
  noted), resume p50 ~0.5ms, guard p50 ~0.2ms in-process; normalization
  with 500 declared files p50 ~23ms. Hook CLI startup dominates (~96ms).
- Determinism: same event sequence twice → identical resume pack and
  search ordering (IDs stripped).

## Bugs found and fixed

1. **Redaction quadratic blowup**: connection-string regex hung >40s on
   100k-char input. Bounded quantifiers; 500k chars now ~0.1s.
2. `x-api-key:` and auth/access/refresh token headers not redacted.
3. Duplicate `PostToolUse` delivery created duplicate experiments.
4. MCP server crashed on non-object JSON lines; structuredContent uncapped.
5. Confirm claim/correction replay created spurious versions.
6. **Stale normalization cache** caused false exact blocks after code
   edits. Cache removed (normalization is ~0.05ms typical).
7. Locked DB delayed hooks ~5s. busy_timeout 250ms, read-first
   `ensure_user`, hook fails open.
8. Search missed claims (README example returned `[]`). Claims indexed
   into search results.
9. Corrupt DB produced a traceback. Clean error, JSON with `--json`,
   exit 2; hook still returns `{}`.
10. Config: inline lists unparsed; `../` paths escaping project root
    accepted. Both fixed.
11. Classifier: pytest exit 4/5 → configuration; exit 126/127 →
    configuration; oversized commands → unknown identity.
12. `consolidate --command` argparse dest collided with subcommand
    dest and silently did nothing. Fixed (found by e2e test).
13. Concurrent confirm-claim race raised UNIQUE constraint error.
    Confirm is now race-idempotent.
14. Writer daemon start failed without installed package on PYTHONPATH.
    Daemon spawn now propagates package path.

## Phase 3.5 / 4 implemented (experimental)

- Writer daemon: Unix socket, priority lanes guard > normal > poller,
  stale-socket handling, start/stop/status, direct-SQLite fallback.
- PATH shims: install/uninstall/status for databricks/az/pytest,
  kill-switch passthrough, recursion guard, exit code/stdout/stderr
  preserved, pending reconciliation, fake-binary tests.
- Poller: run-once/daemon, running→success/failure/cancelled,
  429 backoff, freshness fields, claim transitions, unknown aging.
  **Profiles unvalidated against real Databricks/ADF.**
- Phase 4 consolidator interface: external command, bounded JSON,
  proposals only (`model_assertion`, never facts), disabled by
  default, timeout/fail-open. No built-in LLM dependency.

## Remaining risks

- Databricks/ADF command/output profiles are hypotheses until run
  against real environments; run-ID extractors may need adjustment.
- Claude Code hook payload shapes simulated, not live-verified.
- Windows was out of scope at report time; since added (TCP-loopback writer, `.cmd` shims, PowerShell scripts, `tests/test_windows.py`, windows-latest CI).
- Search at 100k events ~266ms p50; fine locally, optimize if needed.
- TTY confirmation is an auditable user action, not a cryptographic
  boundary against a malicious same-user process.
- Read-only-directory test inconclusive in root VM; clean-error path
  covered via corrupt DB instead.
- CI (`.github/workflows/tests.yml`, Linux+macOS, Python 3.11–3.13)
  runs on push; not yet observed green on GitHub.

## Hardening update (external review)

- Claim evidence is closed-loop: supported/rejected versions store
  `evidence_identity_json` (canonical argv, env hashes, file hashes),
  `evidence_event_ids_json`, and `evidence_experiment_id`. Supported
  identity-tracked claims become `stale` on read or Edit/Write when an
  evidence file changes or disappears.
- Scope order is `none < unit < integration < production`. Contrary
  evidence rejects a supported claim only at equal/greater scope
  (link `required_scope`, defaulting to claim scope). Infrastructure,
  configuration, and timeout outcomes never contradict supported claims.
- Claim matchers are structured and argv-based: plain token, `tool:pytest`,
  `argv_contains:a,b`, `argv_regex:pattern`, or JSON
  `{"tool":"pytest","argv_contains":["test_x"]}`. Plain matchers match
  argv token/basename/stem, never substrings (`test` != `contest.py`).
- Task resolution is repo/branch scoped. Ambiguous scope returns a task
  index and guesses nothing; global fallback requires exactly one active
  task. Set `LEDGER_TASK_ID` to disambiguate.
- Async submit with empty stdout is `submitted`/`unknown` with
  `run_id_extraction_failed=1`, never completed. ADF factory/resource-group
  context is persisted from the submit command, `LEDGER_ADF_*` env, or
  `.ledger.yaml` (`adf_factory_name`, `adf_resource_group`); missing context
  is reported as `missing_context`, never polled with a bogus command.
- Shims fail open on import (POSIX exec fallback, Windows `.cmd` import
  check), preserve stdin/TTY/streaming, tee async stdout with bounded
  head+tail capture, and propagate `LEDGER_SESSION_ID`,
  `LEDGER_ROOT_SESSION_ID`, and `LEDGER_TASK_ID`.
- Poller writes route through the writer low-priority lane when the daemon
  is present, with direct-SQLite fallback. Writer priority reorders queued
  work only; running operations are not preempted. POSIX writer socket is
  chmod 0600.
- New commands: `ledger metrics --json` and
  `ledger verify-profiles --json` (fixture dry-run only; Databricks/ADF
  profiles remain unvalidated against real environments).
- CI: `.github/workflows/tests.yml` exists locally (Linux/macOS/Windows x
  Python 3.11-3.13) but the GitHub integration used for snapshot pushes
  lacks workflow-file permission. Manual step: repository owner adds that
  exact file via GitHub web UI or a PAT/OAuth token with `workflow` scope,
  then confirms the Actions run is green. Until then CI is not observed
  green; local `bash scripts/verify.sh` and `bash scripts/e2e.sh` are the
  verification gate.


## Emulator update (2026-12-15)

MiniLake 1.9.3 + Databricks CLI v1.31.0 + databricks-sdk 0.176.0:
`bash scripts/minilake-e2e.sh --require` green. Real CLI submit/run-now/
get-run/cancel shapes, shim capture, writer-routed poller transitions
(success/failed/running/cancelled), claim supported→stale, guard block,
kill-switch passthrough, resume/search/metrics. SDK warehouse + SQL
statement + saved-job run-now also green. Bug found: poller status calls
could record through a PATH shim; poller now sets `LEDGER_SHIM_ACTIVE=1`.
Captured shapes in `tests/fixtures/minilake-databricks-shapes.json`.
Azurite blob smoke green. LocalStack Azure preview service list excludes
Data Factory, so ADF remains simulated only. Databricks cloud, ADF,
Claude Code live hooks, and real Windows remain unvalidated.
See `docs/emulator-testing.md`.
