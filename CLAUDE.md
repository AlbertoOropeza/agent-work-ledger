# CLAUDE.md — Agent Work Ledger

Read `AGENTS.md` first. `AGENTS.md` contains the complete step-by-step
procedure, decision tables, do list, do-not list, and error fixes.
Follow `AGENTS.md` exactly. CLAUDE.md lists essentials only.

## Essentials

- Project: deterministic local work ledger for AI coding agents.
- CLI: `ledger`. Storage: SQLite + FTS5. Python >= 3.11, standard library only.
- Default DB: `.agent-work-ledger/ledger.db` in the current directory.
  Override with `--db PATH` (before the subcommand) or `AGENT_WORK_LEDGER_DB`.
- Session start: `ledger status --json`, then `ledger resume`, then
  `ledger task-list --json`.
- Before an experiment command: `ledger experiment-check "COMMAND" --json`.
  Read the `decision` field: `allow` = run, `warn` = state warning then
  change or proceed, `block` = stop and ask the user. Exit code is `0`
  for all three decisions; the `decision` field controls permission.
- After an experiment command:
  `ledger experiment-record "COMMAND" --exit-code EXIT_CODE` with the real
  exit code.
- Exact duplicate blocks. Probable duplicate warns. Unknown identity
  allows and proves nothing — never claim new, never claim done.
- Agent proposes claims. User confirms claims. Confirmation is CLI-only,
  interactive TTY, typed code: `ledger confirm-claim CLAIM_ID` (user runs
  the command). MCP has no confirm tool. Agent never confirms.
- Agent requests confirmation with `ledger request-confirmation CLAIM_ID`
  and hands the user the returned command.
- Overrides: user-only, TTY-only, one-time, 900-second expiry.
  User runs `ledger override-issue "COMMAND"`; agent runs the command once
  with `LEDGER_OVERRIDE=TOKEN`. Agent never issues or reuses a token.
- Guard fails open: internal error or budget overrun allows execution and
  records `degraded_coverage`. Report degraded coverage; never hide the
  degraded coverage.
- Kill switch: `ledger kill-switch status|on|off`. Change state only on
  explicit user instruction. Never use the kill switch to evade a block.
- Remote submit is not completion. Only a terminal remote state completes
  a remote experiment. Databricks/ADF poller profiles are experimental
  and unvalidated; poller output carries `"unvalidated_profiles": true`.
- Consolidator (`ledger consolidate`) is disabled by default and
  proposals-only. Proposals are never facts.
- Writer daemon (`ledger writer start|stop|status`) and PATH shims
  (`ledger shim install|uninstall|status`) are optional and experimental.
  Start or install only after user approval.
- Machine-readable reference: `agent-manifest.json`.
  Five-minute walkthrough: `docs/agent-quickstart.md`.
  Architecture: `docs/architecture.md`. Specification: `docs/spec.md`.
- Verify: `bash scripts/verify.sh`. End-to-end: `bash scripts/e2e.sh`.
  Bootstrap a fresh clone: `bash scripts/bootstrap.sh`.
- Never edit the SQLite database directly. Never delete the database to
  clear a block. Never add dependencies. Never invent IDs, commands,
  options, or output keys — copy IDs character for character.

- Windows supported: `scripts\bootstrap.ps1`, `.venv\Scripts\ledger.exe`, TCP-loopback writer, `.cmd` shims. See `docs/windows-quickstart.md`. Consolidator enable flow: `ledger consolidate status|enable --command CMD|disable`.
