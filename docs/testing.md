# Agent Work Ledger: Simulation and Test Plan

## Goal

Validate the implementation without requiring a real Claude Code session, Databricks workspace, or Azure Data Factory for every test run.

The strategy is to simulate every external boundary with deterministic fakes, recorded contract fixtures, virtual time, and fault injection. Real-environment validation remains a final smoke test, not the primary development loop.

## Test architecture

```text
Scenario DSL / pytest fixtures
        |
        +-- Fake Claude Code hook driver
        +-- Fake shell commands and PATH shims
        +-- Fake Databricks CLI
        +-- Fake Azure CLI / ADF
        +-- Fake MCP client
        +-- Virtual clock
        +-- Fault injector
        |
        v
Agent Work Ledger
  hooks -> guard -> writer -> SQLite -> projection -> resume pack
        |
        v
Assertions on decisions, DB state, events, latency, and generated context
```

## Core simulators

### 1. Fake Claude Code driver

Emits hook JSON payloads exactly as command hooks receive them:

- `SessionStart` with `startup`, `resume`, `clear`, `compact`
- `UserPromptSubmit`
- `PreToolUse` for Bash, Edit, Write, and subagent tools
- `PostToolUse`
- `PostToolUseFailure`
- `SubagentStart` / `SubagentStop` where supported by target host version
- `PreCompact` / `PostCompact`
- `SessionEnd`

The driver captures hook stdout, stderr, exit code, permission decision, additional context, and latency.

Required scenarios:

- new session injects resume pack;
- resumed session resolves correct task;
- ambiguous task injects task index, not wrong pack;
- compaction checkpoint and reduced-index reinjection;
- Bash command allowed, warned, blocked, overridden;
- Edit invalidates hash cache and marks supported claim stale;
- subagent command uses same root session family;
- hook timeout fails open and records degraded coverage;
- kill switch disables injection/blocking without breaking tools.

### 2. Fake shell and command corpus

Create a corpus of command strings with expected canonical identity and confidence.

Cases:

- flag reordering for known tools;
- unknown-tool order preservation;
- `python -m pytest` vs `pytest` vs `py.test`;
- relative vs absolute paths;
- symlinks and symlink target changes;
- `cd repo && pytest ...`;
- `bash -c "pytest ..."`;
- compound commands with `&&`, `;`, pipes;
- environment assignments;
- ledger control variables excluded from identity;
- quoting and whitespace;
- glob expansion;
- command substitution and shell loops -> unknown;
- nonexistent paths -> probable;
- `argv_contains` with `::test_name` selector;
- trailing slash path normalization.

Property tests:

- normalization is idempotent;
- equivalent known-tool commands hash equally;
- ledger variables never change identity;
- unknown commands never become exact by accident;
- secret environment values never appear in DB, logs, FTS, or resume pack.

### 3. Fake Databricks CLI

Implement an executable named `databricks` in a temporary PATH directory.

Supported simulated commands:

```bash
databricks jobs submit --no-wait --json @submit.json
databricks jobs run-now JOB_ID
databricks jobs get-run RUN_ID
databricks jobs get-run-output TASK_RUN_ID
databricks jobs cancel-run RUN_ID
```

State is stored in a JSON file controlled by the test.

Submit output variants:

```json
{"run_id": 123456789}
```

```json
{"run_id": 123456789, "number_in_job": 1}
```

Malformed variants:

- text output instead of JSON;
- JSON with missing run_id;
- run_id as string;
- extra logs before/after JSON;
- exit code non-zero with structured error;
- exit code 0 but empty stdout.

Get-run state sequence:

```text
PENDING -> RUNNING -> TERMINATED + SUCCESS
PENDING -> RUNNING -> TERMINATED + FAILED
PENDING -> RUNNING -> TERMINATED + CANCELED
RUNNING -> INTERNAL_ERROR
RUNNING -> SKIPPED
```

Assertions:

