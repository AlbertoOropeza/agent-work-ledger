# Agent Work Ledger: Consolidated Specification

This document supersedes the research report, revised design, final specification, implementation decisions, and the implementation decisions and Amendments 2–4. Implement from this document alone.

## 1. Purpose and scope

The system prevents agent session amnesia from causing repeated technical work, lost decisions, and false confidence.

It does this through:

- deterministic capture of work events;
- an append-only local ledger;
- deterministic projection of current state;
- a bounded resume pack at session start and after compaction;
- an interceptive guard against identifiable experiment repetition;
- explicit evidence, scope, and identity for claims;
- optional LLM consolidation only after measurement proves deterministic projection insufficient.

The guard protects against **identifiable repetition**. It does not prevent creative forgetting, such as reproposing a rejected approach in new language. That risk is mitigated probabilistically by the resume pack, overflow brief, and search.

**The agent works. The harness captures and intercepts identifiable repetition. The deterministic projection remembers. The LLM consolidates only when necessary. The database proves it. The override leaves a trace. The subagent is not a bypass. A remote submit is not a completed experiment. The poller is part of the system, not an idea.**

## 2. Non-negotiable rules

1. Capture can be deterministic; interpretation cannot.
2. The experiment guard is interceptive, not consultive.
3. Unknown identity means unknown. It never implies new or already done.
4. False-positive blocking is more expensive than a missed duplicate, except for exact high-cost remote work already running or unverifiable.
5. No claim is simply “confirmed.” It has status, confirmation scope, evidence level, and evidence identity.
6. Version 1 has no LLM consolidator.
7. Resume-pack selection uses explicit inclusion rules until evaluations justify weighted ranking.
8. Compaction must not erase the ledger view.
9. Subagents are inside the guard boundary.
10. Every phase has proceed criteria, not only stop criteria.
11. The human has identity. Two terminals for the same human and task are not independent branches by default.
12. Experiment `status` and `remote_state` are different concepts and must not be conflated.
13. No Databricks or ADF tool profile is declared correct before validation against a real environment.

## 3. Identity model

### Human and agent actors

```sql
users(
  user_id,
  display_name,
  created_at
)

sessions(
  session_id,
  user_id,
  parent_session_id,
  root_session_id,
  task_id,
  actor_type,          -- main, subagent, scheduled, external
  agent_actor_id,      -- haiku, opus, sonnet, human, system
  started_at,
  ended_at
)
```

- `user_id` identifies the human.
- `agent_actor_id` identifies the agent or system actor.
- Overrides record both: the invoking agent and the human user whose session family authorized the work.
- Cross-family policy uses `user_id`, not agent identity.

### Session families

A main session is its own root. Subagents inherit `root_session_id` from their parent. Concurrency compares session families.

## 4. Task identity

Resolve `task_id` in this order:

1. explicit task from environment, wrapper, or user marker;
2. active promoted task mapped to repository and branch;
3. most recently active promoted task for the working directory within a configured window;
4. if multiple tasks plausibly match, inject only a short task index;
5. if none match, create a provisional task only from a substantive work prompt.

A wrong resume pack is worse than none.

### Provisional tasks

Create only when the prompt contains a work request, file/pipeline/table/job/ticket/error reference, named objective, command, or artifact.

Promote when the user confirms it, work spans two sessions, or a blocker/decision/next action is recorded.

Archive empty provisional tasks after 14 days without tool events or open items.

Merges are explicit or proposed, never silent. Events retain original task IDs; projections resolve through merge mappings.

## 5. Capture

Capture main-agent and subagent activity:

- user prompts;
- model assertions;
- tool calls and results;
- file edits;
- shell commands and exit codes;
- Git state and working-tree hashes;
- Databricks and ADF run IDs;
- subagent launch prompt, transcript, result, and touched artifacts;
- compaction and session lifecycle events;
- overrides, guard warnings, blocks, and timeouts.

Hooks append or enqueue quickly. Parsing and projection happen in a local worker.

Unknown transcript records are preserved raw. Parser failure degrades projection, never evidence retention.

### Retention and privacy

- Redact secrets before FTS indexing.
- Store large outputs by path and hash.
- Compress raw transcripts.
- Default raw retention: 30–90 days unless pinned.
- Structured events may be retained longer.
- Support task-level deletion.
- No external memory service by default.

