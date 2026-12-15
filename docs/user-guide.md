# User Guide

Agent Work Ledger keeps a deterministic local record of agent work —
tasks, decisions, claims, experiments — so a new session resumes instead
of repeating. Storage is a local SQLite database with FTS5 search. Nothing
leaves the machine.

New here? Start with [agent-quickstart.md](agent-quickstart.md) (5
minutes, expected outputs included). Agent procedure:
[../AGENTS.md](../AGENTS.md). Design: [architecture.md](architecture.md).

## Install and initialize

```bash
git clone <repo-url> agent-work-ledger
cd agent-work-ledger
bash scripts/bootstrap.sh
source .venv/bin/activate   # or use .venv/bin/ledger in place of ledger
ledger init
ledger doctor --json
```

`ledger init` creates `.agent-work-ledger/ledger.db` in the current
directory. Point every command at another database with `--db PATH`
(before the subcommand) or the `AGENT_WORK_LEDGER_DB` environment
variable. One database per project directory is the normal setup: run
`ledger init` in each project root.

`ledger doctor --json` reports Python version, package version, DB
integrity, FTS5, config validity, hooks example presence, kill-switch
state, DB writability, and writer status. Doctor exits `0` even when a
check fails — read the `checks` array. The `hooks_example` check only
passes from the repository root; elsewhere the check is a warning.

## Claude Code hooks

Merge `examples/claude-code-settings.json` into Claude Code settings. The
hooks then, automatically:

- inject the resume pack at `SessionStart` (reduced index after
  compaction),
- capture prompts and markers on `UserPromptSubmit`,
- intercept exact duplicate Bash experiments on `PreToolUse`,
- record outcomes on `PostToolUse` / `PostToolUseFailure`,
- checkpoint on `PreCompact`.

The guard fails open: a timeout, an internal error, or a guard slower
than the 150 ms budget allows execution and records a
`degraded_coverage` event. Watch the metric with `ledger status --json`.

### Prompt markers

Type markers at the start of a line in a prompt:

| Marker | Effect |
|---|---|
| `/decision <text>` | Record a user decision claim |
| `/reject <text>` | Record a rejected approach (agent must not repropose unchanged) |
| `/correction <text>` | Record a confirmed correction |
| `/next <text>` | Set the primary next action |

Prompts that look like corrections without a marker become correction
candidates; confirm one with `ledger confirm-correction <candidate_id>`
(interactive TTY, typed code).

## Daily workflow

```bash
ledger status --json                 # counts, guard metrics, kill switch
ledger task-create "Title" --objective "..." --next "Next action"
ledger task-list --json
ledger resume                        # deterministic resume pack
ledger resume --overflow             # full lists, metrics, recent events
ledger resume --reduced              # post-compaction index
ledger search "watermark" --json     # FTS5 over events + claims
ledger event-add "note text" --type note
```

Task resolution order: explicit `--task`, then `LEDGER_TASK_ID`, then an
active task mapped to the current directory, then the most recently
updated active task, then a new provisional task. Promote a provisional
task with `ledger task-promote <task_id> --title "Real title"`. If
multiple tasks match at session start, only a task index is injected —
set `LEDGER_TASK_ID` to disambiguate.

## Claims and confirmation

A claim is a statement with status, confirmation scope, evidence level,
and version history — never a bare fact.

```bash
ledger claim-add "Late partitions do not advance the watermark" --scope unit
ledger claim-list --json
ledger claim-list --status proposed --json
ledger claim-link-test <claim_id> unit-tests --relationship refutes_if_fails
```

- The agent proposes claims (MCP `ledger_create_claim`, evidence
  `model_assertion`). Proposals are hypotheses.
- Linked experiments move claims deterministically: start →
  `testing`; pass/fail applies the relationship → `supported`/`rejected`;
  infrastructure/configuration/timeout/unknown outcomes →
  `needs_interpretation`.
