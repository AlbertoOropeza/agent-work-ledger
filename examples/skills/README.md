# Agent skills / rules

Concise per-agent instructions teaching the agent when to consult the
ledger, how to react to guard blocks, what the prompt markers mean, and
why it must never self-confirm a claim. They complement the hooks/MCP
installed by `ledger setup`; they do not replace them.

| Agent | File | Install to |
|---|---|---|
| Claude Code | `claude/SKILL.md` | `.claude/skills/agent-work-ledger/SKILL.md` |
| OpenCode | `opencode/SKILL.md` | `.opencode/skills/agent-work-ledger/SKILL.md` |
| Cline | `cline/agent-work-ledger.md` | `.clinerules/agent-work-ledger.md` |

The three files share one core procedure; only install paths and hook
mechanics differ. The full day-one procedure is `AGENTS.md` at the repo
root.