## 6. Single writer

All SQLite writes go through one local writer service.

- Normal events: asynchronous low-priority queue.
- Guard reservations and pending claims: priority synchronous requests.
- Poller updates: low-priority batch channel to the writer.
- Projection updates: writer-owned.
- No component writes SQLite directly except the writer.

Writer work is chunked to at most 25 ms. Priority requests reorder ahead of queued normal work and wait at most for the current chunk.

If the writer does not respond within the guard timeout, the guard allows execution and records degraded coverage when possible.

## 7. Command normalization

Identity is computed from canonical argv segments, never from a raw shell string alone.

### Parsing pipeline

1. Parse shell structure without executing it.
2. Split compound commands at `&&`, `||`, `;`, and pipeline boundaries.
3. Track `cd` and effective working directory.
4. Unwrap `bash -c` and `sh -c` recursively to a fixed depth.
5. Extract leading environment assignments.
6. Tokenize with POSIX shell quoting rules.
7. Canonicalize executable through tool profiles.
8. Canonicalize paths and known flags through tool profiles.
9. Preserve unknown argument order.
10. Hash canonical JSON.

Parse failure, command substitution, shell loops, or generated command lists that cannot be expanded deterministically produce `unknown` identity for the affected work.

### Ledger control variables

Excluded from identity:

```text
LEDGER_OVERRIDE
LEDGER_OVERRIDE_REASON
LEDGER_EXPERIMENT_TOKEN
LEDGER_TASK_ID
```

Other leading assignments are identity components unless a tool profile excludes them. Secret values are hashed, never stored plaintext.

### Paths

- Resolve relative to effective working directory.
- Normalize `.` and `..`.
- Resolve symlinks; symlink target changes change identity.
- Store repository-relative paths when inside the task repository.
- Expand globs deterministically when possible.
- Nonexistent paths are `probable`.
- Remove trailing slash for matching, except filesystem root.

### Flags and aliases

Only known tool profiles may reorder flags or canonicalize aliases. Unknown tools preserve order and are at most `probable` when equivalent forms differ.

### `.ledger.yaml` matching

Matching is against canonical argv.

Supported matchers:

- `tool`
- `argv_prefix`
- `argv_contains`
- `argv_regex`
- `raw_regex` for classification, warning, and reporting only; never exact blocking alone

`argv_contains: [tests/test_batch_planner.py]` matches the exact token or that token followed by a selector separator such as `::`. It does not match arbitrary substrings.

Normalization changes increment `normalizer_version` and ship with fixture tests.

## 8. Experiment identity

An experiment identity is a record with confidence per component:

```json
{
  "command": {"canonical_argv": ["pytest", "tests/test_batch_planner.py"], "hash": "..."},
  "code_identity": {"method": "declared_paths", "hash": "...", "confidence": "exact"},
  "input_identity": {"method": "delta_version", "value": "catalog.schema.table@481", "confidence": "exact"},
  "config_identity": {"hash": "...", "confidence": "probable"},
  "environment": "dev",
  "overall_confidence": "probable"
}
```

Overall confidence is the minimum confidence of required components.

### Declared paths

Project configuration declares relevant paths, input identity method, environment, cost class, and ignore patterns.

Resolution order:

1. command-specific declared paths;
2. task-level declared paths;
3. dependency manifest;
4. changed files plus files named in the command;
5. whole working tree, marked probable unless fully relevant.

Hash relevant working-tree content after edits. Do not wait for commits.

### Configuration staleness

Downgrade exact to probable when changed files outside declared paths are imported/referenced by declared files, are referenced configuration/fixture/schema/migration/pipeline definitions, match `watch_paths`, or are generated inputs.

Same language or broad source root alone does not downgrade when dependency information exists.

Record `downgrade_reason`, `downgrade_paths_json`, and dependency manifest version.

Provide `ledger check-config` to report missing paths, uncovered changed files, repeated downgrades, unused matchers, and suggested additions.

## 9. Experiment schema and states

