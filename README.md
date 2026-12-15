# Agent Work Ledger

Deterministic local work ledger for AI coding agents. It prevents session
amnesia from causing repeated technical work, lost decisions, and false
confidence.

**The agent works. The harness captures and intercepts identifiable
repetition. The deterministic projection remembers. The database proves it.
The agent proposes, the user confirms, the system versions. A remote submit
is not a completed experiment. Unknown identity means unknown.**

Phase 1–3: capture + SQLite/FTS5 + deterministic resume pack (quotas,
overflow, reduced post-compaction index, unknown-remote aging) + claims with
evidence/scope + deterministic outcome classifier + Claude Code hooks +
interceptive guard (exact-duplicate blocking, one-time user overrides,
reservation TTL/heartbeat, cross-family blocking) + MCP query server +
secret redaction + kill switch / fail-open guard. Phase 3.5 (experimental):
single-writer daemon, PATH shims, Databricks/ADF poller. Phase 4
(experimental): proposals-only consolidator, disabled by default.

No LLM consolidator in v1. Python >= 3.11, standard library only,
Linux/macOS/Windows. Windows: `powershell -ExecutionPolicy Bypass -File scripts\bootstrap.ps1`, then `.venv\Scripts\ledger.exe doctor --json`; see `docs/windows-quickstart.md`.

## Install

```bash
git clone <repo-url> agent-work-ledger
cd agent-work-ledger
bash scripts/bootstrap.sh   # creates .venv, installs, runs init + doctor
source .venv/bin/activate   # or use .venv/bin/ledger in place of ledger
ledger doctor --json
```

Or install manually / run without installing:

```bash
python3 -m pip install -e .
ledger init
PYTHONPATH=src python3 -m agent_work_ledger status --json
```

The database defaults to `.agent-work-ledger/ledger.db` in the current
directory; override with `--db PATH` (before the subcommand) or
`AGENT_WORK_LEDGER_DB`.

## One-command setup (safe profile)

```bash
ledger setup --agent claude --project .   # or --agent cline|opencode
ledger setup --agent claude --dry-run     # preview, writes nothing
ledger why-blocked "pytest -q tests"      # explain a guard decision
ledger pilot-report --json                # 7-day pilot metrics
```

Setup creates/reuses the task (repo+branch), generates `.ledger.yaml` from a
repo scan, merges hook/MCP config with backups, and runs doctor. Default is
hooks+resume+guard only; writer/shims/poller/consolidator stay opt-in.
Kill switch: `ledger kill-switch on`. Pilot protocol: `docs/pilot.md`.

## Readiness scorecard (honest)

| Area | Status |
|---|---|
| Core capture/resume/guard/claims | Tested, 108 tests, simulated multi-day |
| OpenCode MCP | Real client connected (opencode 1.19.6, `mcp list` OK) |
| Claude Code config/MCP | Real CLI 2.1.347 doctor OK; MCP pending user approval; live hook session needs auth |
| Cline | Simulated payloads only; real CLI not validated |
| PowerShell scripts | pwsh 7.4.6 on Linux parse+run; real Windows unvalidated |
| Databricks / BigQuery | Emulator-validated; real cloud unvalidated |
| ADF pipeline-run | Simulated only |
| Work-laptop use | Needs IT/security approval; not a technical decision |

Not 9/10 ready until: 7-day personal pilot passes `docs/pilot.md` criteria,
real Windows first run, and one live Claude Code session with hooks firing.

## Quick start

```bash
ledger task-create "Fix batch planner" --next "Run late-partition test"
ledger claim-add "Late partitions do not advance the watermark" --scope unit
ledger experiment-record "pytest tests/test_batch_planner.py -q" --exit-code 0
ledger experiment-check "pytest -q tests/test_batch_planner.py" --json  # decision=block
ledger sync-config          # sync claim_tests from .ledger.yaml
ledger resume               # --overflow / --reduced / --json also available
ledger search "watermark" --json
ledger status --json
ledger doctor --json        # exits 0 even on failed checks; read "checks"
```

Most commands print JSON; `--json` is accepted before the subcommand and
after subcommands that define it. `experiment-check` exits `0` for
allow/warn/block — read the `decision` field. Exit codes: `0` success,
`1` known user error (unknown claim, invalid config), `2` TTY-requirement
or database/usage error. Full reference: `agent-manifest.json`.
Five-minute walkthrough with expected outputs: `docs/agent-quickstart.md`.

## Claude Code hooks

Merge `examples/claude-code-settings.json` into your Claude Code settings.
Hooks capture prompts/tool calls, inject the resume pack at `SessionStart`
and after compaction, and intercept exact duplicate experiments in
`PreToolUse`. The guard **fails open**: timeout or internal error allows
execution and records degraded coverage. A broken guard must not break work.
Sample payloads and expected responses: `examples/agent-session/`.

Prompt markers:

- `/decision <text>` — record a user decision claim
- `/reject <text>` — record a rejected approach
- `/correction <text>` — record a confirmed correction
- `/next <text>` — set the primary next action

## Confirmation authorization

Who confirms cannot be who proposes. The agent may propose claims via MCP
(`ledger_create_claim`, evidence `model_assertion`) and request confirmation
(`ledger_request_confirmation`). There is **no MCP confirm tool** and no
bearer token. Confirmation is CLI-only and interactive:

```bash
ledger request-confirmation <claim_id>   # agent-safe; confirms nothing
ledger confirm-claim <claim_id>          # user only; TTY + typed code
```

Non-interactive invocation, piped stdin, and environment-variable tokens
fail without changing state. This prevents accidental/routine agent
self-confirmation; it is not a cryptographic boundary against a malicious
process running as the same OS user (see `docs/spec.md`).