- Scope matters: a claim supported at `unit` scope is not production
  evidence. Scope `none` is never evidence.

Confirmation is yours alone. The agent runs
`ledger request-confirmation <claim_id>` and hands you a command; you run
it in an interactive terminal and type the shown code:

```bash
ledger confirm-claim <claim_id>      # TTY required; type the code
```

There is no MCP confirm tool, no token, and no non-interactive path.
Confirmation promotes evidence to `user_assertion` as a new claim
version; status does not change. This prevents accidental or routine
agent self-confirmation; it is not a cryptographic boundary against a
malicious process running as your OS user (see [spec.md](spec.md)).

## Experiment guard and overrides

Before a Bash experiment runs, the `PreToolUse` hook normalizes the
command (canonical argv, resolved paths, known-tool flag order) and
checks identity against prior experiments:

- **Exact duplicate** of a completed/failed experiment, or exact work
  already in flight in the same session family or for the same user+task:
  **blocked**.
- **Probable duplicate**, or exact work in flight in another family:
  **warned**, execution allowed.
- **Unknown identity** (command substitution, shell keywords): allowed,
  and proves nothing either way.

Check manually any time:

```bash
ledger experiment-check "pytest -q tests/test_batch_planner.py" --json
ledger experiment-record "pytest tests/test_batch_planner.py -q" --exit-code 0
ledger experiment-heartbeat <experiment_id>   # extend in-flight TTL
```

`experiment-check` exits `0` for allow/warn/block; read the `decision`
field.

To rerun a blocked command unchanged, issue a one-time override in your
terminal:

```bash
ledger override-issue "pytest -q tests/test_batch_planner.py" --reason "flake check"
LEDGER_OVERRIDE=<token> pytest -q tests/test_batch_planner.py
```

Tokens bind to experiment identity + task, expire in 900 seconds, are
stored hashed, and work exactly once. The agent cannot issue its own
override (non-TTY issuance exits `2`).

## Project configuration (`.ledger.yaml`)

Copy `examples/.ledger.yaml` or `examples/agent-session/.ledger.yaml` to
`.ledger.yaml` in the project root, edit paths, then:

```bash
ledger check-config --config .ledger.yaml   # exit 1 on error
ledger sync-config --config .ledger.yaml    # sync claim_tests into the DB
```

Fields: `project`, `declared_paths`, `watch_paths`, `matchers` /
`experiment_matchers`, and `claim_tests` entries (`id`, `statement`,
`experiment_matcher`, plus optional `confirmation_scope`,
`staleness_policy`, `relationship`, `required_scope`). Declared paths
must exist and stay inside the project root. The parser supports a
documented YAML subset only — scalar lists and `claim_tests` blocks, no
anchors, no nested maps beyond claim fields. Removed claim entries become
inactive; history is preserved. Re-running `sync-config` is idempotent;
cosmetic statement reformatting creates no new claim version.

## Remote jobs (Databricks / ADF) — experimental

Submits (`databricks jobs submit|run-now`,
`az datafactory pipeline create-run`) are recorded as `submitted`, never
completed. The poller checks remote state and completes the experiment
only on a terminal state:

```bash
ledger poller run-once --json
ledger poller daemon --interval 30 --max-iterations 10 --json
```

Profiles are hypotheses, unvalidated against real Databricks/ADF
environments; output always carries `"unvalidated_profiles": true`.
Unknown remote state stays unknown and ages in the resume pack (check at
4 h, stale at 24 h, very stale at 7 d — never treat aged unknowns as
completed). Validate run state in Databricks/ADF directly before
repeating a submit; the guard blocks exact resubmits while a run is
submitted for the same user+task.

## Optional subsystems

### Writer daemon

Serializes writes with priority lanes (guard > normal > poller): Unix
socket on Linux/macOS, authenticated TCP loopback on Windows
(`writer.endpoint.json` holds host/port/token). Optional: absent writer
means direct SQLite.