```sql
experiments(
  experiment_id,
  task_id,
  user_id,
  session_id,
  root_session_id,
  agent_actor_id,
  prior_experiment_id,
  identity_hash,
  identity_json,
  identity_confidence,       -- exact, probable, unknown
  status,                    -- in_flight, submitted, completed_unclassified,
                             -- completed, failed, cancelled, abandoned, superseded
  completion_source,         -- process_exit, remote_state, wrapper_report, manual
  cost_class,                -- low, medium, high; default medium
  started_at,
  heartbeat_at,
  expires_at,
  completed_at,
  exit_code,
  outcome_class,
  cancelled_reason,
  remote_system,
  remote_run_id,
  remote_run_metadata_json,
  remote_state,              -- submitted, running, succeeded, failed, cancelled, unknown, null
  remote_state_checked_at,
  last_successful_remote_check_at,
  run_id_extraction_failed,
  poller_error,
  consecutive_poller_failures,
  next_poll_at,
  abandoned_reason,
  superseded_by_experiment_id,
  reconciled_from_experiment_id,
  downgrade_reason,
  downgrade_paths_json
)
```

### Status versus remote state

- `status` is the ledger lifecycle state.
- `remote_state` is the last verified remote-system state.
- `unknown_remote_state` is not a status.
- `stale_unknown` is a derived projection label, not a stored status.

Cases:

| Case | status | remote_run_id | remote_state | run_id_extraction_failed |
|---|---|---|---|---|
| Submitted, run ID known, poller verified running | submitted | present | running | false |
| Submitted, run ID known, poller cannot verify | submitted | present | unknown | false |
| Submitted, run ID extraction failed | submitted | null | unknown | true |
| Remote terminal success | completed | present | succeeded | false |
| Remote terminal failure | failed | present | failed | false |

`remote_run_id` is singular: the primary run. Additional task or child run IDs go in `remote_run_metadata_json`.

## 10. Interceptive guard

`PreToolUse` evaluates relevant commands before execution, whether or not the agent queried the ledger.

### Decision policy

| Identity / state | Decision |
|---|---|
| Exact match, prior completed result | Block; show prior result; override available |
| Probable match | Warn; allow |
| Unknown identity | Allow; record without claiming novelty |
| Exact identity in flight, same session family | Block |
| Exact identity in flight, other family | Warn; allow |
| Exact remote submitted/running, same user and task, other family | Block with override |
| Exact remote submitted/running, different task or user | Warn; allow |
| Exact remote unknown, same user/task, high cost | Block with override |
| Exact remote unknown, low/medium cost | Warn; allow |

Subagents use the same guard. If a host does not propagate hooks into a subagent type, that subagent must not run expensive repeatable experiments directly.

### Latency

- p50 target under 20 ms;
- p95 target under 75 ms;
- hard timeout 150 ms;
- timeout or internal error allows execution and records degraded coverage.

The guard reads cached file hashes. It does not hash the whole tree synchronously.

File identity cache is invalidated and refreshed asynchronously after edits. Metadata mismatch without refreshed content hash downgrades identity to probable.

### Reservations

When the guard allows an identifiable experiment, it synchronously requests a reservation through the writer priority lane.

Local experiment TTL defaults to 30 minutes with heartbeat extension. Expired local reservations become abandoned only when no remote run ID exists or abandonment rules in Section 12 are met.

### Override

Exact blocking returns prior experiment ID, prior result, matched identity components, and a one-time override token bound to identity and task.

Override variables are excluded from identity. Verification occurs after normalization.

Overrides record user, agent actor, root session, prior experiment, reason, expiry, and use time. Overrides appear in the next resume pack.

## 11. Guard-shim coordination

When the guard allows an identifiable experiment, the writer creates a reservation and a pending coordination record.

```sql
session_pending_experiment(
  pending_id,
  experiment_id,
  task_id,
  user_id,
  session_id,
  root_session_id,
  identity_hash,
  repository_context,
  created_at,
  expires_at,
  claimed_at,
  claimed_by
)
```

Default pending TTL: 30 seconds, configurable.

`repository_context` is a structured value containing canonical repository root, Git remote identity hash when available, branch, and working-directory-relative path. Pending claim requires identity hash plus compatible repository root and task; branch mismatch prevents claim unless the experiment profile explicitly declares branch-independent identity.

A shim atomically claims the oldest unclaimed, unexpired pending record with matching identity and compatible task/repository context. If claimed, it reuses that experiment ID. If none exists, it creates its own reservation.

### Reconciliation

