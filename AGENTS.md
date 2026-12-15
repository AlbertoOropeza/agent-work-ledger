# AGENTS.md — Agent Work Ledger

Read AGENTS.md completely before running commands.
Follow AGENTS.md exactly.
Use short steps.
Run one command at a time.
Check exit code after every command.
Stop after an unexpected exit code. Report the exact command, exact stdout, exact stderr, exact exit code.

## 1. Identity

- Project name: `agent-work-ledger`.
- CLI name: `ledger`.
- Purpose: deterministic local work ledger for AI coding agents.
- Storage: SQLite database plus FTS5 search index.
- Language: Python 3.11 or newer.
- Dependencies: Python standard library only. Add no dependency.
- Platforms: Linux, macOS, and Windows. Windows differences: `scripts\bootstrap.ps1`, `.venv\Scripts\ledger.exe`, TCP-loopback writer (`writer.endpoint.json`), `.cmd` shims in `%LOCALAPPDATA%\agent-work-ledger\shims`. Read `docs/windows-quickstart.md` on Windows.
- Default database path: `.agent-work-ledger/ledger.db` under the current directory.
- Database override option: `--db PATH` before the subcommand.
- Database override environment variable: `AGENT_WORK_LEDGER_DB`.
- Machine-readable command list: `agent-manifest.json`.
- Human quickstart: `docs/agent-quickstart.md`.
- Architecture document: `docs/architecture.md`.
- Specification document: `docs/spec.md`.

## 2. First commands in a fresh clone

Run commands in exact order:

```bash
cd agent-work-ledger
bash scripts/bootstrap.sh
bash scripts/verify.sh
.venv/bin/ledger init
.venv/bin/ledger doctor --json
.venv/bin/ledger status --json
```

Expected results:

1. `bash scripts/bootstrap.sh` exits with code `0`. Bootstrap creates `.venv` and installs the package into `.venv`. Bootstrap runs `.venv/bin/ledger init` and `.venv/bin/ledger doctor`.
   - After bootstrap, use `.venv/bin/ledger` in place of `ledger` in every command, or run `source .venv/bin/activate` first and then use `ledger`.
   - `ledger: command not found` after bootstrap means `.venv` activation is missing. Use `.venv/bin/ledger`.
2. `bash scripts/verify.sh` exits with code `0`.
3. `.venv/bin/ledger init` prints JSON with keys `db_path` and `status`.
4. `.venv/bin/ledger init` prints `"status": "initialized"`.
5. `.venv/bin/ledger doctor --json` prints JSON with keys `ok`, `db_path`, `checks`.
6. `.venv/bin/ledger status --json` prints JSON with keys `db_path`, `kill_switch`, `observe_only`, `counts`, `metrics`, `task_id`.

Fallback install command, only after `bash scripts/bootstrap.sh` fails:

```bash
python3 -m pip install -e .
```

Fallback run command, only after install fails:

```bash
PYTHONPATH=src python3 -m agent_work_ledger status --json
```

Doctor rule:

- `ledger doctor --json` exits with code `0` even after a failed check.
- Read the `checks` array.
- Read every `ok` field inside the `checks` array.
- Treat `hooks_example` with `"ok": false` as a warning after running doctor outside the repository root.
- Treat `db_integrity` with `"ok": false` as a hard failure. Stop. Report the full doctor JSON.
- Treat `fts5` with `"ok": false` as a hard failure. Stop. Report the full doctor JSON.

## 3. Golden rules

1. Agent proposes. User confirms. System versions.
2. Confirmation requires an interactive TTY and a typed confirmation code.
3. MCP has no confirm tool. Never search for an MCP confirm tool.
4. Agent never confirms a claim.
5. Agent never confirms a correction.
6. Agent never issues an override token.
7. Override issuance requires an interactive TTY. User runs `ledger override-issue`.
8. Override token works one time only. Override token expires after 900 seconds.
9. Exact duplicate experiment blocks execution.
10. Probable duplicate experiment warns and allows execution.
11. Unknown experiment identity allows execution and proves nothing.
12. Unknown identity never means new work. Unknown identity never means completed work.
13. Remote submit never means completed experiment.
14. Only a terminal remote state completes a remote experiment.
15. Guard failure allows execution. Guard failure records degraded coverage when recording remains possible.
16. Kill switch ON means no resume injection and no guard blocking.
17. Consolidator output creates proposals only. Consolidator output never creates facts.
18. Consolidator stays disabled until a user configures a consolidator command.
19. Databricks profile is MiniLake-emulator-validated, cloud-unvalidated. ADF profile remains simulated only (cloudemu = factory CRUD only). BigQuery profile is goccy-emulator-validated, real-GCP-unvalidated.
20. Never claim Databricks cloud correctness. Never claim ADF correctness. Read `docs/emulator-testing.md`.

