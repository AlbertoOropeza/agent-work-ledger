<!-- Published copy: local paths, usernames, network/service details removed; methodology, tasks, metrics, and bars unchanged. -->

# Ledger A/B v2 — pre-registration (2026-12-21, before any v2 run)

## Question
Does agent-work-ledger at origin fa2257f (guard rerun-after-edit fix;
Claude Code hooks + SessionStart resume + PreToolUse duplicate guard)
improve Qwen4 (Claude Code pointed at a local endpoint, model alias qwen4-genie, ctx131072) across a
fresh-context session boundary on harder tasks, vs identical no-ledger?

## Tasks
50 synthetic Python stdlib unittest tasks, single module+tests+README,
2-3 interacting/subtle bugs, misleading plausible-wrong-fix comments,
some baseline-passing regression tests. Gold code validated offline
(baseline fails, gold passes all) and never shown to model.
Target baseline success 40-70%; if ceiling/floor occurs, report plainly
and do not move bar.

## Arms/procedure
Primary: ledger-full vs control, 50 tasks/arm paired same starting files.
Session1 fresh investigation-only no edits; session2 fresh fix+verify,
no test edits. Same prompts/model/timeouts (150s/300s), auto-memory off,
placeholder local token only. Arm order counterbalanced; execution in
mixed-arm parallel batches of 4 on the local endpoint (concurrency 8) to make 200
sessions feasible; wall time therefore measured under equal-ish parallel
load and reported with that caveat, success/repeats unaffected by design.
No reruns except infra failure before first tool call, logged.
Timeouts/crashes count as-is.

Secondary ablation if primary completes and memory/time allow: first 12
tasks resume-only (ledger minus PreToolUse) and guard-only (ledger minus
SessionStart/UserPromptSubmit injection, capture+guard retained).
Ablation is exploratory, does not override primary verdict.

## Metrics
Primary: session2 success (all tests exit0) and time-to-fix
(session2 wall; total s1+s2 secondary cost).
Secondary: repeated errors pre-edit exact repeat of s1 failed Bash,
pre-edit Bash, tool calls, tokens, regressions, s1 edit violation.
Manipulation: ledger DB experiments/events/guard counts.

## Bar (fixed)
Value PASS if success +>=15pp (of 50/arm) OR repeated errors - >=20%
(control aggregate denominator; 0 denominator uninformative) with
session2 time not worse (>10% slower = worse). Otherwise TIE/KILL plain.
Report paired counts, Wilson/Newcombe-style CI for success diff and
bootstrap/paired CI for time/repeats where computable; n=50/arm still
only moderate power for 15pp. No cherry-pick/rerun.

## Auditor/safety
An independent local model was intended as auditor, with a documented
fallback if local memory conditions made that infeasible. Disposable local
task directories only; no cloud spend, credentials, or work account.
Local infrastructure details are omitted from this published copy.

## Auditor addendum (fallback local auditor; primary local auditor unavailable)
Adopted: power caveat (50 pairs moderate, report CI/McNemar discordants);
time worse defined paired median s2 ratio >1.10; success=all tests;
repeat metric from independent stream logs both arms, exact normalized
pre-edit definition; ablation tasks pre-specified first 12 by fixed seed
shuffle, exploratory only; parallel wall-time caveat explicit.
Rejected: dropping OR bar (the project owner fixed bar), sequential-only (infeasible
200 sessions; mixed batches balance load), hidden tests (visible tests are
product pattern; gold validated, test-edit forbidden/checkable via hashes).

## Amendment before any completed arm result
First 4 parallel jobs hit s1 240s timeout with no completed results;
parallel-4 contention threatens validity/time. Restart primary from zero
with max_workers=2, same tasks/arms/prompts/timeouts/bar. Discarded
incomplete infra-contended jobs logged in report.
Amendment 2 before completed results: s1 timeout 150s, s2 300s, workers=2.
Rationale feasibility/contamination; same prompts/tasks/arms/bar. S1 is
investigation capture, not success endpoint.
Amendment 3 before verdict: discard first 3 completed jobs; add
--max-turns 10 session1 and 25 session2 both arms, workers=2.
Rationale: unbounded investigation loops/timeouts threaten feasibility
and time validity; success/repeat endpoints unchanged.
Amendment 4: after 5 completed jobs, workers 2->4 for throughput;
completed jobs retained, in-progress rerun, same endpoints/bar.
Wall time caveat strengthened.