If pending expiry causes both guard and shim reservations for one physical launch:

1. Guard experiment survives because it has the earliest reservation.
2. Shim experiment is marked `superseded` with `superseded_by_experiment_id` pointing to the guard experiment.
3. Guard experiment records `reconciled_from_experiment_id`.
4. Run ID, exit code, remote state, and completion fields are copied from shim experiment to guard experiment when missing.
5. Events remain attached to their original experiment IDs; projection resolves through supersession.
6. If both have conflicting terminal outcomes, guard experiment enters `needs_interpretation` projection state and the conflict is surfaced.
7. If guard experiment was incorrectly marked completed for an async tool and shim experiment is submitted, guard experiment is corrected to `submitted` and the profile error is recorded.

Reconciliation is deterministic when identity, task, repository, and launch window match. Ambiguous matches are not merged automatically.

## 12. Async tools and remote jobs

Tool profiles declare:

```yaml
tool_profiles:
  - name: databricks
    async_submission: true
    completion_source: remote_state
    run_id_extractor:
      source: stdout_json
      path: run_id
    remote_system: databricks
    default_cost_class: high
```

Example extractors are hypotheses until validated against real CLI output.

For async tools:

1. Guard creates `in_flight` reservation.
2. CLI/shim submits remote work.
3. `PostToolUse` or shim extracts primary run ID.
4. Experiment becomes `submitted`, not completed.
5. Poller verifies remote state.
6. Terminal remote state completes, fails, or cancels the experiment.

If run ID extraction fails, status remains `submitted`, `remote_run_id` is null, `remote_state=unknown`, and `run_id_extraction_failed=true`.

### Completion sources

- `process_exit`: synchronous tools.
- `remote_state`: async remote tools verified by poller.
- `wrapper_report`: shim or wrapper explicitly reports completion through the writer; if wrapper crashes, reservation TTL and reconciliation rules apply.
- `manual`: user completes through CLI, for example `ledger mark-complete exp_123 --outcome passed --reason "..."`.

Manual completion is allowed in v1. Wrapper report is allowed only for installed shims/wrappers with verified passthrough and completion reporting.

Wrapper completion is reported through the writer IPC using the same priority protocol as pending claims. The CLI equivalent is `ledger complete <experiment_id> --outcome <outcome_class> --exit-code <code>`. If the wrapper crashes before reporting, reservation TTL, reconciliation, and remote-state rules apply; silence is never treated as success.

### Abandonment

Abandon only when:

- remote state is terminal but outcome capture failed;
- remote run cannot be found after a default 24-hour grace period;
- user explicitly cancels or abandons;
- local TTL expires and no remote run ID exists.

`abandoned_reason` is required.

## 13. Remote-state poller

The poller is Phase 3.5 scope.

### Authentication

Use existing CLI/SDK credential chains. Store profile names, never secret values.

For headless polling, guide users toward service principal or credential-helper configuration rather than interactive login.

### Frequency and freshness

Defaults:

- submitted/running: poll every 60 seconds;
- unknown: every 5 minutes with backoff;
- terminal: stop.

Freshness is based on `last_successful_remote_check_at`, not simply poll interval.

Projection labels:

- fresh running/submitted when last successful check is within max(5 minutes, 3× base interval);
- `stale_unknown` when last successful check is older than that;
- unknown after 3 consecutive poller failures, with error recorded.

Each poller failure degrades displayed confidence immediately; the system must not keep presenting old `running` as current.

Poller writes go through the writer low-priority batch channel.

### Deterministic outcome classifier

`completed_unclassified` is a transient state, not a v1 resting state.

A deterministic classifier runs in the writer worker after `PostToolUse`, shim completion, poller terminal state, or manual completion. It does not block the guard and does not require an LLM.

Rules:

- Exit code 0 with a known tool profile: `status=completed`; `outcome_class` from the profile, such as `passed` for pytest or `succeeded` for a successful synchronous CLI.
- Non-zero exit code with a known tool profile: `status=failed`; `outcome_class` from profile exit-code and structured-output rules, such as `failed_assertion`, `failed_infrastructure`, or `failed_configuration`.
- Remote terminal success: `status=completed`, `outcome_class=passed` or `succeeded` according to profile.
- Remote terminal failure: `status=failed`, with outcome class from remote error category when deterministically mappable.
- Cancelled outcome: `status=cancelled`, `outcome_class=cancelled`, with `cancelled_reason`.
- Ambiguous exit/output: remain `completed_unclassified`, `outcome_class=unknown`, and surface for manual `ledger mark-complete` or later consolidation.

