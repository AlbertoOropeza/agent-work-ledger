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
