# 7-day pilot protocol

Goal: decide with data whether the ledger solves the original problem —
agent-maintained JSON wasting tokens, memory left to the agent failing, and
work repeating the next day.

## Setup (day 0, personal project only)

```bash
ledger setup --agent claude --project .        # or cline / opencode
ledger doctor --json
```

Safe profile only: hooks + resume + guard. Do not enable writer, shims,
poller, or consolidator during the pilot. Kill switch anytime:
`ledger kill-switch on`.

Windows: `powershell -ExecutionPolicy Bypass -File scripts\bootstrap.ps1`,
then `.venv\Scripts\ledger.exe setup --agent claude --project .`

## Daily use

- Work normally. Markers (`/decision`, `/reject`, `/next`) are optional;
  count them as friction if you need them often.
- When blocked, run `ledger why-blocked "<command>"`. Override only from an
  interactive terminal if the rerun is genuinely needed; every override is
  counted as a possible false block.
- Note minutes spent on ledger ritual per day (setup, markers, overrides,
  config edits). The tool cannot measure this for you.

## Day 7

```bash
ledger pilot-report --json
ledger metrics --json
```

## Pass / fail criteria

Keep it only if most pass:

| Criterion | Pass |
|---|---|
| Exact identity coverage | >= 70% of experiments |
| False-block proxy (overrides / blocks) | <= 20% |
| Manual markers | <= 10 in the week |
| Resume pack | <= 6,000 chars (~1,500 tokens) |
| Degraded coverage events | 0 |
| Next-day resume | You start from the pack without re-exploring |
| Ritual time | < 5 min/day average |
| Repeated experiments | At least one real duplicate blocked or visibly avoided |

Fail honestly if: resume packs are correct but useless, guard blocks annoy
more than repeats cost, setup/config needs constant edits, or you stop
trusting it and go back to manual JSON. A failed pilot is a successful
experiment; delete the hooks and keep the data.

## Work computer

Do not pilot on a work laptop without IT/security approval. Local capture
of commands, outputs, and context in SQLite can conflict with
approved-software, retention, and monitoring policy even with no egress.
