#!/usr/bin/env python3
"""Optional MiniLake integration test for agent-work-ledger.

Validates the Databricks profile against a local MiniLake emulator using
the real Databricks CLI (submit/get-run/cancel-run shapes), the ledger
PATH shim, poller, claim evidence/staleness, guard, writer, kill switch,
resume/search/metrics.

Skips cleanly (exit 0, prints SKIP) when MiniLake or the Databricks CLI
is unavailable, unless --require is passed. No cloud account, no real
credentials: MiniLake accepts any token on localhost.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"


def health(host: str) -> bool:
    try:
        with urllib.request.urlopen(host + "/_minilake/health", timeout=3) as r:
            return json.loads(r.read()).get("status") == "ok"
    except Exception:
        return False


def run(cmd, env, cwd=None, check=True, timeout=120):
    proc = subprocess.run(cmd, env=env, cwd=cwd, capture_output=True,
                          text=True, timeout=timeout)
    if check and proc.returncode != 0:
        raise AssertionError(
            f"command failed rc={proc.returncode}: {cmd}\n"
            f"stdout={proc.stdout}\nstderr={proc.stderr}")
    return proc


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default=os.environ.get(
        "MINILAKE_HOST", "http://localhost:18000"))
    ap.add_argument("--require", action="store_true",
                    help="fail instead of skip when tools are missing")
    args = ap.parse_args()

    databricks = os.environ.get("DATABRICKS_CLI") or shutil.which("databricks")
    minilake = shutil.which("minilake")
    server = None
    if not health(args.host):
        if minilake:
            port = args.host.rsplit(":", 1)[-1].strip("/")
            env = dict(os.environ, MINILAKE_JOB_EXECUTOR="subprocess",
                       MINILAKE_SPARK_PREWARM="0")
            server = subprocess.Popen(
                [minilake, "--port", port], env=env,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(60):
                if health(args.host):
                    break
                time.sleep(0.5)
    if not health(args.host) or not databricks:
        msg = (f"SKIP minilake-e2e: minilake_health={health(args.host)} "
               f"databricks_cli={bool(databricks)}")
        print(msg)
        if server:
            server.terminate()
        return 1 if args.require else 0

    results = {}
    tmp = Path(tempfile.mkdtemp(prefix="ledger-minilake-"))
    project = tmp / "project"; project.mkdir()
    db = tmp / "ledger.db"
    shim_dir = tmp / "shims"
    real_dir = str(Path(databricks).parent)
    base_env = dict(os.environ)
    base_env.update({
        "DATABRICKS_HOST": args.host,
        "DATABRICKS_TOKEN": "dummy-local-token",
        "AGENT_WORK_LEDGER_DB": str(db),
        "PYTHONPATH": str(SRC) + os.pathsep + base_env.get("PYTHONPATH", ""),
        "LEDGER_SESSION_ID": "minilake-e2e",
        "LEDGER_ROOT_SESSION_ID": "minilake-e2e",
    })
    # Poller/ledger commands use real CLI first; submits use shim first.
    env_real = dict(base_env, PATH=real_dir + os.pathsep + base_env["PATH"])
    env_shim = dict(base_env, PATH=str(shim_dir) + os.pathsep + real_dir
                    + os.pathsep + base_env["PATH"])

    def ledger(*a, env=None, check=True):
        return run([sys.executable, "-m", "agent_work_ledger", "--db",
                    str(db), *a], env or env_real, cwd=project, check=check)

    def ledger_json(*a, env=None):
        return json.loads(ledger(*a, env=env).stdout)

    def db_rows(sql, params=()):
        conn = sqlite3.connect(db); conn.row_factory = sqlite3.Row
        rows = [dict(r) for r in conn.execute(sql, params)]
        conn.close(); return rows

    try:
        # Project with declared evidence file.
        (project / "evidence.py").write_text("VALUE = 1\n")
        (project / ".ledger.yaml").write_text(
            "declared_paths:\n  - evidence.py\n")
        ledger("init")
        task = ledger_json("task-create", "MiniLake validation",
                           "--objective", "Validate Databricks profile",
                           "--next", "Submit ok job")
        task_id = task["task_id"]
        base_env["LEDGER_TASK_ID"] = task_id
        env_real["LEDGER_TASK_ID"] = task_id
        env_shim["LEDGER_TASK_ID"] = task_id

        claim = ledger_json("claim-add",
                            "MiniLake ok job supports the batch planner",
                            "--task", task_id, "--scope", "integration")
        claim_id = claim["claim_id"]
        ledger("claim-link-test", claim_id, "argv_contains:submit-ok.json",
               "--relationship", "supports_if_passes",
               "--required-scope", "integration")

        # Stage scripts in MiniLake workspace via real CLI.
        ws = f"/Shared/ledger-emu-{os.getpid()}"
        run([databricks, "workspace", "mkdirs", ws, "-o", "json"], env_real)
        scripts = {"ok": 'print("hello from minilake job")\n',
                   "fail": 'raise SystemExit("boom failure")\n',
                   "sleep": "import time; time.sleep(20); print('slept')\n"}
        for name, body in scripts.items():
            local = project / f"{name}.py"; local.write_text(body)
            run([databricks, "workspace", "import", f"{ws}/{name}.py",
                 "--file", str(local), "--format", "AUTO", "--overwrite",
                 "-o", "json"], env_real)
            payload = {"run_name": f"ledger-emu-{name}", "tasks": [
                {"task_key": "main",
                 "spark_python_task": {"python_file": f"{ws}/{name}.py"}}]}
            (project / f"submit-{name}.json").write_text(json.dumps(payload))

        # Writer + shim install.
        ledger_json("writer", "start", "--json")
        results["writer"] = ledger_json("writer", "status", "--json")
        shim = ledger_json("shim", "install", "--tools", "databricks",
                           "--dir", str(shim_dir), "--json", env=env_real)
        assert "databricks" in shim["installed"], shim

        def submit(name, env=None):
            cmd = ["databricks", "jobs", "submit", "--no-wait",
                   "--json", f"@submit-{name}.json", "-o", "json"]
            proc = run(cmd, env or env_shim, cwd=project)
            return json.loads(proc.stdout)["run_id"], cmd

        def poll_until(predicate, timeout=90):
            deadline = time.time() + timeout
            summary = {}
            while time.time() < deadline:
                summary = ledger_json("poller", "run-once", "--json",
                                      env=env_shim)
                if predicate():
                    return summary
                time.sleep(1)
            raise AssertionError(f"poll timeout; last summary={summary}")

        # 1. Success submit through shim -> submitted -> poller -> completed.
        run_id, ok_cmd = submit("ok")
        rows = db_rows("SELECT * FROM experiments WHERE remote_run_id=?",
                       (str(run_id),))
        assert rows and rows[0]["status"] == "submitted", rows
        assert rows[0]["remote_system"] == "databricks"
        results["submit_ok_run_id"] = run_id
        summary = poll_until(lambda: db_rows(
            "SELECT status FROM experiments WHERE remote_run_id=?",
            (str(run_id),))[0]["status"] == "completed")
        results["poller_ok"] = summary
        claims = ledger_json("claim-list", "--task", task_id, "--json")
        assert claims[0]["status"] == "supported", claims
        assert claims[0]["evidence_identity_json"], claims
        results["claim_supported"] = True

        # 2. Duplicate guard blocks exact resubmit command.
        check = ledger_json("experiment-check", " ".join(ok_cmd), "--json")
        assert check["decision"] == "block", check
        results["guard_block"] = check["decision"]

        # 3. Evidence edit -> supported claim goes stale on read.
        (project / "evidence.py").write_text("VALUE = 2\n")
        claims = ledger_json("claim-list", "--task", task_id, "--json")
        assert claims[0]["status"] == "stale", claims
        results["claim_stale_after_edit"] = True

        # 4. Failure submit -> poller -> failed.
        fail_id, _ = submit("fail")
        poll_until(lambda: db_rows(
            "SELECT status FROM experiments WHERE remote_run_id=?",
            (str(fail_id),))[0]["status"] in ("failed", "completed"))
        row = db_rows("SELECT * FROM experiments WHERE remote_run_id=?",
                      (str(fail_id),))[0]
        assert row["remote_state"] == "failed", row
        results["submit_fail_remote_state"] = row["remote_state"]

        # 5. Long-running -> still running -> cancel -> cancelled.
        sleep_id, _ = submit("sleep")
        time.sleep(2)
        summary = ledger_json("poller", "run-once", "--json", env=env_shim)
        row = db_rows("SELECT * FROM experiments WHERE remote_run_id=?",
                      (str(sleep_id),))[0]
        assert row["status"] == "submitted", row
        results["sleep_still_submitted"] = row["remote_state"]
        run([databricks, "jobs", "cancel-run", str(sleep_id), "-o", "json"],
            env_real, timeout=90)
        poll_until(lambda: db_rows(
            "SELECT remote_state FROM experiments WHERE remote_run_id=?",
            (str(sleep_id),))[0]["remote_state"] == "cancelled", timeout=90)
        results["sleep_cancelled"] = True

        # 6. Kill switch passthrough: no new experiment recorded.
        before = db_rows("SELECT COUNT(*) c FROM experiments")[0]["c"]
        ledger("kill-switch", "on")
        submit("ok")
        after = db_rows("SELECT COUNT(*) c FROM experiments")[0]["c"]
        assert after == before, (before, after)
        ledger("kill-switch", "off")
        results["kill_switch_passthrough"] = True

        # 7. Resume/search/metrics/status surfaces.
        resume = ledger("resume", "--task", task_id).stdout
        assert "MiniLake" in resume, resume
        found = ledger_json("search", "MiniLake", "--json")
        assert found, found
        metrics = ledger_json("metrics", "--json")
        status = ledger_json("status", "--json")
        results["metrics_keys"] = sorted(metrics.keys())
        results["experiments_total"] = status["counts"].get("experiments")
        # Poller must not record its own get-run calls as experiments.
        poller_rows = db_rows(
            "SELECT COUNT(*) c FROM experiments WHERE command LIKE '%get-run%'")
        assert poller_rows[0]["c"] == 0, poller_rows
        results["poller_self_recording"] = 0

        ledger_json("writer", "stop", "--json")
        print(json.dumps({"ok": True, "host": args.host,
                          "results": results}, indent=2))
        return 0
    finally:
        try:
            ledger_json("writer", "stop", "--json")
        except Exception:
            pass
        if server:
            server.terminate()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
