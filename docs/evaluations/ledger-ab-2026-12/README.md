# Does deterministic agent memory make a local coding model more efficient?

## TL;DR

We tested `agent-work-ledger` — deterministic, local capture of coding-agent
experiments, a fresh-session resume pack, and a duplicate-command guard — against
an otherwise identical no-ledger control, using a local Qwen4-35B-A3B model
through Claude Code.

The honest result: **efficiency and less repetition, not proven higher
capability.**

In the larger test (50 tasks per arm):

- Success: ledger **50/50**, control **48/50** (+4 percentage points; paired
  bootstrap 95% CI 0 to +10pp; McNemar exact p=0.50). This did **not** meet our
  pre-registered +15pp success bar. The control success rate was 96%, so the
  tasks hit a ceiling despite being designed to be harder.
- Repeated errors: ledger **3**, control **7** (-57% relative to the control
  aggregate). This crossed our pre-registered -20% bar, but the paired
  difference 95% CI was -10 to +2, which **includes 0**.
- Session-2 median time: ledger **117.6s**, control **212.1s** (ratio 0.55;
  95% CI 0.39-0.73), measured under parallel load.
- Tool calls total: ledger **834**, control **1053**.
- Session-2 pre-edit Bash calls: ledger **102**, control **160**.
- Session-2 timeouts: ledger **6/50**, control **16/50**.
- Regressions: **0** in both arms.

Mechanical pre-registered verdict: **PASS** by the repeated-errors-plus-time
rule. Statistical verdict: **value not proven** for success or repeats; the
efficiency signal is the strongest part.

If your goal is "make the same model waste less time rediscovering failed
commands across fresh sessions," this is encouraging. If your claim is "memory
makes the model smarter," this experiment does not prove that.

## What agent-work-ledger is

`agent-work-ledger` is an open-source, local-first work ledger for coding
agents. The idea is deliberately boring:

1. Capture tool experiments deterministically through agent hooks, instead of
   asking the model to maintain its own notes.
2. Store events locally in SQLite with full-text search.
3. On a fresh session, inject a compact resume pack: what was tried, what
   failed, what passed, and what evidence exists.
4. Guard against exact duplicate reruns of commands that already failed,
   unless a file edit happened in between.

No LLM consolidator is required for the core loop. The ledger is meant to be
auditable memory, not a second brain making unverifiable summaries.

Repository: https://github.com/AlbertoOropeza/agent-work-ledger

## Why test across a fresh-session boundary?

Long coding sessions accumulate context. When a session ends, compacts, or a
new agent starts, the next session often repeats investigation: rerunning the
same failing test command, re-reading the same files, and re-deriving facts the
previous session already paid for.

So both experiments used two fresh sessions per task:

- **Session 1:** investigation only, no edits.
- **Session 2:** fresh context, fix and verify.

The only intended difference between arms was ledger hooks/resume/guard versus
nothing. Auto-memory was off in both arms. Prompts, model, timeouts, and
starting files were matched.

A "repeated error" was pre-defined narrowly: in session 2, before any edit,
rerunning the exact normalized Bash command that had failed in session 1.
Post-edit verification reruns were not counted as repeats.

## Experiment 1: 10 tasks

The first test used 10 synthetic Python bug tasks, 10 tasks per arm.

| Metric (denominator: 10 tasks/arm unless stated) | Ledger | Control |
|---|---:|---:|
| Success | 10/10 | 10/10 |
| Repeated errors (aggregate) | 0 | 8 |
| Session-2 pre-edit Bash calls | 16 | 29 |
| Session-2 tool calls | 72 | 102 |
| Session-2 wall time | 330s | 431s |
| Total wall time (session 1 + 2) | 835s | 1100s |
| Total tool calls | 161 | 227 |
| Output tokens total | 54,285 | 84,374 |
| Regressions | 0 | 0 |

Repeated errors were 0 vs 8: 8 of 10 control tasks had exactly one repeat, and
2 had none. That crossed the pre-registered -20% bar. Success was 10/10 in
both arms, so the tasks were too easy to test repair capability.

Manipulation check: ledger databases captured 6-19 experiments per task, and
guard warn/block events appeared in 7/10 ledger tasks. The treatment was live,
not a null arm.

One real bug was found by this test: the guard initially blocked a legitimate
verification rerun after an edit. That was fixed before experiment 2: a rerun
is allowed when a same-task file edit intervenes; an exact repeat with no edit
still blocks, and a fresh failure re-arms the guard.

Caveat: session-1 tool calls also differed (ledger 89 vs control 125) even
though session 1 had only hooks/guard and an empty resume. At n=10, stochastic
variance is large. Session-2 deltas are the cleaner read, and even those are
noisy.

## Experiment 2: 50 harder tasks

The second test used 50 paired synthetic Python tasks per arm. Each task had a
single module, tests, and README, with 2-3 interacting or subtle bugs,
misleading plausible-wrong-fix comments, and some baseline-passing regression
tests. Gold code was validated offline (baseline fails, gold passes) and never
shown to the model. The target control success rate was 40-70%; the actual
control success rate was 48/50 = 96%, so the ceiling problem remained.

