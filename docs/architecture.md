# Architecture

Agent Work Ledger is a deterministic, local-only work ledger for AI coding
agents. Python >= 3.11, standard library only, SQLite + FTS5 storage,
Linux/macOS/Windows. No external network service (Windows writer is loopback-only), no LLM in the core loop.

**The agent works. The harness captures and intercepts identifiable
repetition. The deterministic projection remembers. The database proves it.
The agent proposes, the user confirms, the system versions. A remote submit
is not a completed experiment. Unknown identity means unknown.**

Normative detail lives in [spec.md](spec.md). Machine-readable command,
hook, MCP, config, and invariant definitions live in
[../agent-manifest.json](../agent-manifest.json). Agent procedure lives in
[../AGENTS.md](../AGENTS.md).

## Design invariants

1. Capture can be deterministic; interpretation cannot. No LLM consolidator
   in v1; the Phase 4 consolidator is proposals-only and disabled by default.
2. The experiment guard is interceptive (`PreToolUse`), not consultive.
3. Unknown identity means unknown. Unknown never implies new or done.
4. False-positive blocking costs more than a missed duplicate, except exact
   high-cost remote work already running or unverifiable.
5. No claim is simply "confirmed". Every claim carries status, confirmation
   scope, evidence level, and version history.
6. Who confirms cannot be who proposes. Confirmation and override issuance
   are CLI-only, interactive-TTY, typed-code user actions. MCP has no
   confirm tool and no override tool.
7. The guard fails open. Timeout, budget overrun, or internal error allows
   execution and records `degraded_coverage` when possible. A broken guard
   must not break work.
8. Compaction must not erase the ledger view: a reduced index is reinjected
   after compaction.
9. Subagents are inside the guard boundary (session families share a
   `root_session_id`).
10. Experiment `status` and `remote_state` are different concepts.
11. No Databricks or ADF profile is declared correct before validation
    against a real environment. Poller output carries
    `"unvalidated_profiles": true`.
12. Secrets are redacted before storage and FTS indexing.

## Components

| Component | File | Role |
|---|---|---|
| CLI | `src/agent_work_ledger/cli.py` | `ledger` entry point, TTY confirmation/override gates, `doctor`, `--json` handling, exit codes |
| Core | `src/agent_work_ledger/core.py` | Capture, tasks, claims, experiments, guard decisions, search, overrides, retention |
| Database | `src/agent_work_ledger/db.py` | SQLite schema v2, WAL, FTS5, additive migrations (`PRAGMA user_version`) |
| Hooks | `src/agent_work_ledger/hooks.py` | Claude Code hook handler, prompt markers, fail-open guard, resume injection |
| Normalization | `src/agent_work_ledger/normalization.py` | Canonical argv identity, confidence `exact`/`probable`/`unknown`, statement normalization |
| Classifier | `src/agent_work_ledger/classifier.py` | Deterministic outcome classification from exit code / remote state / output patterns |
| Resume | `src/agent_work_ledger/resume.py` | Resume pack, overflow brief, reduced index, task index; explicit quotas and omission counts |
| MCP | `src/agent_work_ledger/mcp_server.py` | Stdio JSON-RPC query/propose server; responses capped at 8000 chars, redacted |
| Config | `src/agent_work_ledger/config.py` | `.ledger.yaml` subset parser and validation (no YAML dependency) |
| Remote parsing | `src/agent_work_ledger/remote.py` | Databricks/ADF submit and state parsing (hypotheses, unvalidated) |
| Redaction | `src/agent_work_ledger/redaction.py` | Secret redaction before storage/indexing |
| Writer daemon | `src/agent_work_ledger/writer.py` | Experimental single-writer daemon (Unix socket POSIX / TCP loopback Windows), priority lanes |
| PATH shims | `src/agent_work_ledger/shims.py` | Experimental command wrappers that record + pass through |
| Poller | `src/agent_work_ledger/poller.py` | Experimental async remote-state poller with backoff |
| Consolidator | `src/agent_work_ledger/consolidator.py` | Phase 4 optional external-command consolidator, proposals-only |