## 4. Session start procedure

Run commands in exact order at session start:

```bash
ledger status --json
ledger resume
ledger task-list --json
```

Decision rules:

| Condition | Required action |
|---|---|
| `kill_switch` equals `"on"` | Stop guard actions. Report kill switch ON. Ask user before changing kill switch state. |
| Resume pack lists a primary next action | Start work from the primary next action. |
| Resume pack lists rejected approaches | Never repropose a rejected approach without a material change. State the material change first. |
| Resume pack lists in-flight experiments | Check experiment state before repeating a command. |
| Resume pack lists submitted experiments | Treat submitted experiments as unfinished. Run `ledger poller run-once --json
ledger metrics --json
ledger verify-profiles --json` only after user approval for remote checks. |
| Resume pack lists omitted items | Run `ledger resume --overflow`. Read the overflow brief. |
| Multiple tasks match the workspace | Ask user for a task ID. Never guess a task ID. |
| No task exists | Create one task with `ledger task-create`. |

Create a task with exact command shape:

```bash
ledger task-create "TITLE" --objective "OBJECTIVE" --next "NEXT ACTION"
```

Save the returned `task_id` value exactly.
Use the saved `task_id` value in later `--task TASK_ID` options.
Never invent a task ID.
Never shorten a task ID.
Never edit a task ID.

## 5. Before running an experiment command

Step 1: Run the guard check first.

```bash
ledger experiment-check "COMMAND_TEXT" --json
```

Step 2: Read the `decision` field.
Step 3: Follow the decision table exactly.

| `decision` value | `confidence` value | Required action |
|---|---|---|
| `allow` | `exact` | Run the command. Record the result after completion. |
| `allow` | `probable` | Run the command. Record the result after completion. |
| `allow` | `unknown` | Run the command. State identity unknown. Claim no novelty. Claim no duplication. |
| `warn` | `probable` | Read the `reason` field. State the warning. Change the command materially, or run the command and record the result. |
| `warn` | `exact` | Read the `reason` field. Check in-flight state. Ask user before duplicating in-flight work from another session family. |
| `block` | `exact` | Stop. Do not run the command. Read `prior_experiment_id`. Read `prior_status`. Read `prior_outcome`. Change the experiment materially, or ask user for an override. |
| Missing `decision` field | Any value | Stop. Report the full JSON output. |

Block procedure, exact steps:

1. Stop command execution.
2. Report `prior_experiment_id` exactly.
3. Report `reason` exactly.
4. Propose one material change: different code, different input, different scope, different parameters, or different environment.
5. Wait for user approval after proposing an unchanged rerun.
6. Ask user to run the override command in an interactive terminal:

```bash
ledger override-issue "COMMAND_TEXT" --reason "REASON"
```

7. Receive the one-time token from the user.
8. Run the command one time with the token:

```bash
LEDGER_OVERRIDE=TOKEN_FROM_USER COMMAND_TEXT
```

9. Never reuse the token.
10. Never request a second token for the same unchanged command without new evidence.

Exit code rule for guard checks:

- `ledger experiment-check` exits with code `0` for `allow`, `warn`, and `block` decisions.
- Exit code `0` never means permission to run a blocked command.
- The `decision` field controls permission.

## 6. After running an experiment command

Record every completed experiment:

```bash
ledger experiment-record "COMMAND_TEXT" --exit-code EXIT_CODE
```

Rules:

- Replace `EXIT_CODE` with the real process exit code.
- Never invent an exit code.
- Never record exit code `0` after a failed command.
- Add `--stdout "SHORT OUTPUT"` only with real output text.
- Keep stdout text short. Secrets never belong in stdout text.
- Remote submit commands require real stdout text for run ID extraction.

Long-running experiment rule:

```bash
ledger experiment-heartbeat EXPERIMENT_ID
```

- Run heartbeat before the 30-minute reservation expiry.
- Heartbeat extends `expires_at` by 1800 seconds.
- Expired in-flight reservations become `abandoned`.

## 7. Claims procedure

Create a claim proposal:

```bash
ledger claim-add "STATEMENT" --scope SCOPE
```

