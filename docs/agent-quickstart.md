# Agent Quickstart (5 minutes)

Clone → install → init → doctor → hooks → task → resume → guard block →
override request. Every step shows the expected output shape. IDs
(`task_...`, `claim_...`, `exp_...`), paths, timestamps, and hashes differ
on every machine; copy IDs character for character from real output.

Prerequisites: Python >= 3.11, git, Linux or macOS.

## 1. Clone and install

```bash
git clone <repo-url> agent-work-ledger
cd agent-work-ledger
bash scripts/bootstrap.sh
bash scripts/verify.sh
```

Expected: both scripts exit `0`. Bootstrap creates `.venv`, installs the
package into `.venv`, and runs `.venv/bin/ledger init` plus
`.venv/bin/ledger doctor`. After bootstrap, either run
`source .venv/bin/activate` (then `ledger` works) or substitute
`.venv/bin/ledger` for `ledger` in every command below. Fallback if
bootstrap fails:

```bash
python3 -m pip install -e .
ledger status --json
```

Fallback without installing:

```bash
PYTHONPATH=src python3 -m agent_work_ledger status --json
```

## 2. Init

```bash
ledger init
```

Expected output (exit `0`):

```json
{
  "db_path": "/path/to/agent-work-ledger/.agent-work-ledger/ledger.db",
  "status": "initialized"
}
```

The database defaults to `.agent-work-ledger/ledger.db` in the current
directory. Override with `--db PATH` before the subcommand, or with the
`AGENT_WORK_LEDGER_DB` environment variable.

## 3. Doctor

```bash
ledger doctor --json
```

Expected output shape (exit `0` even when a check fails — read `checks`):

```json
{
  "ok": true,
  "db_path": "/path/to/agent-work-ledger/.agent-work-ledger/ledger.db",
  "checks": [
    {"name": "python", "ok": true, "detail": "3.12.3"},
    {"name": "version", "ok": true, "detail": "0.1.0"},
    {"name": "db_integrity", "ok": true, "detail": "ok"},
    {"name": "fts5", "ok": true, "detail": "events_fts queryable"},
    {"name": "config", "ok": true, "detail": "no .ledger.yaml (optional)"},
    {"name": "hooks_example", "ok": true, "detail": "examples/claude-code-settings.json"},
    {"name": "kill_switch", "ok": true, "detail": "off"},
    {"name": "db_writable", "ok": true, "detail": "/path/to/agent-work-ledger/.agent-work-ledger"},
    {"name": "writer", "ok": true, "detail": "{'running': False, 'socket': '.../writer.sock'}"}
  ]
}
```

Notes:

- Run doctor from the repository root, or `hooks_example` reports
  `"ok": false` with detail `not in cwd; see repo
  examples/claude-code-settings.json`, and top-level `ok` becomes `false`.
  Exit code stays `0`.
- `db_integrity` or `fts5` with `"ok": false` is a hard failure: stop,
  preserve the database file, report the full JSON.

## 4. Install Claude Code hooks

Merge `examples/claude-code-settings.json` into Claude Code settings. The
file wires `ledger hook` to `SessionStart`, `UserPromptSubmit`,
`PreToolUse` (Bash), `PostToolUse` (Bash|Edit|Write), `PostToolUseFailure`
(Bash), and `PreCompact`.

Manual hook smoke test (no Claude Code needed):

```bash
printf '%s' '{"hook_event_name":"SessionStart","session_id":"demo-1","cwd":".","source":"startup"}' | ledger hook
```

Expected: one JSON line,
`{"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "# Resume pack: ..."}}`,
exit `0`. Malformed input returns `{}` with exit `0` (fail open).

Sample payloads and expected responses:
[../examples/agent-session/](../examples/agent-session/).

## 5. Create a task and a claim

```bash
ledger task-create "Fix batch planner" --next "Run late-partition test"
```

Expected (exit `0`): `{"task_id": "task_<16 hex chars>"}`. Save the
`task_id` exactly.

```bash
ledger claim-add "Late partitions do not advance the watermark" --scope unit
```

Expected (exit `0`):
`{"claim_id": "claim_<16 hex chars>", "task_id": "task_<same id>"}`.

## 6. Record an experiment, then read the resume pack

```bash
mkdir -p tests && touch tests/test_batch_planner.py
ledger experiment-record "pytest tests/test_batch_planner.py -q" --exit-code 0
```

Expected (exit `0`): a full experiment object. Key fields:
`"status": "completed"`, `"outcome_class": "passed"`,
`"identity_confidence": "exact"`, `"experiment_id": "exp_<16 hex chars>"`.

```bash
ledger resume
```

Expected output shape:

```text
# Resume pack: Fix batch planner
Task: task_<id>  Status: active
Primary next action: Run late-partition test

## Active hypotheses / claims needing evidence
- [claim_<id>] (proposed, scope=unit, evidence=user_assertion) Late partitions do not advance the watermark

## Exact experiments not to repeat unchanged
- [exp_<id>] passed: pytest tests/test_batch_planner.py -q

Omissions: none.
Overflow brief: /path/to/.agent-work-ledger/overflow-task_<id>.md

Ledger tools: ledger_status, ledger_search, ledger_experiment_check, ledger_create_claim (propose only). Claim confirmation is CLI-only by the user.
```

Variants: `ledger resume --overflow` (full lists), `ledger resume
--reduced` (post-compaction index), `ledger resume --json` (object with
`task_id`, `resume_pack`, `overflow_brief`, `reduced_index`).

## 7. Trigger a guard block

Flag order does not change identity for known tools, so the reordered
command is an exact duplicate:

```bash
ledger experiment-check "pytest -q tests/test_batch_planner.py" --json
```

Expected output shape (exit `0` — the `decision` field controls):

```json
{
  "identity_hash": "<64 hex chars>",
  "confidence": "exact",
  "tool": "pytest",
  "canonical_argv": ["pytest", "-q", "/path/to/tests/test_batch_planner.py"],
  "prior_experiment_id": "exp_<id>",
  "prior_status": "completed",
  "prior_outcome": "passed",
  "decision": "block",
  "reason": "exact duplicate of exp_<id> (completed, passed)",
  "override_available": true,
  "latency_ms": 1.2
}
```

The same command through the hook is denied:

```bash
printf '%s' '{"hook_event_name":"PreToolUse","session_id":"demo-1","cwd":".","tool_name":"Bash","tool_input":{"command":"pytest -q tests/test_batch_planner.py"}}' | ledger hook
```

Expected (exit `0`):

```json
{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": "Agent Work Ledger: exact duplicate of exp_<id> (completed, passed). Prior experiment: exp_<id>. Change the experiment or ask the user for an override."}}
```

Correct agent behavior on `block`: stop, report `prior_experiment_id` and
`reason`, propose a material change, or ask the user for an override.
Never reword the command to evade identity.

Contrast cases:

```bash
ledger experiment-check "some-unknown-tool --flag x" --json
# decision=allow, confidence=probable, reason="no prior experiment"

ledger experiment-check 'echo $(date)' --json
# decision=allow, confidence=unknown,
# reason="unknown identity; not claiming new or already done"
```

## 8. Request an override (user action)

The agent cannot issue an override. Non-TTY issuance fails:

```bash
ledger override-issue "pytest -q tests/test_batch_planner.py" < /dev/null
# stderr: error: override issuance requires an interactive TTY; the agent cannot issue its own override.
# exit code: 2
```

Ask the user to run, in an interactive terminal:

```bash
ledger override-issue "pytest -q tests/test_batch_planner.py" --reason "rerun after flake"
```

Expected user-side output shape: JSON with `override_id`, `token`,
`identity_hash`, `task_id`, `expires_at`, and
`usage: "LEDGER_OVERRIDE=<token> <command>"`. The token is one-time,
bound to identity + task, expires in 900 seconds, and is stored hashed.

The user then runs the command once with the token, or hands the token to
the agent for one run:

```bash
LEDGER_OVERRIDE=<token> pytest -q tests/test_batch_planner.py
```

A second use, an expired token, or a token bound to another identity/task
leaves the block in place.

## 9. Request claim confirmation (user action)

```bash
ledger request-confirmation claim_<id>
```

Expected output shape (exit `0`, confirms nothing):

```json
{
  "claim_id": "claim_<id>",
  "statement": "Late partitions do not advance the watermark",
  "status": "proposed",
  "evidence_level": "user_assertion",
  "command": "ledger confirm-claim claim_<id>",
  "note": "Confirmation is CLI-only and requires an interactive TTY. This request does not confirm anything."
}
```

The user runs `ledger confirm-claim claim_<id>` in an interactive TTY and
types the shown confirmation code. MCP has no confirm tool; agent
self-confirmation is impossible through supported interfaces.

## 10. Verify the setup end to end

```bash
bash scripts/e2e.sh
ledger status --json
ledger search watermark --json
```

Expected: `e2e.sh` exits `0`; `status` shows counts for tasks/events/
claims/experiments plus guard metrics (`guard_block`, `guard_warn`,
`guard_override`, `degraded_coverage`, `in_flight`, `unknown_remote`);
`search` returns the claim with `event_type: "claim"`.

Next reading: [../AGENTS.md](../AGENTS.md) (procedure),
[user-guide.md](user-guide.md) (daily use),
[architecture.md](architecture.md) (design),
[../agent-manifest.json](../agent-manifest.json) (machine-readable).