### Storage

Default database: `.agent-work-ledger/ledger.db` in the current directory.
Override with `--db PATH` (before the subcommand) or the
`AGENT_WORK_LEDGER_DB` environment variable (`LEDGER_DB` also accepted).
SQLite runs in WAL mode with a 250 ms busy timeout; a locked database still
permits reads and fail-open guard behavior. Schema migrations are additive
and preserve existing data. The overflow brief is written beside the
database as `overflow-<task_id>.md` whenever a resume pack is built with an
overflow directory.

### Capture paths

Three capture paths feed the same core, so records stay consistent:

- **Hooks** (`ledger hook`): prompts, markers, Bash tool calls/results,
  file edits, compaction checkpoints, session lifecycle.
- **CLI**: explicit `task-create`, `event-add`, `claim-add`,
  `experiment-record`, `sync-config`, and management commands.
- **Shims** (experimental): wrapped binaries record start/completion while
  preserving stdout, stderr, and exit code. A pending record created by the
  `PreToolUse` hook lets the shim claim the hook's reservation instead of
  double-recording.
- **MCP**: query plus claim proposal/link/request-confirmation only.

### Experiment identity and the guard

`normalization.py` canonicalizes a shell command into argv segments:
compound commands split on `&&`/`||`/`;`/`|`, ledger control variables
(`LEDGER_OVERRIDE`, etc.) stripped, known-tool flag order canonicalized
(`pytest`, `python`, `databricks`, `az`, `git`), `py.test` aliased to
`pytest`, and path tokens resolved against the working directory with file
identity considered. The identity hash covers the canonical form.

Confidence rules:

- `exact` — identity fully determined. Exact duplicates block.
- `probable` — identity likely but not certain (for example unknown tools).
  Probable duplicates warn and allow.
- `unknown` — identity cannot be determined (for example `$(...)` command
  substitution, shell keywords). Unknown always allows and proves nothing.

Guard decision summary (`check_experiment` in `core.py`):

| Prior state | Confidence | Decision |
|---|---|---|
| No prior experiment | any | `allow` |
| Unknown identity | `unknown` | `allow` (proves nothing) |
| `in_flight`/`submitted`, same session family | exact hash match | `block` |
| `in_flight`/`submitted`, same user + task (cross-family) | exact hash match | `block` |
| `in_flight`/`submitted`, other family/task | exact hash match | `warn` |
| `completed`/`failed` | `exact` | `block` |
| `completed`/`failed` | `probable` | `warn` |
| `completed_unclassified`, exit code 0 | `exact` | `block` |
| `completed_unclassified`, other | any | `warn` |
| `cancelled`/`abandoned` prior | any | `allow` (abandoned priors ignored) |

Reservations: an allowed `PreToolUse` creates an `in_flight` experiment
with a 30-minute TTL plus a 30-second pending record for shim coordination.
`experiment-heartbeat` extends the TTL by 1800 seconds. Expired reservations
become `abandoned` with reason `reservation TTL expired`. `PostToolUse`
completes the reservation row in place instead of inserting a duplicate;
duplicate hook delivery for the same session/identity/outcome is idempotent.

Overrides: user-issued in an interactive TTY, bound to identity hash + task,
900-second expiry, stored as a SHA-256 token hash, consumed exactly once
(`LEDGER_OVERRIDE=<token> <command>` or `--override-token`). An invalid,
expired, used, or mis-bound token leaves the block in place and says why.

Guard latency: default budget 150 ms (`guard_budget_ms` setting). Over
budget, the hook fails open and records `degraded_coverage`. Every guard
decision reports `latency_ms`.

### Claims, evidence, and versions