Scope values in normal use: `none`, `unit`, `integration`, `production`.
Use `none` after scope remains unknown.
Scope `none` never counts as evidence.

Claim rules:

1. A proposed claim is a hypothesis. A proposed claim is not a fact.
2. `evidence_level` value `model_assertion` means model assertion only.
3. `evidence_level` value `user_assertion` means user assertion.
4. `evidence_level` value `test_result` means linked experiment evidence.
5. Never upgrade evidence level manually.
6. Never edit the SQLite database directly.
7. Link a claim to a test matcher before claiming test evidence:

```bash
ledger claim-link-test CLAIM_ID MATCHER --relationship refutes_if_fails
```

Relationship values: `supports_if_passes`, `refutes_if_fails`, `supports_if_fails`, `refutes_if_passes`, `informational`.

Request user confirmation:

```bash
ledger request-confirmation CLAIM_ID
```

Expected output keys: `claim_id`, `statement`, `status`, `evidence_level`, `command`, `note`.
`ledger request-confirmation` confirms nothing.
Give the user the exact command from the `command` field:

```bash
ledger confirm-claim CLAIM_ID
```

User runs the confirmation command in an interactive TTY.
User types the confirmation code.
Agent waits for user confirmation.
Agent runs `ledger claim-list --json` after user confirmation.
Agent reads the claim status from `ledger claim-list --json` output.

Correction rule:

- `ledger confirm-correction CANDIDATE_ID` belongs to the user only.
- Agent never runs `ledger confirm-correction`.
- Prompt marker `/correction TEXT` records a confirmed correction from the user prompt.

## 8. Prompt markers

User prompt markers have exact meanings:

| Marker | Effect |
|---|---|
| `/decision TEXT` | Records a user decision claim with status `proposed` and evidence `user_assertion`. |
| `/reject TEXT` | Records a rejected approach claim with status `rejected`. |
| `/correction TEXT` | Records a confirmed correction event. |
| `/next TEXT` | Sets the primary next action for the resolved task. |

Agent never fabricates a user prompt marker.
Agent never treats agent text as a user decision.

## 9. Search procedure

Search before proposing a previously rejected approach:

```bash
ledger search "SEARCH TERMS" --json
```

Rules:

- Search terms use AND matching across terms.
- Empty search result means no matching record. Empty search result never proves novelty.
- Read `excerpt`, `event_type`, `created_at`, and `task_id` fields.
- Claim search results use `event_type` value `claim`.

## 10. Hooks procedure

Hook settings file: `examples/claude-code-settings.json`.
Hook command: `ledger hook`.
Hook input: one JSON object on stdin.
Hook output: one JSON object on stdout.
Hook exit code: always `0`.
Malformed hook input returns `{}` and exit code `0`.

