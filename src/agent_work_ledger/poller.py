"""Async remote-job poller (Phase 3.5, experimental).

Profiles are hypotheses until validated against real Databricks/ADF
environments. A submit is never a completed experiment; only a terminal
remote state completes it. Poller failures degrade freshness, never
fabricate a result.
"""
from __future__ import annotations

import shutil
import subprocess
from datetime import datetime, timedelta, timezone

from .classifier import classify
from .core import Ledger, now_iso
from .remote import parse_adf_pipeline_run, parse_databricks_get_run

TERMINAL = {"succeeded", "failed", "cancelled"}


def _status_command(exp: dict) -> list[str] | None:
    run_id = exp.get("remote_run_id")
    if not run_id:
        return None
    if exp.get("remote_system") == "databricks":
        return ["databricks", "jobs", "get-run", str(run_id)]
    if exp.get("remote_system") == "adf":
        return ["az", "datafactory", "pipeline-run", "show",
                "--run-id", str(run_id)]
    return None


def poll_once(ledger: Ledger, runner=None, now=None) -> dict:
    """Poll every submitted experiment once. runner(cmd)->(rc,stdout,stderr)."""
    if runner is None:
        def runner(cmd):
            from .platform_support import command_for_real
            real = shutil.which(cmd[0]) or cmd[0]
            proc = subprocess.run(command_for_real(real, cmd[1:]),
                                  capture_output=True, text=True, timeout=60)
            return proc.returncode, proc.stdout, proc.stderr
    now = now or datetime.now(timezone.utc)
    rows = [dict(r) for r in ledger.conn.execute(
        "SELECT * FROM experiments WHERE status='submitted'"
        " ORDER BY started_at")]
    summary = {"checked": 0, "completed": 0, "failed": 0, "cancelled": 0,
               "still_running": 0, "errors": 0, "unknown": 0,
               "unvalidated_profiles": True}
    for exp in rows:
        if exp.get("next_poll_at") and exp["next_poll_at"] > now.isoformat():
            continue
        cmd = _status_command(exp)
        summary["checked"] += 1
        if cmd is None:
            summary["unknown"] += 1
            continue
        try:
            rc, stdout, stderr = runner(cmd)
        except Exception as exc:
            rc, stdout, stderr = 1, "", str(exc)
        failures = int(exp.get("consecutive_poller_failures") or 0)
        if rc != 0:
            failures += 1
            backoff = min(3600, 30 * (2 ** min(failures, 7)))
            with ledger.conn:
                ledger.conn.execute(
                    "UPDATE experiments SET poller_error=?,"
                    " consecutive_poller_failures=?, next_poll_at=?,"
                    " remote_state_checked_at=? WHERE experiment_id=?",
                    ((stderr or stdout)[:500], failures,
                     (now + timedelta(seconds=backoff)).isoformat(),
                     now.isoformat(), exp["experiment_id"]))
            summary["errors"] += 1
            continue
        state = (parse_databricks_get_run(stdout)
                 if exp["remote_system"] == "databricks"
                 else parse_adf_pipeline_run(stdout))
        with ledger.conn:
            ledger.conn.execute(
                "UPDATE experiments SET remote_state=?,"
                " remote_state_checked_at=?,"
                " last_successful_remote_check_at=?, poller_error=NULL,"
                " consecutive_poller_failures=0, next_poll_at=NULL"
                " WHERE experiment_id=?",
                (state, now.isoformat(), now.isoformat(),
                 exp["experiment_id"]))
        if state in TERMINAL:
            cls = classify(None, exp.get("identity_json") and None,
                           stdout, stderr, remote_state=state)
            status = cls.status
            with ledger.conn:
                ledger.conn.execute(
                    "UPDATE experiments SET status=?, outcome_class=?,"
                    " completion_source='remote_state', completed_at=?"
                    " WHERE experiment_id=?",
                    (status, cls.outcome_class, now.isoformat(),
                     exp["experiment_id"]))
            updated = ledger.get_experiment(exp["experiment_id"])
            ledger.apply_experiment_outcome_to_claims(updated)
            ledger.add_event(
                "remote_completed",
                f"{exp['remote_system']} run {exp['remote_run_id']} -> {state}",
                task_id=exp.get("task_id"))
            if state == "succeeded":
                summary["completed"] += 1
            elif state in summary:
                summary[state] += 1
        elif state == "unknown":
            summary["unknown"] += 1
        else:
            summary["still_running"] += 1
    return summary