The guard treats `completed_unclassified` as a prior experiment with unknown outcome. Exact identity with prior exit code 0 blocks with override because successful exit is strong evidence the experiment already ran; exact identity with non-zero or missing exit code warns and allows. The guard never claims pass/fail beyond the recorded exit evidence.

## 14. Claims, evidence, and transitions

```sql
claims(
  claim_id,
  task_id,
  current_version_id,
  origin_type,             -- config, mcp, cli, marker
  config_source_id,        -- nullable; stable config file identity
  config_claim_id,         -- nullable; stable ID inside config
  config_link_active,      -- boolean for config-origin claims
  config_removed_at,
  created_at
)

claim_versions(
  claim_version_id,
  claim_id,
  version,
  statement,
  status,
  confirmation_scope,     -- none, static, unit, integration, staging, production
  evidence_level,         -- model_assertion, user_assertion, code_inspection,
                          -- test_result, pipeline_run, production_observation
  evidence_identity_json,
  staleness_policy,       -- identity_tracked, manual
  valid_from,
  valid_to,
  superseded_by_version_id,
  transition_reason,
  created_by_user_id,
  created_by_agent_actor_id,
  created_at
)
```

Exactly one current version per claim is enforced through `claims.current_version_id`.

### Claim creation in v1

A claim does not exist until someone creates it. No decision appears in the resume pack by magic.

Creation routes:

| Route | Creator | Initial status | Evidence level | Staleness policy |
|---|---|---|---|---|
| MCP `ledger_create_claim` | agent | proposed | model_assertion | identity_tracked unless declared manual |
| CLI `ledger claim-add` | user | proposed | user_assertion | manual unless declared identity_tracked |
| `/decision <text>` marker | user | proposed | user_assertion | manual |
| `/reject <text>` marker | user | rejected | user_assertion | manual |
| Inline `claim_tests` declaration | project configuration | proposed or testing when linked experiment starts | user_assertion for statement, test_result only after evidence | identity_tracked |

Agent-created claims are proposals, not facts. User confirmation may promote a model assertion to user assertion only through direct interactive CLI execution: `ledger confirm-claim <claim_id>`. Confirmation creates a new claim version with changed evidence level.

`confirmation_scope=none` means the claim has no verified execution scope yet, or it is a user decision/preference that is not verified by running a test. It must never be rendered as supported technical evidence.

### Inline claim-test declarations

`claim_tests` may declare the claim inline so statement, scope, matcher, and relationship live in one place:

```yaml
claim_tests:
  - id: watermark-late-partition
    statement: "Late partitions do not advance the watermark before registration."
    confirmation_scope: unit
    staleness_policy: identity_tracked
    experiment_matcher: batch-planner-late-partition
    relationship: refutes_if_fails
    required_scope: unit
```

On config load, the system creates or updates the claim by stable config ID, records config provenance, and links matching experiments deterministically. If the statement changes, a new claim version is created. Removing the declaration does not delete claim history; it marks the link inactive.

Existing claims may also be linked explicitly through CLI `ledger claim-link-test` or MCP `ledger_link_claim_test`, but inline declaration is the default low-friction path.

### Confirmation authorization

Who confirms cannot be who proposes.

Confirmation is CLI-only in v1. There is no MCP `ledger_confirm_claim` or `ledger_confirm_correction` tool and no bearer confirmation token for the agent to present.

`ledger confirm-claim <claim_id>` and `ledger confirm-correction <candidate_id>` require stdin and stdout to be interactive TTYs, display the exact statement/candidate, and require the user to type the short confirmation code shown for that item. Non-interactive invocation, piped stdin, environment-variable tokens, and MCP calls fail without changing claim state.

The agent may request confirmation and surface the exact statement plus the CLI command for the user to run in a separate terminal. It cannot convert its own `model_assertion` into `user_assertion` through MCP, an environment variable, or a non-interactive shell command.