- submit returns experiment `submitted`, not completed;
- run ID extracted to primary `remote_run_id`;
- task run IDs stored in metadata;
- poller transitions only on terminal state;
- duplicate exact submit while running blocks same user/task;
- extraction failure sets `run_id_extraction_failed=true`;
- wrapper crash does not abandon remote job;
- poller failure degrades freshness to stale unknown.

### 4. Fake Azure CLI / ADF

Implement executable `az` in temporary PATH.

Supported simulated commands:

```bash
az datafactory pipeline create-run --factory-name F --name P --resource-group RG
az datafactory pipeline-run show --factory-name F --resource-group RG --run-id ID
az datafactory pipeline-run cancel --factory-name F --resource-group RG --run-id ID
```

Create-run output:

```json
{"runId": "2f7fdb90-5df1-4b8e-ac2f-064cfa58202b"}
```

Pipeline-run states:

```text
Queued -> InProgress -> Succeeded
Queued -> InProgress -> Failed
Queued -> InProgress -> Cancelled
InProgress -> Canceling -> Cancelled
```

Error variants:

- auth expired;
- throttling / rate limit;
- factory not found;
- pipeline not found;
- malformed JSON;
- run ID missing;
- poller receives 404 after submission;
- poller receives 500 repeatedly.

Assertions mirror Databricks: submitted is not completed, unknown state ages correctly, high-cost same-task duplicate blocks, and poller backoff/freshness rules hold.

### 5. Fake MCP client

Send JSON-RPC `tools/list` and `tools/call` requests over the same transport used by the implementation.

Test tools:

- `ledger_status`
- `ledger_search`
- `ledger_experiment_check`
- `ledger_recent_events`
- `ledger_open_items`
- `ledger_create_claim`
- `ledger_confirm_claim`
- `ledger_link_claim_test`
- `ledger_confirm_correction`

Critical authorization tests:

- agent creates claim as `model_assertion`;
- agent cannot confirm its own claim without user token;
- valid one-time user token confirms exactly once;
- expired/reused/wrong-claim token fails;
- correction confirmation follows same rule;
- MCP responses are capped and structured;
- invalid arguments return tool errors without corrupting DB.

### 6. Virtual clock

All TTL, heartbeat, polling, freshness, aging, and reservation expiry logic uses an injectable clock.

Scenarios:

- pending record claimed at 29s, expired at 31s;
- local reservation heartbeat extends TTL;
- remote job runs for 2 simulated hours;
- poller fails for 3 cycles with backoff;
- unknown remote state ages through 4h, 24h, 7d resume-pack rules;
- override token expires;
- provisional task archives after 14 days.

No test should sleep for real minutes or hours.

### 7. Fault injection

Inject failures at every boundary:

- writer queue saturated;
- writer process killed;
- SQLite locked;
- disk full simulation;
- hook process timeout;
- shim crashes before launch;
- shim crashes after remote submit;
- guard creates reservation, shim starts after pending expiry;
- duplicate shim claim race;
- transcript file truncated or malformed;
- config YAML invalid;
- `.ledger.yaml` relevant paths stale;
- hash cache stale;
- poller auth failure;
- remote API throttling;
- clock jumps forward/backward.

Expected behavior is explicit: fail open for normal work, never silently claim success, record degraded coverage, and preserve evidence.

## Scenario tests

### A. Session amnesia prevented

1. Session 1 creates task, claim, failed experiment, next action.
2. Session ends.
3. Session 2 starts in same repo/branch.
4. Assert resume pack contains objective, next action, rejected approach, unverified change, and experiment not to repeat.

### B. Exact duplicate blocked

1. Run pytest experiment successfully.
2. Run equivalent command with flags reordered.
3. Assert guard blocks, shows prior result, and override token works once.
4. Assert override event is visible in next resume pack.

### C. Probable duplicate warned

1. Change a file outside declared paths but imported by declared file.
2. Rerun experiment.
3. Assert identity downgrades to probable with reason and guard warns, not blocks.

### D. Claim lifecycle

1. Inline `claim_tests` creates proposed claim.
2. Linked experiment starts; claim moves to testing.
3. Test fails assertion with `refutes_if_fails`; claim rejected.
4. Infrastructure failure in another claim moves to needs_interpretation, not rejected.
5. Supported claim becomes stale after relevant code change.

