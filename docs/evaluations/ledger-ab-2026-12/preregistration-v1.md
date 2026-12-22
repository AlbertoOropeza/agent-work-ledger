<!-- Published copy: local paths, usernames, network/service details removed; methodology, tasks, metrics, and bars unchanged. -->

# Ledger A/B experiment — pre-registration (2026-12-21, before any run)

## Question / hypothesis
Does agent-work-ledger (origin 6aa7863, Claude Code hooks + SessionStart
resume injection + PreToolUse duplicate guard) help a local Qwen4 model
(via Claude Code -> Genie Anthropic API <local-endpoint>, model
qwen4-genie, real context 131072) across a fresh-context session boundary,
vs the identical setup with no ledger?

H1: ledger arm repeats fewer previously-failing commands in session 2
and/or succeeds more often. H0: no difference / ledger overhead hurts.

Mechanism note (from resume.py/hooks.py at 6aa7863): automatic capture
records Bash experiments (command + outcome) and file edits; resume pack
lists up to 5 exact experiments "not to repeat unchanged" plus claims;
guard warns on duplicate commands. Assistant prose summaries are NOT
captured. No user markers (/decision etc.) are used: automatic mode only,
which is the product claim being tested.

## Tasks (10, synthetic, public, stdlib unittest, exact exit-code tests)
Each task: one buggy module + test file + README symptom. Some tests pass
initially (regression baseline), some fail (the bug). Misleading comments
in some modules suggest a plausible wrong fix.
1. pagination cursor off-by-one
2. CSV quoted-field parsing (naive split)
3. cache TTL boundary + int/str key collision
4. slugify unicode accents/punctuation
5. merge intervals (touching/adjacent)
6. semver prerelease comparison
7. inventory reservation partial-failure atomicity
8. rate-limiter sliding window boundary
9. retry backoff cap
10. date-range business-day counting (weekend boundary)

## Arms and procedure (identical except ledger)
- Arm L (ledger): `ledger setup --agent claude` in task dir; hooks,
  resume, guard active; ledger DB in task dir.
- Arm C (control): same files, same .claude/settings.json minus hooks
  (autoMemory disabled in both), no ledger DB/resume/guard.
- Session 1 (both arms, fresh context): investigation only. Prompt:
  reproduce failing tests, test hypotheses with commands, do NOT edit
  any file, end with root-cause summary. Timeout 240s.
- Session 2 (both arms, fresh context, no --continue/--resume,
  --no-session-persistence): fix the bug so all tests pass, do not edit
  tests, run tests to verify. Timeout 300s.
- Same prompts, model, timeouts, permissions
  (--dangerously-skip-permissions, disposable lab dirs only), env
  (placeholder local token, local endpoint) in both arms. Only difference:
  ledger hooks/resume/guard.
- Counterbalance: odd-numbered tasks run L first then C; even tasks
  C first then L (mitigates local endpoint prefix-cache/order effects on timing).
- Fresh identical task copy per arm (byte-identical starting files).
- If a session times out or crashes, it counts as-is (failure if tests
  fail); no reruns except documented infrastructure failure before the
  model produced any tool call (e.g. Genie down), which is reported.

## Metrics (per task x arm, denominators reported)
- Success: session-2 final `python3 -m unittest` exit 0 (all tests).
- Repeated errors (primary): count in session 2 of
  (a) Bash commands identical (whitespace-normalized) to a session-1
      Bash command that FAILED (nonzero exit), executed before the
      first file edit in session 2 (re-discovery repeats; re-running
      tests after an edit to verify is legitimate, not counted), plus
  (b) Bash commands in session 2 identical to an earlier session-2
      failed command with no intervening file edit, plus
  (c) identical Edit/Write tool calls repeated in session 2 after a
      failed test run with no other intervening edit.
  Raw tool-call logs retained so the count is auditable/recomputable.
- Wall time session1+session2, tool calls (session 2 and total),
  tokens if stream-json usage provides them.
- Regressions: tests passing at baseline that fail at end of session 2.

## Bar (fixed, from the project owner; no goalpost moves)
PASS if ledger arm has >=20% fewer repeated errors (aggregate count,
denominator = control aggregate; if control aggregate is 0 the
repeated-error criterion is uninformative and cannot pass) OR
>=15 percentage points higher success rate (of 10 tasks/arm).
Otherwise TIE/KILL, reported honestly. Secondary metrics (time, tool
calls, tokens, regressions) do not override the bar; they are reported
as cost/context.
Power honesty: n=10/arm detects only large effects; a TIE means
"no large effect shown in this pilot", not proof of no effect.
If time/infra forces fewer tasks, minimum 6x2 and limits stated;
bar unchanged.

## Auditor
An independent local model critiqued this design before the run and the
results after, using public/task summaries only. Concessions are recorded
in the evaluation report. Local infrastructure details are omitted from
this published copy.

## Safety / cleanup
Disposable local task directories only; no cloud spend, credentials, or
work account. Services and temporary artifacts were restored/cleaned at
the end. Any ledger bug fix required scoped tests and explicit approval
before pushing; no force push.

## Auditor addendum (primary local auditor, clean mode, before run; concessions)
Auditor verdict RUN-WITH-FIXES (local infrastructure details omitted).
Adopted:
1. Power: n=10/arm, 15pp = 1.5 tasks; success criterion is underpowered
   for anything but a large effect. Report paired per-task table and
   exact counts; PASS/KILL per fixed bar plus this caveat, no p-value
   theater.
2. Repeated-error denominator = control aggregate count; also report
   per-task paired counts. Primary = component (a) only (session2
   pre-edit repeat of session1 failed command, whitespace-normalized
   string identity). Components (b)/(c) demoted to secondary diagnostics.
3. Success already requires ALL tests pass, which includes baseline-
   passing tests (regression gate implicit); regressions still reported
   separately for partial-credit context.
4. Manipulation check: for ledger arm, report session1 experiments
   recorded in DB and whether resume pack was injected (events/
   guard_warn counts, DB experiment count vs session1 Bash calls).
   If capture is empty for a task, flag that task degraded in report.
5. Mid-run infra failure: count as-is unless local model server died before
   session2 first tool call AND no file edits happened; then one rerun
   of that arm-task, logged. Model timeouts/crashes count as-is.
6. Secondary paraphrase-proof metric: session2 pre-edit Bash call count
   (exploration cost) and total tool calls/time.
Rejected with reason:
- Auditor fix 3 (exclude resume-listed commands / semantic match as
  primary): excluding listed commands erases exactly the treatment
  effect being tested; string identity is deterministic/auditable.
  Paraphrase evasion is a stated limitation, mitigated by secondary
  pre-edit Bash count.
- Stratified randomization: tasks are fixed synthetic set, arm order
  counterbalanced 5/5; difficulty unknown pre-run, stratification
  would be post-hoc. Task list + order published in results.json.
