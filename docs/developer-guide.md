# Developer Guide

Python >= 3.11, standard library only. No build step beyond packaging.
Normative behavior: [spec.md](spec.md). Design overview:
[architecture.md](architecture.md). Agent procedure:
[../AGENTS.md](../AGENTS.md). Machine-readable surface:
[../agent-manifest.json](../agent-manifest.json) — update the manifest in
the same change as any CLI/hook/MCP/config change.

## Repository layout

```text
agent-work-ledger/
├── AGENTS.md                  # step-by-step agent procedure
├── CLAUDE.md                  # essentials, points to AGENTS.md
├── llms.txt                   # documentation index for LLM tools
├── agent-manifest.json        # machine-readable commands/hooks/MCP/config
├── README.md
├── pyproject.toml             # setuptools, console script: ledger
├── docs/
│   ├── architecture.md        # design + Mermaid diagrams
│   ├── user-guide.md
│   ├── developer-guide.md     # this file
│   ├── agent-quickstart.md
│   ├── spec.md                # consolidated specification
│   ├── testing.md             # simulation and test plan
│   ├── dogfood-report.md
│   └── diagrams/*.drawio      # editable diagram sources
├── examples/
│   ├── claude-code-settings.json
│   ├── .ledger.yaml
│   └── agent-session/         # hook payloads, responses, resume pack
├── scripts/
│   ├── bootstrap.sh           # fresh-clone setup
│   ├── verify.sh              # verification gate
│   └── e2e.sh                 # end-to-end check
├── src/agent_work_ledger/     # package (see module map)
└── tests/                     # unittest suites
```

## Setup and test commands

```bash
bash scripts/bootstrap.sh
bash scripts/verify.sh
bash scripts/e2e.sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
python3 -m pip install -e .          # editable install, provides `ledger`
PYTHONPATH=src python3 -m agent_work_ledger status --json   # no install
```

Use `python3`, not `python` (many systems ship only `python3`). Tests use
`unittest` and temporary databases; tests must never touch a real
`.agent-work-ledger/ledger.db`, a real home shim directory, or a real
Databricks/ADF environment.

## Module map

| Module | Responsibility | Key entry points |
|---|---|---|
| `cli.py` | argparse CLI, TTY gates, doctor, exit codes | `build_parser()`, `main()`, `_dispatch()`, `_doctor()` |
| `core.py` | Ledger facade: tasks, events, claims, experiments, guard, search, overrides, retention | `Ledger`, `default_db_path()` |
| `db.py` | Schema v2, WAL connect, migrations | `connect()`, `migrate()`, `SCHEMA_VERSION` |
| `hooks.py` | Claude Code hook dispatch, markers, fail-open | `handle_hook()` |
| `normalization.py` | Command identity + statement normalization | `normalize_command()`, `normalize_statement()`, `NORMALIZER_VERSION` |
| `classifier.py` | Deterministic outcome classification | `classify()` |
| `resume.py` | Resume pack / overflow / reduced / task index | `build_resume_pack()`, `build_overflow_brief()`, `build_reduced_index()` |
| `mcp_server.py` | Stdio JSON-RPC MCP server | `TOOLS`, `call_tool()`, `handle_request()`, `serve()` |
| `config.py` | `.ledger.yaml` subset parser + validation | `parse_ledger_yaml()`, `check_config()` |
| `remote.py` | Databricks/ADF submit/state parsing | `detect_async_submit()`, `parse_*()` |
| `redaction.py` | Secret redaction | `redact()` |
| `writer.py` | Single-writer daemon (Unix socket POSIX / TCP loopback Windows) | `WriterServer`, `WriterClient`, `start_writer()`, `stop_writer()` |
| `shims.py` | PATH shim install/run/uninstall | `install_shims()`, `shim_main()` |
| `poller.py` | Remote-state polling with backoff | `poll_once()` |
| `consolidator.py` | Phase 4 proposals-only consolidator | `run_consolidator()` |

## Invariants — do not break

1. **Fail open.** `ledger hook` always exits `0` and prints one JSON
   object; any exception returns `{}` and records `degraded_coverage`
   when possible. Shims and the consolidator follow the same rule: never
   block the real command, never store partial proposals.