### E. Subagent bypass prevented

1. Main session starts exact experiment.
2. Subagent in same family tries same experiment while in flight.
3. Assert block.
4. Other family same user/task remote job also blocks with override.
5. Different task warns.

### F. Async remote job

1. Fake Databricks submit returns run_id.
2. Assert status submitted.
3. Duplicate submit blocks.
4. Poller sees RUNNING, then TERMINATED/SUCCESS.
5. Assert completed only after terminal state.
6. Repeat with ADF Succeeded/Failed/Cancelled.

### G. Guard-shim reconciliation

1. Guard creates reservation and pending record.
2. Shim starts after pending TTL.
3. Shim creates its own reservation and submits remote job.
4. Reconciliation keeps guard experiment, supersedes shim experiment, copies run ID.
5. Conflicting outcomes surface needs_interpretation.

### H. Compaction

1. Long session accumulates blockers, claims, in-flight job.
2. PreCompact checkpoints.
3. PostCompact or SessionStart compact reinjects reduced index.
4. Assert next action, do-not-repeat experiments, and in-flight job survive.

### I. Confirmation authorization

1. Agent creates claim.
2. Agent tries to confirm without token; fails.
3. User token confirms once.
4. Reused token fails.
5. Claim version records evidence-level change.

## Performance tests

Measure guard latency under:

- empty ledger;
- 10k, 100k, 1M events;
- monorepo with 10k files;
- writer queue saturated with normal events;
- hash cache cold and warm;
- claim_tests lookup with many declarations.

Targets:

- p50 under 20 ms;
- p95 under 75 ms;
- hard timeout 150 ms with fail-open;
- no whole-tree synchronous hashing in guard path.

## Contract fixture policy

Fixtures are versioned and labeled by source:

```text
tests/fixtures/contracts/
  claude_code/
    session_start_startup.json
    pre_tool_use_bash.json
    post_tool_use_bash_success.json
    post_tool_use_failure.json
    pre_compact_auto.json
  databricks/
    jobs_submit_no_wait.json
    jobs_get_run_running.json
    jobs_get_run_terminated_success.json
    jobs_get_run_terminated_failed.json
  adf/
    pipeline_create_run.json
    pipeline_run_in_progress.json
    pipeline_run_succeeded.json
    pipeline_run_failed.json
  mcp/
    tools_list.json
    tools_call_create_claim.json
```

Each fixture records:

- source documentation or captured environment;
- CLI/product version when known;
- date captured;
- fields relied upon;
- fields intentionally ignored.

When real CLI output differs, update fixture and extractor together; do not silently broaden parsing until identity becomes guesswork.

## CI matrix

Run on Linux and macOS.

Python versions: minimum supported plus latest stable.

CI jobs:

- unit tests;
- normalization corpus;
- hook simulator scenarios;
- fake Databricks/ADF async scenarios;
- MCP authorization tests;
- concurrency and fault-injection tests;
- performance smoke tests;
- packaging test: clone, install, run demo, verify CLI and hooks.

## Real-environment smoke tests

Simulation does not replace final validation. Before declaring Phase 3.5 correct:

1. Run one real low-cost Databricks job.
2. Run one real low-cost ADF pipeline if available.
3. Capture actual stdout, stderr, exit code, and state transitions.
4. Verify headless poller authentication.
5. Verify duplicate blocking and override.
6. Run one full workday dogfood and measure false positives, warnings acted on, guard latency, and resume-pack usefulness.

## Definition of done for simulation coverage

The implementation is ready for public release when:

- all scenario tests pass in CI;
- fake CLI contracts cover success, failure, malformed output, auth failure, throttling, and unknown state;
- guard latency targets hold under load;
- no test requires real cloud credentials;
- demo repo clone/install/run works from clean environment;
- known limitations are documented honestly, especially creative forgetting and unvalidated remote profiles.


## Amendment: spec-promise coverage