Hook events: `SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `PostToolUseFailure`, `PreCompact`, `PostCompact`, `SessionEnd`.

Decision rules:

| Hook event | Required agent behavior |
|---|---|
| `SessionStart` | Read injected resume pack. Follow Section 4 decision rules. |
| `UserPromptSubmit` | Respect prompt markers from Section 8. |
| `PreToolUse` with `permissionDecision` value `deny` | Stop. Follow Section 5 block procedure. |
| `PreToolUse` with `permissionDecision` value `allow` plus warning context | Read warning context. Follow Section 5 warn procedure. |
| `PreToolUse` with `{}` output | Run the command. Record completion through `PostToolUse` capture or manual `experiment-record`. |
| `PostToolUse` | Trust recorded experiment state. Verify with `ledger status --json` after doubt. |
| `PreCompact` | Expect a reduced index after compaction. |
| `PostCompact` | Read reduced index. Run `ledger resume` for full context. |

Guard budget rule:

- Default guard budget: 150 milliseconds.
- Guard over budget allows execution.
- Guard over budget records `degraded_coverage`.
- Report degraded coverage. Never hide degraded coverage.

Manual hook test command:

```bash
printf '%s' '{"hook_event_name":"PreToolUse","session_id":"manual-1","cwd":".","tool_name":"Bash","tool_input":{"command":"pytest -q tests"}}' | ledger hook
```

Expected manual hook test output: `{}` for allow, or a `hookSpecificOutput` object for warn and block decisions.

## 11. MCP procedure

Start MCP server:

```bash
ledger mcp
```

MCP transport: stdio JSON-RPC, one JSON object per line.
MCP methods: `initialize`, `tools/list`, `tools/call`.
MCP tools: `ledger_status`, `ledger_search`, `ledger_experiment_check`, `ledger_recent_events`, `ledger_open_items`, `ledger_create_claim`, `ledger_link_claim_test`, `ledger_request_confirmation`.

MCP rules:

1. `ledger_create_claim` creates a proposal only.
2. `ledger_request_confirmation` returns a CLI command only.
3. No MCP tool confirms a claim.
4. No MCP tool issues an override.
5. MCP responses cap at 8000 characters.
6. Read `structuredContent` first. Read `content` text second.
7. Treat `isError` value `true` as a failed tool call. Report the error text exactly.

## 12. Optional subsystems: writer, shims, poller, consolidator

### Writer daemon

```bash
ledger writer status --json
ledger writer start --json
ledger writer stop --json
```

Rules:

- Writer daemon uses a Unix socket on Linux/macOS and authenticated TCP loopback on Windows.
- Default endpoint: `writer.sock` (POSIX) or `writer.endpoint.json` (Windows) beside the database file.
- Force transport only for tests: `ledger writer start --transport tcp --json`.
- Priority lanes: `guard` first, `normal` second, `poller` third.
- Writer daemon absence never blocks work. Direct SQLite access remains the fallback.
- Start the writer daemon only after user approval.
- Stop the writer daemon after a test session ends.

### PATH shims

```bash
ledger shim status --json
ledger shim install --tools databricks,az,pytest --json
ledger shim uninstall --json
```

Rules:

- Shim install requires user approval.
- Shim directory default: `~/.agent-work-ledger/shims` (POSIX) or `%LOCALAPPDATA%\agent-work-ledger\shims` with `.cmd` shims (Windows). Use the printed `path_hint` exactly.
- User must place the shim directory first on `PATH`.
- Shim preserves stdout, stderr, and exit code from the real command.
- Kill switch ON makes shims pass through without recording.
- Run `ledger shim uninstall --json` after shim testing ends.
- Report `missing` tools exactly. Missing tool means no real binary found on `PATH`.

### Poller

```bash
ledger poller run-once --json
ledger metrics --json
ledger verify-profiles --json
ledger poller daemon --interval 30 --max-iterations 10 --json
```

Rules:

- Poller checks submitted remote experiments.
- Poller output always contains `"unvalidated_profiles": true`.
- Databricks profile remains unvalidated. ADF profile remains unvalidated.
- Poller error never fabricates a result.
- Unknown remote state stays unknown.
- Run poller daemon only with `--max-iterations` set, unless user explicitly requests an unbounded daemon.

### Consolidator

```bash
ledger consolidate status --json
ledger consolidate enable --command "<external command>"   # user approval required
ledger consolidate --json
ledger consolidate disable --json
```

Why disabled by default: deterministic core needs no LLM/network/cost; the external command receives task context, so enabling is an explicit user trust decision; LLM output is probabilistic and stored only as proposals.

Expected disabled output:

```json
{"enabled": false, "proposals_stored": 0}
```

Rules:

- Consolidator disabled output is correct default behavior.
- Consolidator command configuration requires user approval.
- Consolidator proposals require user confirmation or experiment evidence before factual use.
- Maximum stored proposals per run: 10.

## 13. Kill switch procedure

```bash
ledger kill-switch status
ledger kill-switch on
ledger kill-switch off
```

Rules:

- Change kill switch state only after explicit user instruction.
- Kill switch ON stops resume injection.
- Kill switch ON stops guard blocking.
- Kill switch ON plus observe-only ON records observed tool calls.
- Report kill switch state at session start after `kill_switch` equals `"on"`.

## 14. Configuration procedure

Configuration file name: `.ledger.yaml`.
Sample configuration file: `examples/.ledger.yaml`.
Agent-session sample configuration file: `examples/agent-session/.ledger.yaml`.

Validate configuration:

```bash
ledger check-config --config .ledger.yaml
```

Sync configuration claims:

```bash
ledger sync-config --config .ledger.yaml
```

Rules:

- `ledger check-config` exits with code `1` after a configuration error.
- `ledger check-config` exits with code `0` after valid configuration.
- Declared paths must exist.
- Declared paths must stay inside the project root.
- Every `claim_tests` entry requires `id`, `statement`, and `experiment_matcher`.
- Removed configuration claims become inactive. History remains stored.
- Configuration format supports a documented YAML subset only. Full YAML syntax remains unsupported.

## 15. Destructive commands

Destructive commands require explicit user instruction naming the exact target:

| Command | Effect |
|---|---|
| `ledger delete-task TASK_ID` | Deletes task rows, events, experiments, claims, corrections, pending records, overrides for TASK_ID. |
| `ledger retention-run --days 90` | Deletes old raw events for unpinned tasks. Claims and experiments remain stored. |
| `ledger shim uninstall --json` | Removes shim files and shim manifest. |
| `ledger writer stop --json` | Stops writer daemon. |

Rules:

1. Repeat the exact target back to the user before execution.
2. Wait for explicit user confirmation.
3. Run the command one time.
4. Verify with `ledger status --json`.
5. Report deleted counts exactly.

## 16. Do list

- Do run `ledger status --json` at session start.
- Do run `ledger resume` at session start.
- Do run `ledger experiment-check` before experiment commands.
- Do record experiment results with real exit codes.
- Do search before reproposing an approach.
- Do propose claims with scope `none` after scope remains unknown.
- Do request confirmation through `ledger request-confirmation`.
- Do report guard blocks with `prior_experiment_id` and `reason`.
- Do report degraded coverage events.
- Do verify changes with `bash scripts/verify.sh`.
- Do run end-to-end checks with `bash scripts/e2e.sh` after CLI changes.
- Do read `agent-manifest.json` before inventing command syntax.
- Do copy IDs character for character from command output.

## 17. Do-not list

- Do not confirm claims.
- Do not confirm corrections.
- Do not issue override tokens.
- Do not reuse override tokens.
- Do not bypass a guard block with command rewording.
- Do not add shell wrappers to evade experiment identity.
- Do not edit the SQLite database directly.
- Do not delete `.agent-work-ledger/ledger.db` to clear a guard block.
- Do not turn kill switch ON to evade a guard block.
- Do not treat a remote submit as completion.
- Do not treat unknown identity as proof.
- Do not treat a proposed claim as a fact.
- Do not treat consolidator proposals as facts.
- Do not add Python dependencies.
- Do not push git commits without explicit user instruction.
- Do not modify `src/` or `tests/` during documentation tasks.
- Do not invent command names, option names, IDs, exit codes, or output keys.

## 18. Verify procedure

After documentation changes:

```bash
python3 -m json.tool agent-manifest.json > /dev/null
bash scripts/verify.sh
```

After code changes, only after user authorizes code changes:

```bash
bash scripts/verify.sh
bash scripts/e2e.sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