Procedure: session 1 fresh investigation only (150s, max 10 turns), session 2
fresh fix and verify (300s, max 25 turns). Arm order was counterbalanced.
Execution used mixed parallel workers, so wall time was measured under
parallel load and should be read with that caveat. No completed jobs were
rerun; timeouts counted as-is. Session-1 edits were 0 in both arms.

Pre-registered value bar: success at least +15pp, **or** repeated errors at
least 20% lower with session-2 time not worse. Otherwise report tie/kill
plainly.

| Metric (denominator: 50 tasks/arm unless stated) | Ledger | Control |
|---|---:|---:|
| Success | 50/50 | 48/50 |
| Repeated errors (aggregate) | 3 | 7 |
| Session-2 pre-edit Bash calls | 102 | 160 |
| Tool calls total | 834 | 1053 |
| Session-2 median time | 117.6s | 212.1s |
| Total wall time (session 1 + 2) | 14,638.8s | 18,315.0s |
| Session-1 timeouts | 41/50 | 44/50 |
| Session-2 timeouts | 6/50 | 16/50 |
| Regressions | 0 | 0 |

Manipulation check: ledger databases captured 500 experiments across 50 tasks,
and guard warn/block events were present.

Interpretation:

- **Success:** +4pp, below the +15pp bar, CI includes small/no effect, ceiling.
- **Repeats:** -57% relative, above the -20% bar, but CI for the paired
  difference includes 0. Directionally good, not statistically settled.
- **Time/tool use:** session-2 median time ratio 0.55, fewer pre-edit Bash
  calls, fewer total tool calls, fewer session-2 timeouts. This is the
  clearest signal, with the parallel-load caveat.

## Ablation: resume vs guard (exploratory, n=12)

On 12 pre-specified tasks, we also ran resume-only and guard-only variants.
This was exploratory and not powered for firm conclusions.

| Arm (12 tasks) | Success | Repeated errors | Session-2 median time |
|---|---:|---:|---:|
| Full ledger | 12/12 | 0 | 114.4s |
| Control | 11/12 | 3 | 267.6s |
| Resume-only | 11/12 | 2 | 235.1s |
| Guard-only | 10/12 | 0 | 295.1s |

Exploratory read: the guard suppresses exact repeats but alone is slow;
resume alone cuts some time but not repeats; the full combination looked best
on this subset. With n=12, do not overclaim synergy.

## Limitations

- Synthetic single-file Python tasks, not real multi-file repositories.
- One local model (Qwen4-35B-A3B) and one agent harness (Claude Code).
- Success ceiling in both experiments; control success was 100% in v1 and
  96% in v2, far above the intended 40-70% discriminating range.
- Repeated-error metric is exact-string based. Paraphrased commands can evade
  it; pre-edit Bash counts only partially cover that.
- Session-1 timeout rates in v2 were very high in both arms (41/50 ledger,
  44/50 control), reflecting investigation loops and time/turn limits.
- Wall time in v2 was measured under mixed parallel load.
- Minor capture inconsistency remains: in some databases, session start/end
  event counts were incomplete, although resume still worked.
- No claim is made about cloud frontier models, other languages, or real
  production codebases.

## What would prove more?

The next decisive test is not more easy synthetic tasks. It needs tasks where
the control actually struggles: real multi-file repo issues or much harder
hidden-test tasks with control success around 40-70%. If success is the
endpoint, plan for at least 100 paired tasks. Time, tool calls, tokens, and
repeated investigation should remain secondary endpoints, because efficiency
may be the real product value even when success does not move.

Help wanted: hard task suites, other models/harnesses, and real-repo
replication. Especially valuable are tasks where a fresh session plausibly
repeats expensive investigation.

## Reproducibility notes

- Model: Qwen4-35B-A3B served locally; Claude Code pointed at a local
  Anthropic-compatible endpoint. No cloud model credits were used for the
  agent runs.
- Ledger version for v2 included the guard rerun-after-edit fix.
- Auto-memory off in both arms; same prompts/timeouts; counterbalanced order;
  timeouts counted as-is; no reruns of completed jobs.
- Success meant all task tests passing. Test edits were forbidden/checkable.
- Repeated errors were counted from independent stream logs in both arms using
  the pre-registered exact normalized pre-edit definition.

Evidence in this folder (machine-specific paths and local infrastructure
details removed; model summary tails omitted from result JSON):

- [Pre-registration v1](preregistration-v1.md)
- [Pre-registration v2](preregistration-v2.md)
- [Results v1](results-v1.json)
- [Results v2](results-v2.json)
- [Analysis v2](analysis-v2.json)
- [Logs summary v2](logs-summary-v2.txt)

## Bottom line

Deterministic agent memory did not prove it makes a local coding model more
capable. It did show a consistent efficiency pattern across two tests: fewer
repeated failed commands, fewer pre-edit probes, fewer tool calls, and faster
second sessions.

For agent tooling, that may be enough. Tokens, time, and repeated
investigation are real costs. But the claim should stay exactly that size
until harder tasks prove more.
