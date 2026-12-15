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
secret redaction + kill switch / fail-open guard.

No LLM consolidator in v1. Python >= 3.11, standard library only,
Linux/macOS (Windows out of scope for v1).

## Install

```bash
git clone <repo-url> agent-work-ledger
cd agent-work-ledger
pip install -e .
ledger init
```

Or run without installing:

```bash
PYTHONPATH=src python -m agent_work_ledger status
```

The database defaults to `.agent-work-ledger/ledger.db` in the current
directory; override with `--db PATH` or `AGENT_WORK_LEDGER_DB`.

## Quick start

```bash
ledger task-create "Fix batch planner" --next "Run late-partition test"
ledger claim-add "Late partitions do not advance the watermark" --scope unit
ledger experiment-record "pytest tests/test_batch_planner.py -q" --exit-code 0
ledger experiment-check "pytest -q tests/test_batch_planner.py"   # exact duplicate -> block
ledger sync-config          # sync claim_tests from .ledger.yaml
ledger resume               # --overflow / --reduced also available
ledger search "watermark"
```

## Claude Code hooks

Merge `examples/claude-code-settings.json` into your Claude Code settings.
Hooks capture prompts/tool calls, inject the resume pack at `SessionStart`
and after compaction, and intercept exact duplicate experiments in
`PreToolUse`. The guard **fails open**: timeout or internal error allows
execution and records degraded coverage. A broken guard must not break work.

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
ledger confirm-claim <claim_id>   # requires a TTY; type the shown code
```

Non-interactive invocation, piped stdin, and environment-variable tokens
fail without changing state. This prevents accidental/routine agent
self-confirmation; it is not a cryptographic boundary against a malicious
process running as the same OS user (see `docs/spec.md`).

## MCP server

```bash
ledger mcp   # stdio JSON-RPC: tools/list, tools/call
```

Tools: `ledger_status`, `ledger_search`, `ledger_experiment_check`,
`ledger_recent_events`, `ledger_open_items`, `ledger_create_claim`,
`ledger_link_claim_test`, `ledger_request_confirmation`. Responses are
capped and structured.

## Overrides

Exact-duplicate blocks can be overridden once, by the user only:

```bash
ledger override-issue "pytest -q tests/test_batch_planner.py"  # TTY required
LEDGER_OVERRIDE=<token> pytest -q tests/test_batch_planner.py  # consumed once
```

Tokens are bound to experiment identity + task, expire, and are stored hashed.
The agent cannot issue its own override (non-TTY issuance fails).

## Kill switch

```bash
ledger kill-switch on     # no injection, no blocking; capture observe-only
ledger kill-switch off
ledger kill-switch status
```

## Configuration

See `examples/.ledger.yaml` and `ledger check-config`.

## Docs

- `docs/spec.md` — consolidated specification
- `docs/testing.md` — simulation and test plan
- `docs/dogfood-report.md` — empirical dogfood findings and metrics

## Tests

```bash
PYTHONPATH=src python -m unittest discover -s tests -v
```

## Limitations

- Single-writer daemon, PATH shims, and the Databricks/ADF poller are later
  phases; async submit parsing exists but no tool profile is declared
  correct before real-environment validation.
- The guard prevents identifiable repetition, not creative forgetting;
  the resume pack mitigates that probabilistically.
- Windows is out of scope for v1.

## License

MIT. See `LICENSE`.