Claims are versioned rows: `claims` points at the current `claim_versions`
row; transitions that change evidence or outcome create a new version and
supersede the old one. Statuses: `proposed`, `testing`, `supported`,
`rejected`, `blocked`, `needs_interpretation`, `stale`, `superseded`.
Evidence levels: `model_assertion` (agent/consolidator), `user_assertion`
(user marker, config, or TTY confirmation), `test_result` (linked
experiment outcome). Confirmation scope (`none`, `unit`, `integration`,
`production`, ...) travels with the claim; scope `none` is never evidence.

Deterministic transitions: a linked experiment starting moves
`proposed → testing`; completion applies the `claim_tests` relationship
(`supports_if_passes`, `refutes_if_fails`, `supports_if_fails`,
`refutes_if_passes`, `informational`). Infrastructure, configuration,
timeout, and unknown outcomes move claims to `needs_interpretation` —
never to `supported` or `rejected`. Cosmetic statement reformatting does
not create a new version (statement normalization). Config-synced claims
keep provenance (`config_source_id`, `config_claim_id`); removed config
entries become inactive, history preserved.

Correction candidates: prompts matching correction hints without a
`/correction` marker become candidates. Only the user confirms a candidate,
via `ledger confirm-correction` in a TTY.

### Resume projection

The resume pack is a deterministic projection with explicit quotas:
blockers 3, rejected approaches 3, hypotheses 3, user decisions 5,
supported results 5, in-flight/submitted 10, exact experiments not to
repeat 5. Omitted counts are printed; the overflow brief carries the full
lists, guard metrics, recent events, and unknown-remote aging labels
(4 h: check state; 24 h: stale unknown; 7 d: very stale, treat as unknown,
not completed). After compaction, a reduced index (next action, rejected,
in-flight, do-not-repeat) is injected instead. If multiple active tasks
match the workspace, only a task index is injected — a wrong resume pack is
worse than none.

### Async remote jobs

`remote.py` detects `databricks jobs submit|run-now` and
`az datafactory pipeline create-run`. On submit with stdout present, the run
ID is extracted (`run_id` / `runId`); extraction failure sets
`run_id_extraction_failed=1` and `remote_state=unknown`. The experiment
stays `submitted` until the poller observes a terminal remote state
(`succeeded`/`failed`/`cancelled`), at which point
`completion_source=remote_state`, the deterministic classifier assigns the
outcome, and linked claims transition. Poller failures back off
exponentially (30 s doubling, capped at 3600 s) and never fabricate a
result. All Databricks/ADF profiles are hypotheses until validated against
real environments.

### Writer daemon, shims, consolidator (experimental)

- **Writer**: single-writer daemon over a Unix socket (POSIX) or authenticated TCP loopback (Windows)
  (`writer.sock` beside the DB), priority lanes `guard` (0) > `normal` (1)
  > `poller` (2), allow-listed operations only. Absent or dead socket →
  callers fall back to direct SQLite. The daemon is an optimization for
  write contention, never a hard dependency. Stale sockets are detected by
  ping and rebound.
- **Shims**: generated wrappers in `~/.agent-work-ledger/shims` for
  `databricks`, `az`, `pytest` by default. Recursion guarded by
  `LEDGER_SHIM_ACTIVE`; kill switch means transparent passthrough; signal
  exits map to `128 + signal`.
- **Consolidator**: external command receives bounded JSON (20 000 chars)
  on stdin and returns `{"proposals": [{"statement": ...}]}`. At most 10
  proposals stored, always as `proposed` claims with `model_assertion`
  evidence. Timeout or failure fails open and stores nothing. Disabled
  unless `--command` is passed or `consolidator_command` is set.

### Kill switch and doctor

`ledger kill-switch on` stops resume injection and guard blocking; with
observe-only on (the default), tool calls are still recorded as
`tool_call_observed`. `ledger doctor --json` checks Python version, package
version, DB integrity, FTS5 queryability, config validity, hooks example
presence, kill-switch state, DB writability, and writer status. Doctor
exits 0 even when a check fails — read the `checks` array.