Threat model: this prevents accidental or routine agent self-confirmation and creates an auditable user action. It is not a cryptographic boundary against a malicious process running as the same OS user with filesystem and pseudo-TTY access; that stronger guarantee would require a separate OS user, privileged daemon, or hardware-backed user approval and is out of scope for v1.

### Config provenance

Config-created claims record `origin_type=config`, `config_source_id`, `config_claim_id`, and `config_link_active`. Removing a declaration sets `config_link_active=false` and `config_removed_at`; claim history is preserved.

Config-created claims use `created_by_user_id=null` and `created_by_agent_actor_id=system` unless project configuration explicitly maps config ownership to a user. Git author is provenance metadata, not authorization identity.

### Statement normalization

Config reload compares normalized statements:

1. Unicode NFC normalization;
2. trim leading/trailing whitespace;
3. collapse internal whitespace and newlines to one space;
4. normalize curly apostrophes/quotes to straight forms;
5. compare case-insensitively for change detection, while preserving original statement text for display.

Cosmetic reformatting does not create a new version. Content changes do.

### Claim transition on experiment start

When the guard allows a command, the writer reservation request checks active `claim_tests` matchers in the same ordered operation that creates the reservation. Linked claims in `proposed` transition in-place to `testing` and record the experiment ID.

This lookup is indexed by experiment matcher/tool and must fit inside the guard latency budget. If lookup times out, the command is allowed, reservation creation proceeds when possible, and claim transition is reconciled asynchronously from the captured experiment event.




### Version creation

In-place lifecycle transitions:

- `proposed -> testing`
- `testing -> proposed` after cancellation before evidence
- `testing -> needs_interpretation`
- `needs_interpretation -> testing`
- `proposed -> blocked`, `testing -> blocked`, `needs_interpretation -> blocked`, `blocked -> proposed`, `blocked -> testing`, and `blocked -> needs_interpretation` when evidence does not change

New version required when statement, scope, evidence identity, evidence level, validity, or status to supported/rejected/stale/superseded changes. `blocked -> rejected` and `rejected -> blocked` require new evidence or explicit user assertion and therefore create a new version; rejected claims are not reopened directly, they are superseded by a new claim version under changed conditions.

### Deterministic outcome rules

Semantic relationships:

- `supports_if_passes`
- `refutes_if_fails`
- `supports_if_fails`
- `refutes_if_passes`

`informational` is not semantic and never transitions claims deterministically.

| Relationship | Outcome | Transition |
|---|---|---|
| none or informational | any | remains testing |
| semantic | infrastructure/configuration/timeout/unknown failure | needs_interpretation |
| semantic | cancelled | remains testing |
| supports_if_passes | passed | supported |
| supports_if_passes | failed_assertion | needs_interpretation |
| refutes_if_fails | failed_assertion | rejected |
| refutes_if_fails | passed | needs_interpretation |
| supports_if_fails | failed_assertion | supported |
| refutes_if_passes | passed | rejected |

A failed test without declared semantic relationship does not reject a claim.

### Staleness

Use on-change invalidation with on-read verification for high-impact claims.

Maintain claim identity components index. When required code/input/config/environment identity changes, supported claims become stale.

Manual-staleness claims, such as user decisions, become stale only through supersession, correction, or declared review date.

## 15. User corrections

Capture every user prompt raw.

Deterministic candidate detection looks for correction patterns in English and Spanish. Extract the full sentence containing the pattern, plus a following explicit instruction sentence when present. Cap span length and reference the full prompt event.

Candidates are quoted as candidates, not promoted automatically.

Explicit markers remain available but the system must work when forgotten.

| Marker | Effect |
|---|---|
| `/decision <text>` | Create claim: status `proposed`, evidence `user_assertion`, scope `none`, staleness `manual`; include in resume-pack decisions |
| `/reject <text>` | Create claim: status `rejected`, evidence `user_assertion`, scope `none`, staleness `manual`; include in rejected approaches |
| `/correction <text>` | Record confirmed correction event; create or supersede affected claim only when target claim is explicit or deterministically matched; otherwise store as confirmed correction quoted in resume pack |
| `/next <text>` | Set primary next action for the active task |

Correction candidates are promoted through `ledger confirm-correction <candidate_id>`, MCP `ledger_confirm_correction`, or a later explicit `/correction` marker referencing the candidate. Promotion records actor and creates a confirmed correction event; it does not rewrite the original prompt.

