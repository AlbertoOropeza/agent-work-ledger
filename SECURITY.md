# Security Policy

## Reporting a vulnerability

Please **do not** open a public issue for a security problem.

Report privately through GitHub: on the repository, use
**Security → Report a vulnerability** (private vulnerability reporting) at
<https://github.com/AlbertoOropeza/agent-work-ledger/security>. If that
channel is unavailable, open a minimal public issue that says only "security
report, please provide a private channel" — no details, no proof of concept.

Include, privately: affected version/commit, OS and agent, reproduction
steps, impact, and any suggested fix. Expect an acknowledgement within a
few days; this is a small alpha project, so please allow reasonable time
for a fix before public disclosure. Credit is given in the changelog unless
you prefer otherwise.

## Supported versions

Alpha software: only the latest release / current default branch receives
security fixes. There are no backported patches for older `0.x` versions —
upgrade first, then report if it persists.

## Security model (what this tool does and does not promise)

Agent Work Ledger is a **local** tool. Its guarantees are about keeping
agent work honest and local, not about defending a compromised machine.

### By design

- **Local-only safe profile.** Hooks, SQLite/FTS5 storage, resume packs, and
  the guard run on your machine with no network egress and no telemetry.
- **Secret redaction.** Known secret shapes are redacted before storage and
  in MCP responses. Redaction is pattern-based — treat the database as
  sensitive anyway (see below).
- **Confirmation separation.** The agent can propose claims and request
  confirmation; it cannot confirm them. Confirmation and override issuance
  are CLI-only and interactive (TTY + typed code). There is no MCP confirm
  or override tool and no bearer token. Piped stdin and environment-variable
  tokens fail without changing state.
- **One-time overrides.** Bound to experiment identity + task, stored
  hashed, expire in 900 seconds, consumed once.
- **Fail open, visibly.** Guard/hook/shim failures allow work to proceed and
  record degraded coverage rather than silently pretending protection.
- **Opt-in risk.** Writer daemon (Unix socket chmod 0600; TCP loopback on
  Windows), PATH shims, remote poller, and the proposals-only consolidator
  are off by default. Enabling the consolidator sends task context to a
  command you configure — that is an explicit trust decision.

### Explicitly not promised

- **Not a boundary against a same-OS-user attacker.** A malicious process
  running as you can read the database, fake a TTY, or edit config. The TTY
  gates prevent *routine/accidental agent self-confirmation*, not a hostile
  local process.
- **Not a sandbox.** The guard blocks identifiable duplicate experiments; it
  does not judge whether a command is safe, and unknown identity allows.
- **Not a secrets vault.** Redaction reduces accidental capture; it does not
  make stored prompts/outputs safe to share. Review before pasting
  `doctor`/`status`/resume output anywhere public.
- **Not work-laptop approved.** Local capture of commands and outputs can
  conflict with employer approved-software, retention, and monitoring
  policy even with zero egress. Get IT/security approval before use on a
  managed machine; never use this to route around employer policy.

## Handling your data

- Database: `.agent-work-ledger/ledger.db` by default (override with `--db`
  or `AGENT_WORK_LEDGER_DB`). Back it up like source code; delete it to
  erase history. Retention/deletion commands are documented in
  [docs/user-guide.md](docs/user-guide.md); backup/restore/integrity/privacy
  controls are landing this release cycle (`ledger --help`).
- Config merges keep backups beside the originals — check them before
  sharing dotfiles.
- If you believe a secret was captured unredacted, rotate the secret first,
  then delete the affected task/database; deletion cannot un-copy backups
  you already made.

## Scope for reports

In scope: redaction bypasses, confirmation/override bypasses by the agent
surface (hooks/MCP), guard blocks that can be evaded by trivial rephrasing
of an *exact* duplicate, path traversal or injection via config/payloads,
writer-socket exposure, shim privilege or output-integrity issues, and
anything that causes unexpected network egress in the safe profile.

Out of scope: same-user local attacker scenarios (documented above),
employer-policy questions, and vulnerabilities in Claude Code / Cline /
OpenCode themselves (report those upstream; tell us if our adapter makes
them worse).
