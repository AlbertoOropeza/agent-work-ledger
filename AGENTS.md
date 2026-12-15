# AGENTS.md — Agent Work Ledger

Deterministic local work ledger for AI coding agents: SQLite + FTS5,
Python 3.11+, standard library only (add no dependency). CLI: `ledger`.
Default DB: `.agent-work-ledger/ledger.db` (override: `--db PATH` before
the subcommand, or `AGENT_WORK_LEDGER_DB`). Machine-readable command
list: `agent-manifest.json` — read it before inventing syntax. Copy IDs
character for character from output; never invent IDs or exit codes.

## Day one

```bash
bash scripts/bootstrap.sh        # creates .venv, installs, inits, doctors
bash scripts/verify.sh
.venv/bin/ledger setup --agent claude --project .   # or cline / opencode
.venv/bin/ledger doctor --json
.venv/bin/ledger status --json
```

Windows: `scripts\bootstrap.ps1`, then `.venv\Scripts\ledger.exe`;
see `docs/windows-quickstart.md`. If `ledger: command not found`, use
`.venv/bin/ledger` or activate the venv. Fallback:
`PYTHONPATH=src python3 -m agent_work_ledger status --json`.

Doctor exits 0 even on failed checks — read every `ok` in `checks`.
`db_integrity` or `fts5` false is a hard failure: stop, preserve the DB,
report the full JSON. `hooks_example` false outside the repo root is a
warning. Setup installs the safe profile only (hooks + resume + guard).

## Golden rules

1. Agent proposes. User confirms. System versions.
2. Never self-confirm: `confirm-claim`, `confirm-correction`, and
   `override-issue` are user-only, interactive-TTY commands. MCP has no
   confirm tool; do not look for one.
3. Exact duplicate experiment blocks; probable warns; unknown identity
   allows and proves nothing (not new, not done).
4. Remote submit is not completion; only a terminal remote state is.
5. Guard failure fails open and records degraded coverage — report it,
   never hide it. Kill switch on: no resume injection, no blocking.
6. Proposed claim is a hypothesis, not a fact. `scope=none` is never
   evidence. Consolidator output is proposals only, never facts.
7. Never evade a block: no rewording, wrappers, kill-switch toggling,
   direct DB edits, or deleting the DB. Material change or user override.

## Session start

```bash
ledger status --json
ledger resume
ledger task-list --json
```

- Kill switch `"on"`: report it; change it only on explicit user order.
- Start from the resume pack's primary next action. Never repropose a
  rejected approach without stating a material change first.
- In-flight/submitted experiments: check state before repeating;
  submitted means unfinished.
- Omissions listed: run `ledger resume --overflow`.
- Multiple tasks match: ask the user for a task ID; never guess. No
  task: `ledger task-create "TITLE" --objective "..." --next "..."`,
  save the returned `task_id` exactly.

## Experiments

Before running: `ledger experiment-check "<command>" --json` (hooks do
this automatically for Bash). Exit code is 0 for allow, warn, and block;
the `decision` field controls permission.

| Decision | Action |
|---|---|
| `allow` | Run it. If confidence is `unknown`, claim no novelty/duplication. |
| `warn` | State the `reason`; change materially, or proceed and record. |
| `block` | Stop. Run `ledger why-blocked "<command>"`; report prior ID + reason. Material change, or ask the user to run `ledger override-issue "<command>" --reason "..."` in a TTY and give you the one-time token (900s, single use, never reuse). |

After running: `ledger experiment-record "<command>" --exit-code <real
code>` (add short real `--stdout` when useful; never secrets). Long
experiments: `ledger experiment-heartbeat <experiment_id>` before the
30-minute reservation expiry. Search before reproposing anything:
`ledger search "<terms>" --json` (AND matching; empty proves nothing).

## Claims and markers

- Propose: `ledger claim-add "STATEMENT" --scope none|unit|integration|production`
  (`none` when unknown). Link test evidence before claiming it:
  `ledger claim-link-test <claim_id> <matcher> --relationship refutes_if_fails`.
- Request confirmation: `ledger request-confirmation <claim_id>` confirms
  nothing; hand the user the exact `ledger confirm-claim <claim_id>`
  command it prints, wait, then verify via `ledger claim-list --json`.