### Exit codes and JSON

Most commands print JSON. `--json` is accepted globally (before the
subcommand) and after subcommands that define the flag; `resume --json`
wraps the pack in an object. Exit codes: `0` success (including guard
`block` decisions, hook fail-open, and doctor check failures), `1` known
user error (unknown claim/candidate, invalid config, confirmation code
mismatch), `2` TTY-requirement failure, database/OS error, or argparse
usage error. Full per-command detail: [../agent-manifest.json](../agent-manifest.json).

## Diagrams

Each diagram exists as an editable draw.io file and as a Mermaid equivalent
below.

### Architecture overview

[diagrams/architecture-overview.drawio](diagrams/architecture-overview.drawio)

```mermaid
flowchart LR
    user["User (TTY: confirm, override)"] --> cli["ledger CLI"]
    agent["AI coding agent + subagents"] --> hooks["Claude Code hooks<br/>ledger hook"]
    agent --> mcp["MCP server<br/>query + propose only<br/>NO confirm tool"]
    cli --> core["Ledger core<br/>capture, claims, guard,<br/>normalization, classifier"]
    hooks --> core
    mcp --> core
    hooks --> resume["Resume projection<br/>pack / overflow / reduced"]
    resume --> db[("SQLite + FTS5<br/>.agent-work-ledger/ledger.db")]
    core --> db
    writer["Writer daemon (experimental)<br/>Unix socket / TCP loopback, priority lanes"] -.-> core
    shims["PATH shims (experimental)"] -.-> core
    agent --> shims
    poller["Poller (experimental,<br/>profiles UNVALIDATED)"] -.-> core
    poller --> remote["Databricks / ADF"]
    consol["Consolidator (Phase 4)<br/>proposals-only, disabled"] -.-> core
    kill["Kill switch"] -.-> hooks
```

### Session lifecycle

[diagrams/session-lifecycle.drawio](diagrams/session-lifecycle.drawio)

```mermaid
flowchart TD
    start["SessionStart hook"] --> kill{"Kill switch ON?"}
    kill -- yes --> none["No injection, no blocking<br/>observe-only capture"]
    kill -- no --> resolve["Resolve task<br/>explicit > LEDGER_TASK_ID ><br/>repo_path > latest active > provisional"]
    resolve --> ambig{"Multiple tasks match?"}
    ambig -- yes --> index["Inject task index only"]
    ambig -- "no, startup/resume/clear" --> pack["Inject resume pack"]
    ambig -- "no, source=compact" --> reduced["Inject reduced index"]
    pack --> prompt["UserPromptSubmit<br/>capture + markers"]
    index --> prompt
    reduced --> prompt
    prompt --> pre{"PreToolUse Bash<br/>guard check"}
    pre -- "allow / warn" --> run["Command runs<br/>in_flight reservation"]
    pre -- block --> deny["Deny: change experiment<br/>or ask user for override"]
    run --> post["PostToolUse / Failure<br/>record outcome"]
    post --> prompt
    prompt --> compact["PreCompact checkpoint"]
    compact --> reduced
    post --> end["SessionEnd"]
```

### Experiment guard flow

[diagrams/experiment-guard-flow.drawio](diagrams/experiment-guard-flow.drawio)

```mermaid
flowchart TD
    cmd["Bash command"] --> kill{"Kill switch ON?"}
    kill -- yes --> allow0["Allow (observe-only)"]
    kill -- no --> norm["Normalize command<br/>canonical argv + identity hash"]
    norm --> conf{"Identity confidence?"}
    conf -- unknown --> allow1["ALLOW<br/>unknown proves nothing"]
    conf -- "exact / probable" --> prior{"Prior experiment<br/>same identity_hash?"}
    prior -- no --> allow2["ALLOW + reservation"]
    prior -- yes --> state{"Prior status?"}
    state -- "completed/failed + exact" --> block1["BLOCK exact duplicate"]
    state -- "completed/failed + probable" --> warn1["WARN probable duplicate"]
    state -- "in_flight/submitted<br/>same family or user+task" --> block2["BLOCK already in flight"]
    state -- "in_flight/submitted<br/>other family" --> warn2["WARN in flight elsewhere"]
    block1 --> override{"Valid one-time<br/>override token?"}
    block2 --> override
    override -- yes --> allow3["ALLOW once, token consumed"]
    override -- no --> deny["DENY"]
    norm -. "error / over 150ms budget" .-> failopen["FAIL OPEN +<br/>degraded_coverage event"]
```