The test suite is organized by spec promise, not only by component. Every promise below needs an explicit scenario or property test before the phase that depends on it ships.

### Confirmation authorization

Confirmation is CLI-only. There is no MCP confirm tool and no bearer user token.

Required attack tests:

- MCP `tools/list` does not expose `ledger_confirm_claim` or `ledger_confirm_correction`.
- Agent creates a claim as `model_assertion`.
- `ledger_request_confirmation` returns the exact statement and CLI command but does not change state.
- Non-interactive `ledger confirm-claim <id>` fails.
- Piped stdin fails.
- `LEDGER_USER_TOKEN=... ledger confirm-claim <id>` fails.
- Interactive TTY confirmation with wrong code fails.
- Interactive TTY confirmation with correct code succeeds once and creates a new claim version.
- Replaying the same confirmation does not create another version.
- Correction confirmation follows the same rules.

Threat-model note: this blocks accidental/routine self-confirmation. A malicious same-OS-user process with pseudo-TTY and filesystem access is outside the v1 boundary; stronger isolation would require a separate OS user, privileged daemon, or hardware-backed approval.

### Fail-open guard scenarios

Given/When/Then tests are mandatory:

1. Guard exceeds 150 ms: tool executes, agent sees no blocking error, degraded-coverage event is recorded.
2. Writer queue saturated: guard allows execution, reservation failure is recorded, normal events are dropped or deferred according to policy without blocking work.
3. Guard process crashes before decision: tool executes; when guard/writer recovers, crash/degraded coverage is recorded.
4. SQLite locked or unavailable: guard allows, capture degrades visibly in status, no false experiment history is invented.
5. Malformed hook payload: allow, record parse failure with redacted excerpt.

### Kill switch end-to-end

- Activating kill switch stops resume-pack injection.
- `PreToolUse` always allows and creates no reservations.
- Capture continues only if observe-only is configured.
- Shims pass through transparently with no pending claim or registration.
- Existing ledger data and pre-existing in-flight reservations remain intact and visible.
- Activation and deactivation events are recorded.
- Deactivating restores injection and guard blocking.

### Unknown identity

- Command with shell loop, command substitution, or unresolved expansion has identity confidence `unknown`.
- Guard allows it.
- Event is recorded as unknown, never as new or old.
- Resume pack does not claim novelty or repetition for unknown identity.
- Later exact command does not match the unknown record as an exact duplicate.

### Markers and decision creation

- `/decision X` creates claim with status `proposed`, evidence `user_assertion`, staleness `manual`, confirmation scope `none`.
- `/reject X` creates rejected claim with user assertion.
- `/correction X` creates correction candidate, not silent claim mutation.
- `/next X` updates primary next action.
- Marker-created decision appears in next session resume pack.
- `confirmation_scope=none` never renders as supported technical evidence.

### Deterministic outcome classifier

Corpus covers:

- exit 0 with expected output -> completed;
- exit 0 with empty stdout -> completed or completed_unclassified according to tool profile;
- non-zero assertion failure -> failed;
- non-zero infrastructure/config failure -> needs_interpretation;
- timeout -> failed or needs_interpretation according to profile, never refuted claim by default;
- exit 137 / signal termination -> completed_unclassified or needs_interpretation, not assertion failure;
- missing exit code -> completed_unclassified with outcome unknown;
- exact completed_unclassified with exit 0 blocks duplicate with override;
- exact completed_unclassified with non-zero/missing exit warns and allows.

### Resume pack quotas and overflow

- Maximum 3 blockers, 3 rejected approaches, and configured caps for claims/experiments.
- Omission counts are present when caps truncate.
- Overflow brief pointer is present when omitted material exists.
- In-flight/submitted experiments are not omitted by ordinary quotas.
- Unknown remote state aging changes rendering at 4h, 24h, and 7d.
- Rejected approach appears in rejected-approaches section; proxy metric records whether later sessions repropose it.

### Statement normalization and config provenance