2. **No agent confirmation.** Confirmation (`confirm-claim`,
   `confirm-correction`) and override issuance (`override-issue`) require
   `sys.stdin.isatty() and sys.stdout.isatty()` in `cli.py`. MCP exposes
   no confirm or override tool. Do not add one. Do not add token/env-var
   confirmation paths.
3. **Unknown means unknown.** `unknown` identity confidence always
   `allow`s with a reason that claims neither novelty nor duplication.
   Unknown remote state never completes an experiment.
4. **Exact blocks, probable warns.** Blocking requires exact identity
   (hash match plus `exact` confidence for completed priors). Do not
   widen blocking to probable identity.
5. **Submit ≠ completion.** Only terminal remote state
   (`succeeded`/`failed`/`cancelled`) completes a submitted experiment,
   with `completion_source=remote_state`.
6. **Claims carry scope + evidence + version.** Evidence upgrades create
   new `claim_versions` rows. Infra/config/timeout/unknown outcomes go to
   `needs_interpretation`, never `supported`/`rejected`. Scope `none` is
   never evidence.
7. **Redact before storage.** Event text, claim statements, commands, and
   payloads pass through `redact()` before insert and FTS indexing. MCP
   responses are redacted and capped at 8000 chars.
8. **Override tokens hashed, one-time, bound.** Store only
   `sha256(token)`, bind to `identity_hash` + task, 900 s expiry, atomic
   single consumption (`used_at IS NULL` update).
9. **Deterministic projection.** Resume pack selection uses explicit
   quotas and omission counts. No weighted ranking, no LLM in v1
   projection.
10. **Stdlib only, Linux/macOS/Windows.** No new dependencies. Platform
    branching lives in `platform_support.py` with explicit
    `platform_name` parameters so Windows branches are unit-tested on
    Linux (`tests/test_windows.py`); CI also runs `windows-latest`.
11. **Unvalidated remote profiles stay labeled.** Poller output keeps
    `"unvalidated_profiles": true` until real-environment validation;
    docs and code comments keep the experimental label.

## Exit codes and JSON contract

- `0`: success — including guard `block` decisions, hook fail-open, and
  doctor check failures (read the `checks` array).
- `1`: `KeyError`/`ValueError`, unknown claim/candidate, invalid config
  (`check-config`), confirmation code mismatch.
- `2`: TTY-requirement failure, `sqlite3.DatabaseError`/`OSError` opening
  or using the DB, argparse usage errors.

With `--json` (global or per-subcommand where defined), errors print
`{"error": "...", "ok": false}` on stdout. Most commands always print
JSON; `resume` prints Markdown unless `--json`. Keep output keys stable:
agents parse them. Additive keys are fine; renames/removals need a
manifest update and a spec note.

Known sharp edge: argparse `dest` collisions. The subcommand dest is
`command`; a subcommand option also named `--command` (consolidator)
overwrites `args.command`. Name such options with an explicit distinct
`dest` (for example `dest="consolidator_command"`) and add a CLI-level
test that invokes the subcommand end to end.

## Adding a CLI command

1. Add the subparser in `cli.build_parser()`; give `--json` to commands
   whose output is not already always JSON. Watch `dest` collisions with
   `command`, `json`, and `db`.
2. Implement logic in `core.Ledger` (or a focused module); keep `cli.py`
   to argument handling, TTY gates, printing, and exit codes.
3. Dispatch in `_dispatch()`; return explicit exit codes for known user
   errors instead of raising bare exceptions.
4. Add tests: happy path, error path, `--json` shape, exit codes.
5. Update `agent-manifest.json`, `AGENTS.md` (if agents use the command),
   `docs/user-guide.md`, and `README.md` command lists in the same change.

## Adding an MCP tool

1. Add the tool definition to `mcp_server.TOOLS` with an `inputSchema`.
2. Implement in `call_tool()` with argument type validation
   (`ValueError` on bad input → `isError: true` response).
3. Query/propose only. Never add confirm, override, delete, or
   kill-switch tools.
4. Keep responses structured, redacted, and within the 8000-char cap.
5. Update `agent-manifest.json` and docs; add `handle_request` tests.

## Adding a hook event