```bash
ledger writer status --json
ledger writer start --json
ledger writer stop --json
```

Windows install/shim/PATH details: `docs/windows-quickstart.md`.

### PATH shims

Wrappers that record experiments for tools the hooks cannot see, then run
the real binary preserving stdout/stderr/exit code.

```bash
ledger shim install --tools databricks,az,pytest --json
export PATH="$HOME/.agent-work-ledger/shims:$PATH"   # use the printed path_hint
ledger shim status --json
ledger shim uninstall --json
```

Kill switch on = transparent passthrough. Tools with no real binary on
`PATH` are reported under `missing` and not installed.

### Consolidator (Phase 4)

Disabled by default. Why: the deterministic core needs no LLM, network,
or extra cost; the external command receives task context, so enabling
it is an explicit user trust decision; and LLM output is probabilistic,
so it is stored only as proposals, never facts.

```bash
ledger consolidate status --json     # enabled? why disabled? how to enable
ledger consolidate enable --command "<external command>"
ledger consolidate --task <task_id> --json
ledger consolidate disable --json
```

`ledger consolidate --json` reports
`{"enabled": false, "proposals_stored": 0, ...}` until enabled (or a
one-off `--command` is passed). The external command receives
bounded JSON on stdin and returns proposals; at most 10 are stored, always
as proposed claims with `model_assertion` evidence. Proposals become
usable only after your confirmation or experiment evidence.

## Kill switch

```bash
ledger kill-switch status
ledger kill-switch on      # no injection, no blocking; observe-only capture
ledger kill-switch on --observe-only off
ledger kill-switch off
```

Use the kill switch when the ledger itself is in the way. Capture
continues observe-only by default, so history has no gap when you turn
the switch back off.

## Retention and deletion

```bash
ledger retention-run --days 90     # delete old raw events, keep claims/experiments
ledger delete-task <task_id>       # delete one task and all of its records
```

Retention exempts pinned tasks and keeps claims/experiments (the proof);
raw events older than the window are removed from `events` and FTS.
`delete-task` removes the task's events, experiments, claims, corrections,
pending records, and overrides, then writes a content-free audit event.
Both are destructive: name the exact target and confirm before running.

## Privacy

Local only. Secrets are redacted before storage and FTS indexing, event
text is capped at 20 000 characters, MCP responses are capped and
redacted, and override tokens are stored hashed. The database still
contains prompts, commands, and outputs — treat
`.agent-work-ledger/ledger.db` as sensitive project data and keep the
directory out of version control (the repo `.gitignore` already does).

## Troubleshooting

| Symptom | Fix |
|---|---|
| `ledger: command not found` | Run `bash scripts/bootstrap.sh`, or `PYTHONPATH=src python3 -m agent_work_ledger status --json` |
| Doctor `hooks_example` not ok | Run doctor from the repo root, or ignore after hooks are merged |
| Guard blocks a rerun | Change the experiment materially, or issue a one-time override (above) |
| Guard warns `probable duplicate` | Expected for unknown tools; proceed or change the command |
| `confirmation requires an interactive TTY` (exit 2) | Run `ledger confirm-claim` yourself in a terminal |
| `override issuance requires an interactive TTY` (exit 2) | Run `ledger override-issue` yourself in a terminal |
| `unknown claim` (exit 1) | Copy a real ID from `ledger claim-list --json`; check `--db` |
| `config not found` (exit 1) | Create `.ledger.yaml` from the examples, then `ledger check-config` |
| Hooks return `{}` for everything | Check `ledger kill-switch status`, hook JSON validity, `degraded_coverage` metric |
| Poller `unknown` count > 0 | Verify the run in Databricks/ADF; state stays unknown until proven |
| Shim `on_path: false` | Export the `path_hint` printed by `ledger shim install` |

Full error table with causes: [../AGENTS.md](../AGENTS.md) Section 19.
Command reference: [../agent-manifest.json](../agent-manifest.json).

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