Verification rules:

- Exit code `0` means pass.
- Non-zero exit code means fail.
- Report failing test names exactly.
- Never claim pass after a non-zero exit code.
- Never delete a failing test to obtain a pass.

## 19. Common errors and fixes

| Error text or symptom | Cause | Fix |
|---|---|---|
| `ledger: command not found` | Package not installed, or install directory missing from `PATH`. | Run `bash scripts/bootstrap.sh`. Fallback: `PYTHONPATH=src python3 -m agent_work_ledger status --json`. |
| `python: command not found` | System provides `python3` only. | Use `python3` in every command. |
| `error: confirmation requires an interactive TTY` | Agent or pipe attempted confirmation. Exit code `2`. | Stop. Ask user to run `ledger confirm-claim CLAIM_ID` in an interactive terminal. |
| `error: override issuance requires an interactive TTY` | Agent or pipe attempted override issuance. Exit code `2`. | Stop. Ask user to run `ledger override-issue "COMMAND_TEXT"` in an interactive terminal. |
| `error: unknown claim CLAIM_ID` | Claim ID wrong, or database path wrong. Exit code `1`. | Run `ledger claim-list --json`. Copy a real `claim_id`. Check `--db PATH` and `AGENT_WORK_LEDGER_DB`. |
| `error: unknown candidate CANDIDATE_ID` | Correction candidate ID wrong. Exit code `1`. | Stop. Ask user for the correct candidate ID. Agent never confirms corrections. |
| `error: config not found: .ledger.yaml` | Configuration file missing. Exit code `1`. | Copy `examples/agent-session/.ledger.yaml` to `.ledger.yaml`, edit paths, run `ledger check-config`. |
| `declared_paths path does not exist: PATH` | Declared path missing from project root. | Create the path, or remove the declared path entry. Run `ledger check-config` again. |
| `declared_paths path escapes project root: PATH` | Declared path points outside project root. | Replace the path with a project-relative path. Run `ledger check-config` again. |
| Doctor `hooks_example` check has `"ok": false` | Doctor ran outside repository root. | Run doctor from repository root, or accept the warning after hooks already exist in Claude Code settings. |
| Doctor `db_integrity` check has `"ok": false` | SQLite integrity check failed. | Stop. Preserve the database file. Report full doctor JSON. Never delete the database file without user instruction. |
| Guard decision `block` with reason `exact duplicate` | Exact experiment already completed or failed. | Follow Section 5 block procedure. |
| Guard decision `block` with reason `already in flight` | Exact experiment runs in the same session family, or same user and task. | Wait for completion. Run heartbeat only for owned experiments. Ask user before override. |
| Guard decision `warn` with reason `probable duplicate` | Identity confidence equals `probable`. | State the warning. Change the command materially, or proceed and record the result. |
| Guard decision `allow` with reason `unknown identity` | Command identity cannot be determined, example command substitution. | Proceed with caution. Claim no novelty. Claim no duplication. |
| Override token rejected | Token expired, token used, token bound to another identity, or token bound to another task. | Stop. Ask user for a new token only after new evidence exists. |
| `ledger hook` prints `{}` for every event | Kill switch ON, non-Bash tool, empty command, malformed input, or guard failure with fail-open behavior. | Run `ledger kill-switch status`. Validate hook JSON input. Run `ledger status --json`. Read `degraded_coverage` metric. |
| MCP tool call returns `isError` value `true` | Unknown tool, invalid arguments, or unknown claim ID. | Run `tools/list`. Copy exact tool names. Copy exact IDs from ledger output. |
| Poller output contains `"unknown"` count greater than `0` | Remote state unparseable, run ID missing, or profile mismatch. | Treat remote state as unknown. Verify run state in Databricks or ADF directly. Never mark the experiment completed manually. |
| Shim status `on_path` equals `false` | Shim directory missing from `PATH`. | Run the exact `path_hint` export command from `ledger shim install --json` output. |
| Writer status `running` equals `false` | Writer daemon stopped, or socket stale. | Continue with direct SQLite access. Run `ledger writer start --json` only after user approval. |
| Consolidator output `enabled` equals `false` | No consolidator command configured. Default behavior. | Continue normal work. Configure a consolidator command only after user approval. |
| `error: cannot open ledger DB` | Database path unwritable, or database file corrupt. Exit code `2`. | Check directory permissions. Check `--db PATH`. Preserve the database file. Report exact stderr. |
| Argparse error `unrecognized arguments` | Wrong option name or wrong option position. Exit code `2`. | Run `ledger COMMAND --help`. Copy exact option names. Place `--db PATH` before the subcommand. |

