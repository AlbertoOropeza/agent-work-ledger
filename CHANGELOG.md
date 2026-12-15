# Changelog

All notable changes to Agent Work Ledger are documented here. The format
follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the
project aims at [Semantic Versioning](https://semver.org/) once it leaves
alpha: while `0.x`, minor bumps may still break CLI/config surfaces, and
every such break will be called out here.

## [Unreleased]

Distribution and lifecycle overhaul. `pyproject.toml` is bumped to **0.2.0**
for the next release; the coordinator unifies `__init__.__version__` and
`agent-manifest.json` before tagging (see
[docs/release-checklist.md](docs/release-checklist.md)).

### Added

- Lifecycle CLI surface landing this cycle (exact names/flags per
  exact names): `setup --profile`, `uninstall`, `doctor --fix`,
  `import`, `export`, `completion`, `version`, `backup`, `restore`,
  `integrity`, and `privacy`.
- One-command safe-profile setup (`ledger setup --agent claude|cline|opencode`,
  `--dry-run` preview), `ledger why-blocked`, and `ledger pilot-report`
  with the 7-day pilot protocol in `docs/pilot.md`.
- Documentation: landing README with comparison table and FAQ,
  `docs/readiness.md` evidence scorecard, `docs/release-checklist.md`.
- Community files: `CONTRIBUTING.md`, `SECURITY.md`, `CODE_OF_CONDUCT.md`,
  GitHub issue forms and pull-request template.
- Packaging metadata: keywords, classifiers, and project URLs in
  `pyproject.toml`.

### Changed

- README restructured as progressive disclosure: 60-second start first,
  internals behind links. The old "hardening update" appendix moved into
  the 0.1.0 history below and the linked reports.
- Readiness claims are now graded validated / simulated / unvalidated in
  one place (`docs/readiness.md`); scores (≈8 fit, ≈6.5 ready) are stated
  with their blockers instead of implied by feature lists.

### Notes

- Nothing in this release changes the safe default: hooks + resume + guard,
  local-only, fail-open, writer/shims/poller/consolidator opt-in.
- Still unvalidated: live Claude Code hook session, real Windows, green CI,
  real Cline, real Databricks/ADF. See `docs/readiness.md`.

## [0.1.0] — 2026-12-15

First consolidated alpha. Phases 1–4 plus external-review hardening,
adapters, and emulator validation, built 2026-12-14 → 2026-12-15.

### Added

- **Core (Phase 1):** event-sourced local capture, SQLite + FTS5,
  deterministic resume pack (quotas, overflow, reduced post-compaction
  index, unknown-remote aging), claims with status / confirmation scope /
  evidence, deterministic outcome classifier, Claude Code hooks,
  interceptive experiment guard (exact-duplicate blocking, one-time user
  overrides, reservation TTL/heartbeat, cross-family blocking), MCP query
  server, secret redaction, kill switch / fail-open guard. No LLM
  consolidator in the core.
- **Confirmation model:** CLI-only interactive (TTY + typed code)
  confirmation and override issuance; no MCP confirm tool, no bearer token;
  override tokens bound to identity + task, hashed at rest, 900 s expiry.
- **Phase 3.5 (experimental):** single-writer daemon (Unix socket chmod
  0600; TCP loopback on Windows), PATH shims for `databricks`/`az`/`pytest`,
  Databricks/ADF remote-state poller. Writer is an optimization with
  direct-SQLite fallback, never a hard dependency.
- **Phase 4 (experimental):** proposals-only consolidator, disabled by
  default; external-command output stored only as proposed
  `model_assertion` claims.
- **Adapters:** Cline and OpenCode share the same database via additive
  adapters (`docs/adapters.md`, `examples/cline/`, `examples/opencode/`);
  Claude Code remains the intact default.
- **Windows support:** PowerShell bootstrap/verify/e2e scripts, `.cmd`
  shims, TCP-loopback writer. Scripts exercised under pwsh 7.4.6 on Linux;
  real Windows not yet validated.
- **Commands:** `init`, `status`, `task-create`, `task-list`, `event-add`,
  `search`, `claim-add`, `claim-list`, `confirm-claim`,
  `confirm-correction`, `request-confirmation`, `claim-link-test`,
  `experiment-record`, `experiment-check`, `resume`, `sync-config`,
  `override-issue`, `experiment-heartbeat`, `retention-run`, `task-promote`,
  `hook`, `mcp`, `check-config`, `delete-task`, `kill-switch`, `doctor`,
  `metrics`, `verify-profiles`, `writer`, `shim`, `poller`, `consolidate`.
  Machine-readable reference: `agent-manifest.json`.
- **Docs & examples:** spec, architecture (Mermaid + draw.io), user /
  developer / agent / Windows guides, testing plan, dogfood and stability
  reports, sample hook payloads/responses and resume pack, `llms.txt`.

### Hardened (external review)

- Closed-loop claim evidence: supported/rejected versions store canonical
  argv, env hashes, file hashes, evidence event/experiment ids; supported
  identity-tracked claims go `stale` when an evidence file changes or
  disappears.
- Scope order `none < unit < integration < production`; contrary evidence
  rejects only at equal/greater scope; infrastructure/config/timeout
  outcomes never contradict supported claims.
- Structured argv-based claim matchers (plain token, `tool:pytest`,
  `argv_contains:`, `argv_regex:`, JSON) — never substring matching.
- Repo/branch-scoped task resolution; ambiguous scope returns an index and
  guesses nothing.
- Async submit with empty stdout is `submitted`/`unknown`, never completed;
  ADF context persisted from command/env/config, missing context reported
  as `missing_context` instead of polled with a bogus command.
- Shims fail open on import, preserve stdin/TTY/streaming, tee async stdout
  with bounded capture, propagate ledger session/task env.
- Poller writes route through the writer low-priority lane with fallback;
  queued-work reordering only, no preemption.

### Validated vs simulated at 0.1.0

- Emulator-validated: Databricks shapes (MiniLake 1.9.3 + CLI/SDK),
  BigQuery shapes (goccy emulator v0.6.1), ADF factory create/read only
  (cloudemu), Azurite blob smoke. **Real cloud: unvalidated**; ADF
  pipeline-run: simulated only.
- Real-client: OpenCode MCP connected; Claude Code CLI doctor OK.
  Simulated: Cline/OpenCode payloads, Claude Code live hooks, Windows.
- CI workflow written (Linux/macOS/Windows × Python 3.11–3.13) but not
  observed green — the pushing integration lacked workflow-file permission.

[Unreleased]: https://github.com/AlbertoOropeza/agent-work-ledger/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/AlbertoOropeza/agent-work-ledger/releases/tag/v0.1.0
