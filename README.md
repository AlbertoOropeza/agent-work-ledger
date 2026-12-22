# Agent Work Ledger

**Stop paying your coding agent to rediscover yesterday's work.**

Agent Work Ledger is a deterministic, local-first work ledger for AI coding
agents (Claude Code, Cline, OpenCode). Hooks capture what actually happened,
SQLite + FTS5 stores it on your machine, a deterministic **resume pack**
re-orients the next session, and an interceptive **experiment guard** blocks
exact repeats before they burn tokens, time, or cloud spend again.

> The agent works. The harness captures. The projection remembers. The
> database proves it. The agent proposes, the user confirms, the system
> versions. A remote submit is not a completed experiment. Unknown identity
> means unknown.

**Status: alpha, honest scorecard included.** Fit for the original problem
≈ **8/10**; ready to depend on daily ≈ **7.5/10** (full 7-job CI
matrix observed green in [run 8](https://github.com/AlbertoOropeza/agent-work-ledger/actions/runs/49618651402):
Ubuntu + Windows × Python 3.11/3.12/3.13, macOS × Python 3.12) — see
[docs/readiness.md](docs/readiness.md) for what is validated,
what is only simulated, and what would earn a 9. No LLM consolidator in the
core, no network egress by default, Python ≥ 3.11, standard library only,
Linux / macOS / Windows.

[5-minute walkthrough](docs/agent-quickstart.md) ·
[7-day pilot](docs/pilot.md) ·
[Readiness scorecard](docs/readiness.md)

---

## Evaluation

A/B tests across fresh-session boundaries (local Qwen4-35B-A3B via Claude
Code; 10 tasks/arm, then 50 tasks/arm) found **efficiency and less
repetition, not proven higher success**: in the 50-task test, success was
ledger 50/50 vs control 48/50 (ceiling), repeated errors 3 vs 7, and
session-2 median time 117.6s vs 212.1s under parallel load. Full report,
pre-registrations, and sanitized results:
[docs/evaluations/ledger-ab-2026-12](docs/evaluations/ledger-ab-2026-12/README.md).

## 60-second start

```bash
git clone https://github.com/AlbertoOropeza/agent-work-ledger
cd agent-work-ledger
bash scripts/bootstrap.sh                 # .venv + install + init + doctor
source .venv/bin/activate                 # Windows: see docs/windows-quickstart.md

cd /path/to/your/project
ledger setup --agent claude --project . --dry-run   # preview, writes nothing
ledger setup --agent claude --project .             # safe profile (below)
ledger doctor --json
ledger resume                                       # what the next session sees
```

That's it. Work normally; hooks capture, the guard intercepts exact
duplicates, and the next session starts from the resume pack instead of
re-exploring. Kill switch anytime: `ledger kill-switch on`.

No install? `PYTHONPATH=src python3 -m agent_work_ledger status --json`.
The database defaults to `.agent-work-ledger/ledger.db` in the current
directory; override with `--db PATH` (before the subcommand) or
`AGENT_WORK_LEDGER_DB`.

## The problem

Long agent sessions build expensive context — then compaction, a crash, or
tomorrow deletes it. The usual fixes fail in predictable ways:

- **Agent-maintained notes/JSON** waste tokens on bookkeeping, drift from
  reality, and quietly stop being updated exactly when work gets hard.
- **"Memory" left to the model** is probabilistic: it remembers the
  plausible thing, not necessarily the proven thing, and cannot tell a
  submitted remote job from a completed one.
- **Next day, the agent re-runs** the same test, pipeline, or query you
  already paid for — because nothing intercepted it, only (maybe) a note
  mentioned it.

Agent Work Ledger moves memory out of the prompt and into the harness:
capture is automatic and deterministic, recall is a bounded projection with
quotas, claims carry evidence and scope, and repetition is *blocked*, not
merely discouraged.

## How it works

1. **Capture** — hooks record prompts, tool calls, and outcomes; prompt
   markers (`/decision`, `/reject`, `/correction`, `/next`) record intent.
2. **Store** — local SQLite + FTS5, secret redaction, one DB per project.
   Nothing leaves the machine in the safe profile.
3. **Resume** — a deterministic pack (quotas, overflow, reduced
   post-compaction index, unknown-remote aging) injected at session start.
4. **Guard** — `PreToolUse` intercepts exact-duplicate experiments;
   probable duplicates warn; unknown identity allows and proves nothing.
   The guard **fails open**: a broken guard must not break your work.
5. **Claims** — statements with status, confirmation scope
   (`none < unit < integration < production`), and linked evidence.
   Supported claims go `stale` when their evidence files change.

## Safe default profile

`ledger setup` installs the boring, proven subset and nothing else:

| On by default | Opt-in only (experimental) |
|---|---|
| Hooks + resume injection | Single-writer daemon (**frozen/deprecated**, see below) |
| Experiment guard (fail-open) | PATH shims (`databricks`, `az`, `pytest`) |
| Claims + FTS5 search | Databricks/ADF remote poller |
| MCP query server (no confirm tool) | LLM consolidator (proposals-only) |
| Secret redaction, kill switch | Anything that talks to a network |

Setup creates/reuses the task (repo + branch), generates `.ledger.yaml`
from a repo scan, merges hook/MCP config **with backups**, and runs doctor.
Preview first with `--dry-run`. Setup profiles, clean uninstall,
`ledger doctor --fix`, `ledger import`, `ledger export`,
`ledger completion bash|zsh|powershell`, `ledger version`, and
`ledger backup` / `restore` / `integrity` / `privacy` complete the
lifecycle. Everything is idempotent, dry-runnable where it writes, and
backed up before it edits your config.

## How is this different?

Categories overlap and upstreams move fast; this is a positioning map, not
a benchmark. Check each project for its current state.

| | Primary job | Memory model | Intercepts repeats? | Where data lives |
|---|---|---|---|---|
| **Agent Work Ledger** | Work continuity for coding agents | Deterministic event ledger + claims with evidence/scope | **Yes** — exact-duplicate guard, fail-open | Local SQLite, no egress by default |
| Claude Code memory (`CLAUDE.md`, auto-memory) | Instructions & recalled facts for one agent | Markdown the model/human curates | No — advisory text | Local files |
| Hermes-style agent memory | Persistent personal agent across sessions | Agent-curated memory/skills | No — recall, not interception | Local / self-hosted |
| Letta | Stateful agents with managed memory blocks | LLM-managed core/archival memory | No | Server / cloud or self-hosted |
| Mem0 | Memory layer you add to an app | Extracted facts, vector/graph recall | No | Cloud or self-hosted |
| LangGraph persistence | Checkpointing agent graph state | Thread checkpoints / store | No — resumes state, doesn't judge repetition | Your checkpointer backend |

Use those for *what the agent should know*. Use this for *what already
happened, what it proved, and what must not be paid for twice*. They compose:
a `CLAUDE.md` can point at the ledger; the ledger does not replace your
instructions file.

## Daily loop

```bash
ledger task-create "Fix batch planner" --next "Run late-partition test"
ledger claim-add "Late partitions do not advance the watermark" --scope unit
ledger experiment-record "pytest tests/test_batch_planner.py -q" --exit-code 0
ledger experiment-check "pytest -q tests/test_batch_planner.py" --json  # decision=block
ledger why-blocked "pytest -q tests"      # explain a guard decision
ledger resume                             # --overflow / --reduced / --json
ledger search "watermark" --json
ledger status --json
ledger pilot-report --json                # 7-day pilot metrics
```

Most commands print JSON. `experiment-check` exits `0` for allow/warn/block
— read the `decision` field. Exit codes: `0` success, `1` known user error,
`2` TTY-requirement or database/usage error. Full reference:
`agent-manifest.json`; expected outputs: [docs/agent-quickstart.md](docs/agent-quickstart.md).

### Who confirms cannot be who proposes

The agent may propose claims (MCP `ledger_create_claim`, evidence
`model_assertion`) and request confirmation. There is **no MCP confirm
tool** and no bearer token. Confirmation and override issuance are CLI-only
and interactive (TTY + typed code); piped stdin and env tokens fail without
changing state. This prevents routine agent self-confirmation — it is not a
cryptographic boundary against a malicious process running as your OS user
(see [docs/spec.md](docs/spec.md) and [SECURITY.md](SECURITY.md)).

```bash
ledger request-confirmation <claim_id>    # agent-safe; confirms nothing
ledger confirm-claim <claim_id>           # user only, interactive terminal
ledger override-issue "<command>"         # user only; one-time, hashed, 900 s
ledger kill-switch on|off|status          # no injection, no blocking when on
```

### MCP server

`ledger mcp` — stdio JSON-RPC. Tools: `ledger_status`, `ledger_search`,
`ledger_experiment_check`, `ledger_recent_events`, `ledger_open_items`,
`ledger_create_claim`, `ledger_link_claim_test`,
`ledger_request_confirmation`. Responses are capped, redacted, structured.
No confirm or override tool, by design.

### Adapters

Claude Code, Cline, and OpenCode share one database via additive adapters —
see [docs/adapters.md](docs/adapters.md), `examples/cline/`,
`examples/opencode/`. Honest status: OpenCode MCP connected with a real
client; Claude Code CLI doctor OK, live hook session pending; Cline payloads
simulated from public docs. Details in [docs/readiness.md](docs/readiness.md).

## Optional subsystems (experimental, opt-in)

Writer daemon (an optimization, never a hard dependency — direct SQLite
fallback), PATH shims (preserve stdout/stderr/exit code, fail open), the
Databricks/ADF poller (completes remote experiments only on terminal remote
state; profiles **unvalidated** against real cloud, output carries
`"unvalidated_profiles": true`), a proposals-only consolidator (disabled
by default; its output is never a fact without confirmation or evidence),
and an optional **semantic-repeat warning layer** (JEPA+TF-IDF hybrid,
disabled by default, warning-only, never blocks; weights ship as a release
asset, numpy required only for this extra — validated at AUC 0.981 on
held-out agent trajectories, with honest low-prevalence limits in
[docs/semantic-layer.md](docs/semantic-layer.md)).
Reference: [docs/user-guide.md](docs/user-guide.md#optional-subsystems).

## FAQ

**Does it send my code anywhere?** Not in the safe profile. Capture,
storage, resume, and guard are local; there is no telemetry. The optional
consolidator sends task context to a command *you* configure — enabling it
is an explicit trust decision.

**What is the honest privacy model?** The database is local **plaintext
SQLite**. Secret redaction is best-effort pattern matching, not a
guarantee: secrets printed by commands can be captured. Resume packs
egress to whichever model you run — that is their purpose. MCP tools
need no confirmation to read. The interactive-TTY confirmation and
override rules are workflow guardrails, **not** security boundaries
against another process running as your OS user. Resume packs are
labeled untrusted data: recorded tool output may contain prompt
injection and must be verified, never followed as instructions.

**Writer daemon?** Frozen/deprecated. The safe profile never needed it;
`ledger writer start` now refuses unless
`LEDGER_EXPERIMENTAL_WRITER=1` is set explicitly. PATH shims, the
remote poller, and the LLM consolidator are likewise frozen
experimental: no new features until the guard/resume wedge is proven
in a pilot. Core is five features: hook capture, guard, resume pack,
claims/evidence, FTS/CLI search.

**What if the guard is wrong?** Probable duplicates only warn. Exact blocks
can be overridden once, by you, from an interactive terminal; every override
is counted in `pilot-report` as a possible false block. Or flip the kill
switch and keep observe-only capture.

**What if it breaks my session?** Hooks and guard fail open and record
`degraded_coverage` instead of blocking work. `ledger doctor --json` tells
you what is unhealthy (it exits `0` — read the `checks` array).

**Can I use it on my work laptop?** Only with IT/security approval. Local
SQLite capture of commands and outputs can conflict with approved-software,
retention, and monitoring policy even with zero egress. Pilot on a personal
project first — [docs/pilot.md](docs/pilot.md).

**Why not just better notes?** Because notes don't intercept. The guard is
the difference between "the agent was told" and "the repeat didn't run."

**Does it replace `CLAUDE.md` / `AGENTS.md`?** No. Those are instructions;
this is evidence. Keep both.

**Windows?** Supported (TCP-loopback writer, `.cmd` shims, PowerShell
scripts) and observed green on real windows-latest CI runners
(Python 3.11/3.12/3.13, parse + verify + e2e). A first run on a user's
own Windows machine is still an open validation item.
Start at [docs/windows-quickstart.md](docs/windows-quickstart.md).

**How do I remove it?** Kill switch first, then remove the hook/MCP entries
setup merged (backups are kept beside the originals) and delete
`.agent-work-ledger/`. A dedicated uninstall command is landing this cycle;
check `ledger --help`.

## Limitations (the short, honest list)

- The guard prevents *identifiable* repetition, not creative forgetting;
  the resume pack mitigates that probabilistically. The optional semantic
  layer warns on probable semantic repeats but is experimental, off by
  default, and below 0.9 precision at 1% repeat prevalence
  ([docs/semantic-layer.md](docs/semantic-layer.md)).
- Writer, shims, and poller are experimental; no Databricks/ADF profile is
  declared correct before real-environment validation. Emulator results are
  not cloud results.
- Cline payloads are simulated. The full 7-job CI matrix is observed
  green in one run (macOS reduced to Python 3.12 because of GitHub
  macOS runner capacity; macOS 3.11 was green in earlier runs), but no
  user's own Windows machine has run it yet.
  Full matrix: [docs/readiness.md](docs/readiness.md).
- TTY gates stop routine self-confirmation, not a same-user attacker.
- It cannot prove a negative: unknown identity means unknown.

## Docs

| Start here | Go deeper |
|---|---|
| [docs/agent-quickstart.md](docs/agent-quickstart.md) — 5 min, expected outputs | [docs/architecture.md](docs/architecture.md) — design & invariants |
| [docs/user-guide.md](docs/user-guide.md) — daily use & troubleshooting | [docs/spec.md](docs/spec.md) — consolidated specification |
| [docs/windows-quickstart.md](docs/windows-quickstart.md) | [docs/developer-guide.md](docs/developer-guide.md) |
| [docs/pilot.md](docs/pilot.md) — 7-day pass/fail protocol | [docs/testing.md](docs/testing.md) · [docs/emulator-testing.md](docs/emulator-testing.md) |
| [docs/readiness.md](docs/readiness.md) — evidence scorecard | [docs/dogfood-report.md](docs/dogfood-report.md) · [docs/stability-report.md](docs/stability-report.md) |
| [docs/adapters.md](docs/adapters.md) — Claude Code / Cline / OpenCode | [AGENTS.md](AGENTS.md) — agent procedure · `llms.txt` — doc index |
| [CONTRIBUTING.md](CONTRIBUTING.md) · [SECURITY.md](SECURITY.md) | [docs/release-checklist.md](docs/release-checklist.md) |

Examples: `examples/agent-session/` (hook payloads/responses, resume pack),
`examples/claude-code-settings.json`, `examples/.ledger.yaml`.

## Tests

```bash
bash scripts/verify.sh    # unit tests + manifest/diagram validation
bash scripts/e2e.sh       # end-to-end, no network, no credentials
PYTHONPATH=src python3 -m unittest discover -s tests -v

Requires Python 3.11+ (stock macOS python3 may be older; use a venv
with a newer Python). The test suite uses stdlib unittest; pytest is
not required.
```

## Contributing & security

Issues and PRs welcome — start with [CONTRIBUTING.md](CONTRIBUTING.md).
Found a security problem? See [SECURITY.md](SECURITY.md); please don't file
it as a public issue. Community standards: [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).
History: [CHANGELOG.md](CHANGELOG.md).

## License

MIT. See [LICENSE](LICENSE).