## 16. Resume pack and overflow brief

### Core pack inclusion rules

Always include:

1. objective and task status;
2. primary next action;
3. open blockers;
4. uncommitted or unverified changes;
5. exact-match experiments not to repeat unchanged;
6. explicit user decisions, rejections, and corrections affecting next action;
7. highest-scope supported result with scope shown;
8. critical open question;
9. relevant in-flight, submitted, pending-classification, and unknown-remote experiments.

Fill remaining budget with recent failures, rejected approaches likely to be reproposed, active hypotheses, correction candidates, subagent conclusions lacking evidence, and older evidence references.

Quotas:

- 1 primary next action;
- up to 3 blockers;
- up to 3 active hypotheses;
- up to 3 rejected approaches;
- up to 3 open questions;
- up to 5 evidence references;
- up to 3 in-flight experiments, except high-cost or unknown remote state which are always included subject to aging rules.

End with omission counts and overflow-brief pointer.

### Unknown remote-state aging

- Under 4 hours: always include.
- 4–24 hours: include if high cost or same task active.
- Over 24 hours: overflow brief as derived `stale_unknown`, unless pinned.
- Over 7 days: exclude from active projection; remain searchable.

Archiving is a projection filter, not a stored status.

### Overflow brief

Generated per task as Markdown. Contains full active hypotheses, rejected approaches, experiment history, blockers, decisions, correction candidates, subagent conclusions, artifact/run references, and staleness warnings.

Regenerate after session end, compaction checkpoint, claim transition, and on demand. Searchable through FTS5. Never injected wholesale by default.

## 17. Compaction

`PreCompact` forces transcript ingestion, working-tree hash, open experiment/blocker snapshot, and resume-pack regeneration.

After compaction, use `PostCompact` or `SessionStart` compact matcher to reinject a reduced ledger index.

Fallback: pending-compaction flag plus `UserPromptSubmit` injection.

If the host provides neither, document that the first post-compaction turn is partially unprotected. The guard still prevents identifiable reruns.

## 18. Query interface and overhead

- Hooks: capture and interception, no model tokens.
- CLI: scripts, wrappers, setup, manual completion, config checks.
- MCP: agent-initiated history search and status only.

Do not require MCP calls before commands. MCP responses are capped, structured, and reference-first.

`ledger_recent_events(task_id?, limit=20, since?, event_types?)` returns newest-first event references with short excerpts. `ledger_open_items(task_id?)` returns blockers, active hypotheses, needs-interpretation claims, unverified changes, in-flight/submitted experiments, and primary next action.

SessionStart injects brief tool guidance: use `ledger_status` for current state, `ledger_search` for history, `ledger_experiment_check` before expensive commands, and `ledger_create_claim` only to propose claims. Claim and correction confirmation are CLI-only user actions, not MCP tools.

Minimum query tools:

- `ledger_status`
- `ledger_search`
- `ledger_experiment_check`
- `ledger_recent_events`
- `ledger_open_items`
- `ledger_create_claim`
- `ledger_link_claim_test`
- `ledger_request_confirmation` (returns the exact CLI command for the user; does not confirm)

Mid-session claim-transition notification is v2 scope: after a linked experiment transitions a claim, a `PostToolUse` or prompt-time hook may inject a one-line notice. V1 correctness does not depend on it.

## 19. Shims and wrappers

PATH shims are preferred for selected tools that launch work inside scripts or need run-ID capture.

Setup:

```bash
ledger setup --shims databricks,adf
ledger verify-shims
ledger uninstall-shims
```

Setup installs into a user-controlled directory, records real executable paths, verifies PATH precedence, passthrough, pending-claim coordination, and reports conflicts.

Kill-switch shim behavior is pure passthrough: execute real tool, no ledger interaction, preserve output and exit code.

`ledger-run <command>` is fallback, not primary, because explicit invocation recreates the opt-in problem.

## 20. Kill switch

Kill switch disables injection and blocking, and optionally shim registration. It does not delete data. Capture may continue observe-only if configured. Activation and deactivation are events.

## 21. Metrics

Measure:

