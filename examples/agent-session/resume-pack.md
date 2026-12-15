# Resume pack: Fix batch planner
Task: task_0123456789abcdef  Status: active
Primary next action: Run late-partition test

## Active hypotheses / claims needing evidence
- [claim_0123456789abcdef] (proposed, scope=unit, evidence=user_assertion) Late partitions do not advance the watermark

## Exact experiments not to repeat unchanged
- [exp_0123456789abcdef] passed: pytest tests/test_batch_planner.py -q

Omissions: none.
Overflow brief: /path/to/project/.agent-work-ledger/overflow-task_0123456789abcdef.md

Ledger tools: ledger_status, ledger_search, ledger_experiment_check, ledger_create_claim (propose only). Claim confirmation is CLI-only by the user.
