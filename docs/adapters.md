# Agent adapters: Claude Code, Cline, OpenCode

One core, one SQLite database, additive adapters. Using one agent never
breaks another: Claude Code hooks are unchanged (`ledger hook`, default
`--format claude`); Cline and OpenCode translate their events into the
same canonical hook payload (`src/agent_work_ledger/adapters.py`).

> Status (honest): **OpenCode is live-validated** (real sessions, real
> plugin bugs found and fixed). **Claude Code hooks are live-validated
> against Claude Code 2.1.354 with a local mock Anthropic endpoint**
> (2026-12-21: Bash success/failure, duplicate guard warning, Write,
> SessionEnd, status/search/resume); validation against a real local
> model backend (Genie/Qwen4) is still pending. **Cline is simulated
> fixtures only** and is demoted/frozen first among adapters. Adapters
> fail open.
>
> Capability matrix (can block? exit code? stable IDs?):
>
> | Adapter | Status | Can block | Exit code | Stable session/tool IDs |
> |---|---|---|---|---|
> | OpenCode | live-validated, experimental | yes (throw) | **no** (completed_unclassified) | session yes, tool id best-effort |
> | Claude Code | live-validated vs mock endpoint, local-model pending | yes (deny) | yes (success inferred when absent) | session yes |
> | Cline | simulated, frozen | designed (cancel = whole task) | unknown | unknown |

## Compatibility matrix

| Capability | Claude Code | Cline | OpenCode |
|---|---|---|---|
| MCP tools | yes | yes (`cline_mcp_settings.json`) | yes (`opencode.json`) |
| Rules file | CLAUDE.md | `.clinerules/` + AGENTS.md | AGENTS.md |
| Session/task start + resume injection | SessionStart | TaskStart hook `contextModification` | session.created + best-effort chat.message injection |
| Prompt markers `/decision` etc. | UserPromptSubmit | UserPromptSubmit hook | chat.message |
| Guard block before shell | PreToolUse deny | PreToolUse `{"cancel": true}` | tool.execute.before throws |
| Record result after shell | PostToolUse | PostToolUse hook | tool.execute.after |
| Compaction | PreCompact checkpoint; SessionStart `compact` reinjects reduced index; PostCompact records completion | PreCompact hook | session.compacted |
| Session end | SessionEnd | TaskComplete/TaskCancel | session.idle/deleted |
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

> **DB path pinning (OpenCode):** `ledger setup --agent opencode` pins
> `AGENT_WORK_LEDGER_DB` in the MCP entry's `environment` to the project
> directory's `.agent-work-ledger/ledger.db`. The plugin pins spawnSync
> cwd and sets `AGENT_WORK_LEDGER_DB` env (when unset) to the project
> directory. Hook DB resolution precedence:
> `--db` flag > `AGENT_WORK_LEDGER_DB`/`LEDGER_DB` env > payload
> directory (`directory`, `cwd`, `workspaceRoots[0]`) > process cwd.
> Payload directory candidates must be existing directories (local trust
> boundary); non-existent paths are skipped. For each candidate, the CLI
> walks up ancestors to find an existing `.agent-work-ledger` directory;
> if found, uses that ancestor's DB path, otherwise uses
> candidate/.agent-work-ledger/ledger.db.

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
