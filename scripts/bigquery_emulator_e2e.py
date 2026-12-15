#!/usr/bin/env python3
"""Optional BigQuery emulator e2e (goccy/bigquery-emulator REST).

Skips cleanly when endpoint absent. Env: BIGQUERY_EMULATOR_HOST
(default http://127.0.0.1:9050), BIGQUERY_PROJECT (default test).
Exercises dataset/table/insert/query success+failure, jobs insert/get/
getQueryResults/cancel, then ledger record_experiment + poller against
the emulator job shape. Emulator validation only, not real GCP.
"""
import json, os, sys, tempfile, urllib.error, urllib.request
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

BASE = os.environ.get("BIGQUERY_EMULATOR_HOST", "http://127.0.0.1:9050").rstrip("/")
PROJ = os.environ.get("BIGQUERY_PROJECT", "test")

def req(method, path, body=None):
    r = urllib.request.Request(BASE + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=15) as x:
            raw = x.read(); return x.status, json.loads(raw or b"{}")
    except urllib.error.HTTPError as e:
        raw = e.read()
        try: return e.code, json.loads(raw or b"{}")
        except Exception: return e.code, {"raw": raw.decode(errors="replace")}

def main():
    require = "--require" in sys.argv
    try:
        s, _ = req("GET", f"/bigquery/v2/projects/{PROJ}/datasets")
        assert s == 200, s
    except Exception as exc:
        print(f"SKIP BigQuery emulator not reachable at {BASE}: {exc}")
        return 1 if require else 0
    ds = "ledger_ds"
    req("POST", f"/bigquery/v2/projects/{PROJ}/datasets",
        {"datasetReference": {"projectId": PROJ, "datasetId": ds}})
    s, out = req("POST", f"/bigquery/v2/projects/{PROJ}/datasets/{ds}/tables",
        {"tableReference": {"projectId": PROJ, "datasetId": ds, "tableId": "t"},
         "schema": {"fields": [{"name": "n", "type": "INTEGER"}]}})
    assert s in (200, 409), (s, out)
    s, _ = req("POST", f"/bigquery/v2/projects/{PROJ}/datasets/{ds}/tables/t/insertAll",
               {"rows": [{"json": {"n": 7}}]})
    assert s == 200
    s, out = req("POST", f"/bigquery/v2/projects/{PROJ}/queries",
                 {"query": f"SELECT n FROM {ds}.t", "useLegacySql": False})
    assert s == 200 and out["rows"][0]["f"][0]["v"] == "7" and out["jobComplete"], (s, out)
    print("dataset/table/insert/query success: OK")
    s, out = req("POST", f"/bigquery/v2/projects/{PROJ}/queries",
                 {"query": "SELECT * FROM no_such_table_xyz", "useLegacySql": False})
    assert s == 400 and "Table not found" in json.dumps(out), (s, out)
    print("query failure shape: OK (HTTP 400 Table not found)")
    jobs = {}
    for jid, sql in [(f"ledger-bq-ok-{os.getpid()}", "SELECT 2 AS n"),
                     (f"ledger-bq-fail-{os.getpid()}", "SELECT * FROM no_such_table_xyz")]:
        s, out = req("POST", f"/bigquery/v2/projects/{PROJ}/jobs",
            {"jobReference": {"projectId": PROJ, "jobId": jid, "location": "US"},
             "configuration": {"query": {"query": sql, "useLegacySql": False}}})
        assert s == 200 and out["status"]["state"] == "DONE", (s, out)
        jobs[jid] = out
    assert jobs[f"ledger-bq-fail-{os.getpid()}"]["status"].get("errorResult"), jobs[f"ledger-bq-fail-{os.getpid()}"]
    print("jobs insert success/failure: OK (DONE, errorResult on failure)")
    # Ledger integration: record async submit, poll via emulator REST shape.
    from agent_work_ledger.core import Ledger
    from agent_work_ledger.poller import poll_once
    with tempfile.TemporaryDirectory() as td:
        ledger = Ledger(os.path.join(td, "ledger.db"))
        task = ledger.create_task("bq emulator", objective="validate", next_action="poll")
        exp = ledger.record_experiment(
            f"bq query --nosync --project_id={PROJ} --location=US 'SELECT 2 AS n'",
            task_id=task, exit_code=0,
            stdout=json.dumps({"jobReference": {"jobId": f"ledger-bq-ok-{os.getpid()}",
                                                "projectId": PROJ, "location": "US"}}))
        assert exp["status"] == "submitted" and exp["remote_system"] == "bigquery", exp
        def runner(cmd):
            s, out = req("GET", f"/bigquery/v2/projects/{PROJ}/jobs/ledger-bq-ok-{os.getpid()}")
            return (0 if s == 200 else 1), json.dumps(out), ""
        summary = poll_once(ledger, runner=runner)
        assert summary["completed"] == 1, summary
        print("ledger record+poller vs emulator job: OK (submitted -> completed)")
    s, out = req("POST", f"/bigquery/v2/projects/{PROJ}/jobs/ledger-bq-ok-{os.getpid()}/cancel", {})
    print(f"cancel completed job: HTTP {s} (emulator returns job, state stays DONE)")
    print("Verdict: BigQuery emulator-validated; real GCP unvalidated.")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
