"""Async remote-job poller (Phase 3.5, experimental).

Profiles are hypotheses until validated against real Databricks/ADF
environments. A submit is never a completed experiment; only a terminal
remote state completes it. Poller failures degrade freshness, never
fabricate a result.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import datetime, timedelta, timezone

from .classifier import classify
from .core import Ledger, now_iso
from .remote import (parse_adf_pipeline_run, parse_bigquery_job,
                     parse_databricks_get_run)

TERMINAL = {"succeeded", "failed", "cancelled"}


def _remote_context(exp: dict) -> dict:
    for raw in (exp.get("remote_context_json"),
                exp.get("remote_run_metadata_json")):
        try:
            data = json.loads(raw or "{}")
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            context = data.get("remote_context") if "remote_context" in data else data
            if isinstance(context, dict) and context:
                return context
    return {}


def _status_command(exp: dict) -> list[str] | None:
    run_id = exp.get("remote_run_id")
    if not run_id:
        return None
    context = _remote_context(exp)
    if exp.get("remote_system") == "databricks":
        cmd = ["databricks", "jobs", "get-run", str(run_id)]
        if context.get("profile"):
            cmd += ["--profile", str(context["profile"])]
        return cmd
    if exp.get("remote_system") == "bigquery":
        cmd = ["bq", "show", "--format=json", "--job=true"]
        if context.get("project_id"):
            cmd.append(f"--project_id={context['project_id']}")
        if context.get("location"):
            cmd.append(f"--location={context['location']}")
        cmd.append(str(run_id))
        return cmd
    if exp.get("remote_system") == "adf":
        factory = context.get("factory_name")
        group = context.get("resource_group")
        if not factory or not group:
            return None  # missing context: never issue a bogus command
        return ["az", "datafactory", "pipeline-run", "show",
                "--factory-name", str(factory),
                "--resource-group", str(group),
                "--run-id", str(run_id)]
    return None


def _write(ledger: Ledger, op: str, args: dict):
    """Route through writer low-priority lane when daemon is present."""
    try:
        from .writer import WriterClient, default_socket_path
        endpoint = default_socket_path(ledger.path)
        if endpoint.exists():
            return WriterClient(endpoint, timeout=5.0).call(
                op, args, priority="poller")
    except Exception:
        pass  # fallback: direct SQLite
    return getattr(ledger, op)(**args)


def poll_once(ledger: Ledger, runner=None, now=None) -> dict:
    """Poll every submitted experiment once. runner(cmd)->(rc,stdout,stderr)."""
    if runner is None:
        def runner(cmd):
            from .platform_support import command_for_real
            real = shutil.which(cmd[0]) or cmd[0]
            # Never record the poller's own status calls through a PATH
            # shim: LEDGER_SHIM_ACTIVE makes shims transparent passthrough.
            env = dict(os.environ, LEDGER_SHIM_ACTIVE="1")
            proc = subprocess.run(command_for_real(real, cmd[1:]),
                                  capture_output=True, text=True, timeout=60,
                                  env=env)
            return proc.returncode, proc.stdout, proc.stderr
    now = now or datetime.now(timezone.utc)
    rows = [dict(r) for r in ledger.conn.execute(
        "SELECT * FROM experiments WHERE status='submitted'"
        " ORDER BY started_at")]
    summary = {"checked": 0, "completed": 0, "failed": 0, "cancelled": 0,
               "still_running": 0, "errors": 0, "unknown": 0,
               "missing_context": 0, "writer_routed": False,
               "unvalidated_profiles": True}
    try:
        from .writer import default_socket_path
        summary["writer_routed"] = default_socket_path(ledger.path).exists()
    except Exception:
        summary["writer_routed"] = False
    for exp in rows:
        if exp.get("next_poll_at") and exp["next_poll_at"] > now.isoformat():
            continue
        cmd = _status_command(exp)
        summary["checked"] += 1
        if cmd is None:
            summary["unknown"] += 1
            if exp.get("remote_system") == "adf" and exp.get("remote_run_id"):
                summary["missing_context"] += 1
                _write(ledger, "poller_update_experiment", {
                    "experiment_id": exp["experiment_id"],
                    "fields": {
                        "poller_error": "missing ADF context: factory_name/"
                                        "resource_group not persisted from "
                                        "submit command/config; profile "
                                        "unvalidated",
                        "remote_state_checked_at": now.isoformat()}})
            continue
        try:
            rc, stdout, stderr = runner(cmd)
        except Exception as exc:
            rc, stdout, stderr = 1, "", str(exc)
        failures = int(exp.get("consecutive_poller_failures") or 0)
        if rc != 0:
            failures += 1
            backoff = min(3600, 30 * (2 ** min(failures, 7)))
            _write(ledger, "poller_update_experiment", {
                "experiment_id": exp["experiment_id"],
                "fields": {"poller_error": (stderr or stdout)[:500],
                           "consecutive_poller_failures": failures,
                           "next_poll_at": (now + timedelta(seconds=backoff)).isoformat(),
                           "remote_state_checked_at": now.isoformat()}})
            summary["errors"] += 1
            continue
        state = {"databricks": parse_databricks_get_run,
                 "adf": parse_adf_pipeline_run,
                 "bigquery": parse_bigquery_job}.get(
                     exp["remote_system"], lambda _s: "unknown")(stdout)
        if state in TERMINAL:
            cls = classify(None, None, stdout, stderr, remote_state=state)
            _write(ledger, "poller_complete_experiment", {
                "experiment_id": exp["experiment_id"], "state": state,
                "status": cls.status, "outcome_class": cls.outcome_class,
                "checked_at": now.isoformat()})
            if state == "succeeded":
                summary["completed"] += 1
            elif state in summary:
                summary[state] += 1
        else:
            _write(ledger, "poller_update_experiment", {
                "experiment_id": exp["experiment_id"],
                "fields": {"remote_state": state,
                           "remote_state_checked_at": now.isoformat(),
                           "last_successful_remote_check_at": now.isoformat(),
                           "poller_error": None,
                           "consecutive_poller_failures": 0,
                           "next_poll_at": None}})
            if state == "unknown":
                summary["unknown"] += 1
            else:
                summary["still_running"] += 1
    return summary