## MCP server

```bash
ledger mcp   # stdio JSON-RPC: initialize, tools/list, tools/call
```

Tools: `ledger_status`, `ledger_search`, `ledger_experiment_check`,
`ledger_recent_events`, `ledger_open_items`, `ledger_create_claim`,
`ledger_link_claim_test`, `ledger_request_confirmation`. Responses are
capped (8000 chars), redacted, and structured. No confirm or override tool.

## Guard, overrides, kill switch

Exact duplicates block, probable duplicates warn, unknown identity allows
and proves nothing. Blocks can be overridden once, by the user only:

```bash
ledger override-issue "pytest -q tests/test_batch_planner.py"  # TTY required
LEDGER_OVERRIDE=<token> pytest -q tests/test_batch_planner.py  # consumed once
```

Tokens are bound to experiment identity + task, expire in 900 seconds, and
are stored hashed. The agent cannot issue its own override (non-TTY
issuance fails with exit `2`).

```bash
ledger kill-switch on     # no injection, no blocking; capture observe-only
ledger kill-switch off
ledger kill-switch status
```

## Optional subsystems (experimental)

```bash
ledger writer start|stop|status --json   # single-writer daemon (Unix socket; TCP loopback on Windows)
ledger shim install|uninstall|status --json  # PATH shims (databricks,az,pytest)
ledger poller run-once --json            # Databricks/ADF remote-state poller
ledger poller daemon --interval 30 --max-iterations 10 --json
ledger consolidate status --json         # proposals-only; disabled by default (see below)
ledger consolidate enable --command "<cmd>"  # explicit user opt-in
ledger consolidate disable --json
```

The writer daemon is an optimization, never a hard dependency (direct
SQLite fallback). Shims record experiments while preserving
stdout/stderr/exit code. The poller completes submitted remote experiments
only on terminal remote state; Databricks/ADF profiles are **unvalidated**
and poller output carries `"unvalidated_profiles": true`. The consolidator
stores external-command output only as proposed `model_assertion` claims.
It is disabled by default because the deterministic core needs no LLM,
network, or extra cost; the external command receives task context, so
enabling it is an explicit user trust decision; and LLM output is
probabilistic. Enable with `ledger consolidate enable --command "<cmd>"`,
check with `ledger consolidate status --json`, turn off with
`ledger consolidate disable --json`.

## Configuration

See `examples/.ledger.yaml`, `examples/agent-session/.ledger.yaml`,
`ledger check-config` (exit `1` on invalid config), and `ledger sync-config`.

## Commands

`init`, `status`, `task-create`, `task-list`, `event-add`, `search`,
`claim-add`, `claim-list`, `confirm-claim`, `confirm-correction`,
`request-confirmation`, `claim-link-test`, `experiment-record`,
`experiment-check`, `resume`, `sync-config`, `override-issue`,
`experiment-heartbeat`, `retention-run`, `task-promote`, `hook`, `mcp`,
`check-config`, `delete-task`, `kill-switch`, `doctor`,
`writer start|stop|status`, `shim install|uninstall|status`,
`poller run-once|daemon`, `consolidate`.
Machine-readable definitions: `agent-manifest.json`.

## Docs

- `AGENTS.md` — step-by-step agent procedure (decision tables, error fixes)
- `CLAUDE.md` — essentials, pointing to `AGENTS.md`
- `llms.txt` — documentation index for LLM tools
- `docs/agent-quickstart.md` — 5-minute walkthrough with expected outputs
- `docs/windows-quickstart.md` — Windows install, writer/shims, PowerShell scripts
- `docs/architecture.md` — design, invariants, Mermaid diagrams
- `docs/user-guide.md` — daily use, hooks, claims, overrides, troubleshooting
- `docs/developer-guide.md` — repo layout, module map, extension points
- `docs/spec.md` — consolidated specification
- `docs/testing.md` — simulation and test plan
- `docs/emulator-testing.md` — MiniLake/cloudemu/goccy/Azurite emulator validation, validated-vs-simulated matrix
- `docs/dogfood-report.md` — empirical dogfood findings and metrics
- `examples/agent-session/` — sample hook payloads/responses, resume pack

Diagrams (draw.io, Mermaid equivalents in `docs/architecture.md`):

- `docs/diagrams/architecture-overview.drawio`
- `docs/diagrams/session-lifecycle.drawio`
- `docs/diagrams/experiment-guard-flow.drawio`
- `docs/diagrams/claim-lifecycle.drawio`
- `docs/diagrams/data-model.drawio`
- `docs/diagrams/async-remote-jobs.drawio`

## Tests

```bash
bash scripts/verify.sh    # unit tests + manifest/diagram validation
bash scripts/e2e.sh       # end-to-end tests (no network, no credentials)
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## Limitations

- Writer daemon, PATH shims, and the Databricks/ADF poller are experimental;
  no Databricks/ADF tool profile is declared correct before
  real-environment validation.
- The consolidator is proposals-only and disabled by default; proposals are
  never facts without user confirmation or experiment evidence.
- The guard prevents identifiable repetition, not creative forgetting;
  the resume pack mitigates that probabilistically.
- Confirmation/override TTY gates prevent routine agent self-confirmation,
  not a malicious process running as the same OS user.
- Windows is supported (TCP-loopback writer, `.cmd` shims, PowerShell scripts); see `docs/windows-quickstart.md`. PTY-based e2e steps are POSIX-only.

## License

MIT. See `LICENSE`.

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
## Agent adapters

Claude Code, Cline, and OpenCode share one ledger database via additive adapters. See [docs/adapters.md](docs/adapters.md) and `examples/cline/`, `examples/opencode/`.
