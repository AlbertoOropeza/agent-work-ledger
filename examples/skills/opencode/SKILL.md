---
name: agent-work-ledger
description: Consult the local work ledger before repeating experiments, reproposing approaches, or resuming multi-day work; use when a guard block, resume pack, claim, or ledger marker is involved.
---

# Agent Work Ledger (OpenCode)

Install: copy this folder to `.opencode/skills/agent-work-ledger/` in the
project. Setup: `ledger setup --agent opencode --project .` installs the
OpenCode plugin (calls `ledger hook --format opencode`) plus MCP. The
plugin guards shell commands and surfaces resume context; this skill
covers what to do with that output. All agents share one ledger DB, so a
duplicate run under another agent still blocks here.

## When to consult the ledger

- Session start: read the resume context the plugin provides, or run
  `ledger resume`. Start from the primary next action; never repropose a
  rejected approach unchanged. Omissions listed: `ledger resume
  --overflow`.
- Before an expensive or possibly-repeated experiment (test suite,
  Databricks/ADF/BigQuery submit, long pipeline): the plugin checks
  automatically; manually, run `ledger experiment-check "<command>"
  --json` or MCP `ledger_experiment_check`.
- Before proposing an approach that may have been tried: `ledger search
  "<terms>" --json` or MCP `ledger_search`. Empty results prove nothing.
- When unsure of current state: `ledger status --json`, MCP
  `ledger_status` / `ledger_open_items`. There is no `ledger_resume` MCP
  tool; resume is CLI/plugin output.

## Guard decisions

- `block` (exact duplicate / already in flight): stop. Run
  `ledger why-blocked "<command>"` and report the prior experiment ID and
  reason. Either make a material change (code, input, scope, parameters,
  environment) or ask the user to issue a one-time override from an
  interactive terminal: `ledger override-issue "<command>" --reason "..."`.
  Never evade a block by rewording the command, adding wrappers, toggling
  the kill switch, or editing/deleting the database.
- `warn` (probable duplicate): state the warning, then change materially
  or proceed and record the result.
- `allow` with confidence `unknown`: proceed, but claim neither novelty
  nor duplication. Unknown identity proves nothing.
- A remote submit is not a completed experiment; only a terminal remote
  state completes it. After running anything manually, record it:
  `ledger experiment-record "<command>" --exit-code <real code>`.

## Claims and markers

- Claims you create (`ledger claim-add`, MCP `ledger_create_claim`) are
  proposals, not facts. `scope=none` is never evidence.
- Never self-confirm: `ledger confirm-claim`, `confirm-correction`, and
  `override-issue` are user-only, interactive-TTY commands. There is no
  MCP confirm tool; do not look for one. To request confirmation, run
  `ledger request-confirmation <claim_id>` and hand the user the exact
  command it prints.
- Markers are user input, parsed from user prompts only:
  `/decision TEXT`, `/reject TEXT`, `/correction TEXT`, `/next TEXT`.
  Never fabricate a marker or treat your own text as a user decision.
  You may suggest the user record one.

## Boundaries

- Kill switch on (`ledger kill-switch status`): no resume injection, no
  guard blocking. Report it; change it only on explicit user instruction.
- Copy IDs character for character from ledger output; never invent IDs,
  exit codes, or command syntax. Full procedure: `AGENTS.md` in the
  agent-work-ledger repo.