- duplicate and probable duplicate experiments;
- reconstruction time;
- rejected approaches reproposed;
- sessions ending without next action;
- unverified changes carried overnight;
- identity coverage exact/probable/unknown;
- exact blocks, warnings, overrides, repeated overrides;
- warning-to-behavior-change rate;
- in-flight warnings and same-family blocks;
- guard timeout and error rates;
- writer queue delay;
- pending claim rate;
- shim-created experiments without guard registration;
- reconciled duplicate launches;
- unknown remote-state count and age;
- poller failure rate and freshness;
- downgrade rate by reason;
- estimated duplicate runtime avoided, labeled estimate.

Material behavior change means different canonical tool, target experiment, test selector, pipeline ID, input reference, or relevant code hash. Whitespace, flag order, quoting, and ledger variables do not count.

## 22. Phases and gates

### Phase 0: Measurement, 2–3 weeks

Measure session-amnesia pain and identity coverage. Proceed if repeated work or reconstruction occurs several times per week. Otherwise lightweight discipline may suffice.

### Phase 1: Capture and search

Build hooks, transcript/subagent ingestion, SQLite FTS5, working-tree hashing, CLI search, user/session-family schema, experiment reservation schema, claim version schema, and writer service.

Proceed when at least 95% of tool events in test sessions are captured, parser failures preserve raw evidence, search answers prior-command/failure questions, and capture overhead is not noticeable.

### Phase 2: Deterministic resume pack

Build task resolution, rule-based projection, overflow brief, session-start injection, and post-compaction reinjection.

Proceed when fresh sessions identify objective, next action, blockers, and unverified changes without user restatement in most trials, and wrong-task injection is rare and visible.

### Phase 3: Interceptive experiment guard

Build normalization, identity records, declared paths, `PreToolUse` decisions, subagent coverage, override flow, in-flight reservations, and metrics.

Proceed only when identity coverage matters, false-positive blocks are near zero, warnings change behavior or prevent measurable reruns, and unknown coverage is reported honestly.

### Phase 3.5: Async runners, shims, and poller

Build async profiles, run-ID extraction, PATH shims, pending coordination/reconciliation, remote-state poller, freshness degradation, and cross-family expensive-job policy.

Before declaring Databricks or ADF support correct, validate against real environments:

- submit a real low-cost job/pipeline;
- inspect actual stdout/stderr and exit behavior;
- verify run-ID extraction;
- verify poller authentication headlessly;
- verify remote-state transitions;
- verify duplicate blocking and override;
- verify wrapper crash behavior.

### Phase 4: Optional consolidation

Add LLM consolidation only for measured gaps. The consolidator proposes; validators and transition rules dispose.

## 23. End-to-end validation

Before relying on the system for expensive work, run at least one full workday with the complete system active and measure:

- duplicates prevented;
- false-positive blocks;
- warnings ignored or acted on;
- guard latency and timeouts;
- resume-pack usefulness next session;
- rejected approaches reproposed;
- unknown identity percentage;
- poller freshness and failures;
- maintenance time spent on `.ledger.yaml`.

Paper convergence is not empirical validation.

## 24. Stop or simplify criteria

Stop expanding if:

- lightweight discipline removes most pain;
- deterministic packs already resume work reliably;
- identity coverage is too low for the guard to matter;
- maintenance exceeds time saved;
- native platform memory becomes structured, queryable, and interceptive enough;
- the ledger creates false confidence.

## Final position

Build Phase 1 from this consolidated specification. Do not add more conceptual amendments unless implementation or empirical validation exposes a real failure.

**The agent works. The harness captures and intercepts identifiable repetition. The deterministic projection remembers. The LLM consolidates only when necessary. The database proves it. The override leaves a trace. The subagent is not a bypass. The human has identity. Two terminals for the same human and task are not independent branches. A pending record that finds a shim is reconciled, not duplicated. Status is not remote state. A remote submit is not a completed experiment. The poller is part of the system, not an idea. No Databricks profile is correct before it runs against a real Databricks. A claim does not exist until someone creates it. The agent proposes, the user confirms, the system versions. No decision appears in the resume pack by magic. The v1 outcome classifier is deterministic; it is not delegated to a consolidator that does not exist yet. Who confirms cannot be who proposes. A config claim has traceable origin. A reformatted statement does not create a new version; new content does. When the experiment starts, the linked claim moves to testing through the guard/writer path, inside the latency budget.**