- Markers come from user prompts only; never fabricate one:
  `/decision TEXT` (proposed user-assertion claim), `/reject TEXT`
  (rejected approach), `/correction TEXT` (confirmed correction),
  `/next TEXT` (primary next action).

## Hooks and MCP

Hooks: `ledger hook` (Claude Code default), `--format cline`,
`--format opencode`; one JSON object in/out, always exit 0, malformed
input returns `{}`. PreToolUse `deny` = follow the block procedure;
allow-with-warning = follow warn. Guard budget 150ms; over budget fails
open with `degraded_coverage`. All agents share one DB, so duplicates
block across agents. See `docs/adapters.md`; per-agent skills/rules in
`examples/skills/`.

MCP: `ledger mcp` (stdio JSON-RPC). Tools: `ledger_status`,
`ledger_search`, `ledger_experiment_check`, `ledger_recent_events`,
`ledger_open_items`, `ledger_create_claim` (proposal only),
`ledger_link_claim_test`, `ledger_request_confirmation` (returns a CLI
command only). No confirm/override tool exists. Responses cap at 8000
chars; read `structuredContent` first; `isError: true` means failure.

## Configuration

`.ledger.yaml` (sample: `examples/agent-session/.ledger.yaml`; documented
YAML subset only). `ledger check-config` exits 1 on error; declared
paths must exist and stay inside the project root; every `claim_tests`
entry needs `id`, `statement`, `experiment_matcher`.
`ledger sync-config` syncs declared claims; removed ones go inactive,
history remains.

## Destructive commands

Only on explicit user instruction naming the exact target; repeat the
target back, wait for confirmation, run once, verify with
`ledger status --json`, report counts exactly:
`ledger delete-task <task_id>`, `ledger retention-run --days 90`,
`ledger shim uninstall --json`, `ledger writer stop --json`.

## Exit codes and common errors

`0` success (also guard block, hook fail-open, doctor with failed
checks). `1` known user error (unknown ID, invalid config, code
mismatch). `2` TTY requirement, DB open failure, argparse error
(`--db` goes before the subcommand).

- `confirmation/override requires an interactive TTY`: stop; the user
  runs it in a terminal. Never work around this.
- `unknown claim/candidate`: re-list, copy a real ID, check DB path.
- Override rejected: expired/used/wrong identity or task. Ask for a new
  token only with new evidence.
- `ledger hook` always `{}`: kill switch on, non-Bash tool, malformed
  input, or fail-open. Check `ledger kill-switch status` and metrics.

## Verify

```bash
bash scripts/verify.sh
bash scripts/e2e.sh    # after CLI changes
PYTHONPATH=src python3 -m unittest discover -s tests -v
python3 scripts/benchmark.py   # resume/guard/perf numbers, docs/benchmarks.md
```

Never claim pass after a non-zero exit; never delete a failing test to
get one. Do not push without explicit user instruction. End task
reports with Done / Verified (command -> exit code) / Blocked / Next.

## Experimental — quarantined, not day one

Do not enable any of these during a pilot (see `docs/pilot.md`) or
without explicit user approval. Details: `docs/architecture.md`,
`docs/emulator-testing.md`.

- Writer daemon (`ledger writer start|stop|status`): optional; absence
  never blocks work, direct SQLite is the fallback.
- PATH shims (`ledger shim install|uninstall|status`): user must put
  the shim dir first on PATH; uninstall after testing.
- Poller (`ledger poller run-once`, `ledger verify-profiles`): remote
  profiles are emulator/simulated-validated only — Databricks
  (MiniLake), BigQuery (goccy), ADF (factory CRUD only). Never claim
  cloud correctness. Unknown remote state stays unknown; never mark an
  experiment completed manually. Always bound daemon runs with
  `--max-iterations` unless the user asks otherwise.
- Consolidator (`ledger consolidate ...`): disabled by default because
  the deterministic core needs no LLM/network/cost and the external
  command receives task context — enabling is a user trust decision.
  Output is proposals only (max 10/run), never facts.

## Progressive disclosure

Start here, then: `docs/agent-quickstart.md` (agent procedure),
`docs/pilot.md` (7-day pilot), `docs/user-guide.md`,
`docs/adapters.md`, `docs/benchmarks.md`, `docs/architecture.md`,
`docs/spec.md`, `docs/developer-guide.md`, `docs/testing.md`,
`docs/emulator-testing.md`, `docs/windows-quickstart.md`.