## 20. Exit code table

| Exit code | Meaning |
|---|---|
| `0` | Command succeeded. Guard `block` decisions also exit `0`. Hook failures also exit `0` with fail-open behavior. Doctor check failures also exit `0`; read the `checks` array. |
| `1` | Known user error: unknown claim, unknown candidate, invalid configuration, confirmation code mismatch, `KeyError`, or `ValueError`. |
| `2` | TTY requirement failure, database open failure, database error, OS error, or argparse usage error. |

## 21. Report format

End every task report with exact sections:

```text
Done:
- <completed item>

Verified:
- <command> -> exit <code>

Blocked:
- <blocker, or the word none>

Next:
- <one next action>
```

Never write `done` before verification commands pass.
Never hide a failed verification command.

## 22. Hardening rules

- Supported claim with changed evidence files becomes `stale` on read/Edit.
- Scope order: `none < unit < integration < production`. Weaker-scope
  evidence never rejects a stronger-scope supported claim.
- Matcher `test` never matches `contest.py`. Use `tool:`, `argv_contains:`,
  `argv_regex:`, or JSON structured matchers.
- Ambiguous task resolution: stop, read candidates, ask user for task ID.
  Never guess. Set `LEDGER_TASK_ID` only with the exact user-provided ID.
- ADF poller missing factory/resource-group means `missing_context`.
  Never invent factory or resource-group values.
- `ledger verify-profiles --json` is a fixture dry-run only. Profiles stay
  unvalidated until checked against real Databricks/ADF.
## Adapters

- Claude Code: `ledger hook` (default). Cline: `ledger hook --format cline`. OpenCode plugin calls `ledger hook --format opencode`.
- All agents share one DB; duplicate experiments block across agents. See docs/adapters.md.

## Setup / pilot

- `ledger setup --agent claude|cline|opencode [--project PATH] [--dry-run]` safe profile only.
- `ledger why-blocked "COMMAND"` explains guard decisions.
- `ledger pilot-report --json` after 7 days; criteria in docs/pilot.md.
