# Agent adapters: Claude Code, Cline, OpenCode

One core, one SQLite database, additive adapters. Using one agent never
breaks another: Claude Code hooks are unchanged (`ledger hook`, default
`--format claude`); Cline and OpenCode translate their events into the
same canonical hook payload (`src/agent_work_ledger/adapters.py`).

> Status: Cline/OpenCode payload shapes are **simulated fixtures** based
> on public docs, not live-validated against real Cline/OpenCode runs.
> Adapters are defensive and fail open.

## Compatibility matrix

| Capability | Claude Code | Cline | OpenCode |
|---|---|---|---|
| MCP tools | yes | yes (`cline_mcp_settings.json`) | yes (`opencode.json`) |
| Rules file | CLAUDE.md | `.clinerules/` + AGENTS.md | AGENTS.md |
| Session/task start + resume injection | SessionStart | TaskStart hook `contextModification` | session.created + best-effort chat.message injection |
| Prompt markers `/decision` etc. | UserPromptSubmit | UserPromptSubmit hook | chat.message |
| Guard block before shell | PreToolUse deny | PreToolUse `{"cancel": true}` | tool.execute.before throws |
| Record result after shell | PostToolUse | PostToolUse hook | tool.execute.after |
| Compaction | Pre/PostCompact | PreCompact hook | session.compacted |
| Shared DB / cross-agent duplicate block | yes | yes | yes |

## Cline install

Copy `examples/cline/.clinerules/` into your project (hooks must be
executable, named exactly after the event, no extension on
macOS/Linux; `.ps1` variants included for Windows), merge
`examples/cline/cline_mcp_settings.json` into Cline MCP settings, and
ensure `ledger` is on PATH or set `LEDGER_BIN`. Enable Hooks in Cline
settings. Hook entry point: `ledger hook --format cline` (stdin JSON,
stdout `{"cancel": bool, "contextModification": ..., "errorMessage": ...}`).
Note: a Cline `cancel` stops the current task run, not only the tool
call; send a follow-up message to continue with a changed experiment.

## OpenCode install

Copy `examples/opencode/.opencode/plugins/agent-work-ledger.ts`
(or the `.js` fallback) into your project `.opencode/plugins/`, merge
`examples/opencode/opencode.json` MCP config, ensure `ledger` on PATH
or set `LEDGER_BIN`. The plugin (V1 hooks API) calls
`ledger hook --format opencode`, throws on guard block, records after
tool execution, sets `LEDGER_SESSION_ID` via `shell.env`, and injects
the resume pack into the first chat message when parts are mutable;
otherwise use the MCP `ledger_resume` tool. OpenCode V2 plugin API
differs; port before relying on it there.

## Windows / macOS / Linux

Same commands everywhere. Windows: use the `.ps1` Cline hooks and
PowerShell; `LEDGER_BIN` may point to `.venv\Scripts\ledger.exe`.
macOS/Linux: `chmod +x .clinerules/hooks/*` after copying.

## Limitations

- Simulated payloads; real Cline/OpenCode field names may drift.
  Unknown tools/events fail open and are recorded generically.
- Cline task id maps to ledger session (`cline:<id>`), not ledger
  task; set `LEDGER_TASK_ID` to pin a ledger task.
- OpenCode resume injection is best-effort; MCP resume is reliable.
- Confirmation/override remain CLI-only interactive TTY for all agents.