1. Handle the event in `hooks._handle()`; unknown events already record a
   `hook_event` and return `{}`.
2. Preserve fail-open: `handle_hook()` catches everything. New code must
   not raise past that boundary or print to stdout.
3. Respect the kill switch: no injection, no blocking; observe-only
   capture only.
4. `PreToolUse` deny/warn responses use `hookSpecificOutput` with
   `permissionDecision`; context injection uses `additionalContext`.
5. Add payload/response examples under `examples/agent-session/` and
   tests with a fake payload dict (see `docs/testing.md`).

## Schema changes

- Bump `SCHEMA_VERSION` in `db.py`; write an additive migration in
  `migrate()` keyed on `PRAGMA user_version`, inside a transaction,
  preserving existing rows. Record the version in `schema_migrations`.
- New tables/columns need: schema DDL, migration path from every older
  version, data-model diagram update (`docs/diagrams/data-model.drawio`
  plus the Mermaid ER diagram in `architecture.md`), and manifest config
  schema update if user-visible.
- Never rewrite history tables (`events`, `claim_versions`) in a
  migration. Legacy v0 `events` handling is the pattern to follow.

## Normalization and classifier changes

Identity changes are behavior changes: a normalizer change can unblock
duplicates or false-block new work.

- Bump `NORMALIZER_VERSION` when canonicalization changes.
- Add corpus cases first (flag reordering, path forms, aliases, compound
  commands, env assignments, command substitution → `unknown`).
- Identity includes file contents for path tokens; do not cache
  normalization across edits (a stale cache causes false exact blocks).
- Classifier changes need exit-code/output-pattern cases per outcome
  class, including signal exits (`130`/`143` cancelled, `137`/negative
  unclassified) and pytest usage errors (`4`/`5` configuration).

## Writer, shims, poller, consolidator

- Writer ops are allow-listed (`_ALLOWED_OPS`); adding an op means
  reviewing argument safety, since socket callers are local processes.
  Priority lanes: `guard` 0, `normal` 1, `poller` 2. Keep the
  direct-SQLite fallback: the daemon is never a hard dependency.
- Shims must preserve stdout, stderr, and exit code exactly, guard
  recursion with `LEDGER_SHIM_ACTIVE`, pass through under the kill
  switch, and map signal exits to `128 + signal`. Shim scripts are
  generated at install time (snapshot pushes may drop executable bits).
- Poller: injectable `runner` for tests; backoff 30 s doubling capped at
  3600 s; failures update `poller_error`/`next_poll_at` and never
  fabricate state. Keep `unvalidated_profiles: true` until validated.
- Consolidator: bounded input (20 000 chars), max 10 proposals,
  `model_assertion` + `proposed` only, fail open on timeout/error/bad
  JSON. Disabled unless explicitly configured.

## Testing guidance

Suites: `tests/test_ledger.py` (core/hooks/MCP/claims/guard),
`tests/test_phase23.py` (resume/guard hardening), `tests/test_stability.py`
(writer/shims/poller/doctor/JSON), plus end-to-end coverage driven by
`scripts/e2e.sh`. Simulation plan: [testing.md](testing.md).

Rules:

- Use temporary directories and `--db` paths; never the developer's real
  ledger, home shim dir, or PATH.
- Fake remote CLIs through the poller `runner` parameter and canned
  stdout fixtures; no real Databricks/ADF calls in tests.
- Test fail-open paths explicitly: malformed hook JSON, guard over
  budget, locked/corrupt DB, consolidator timeout, writer socket absent.
- Test TTY gates by invoking confirmation/override non-interactively and
  asserting exit `2` with no state change.
- Assert exit codes and JSON keys, not just substrings.

## Documentation checklist for behavior changes

- [ ] `agent-manifest.json` (commands, exit codes, JSON outputs, MCP,
      hooks, config schema, invariants)
- [ ] `AGENTS.md` decision tables / error table (agent-visible behavior)
- [ ] `README.md` command list and limitations
- [ ] `docs/user-guide.md`, `docs/architecture.md` (+ diagrams if flow or
      schema changed; regenerate drawio and Mermaid together)
- [ ] `examples/agent-session/` payloads if hook shapes changed
- [ ] `llms.txt` if files were added or renamed
