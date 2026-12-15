"""Parsing of async remote CLI output (Databricks / ADF).

Extractors are hypotheses until validated against real environments
(spec rule 13). A remote submit is not a completed experiment.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field


@dataclass
class SubmitResult:
    remote_system: str
    remote_run_id: str | None
    extraction_failed: bool
    metadata: dict = field(default_factory=dict)


def _extract_json(stdout: str) -> dict | None:
    text = (stdout or "").strip()
    if not text:
        return None
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        pass
    # Tolerate log lines around a JSON object.
    match = re.search(r"\{.*\}", text, re.S)
    if match:
        try:
            obj = json.loads(match.group(0))
            return obj if isinstance(obj, dict) else None
        except json.JSONDecodeError:
            return None
    return None


def parse_databricks_submit(stdout: str) -> SubmitResult:
    obj = _extract_json(stdout)
    if not obj or obj.get("run_id") is None:
        return SubmitResult("databricks", None, True, {"raw_present": bool(stdout)})
    metadata = {k: v for k, v in obj.items() if k != "run_id"}
    return SubmitResult("databricks", str(obj["run_id"]), False, metadata)


def parse_adf_create_run(stdout: str) -> SubmitResult:
    obj = _extract_json(stdout)
    run_id = obj.get("runId") if obj else None
    if not run_id:
        return SubmitResult("adf", None, True, {"raw_present": bool(stdout)})
    metadata = {k: v for k, v in obj.items() if k != "runId"}
    return SubmitResult("adf", str(run_id), False, metadata)


_DATABRICKS_STATES = {
    "PENDING": "submitted", "RUNNING": "running", "TERMINATING": "running",
    "SKIPPED": "failed", "INTERNAL_ERROR": "unknown",
}
_DATABRICKS_RESULTS = {"SUCCESS": "succeeded", "FAILED": "failed", "CANCELED": "cancelled",
                       "CANCELLED": "cancelled", "TIMEDOUT": "failed"}


def parse_databricks_get_run(stdout: str) -> str:
    """Return normalized remote_state: submitted|running|succeeded|failed|cancelled|unknown."""
    obj = _extract_json(stdout)
    if not obj:
        return "unknown"
    state = obj.get("state") or {}
    life = state.get("life_cycle_state")
    result = state.get("result_state")
    if life == "TERMINATED" and result:
        return _DATABRICKS_RESULTS.get(result, "unknown")
    return _DATABRICKS_STATES.get(life or "", "unknown")


_ADF_STATES = {
    "Queued": "submitted", "InProgress": "running", "Canceling": "running",
    "Succeeded": "succeeded", "Failed": "failed", "Cancelled": "cancelled",
    "Canceled": "cancelled",
}


def parse_adf_pipeline_run(stdout: str) -> str:
    obj = _extract_json(stdout)
    if not obj:
        return "unknown"
    return _ADF_STATES.get(obj.get("status") or "", "unknown")


def detect_async_submit(command: str) -> str | None:
    """Return 'databricks'/'adf' if the command submits async remote work."""
    text = command or ""
    if re.search(r"\bdatabricks\s+jobs\s+(submit|run-now)\b", text):
        return "databricks"
    if re.search(r"\baz\s+datafactory\s+pipeline\s+create-run\b", text):
        return "adf"
    return None


def _flag_value(argv: list[str], *names: str) -> str | None:
    for i, tok in enumerate(argv):
        for name in names:
            if tok == name and i + 1 < len(argv):
                return argv[i + 1]
            if tok.startswith(name + "="):
                return tok.split("=", 1)[1]
    return None


def extract_remote_context(command: str, environ: dict | None = None,
                           config: dict | None = None) -> dict:
    """Persist non-secret routing context needed to poll async jobs.

    ADF pipeline-run show requires factory + resource group. Values come
    from the submit command first, then explicit ledger env/config. No
    credentials are read or stored.
    """
    import os, shlex
    env = os.environ if environ is None else environ
    cfg = config or {}
    try:
        argv = shlex.split(command or "")
    except ValueError:
        argv = (command or "").split()
    system = detect_async_submit(command)
    if system == "adf":
        context = {
            "factory_name": (_flag_value(argv, "--factory-name", "--account-name")
                             or env.get("LEDGER_ADF_FACTORY_NAME")
                             or cfg.get("adf_factory_name")
                             or cfg.get("factory_name")),
            "resource_group": (_flag_value(argv, "--resource-group", "-g")
                               or env.get("LEDGER_ADF_RESOURCE_GROUP")
                               or cfg.get("adf_resource_group")
                               or cfg.get("resource_group")),
            "pipeline_name": (_flag_value(argv, "--name", "--pipeline-name")
                              or cfg.get("adf_pipeline_name")),
        }
        return {k: v for k, v in context.items() if v}
    if system == "databricks":
        context = {"profile": _flag_value(argv, "--profile", "-p")
                   or env.get("LEDGER_DATABRICKS_PROFILE")
                   or cfg.get("databricks_profile")}
        return {k: v for k, v in context.items() if v}
    return {}


def verify_profiles() -> dict:
    """Dry-run extractor fixtures. No network, no credentials."""
    fixtures = [
        ("databricks_submit", parse_databricks_submit('{"run_id": 123}').remote_run_id == "123"),
        ("databricks_submit_empty", parse_databricks_submit("").extraction_failed),
        ("adf_create_run", parse_adf_create_run('{"runId": "abc"}').remote_run_id == "abc"),
        ("adf_create_run_empty", parse_adf_create_run("").extraction_failed),
        ("databricks_get_run_success", parse_databricks_get_run(
            '{"state":{"life_cycle_state":"TERMINATED","result_state":"SUCCESS"}}') == "succeeded"),
        ("adf_pipeline_run_success", parse_adf_pipeline_run(
            '{"status":"Succeeded"}') == "succeeded"),
        ("adf_context", extract_remote_context(
            "az datafactory pipeline create-run --factory-name f "
            "--resource-group rg --name p") == {
                "factory_name": "f", "resource_group": "rg",
                "pipeline_name": "p"}),
    ]
    return {"ok": all(ok for _, ok in fixtures),
            "unvalidated_profiles": True,
            "fixtures": [{"name": n, "ok": bool(ok)} for n, ok in fixtures],
            "note": "Fixture dry-run only; profiles remain unvalidated "
                    "against real Databricks/ADF environments."}