- Whitespace-only YAML reformatting creates no claim version.
- Quote/apostrophe normalization creates no spurious version.
- Case-only change follows spec normalization and creates no version if defined cosmetic.
- Content change creates a new version.
- Punctuation change that changes meaning creates a new version; purely typographic punctuation follows normalization rules.
- Removing declaration marks config link inactive and preserves history.
- Re-adding declaration reactivates link without duplicating claim.

### FTS5 search quality

Fixture corpus with expected top-k results:

- exact term ranking;
- multi-term query;
- phrase query;
- special characters `"`, `*`, `AND`, `OR`, `NEAR` do not crash;
- no-result query returns empty structured response;
- result cap and reference-first truncation;
- compressed/archived transcript remains searchable according to retention policy;
- deleted task content is absent after FTS rebuild.

### Retention, deletion, and privacy

Virtual-clock tests:

- events older than retention window archive or compress according to policy;
- pinned tasks do not archive;
- `ledger delete-task` removes task events, claims, experiments, artifacts metadata, and FTS entries;
- deletion is audited without retaining deleted content;
- secrets are redacted in raw logs, DB, FTS, resume pack, MCP responses, and exports.

Secret corpus includes synthetic examples of:

- Databricks tokens;
- AWS access key IDs and session tokens;
- Azure client secrets and connection strings;
- database URLs with passwords;
- Bearer/JWT tokens;
- private key blocks;
- OAuth refresh tokens and cookies;
- generic `password=`, `secret=`, `token=` assignments.

Each corpus entry declares expected redaction in every sink.

### Schema migration

- Versioned DB fixtures for every released schema.
- Migration preserves users, sessions, tasks, events, claims, claim versions, experiments, and FTS search.
- Projections rebuild deterministically after migration.
- Failed migration leaves original DB untouched or restores backup.
- Downgrade behavior is explicit: supported or refused with clear error.

### Concurrency harness

Concurrency tests use real subprocesses, not only threads:

- Spawn N shims simultaneously against one pending record; exactly one claims it.
- Spawn N guard reservations for same exact experiment; exactly one wins, others block/warn according to family/task rules.
- Writer receives interleaved priority and normal events; priority reservations are not starved.
- Poller and shim update same experiment concurrently; terminal state is not overwritten by stale running state.
- Kill writer mid-transaction; DB remains consistent and recovery records degraded coverage.

### Contract fixture drift

- Fixtures declare product/CLI version and capture date.
- Optional canary job compares real CLI output shape against fixtures without blocking ordinary CI.
- Release checklist for Phase 3.5 requires real Databricks/ADF smoke output review.
- Parser tests fail when required fields move or change type; unknown extra fields are ignored only where spec allows.

### Check-config

`ledger check-config` tests:

- declared path does not exist;
- changed file outside declared paths;
- matcher that never matches known experiments;
- stale relevant paths downgrade identity with reason;
- suggested additions are deterministic and do not mutate config silently.

### Link-claim-test and MCP caps

- CLI `ledger claim-link-test` and MCP `ledger_link_claim_test` create the same link semantics.
- Invalid claim/experiment IDs fail without partial writes.
- MCP list/search/recent-events responses enforce caps, truncation markers, and reference-first structure.
- Oversized query results never return unbounded transcript text.

### Poller throttling and auth

- Fake Databricks/ADF returns 429; poller backs off exponentially with jitter under virtual clock.
- Auth failure marks freshness stale and surfaces action required; it does not mark job failed.
- Repeated 500s degrade to stale unknown after policy threshold.
- Recovery after throttling/auth failure resumes polling and updates freshness.

### Performance fixture generation

Large-ledger performance fixtures are generated by bulk SQLite inserts outside the writer path, then projections/FTS are rebuilt. CI uses 10k/100k events; nightly or manual benchmark uses 1M events. Guard latency is measured separately from fixture generation.

### Platform scope

Windows support added: PATH `.cmd` shims, TCP-loopback writer with token, PowerShell bootstrap/verify/e2e, simulated Windows-branch tests in `tests/test_windows.py`, and windows-latest CI. TTY confirmation requires interactive PowerShell/Windows Terminal; PTY e2e steps are POSIX-only.