### Claim lifecycle

[diagrams/claim-lifecycle.drawio](diagrams/claim-lifecycle.drawio)

```mermaid
stateDiagram-v2
    [*] --> proposed: agent MCP / user marker / config / consolidator
    proposed --> testing: linked experiment starts
    testing --> supported: relationship satisfied (test_result)
    testing --> rejected: relationship refuted (test_result)
    testing --> needs_interpretation: infra / config / timeout / unknown
    proposed --> rejected: /reject marker
    proposed --> blocked: blocker recorded
    proposed --> stale: statement or config changed
    supported --> stale: identity changed
    stale --> superseded: new version created
    proposed --> proposed: user TTY confirmation<br/>(evidence=user_assertion, new version)
    needs_interpretation --> testing: new linked experiment
```

### Data model

[diagrams/data-model.drawio](diagrams/data-model.drawio)

```mermaid
erDiagram
    tasks ||--o{ sessions : "task_id"
    tasks ||--o{ events : "task_id"
    events ||--|| events_fts : "FTS5 indexed text"
    tasks ||--o{ claims : "task_id"
    claims ||--o{ claim_versions : "claim_id, current_version_id"
    claims ||--o{ claim_tests : "claim_id"
    claim_tests }o--o| experiments : "experiment_id / matcher"
    tasks ||--o{ experiments : "task_id"
    experiments ||--o{ session_pending_experiment : "experiment_id"
    tasks ||--o{ overrides : "task_id + identity_hash"
    tasks ||--o{ correction_candidates : "task_id"
```

Tables: `tasks`, `sessions`, `events`, `events_fts` (FTS5), `claims`,
`claim_versions`, `claim_tests`, `experiments`,
`session_pending_experiment`, `correction_candidates`, `overrides`,
`settings`, `users`, `schema_migrations`. Key experiment fields:
`identity_hash`, `identity_confidence` (`exact|probable|unknown`), `status`,
`outcome_class`, `remote_system`, `remote_run_id`, `remote_state`,
`heartbeat_at`, `expires_at`, poller backoff fields. Override tokens are
stored only as `token_hash`. See the drawio file for per-table columns.

### Async remote jobs

[diagrams/async-remote-jobs.drawio](diagrams/async-remote-jobs.drawio)

```mermaid
flowchart TD
    submit["Submit remote job<br/>databricks jobs submit/run-now<br/>az datafactory pipeline create-run"] --> parse["Parse submit stdout<br/>(unvalidated profile)"]
    parse --> extracted{"Run ID extracted?"}
    extracted -- yes --> submitted["status=submitted<br/>remote_state=submitted<br/>NOT completed"]
    extracted -- no --> unknown["remote_state=unknown<br/>run_id_extraction_failed=1"]
    submitted --> poller["Poller run-once / daemon<br/>backoff on failure"]
    poller --> state{"Remote state?"}
    state -- "submitted / running" --> submitted
    state -- unknown --> aging["Unknown aging labels<br/>verify manually"]
    unknown --> aging
    state -- "succeeded / failed / cancelled" --> terminal["Terminal: completion_source<br/>= remote_state, classify outcome"]
    terminal --> claims["Linked claims transition"]
    submitted -. "exact resubmit attempt" .-> block["Guard BLOCK<br/>same user+task / family"]
```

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
