# Example Agent Session

Sample hook payloads, expected hook responses, CLI JSON outputs, a sample
`.ledger.yaml`, and a sample resume pack for one session:
**Fix batch planner**.

IDs (`task_0123456789abcdef`, `claim_...`, `exp_...`), paths
(`/path/to/project`), hashes, and latency values are illustrative.
Real output uses real IDs, paths, hashes, and timestamps. Copy real IDs
character for character from real command output.

## Try the payloads

```bash
cd agent-work-ledger
ledger init
ledger hook < examples/agent-session/hook-session-start.payload.json
ledger hook < examples/agent-session/hook-pretooluse-allow.payload.json
echo 'not json' | ledger hook    # expected: {} (fail open, exit 0)
```

Hook responses depend on database state. The block/warn responses below
assume the experiment in `resume-pack.md` already exists in the database
(record it first with
`ledger experiment-record "pytest tests/test_batch_planner.py -q" --exit-code 0`
from a directory containing `tests/test_batch_planner.py`).

## Files

| File | Contents |
|---|---|
| `hook-session-start.payload.json` | `SessionStart` (startup) payload |
| `hook-session-start.response.json` | Resume pack injection response |
| `hook-session-start-compact.payload.json` | `SessionStart` after compaction |
| `hook-session-start-compact.response.json` | Reduced index injection response |
| `hook-user-prompt-markers.payload.json` | `/decision`, `/reject`, `/next` markers |
| `hook-user-prompt-markers.response.json` | Expected `{}` |
| `hook-pretooluse-allow.payload.json` | New Bash command |
| `hook-pretooluse-allow.response.json` | Expected `{}` (allow + reservation) |
| `hook-pretooluse-block.payload.json` | Exact duplicate Bash command (flag order changed) |
| `hook-pretooluse-block.response.json` | `permissionDecision: deny` with prior experiment |
| `hook-pretooluse-warn.payload.json` | Probable duplicate Bash command |
| `hook-pretooluse-warn.response.json` | `permissionDecision: allow` + warning context |
| `hook-posttooluse.payload.json` | Bash completion, exit code 0 |
| `hook-posttooluse.response.json` | Expected `{}` |
| `hook-posttooluse-failure.payload.json` | Bash failure |
| `hook-posttooluse-failure.response.json` | Expected `{}` |
| `hook-precompact.payload.json` | `PreCompact` checkpoint |
| `hook-precompact.response.json` | Expected `{}` |
| `hook-malformed-input.response.json` | Expected `{}` for malformed stdin (fail open) |
| `experiment-check-block.json` | `ledger experiment-check --json` block decision (exit 0) |
| `experiment-check-unknown.json` | Unknown identity allow decision (proves nothing) |
| `request-confirmation.json` | `ledger request-confirmation` output (confirms nothing) |
| `mcp-tools-list.request.json` | MCP `tools/list` JSON-RPC request |
| `mcp-ledger-status.request.json` | MCP `tools/call` for `ledger_status` |
| `mcp-ledger-status.response.json` | MCP response with `structuredContent` |
| `doctor.json` | `ledger doctor --json` all-checks-pass shape |
| `consolidate-disabled.json` | `ledger consolidate --json` default disabled output |
| `poller-run-once.json` | `ledger poller run-once --json` empty-queue output |
| `.ledger.yaml` | Sample project configuration |
| `resume-pack.md` | Sample `ledger resume` output |

## Session narrative

1. `SessionStart` injects the resume pack: next action, one proposed
   claim, one exact experiment not to repeat.
2. The user prompt records a decision, a rejected approach, and the next
   action through markers.
3. A new test command passes `PreToolUse` (`{}`), runs, and is recorded
   by `PostToolUse`.
4. Re-running the recorded test with reordered flags is denied as an
   exact duplicate. Correct agent behavior: stop, report the prior
   experiment, change the experiment materially, or ask the user for a
   one-time override (`ledger override-issue`, user TTY only).
5. A probable duplicate warns but runs.
6. `PreCompact` checkpoints; the next `SessionStart` with
   `source: compact` injects the reduced index.
7. Claim confirmation stays a user CLI action:
   `request-confirmation.json` shows the handoff shape. MCP has no
   confirm tool.

Full procedure: [../../AGENTS.md](../../AGENTS.md). Walkthrough with
expected outputs: [../../docs/agent-quickstart.md](../../docs/agent-quickstart.md).
