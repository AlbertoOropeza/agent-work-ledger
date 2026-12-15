import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_work_ledger.core import Ledger, matcher_matches
from agent_work_ledger.hooks import handle_hook
from agent_work_ledger.mcp_server import call_tool
from agent_work_ledger.poller import _status_command, poll_once
from agent_work_ledger.remote import verify_profiles
from agent_work_ledger.shims import (posix_shim_content, shim_main,
                                    windows_shim_content)
from agent_work_ledger.writer import start_writer, stop_writer


class HardeningCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "test_x.py").write_text("def test_x(): assert True\n")
        self.ledger = Ledger(self.root / "ledger.db")
        self.task = self.ledger.create_task(
            "Hardening", repo_path=str(self.root), branch="main")

    def tearDown(self):
        self.ledger.close()
        self.tmp.cleanup()

    def supported_claim(self, scope="unit", required="unit",
                        relationship="supports_if_passes"):
        cid = self.ledger.create_claim(
            "planner handles watermark", task_id=self.task,
            confirmation_scope=scope, evidence_level="model_assertion",
            staleness_policy="identity_tracked", user_id=None,
            agent_actor_id="agent")
        self.ledger.link_claim_test(cid, "test_x", relationship, required)
        exp = self.ledger.record_experiment(
            "pytest test_x.py -q", task_id=self.task, cwd=str(self.root),
            exit_code=0, stdout="1 passed")
        return cid, exp


class TestEvidence(HardeningCase):
    def test_evidence_identity_and_staleness_on_read_and_edit(self):
        cid, exp = self.supported_claim()
        claim = self.ledger.get_claim(cid)
        self.assertEqual(claim["status"], "supported")
        self.assertEqual(claim["evidence_experiment_id"], exp["experiment_id"])
        identity = json.loads(claim["evidence_identity_json"])
        self.assertTrue(identity["files"])
        self.assertTrue(json.loads(claim["evidence_event_ids_json"]))
        (self.root / "test_x.py").write_text("def test_x(): assert False\n")
        self.assertEqual(self.ledger.get_claim(cid)["status"], "stale")

    def test_supported_rejected_equal_scope_not_weaker(self):
        cid, _ = self.supported_claim(scope="production", required="unit")
        # Weaker-scope contrary evidence must not reject production claim.
        self.ledger.record_experiment(
            "pytest test_x.py -q", task_id=self.task, cwd=str(self.root),
            exit_code=1, stdout="FAILED test_x assert")
        # supports_if_passes + failure is not refutation; add refuting link
        self.assertEqual(self.ledger.get_claim(cid)["status"], "supported")
        cid2 = self.ledger.create_claim(
            "prod claim", task_id=self.task, confirmation_scope="production",
            evidence_level="model_assertion", user_id=None,
            agent_actor_id="agent")
        self.ledger.link_claim_test(cid2, "test_x", "supports_if_passes",
                                    "production")
        self.ledger.record_experiment(
            "pytest test_x.py -q", task_id=self.task, cwd=str(self.root),
            exit_code=0, stdout="1 passed")
        self.assertEqual(self.ledger.get_claim(cid2)["status"], "supported")
        self.ledger.link_claim_test(cid2, "test_x", "refutes_if_fails", "unit")
        (self.root / "test_x.py").write_text("def test_x(): assert 1\n")
        self.ledger.record_experiment(
            "pytest test_x.py -q", task_id=self.task, cwd=str(self.root),
            exit_code=1, stdout="FAILED test_x assert")
        # unit refutation cannot reject production-supported claim; but
        # staleness from edit may mark stale first.
        self.assertIn(self.ledger.get_claim(cid2)["status"],
                      ("supported", "stale"))
        self.ledger.link_claim_test(cid2, "test_x", "refutes_if_fails",
                                    "production")
        (self.root / "test_x.py").write_text("def test_x(): assert 2\n")
        self.ledger.record_experiment(
            "pytest test_x.py -q", task_id=self.task, cwd=str(self.root),
            exit_code=1, stdout="FAILED test_x assert")
        self.assertEqual(self.ledger.get_claim(cid2)["status"], "rejected")


class TestMatchersTasksAsync(HardeningCase):
    def test_matcher_no_substring_false_positive(self):
        self.assertFalse(matcher_matches("test", "pytest contest.py -q",
                                         cwd=str(self.root)))
        self.assertTrue(matcher_matches("test_x", "pytest -q test_x.py",
                                        cwd=str(self.root)))
        self.assertTrue(matcher_matches(
            '{"tool":"pytest","argv_contains":["test_x"]}',
            "pytest -q test_x.py", cwd=str(self.root)))
        self.assertFalse(matcher_matches("tool:az", "pytest test_x.py",
                                         cwd=str(self.root)))
        self.assertTrue(matcher_matches(r"argv_regex:test_.*\.py",
                                        "pytest test_x.py",
                                        cwd=str(self.root)))

    def test_task_resolution_ambiguous_and_repo_scoped(self):
        other = self.root / "other"; other.mkdir()
        t2 = self.ledger.create_task("Other", repo_path=str(other))
        info = self.ledger.resolve_task_info(cwd=str(self.root))
        self.assertEqual(info["task_id"], self.task)
        info = self.ledger.resolve_task_info(cwd="/nonexistent-elsewhere-xyz")
        self.assertTrue(info["ambiguous"])
        self.assertIsNone(info["task_id"])
        with self.assertRaises(ValueError):
            self.ledger.resolve_task(cwd="/nonexistent-elsewhere-xyz")
        result = handle_hook(
            {"hook_event_name": "SessionStart", "session_id": "s",
             "cwd": "/nonexistent-elsewhere-xyz"}, self.ledger)
        self.assertIn("task index", json.dumps(result))

    def test_async_empty_stdout_never_completed(self):
        exp = self.ledger.record_experiment(
            "databricks jobs submit --no-wait", task_id=self.task,
            cwd=str(self.root), exit_code=0, stdout="")
        self.assertEqual(exp["status"], "submitted")
        self.assertEqual(exp["remote_state"], "unknown")
        self.assertEqual(exp["run_id_extraction_failed"], 1)

    def test_adf_context_persisted_and_missing_context(self):
        exp = self.ledger.record_experiment(
            "az datafactory pipeline create-run --factory-name f "
            "--resource-group rg --name p", task_id=self.task,
            cwd=str(self.root), exit_code=0, stdout='{"runId":"r1"}')
        cmd = _status_command(exp)
        self.assertIn("--factory-name", cmd)
        self.assertIn("rg", cmd)
        exp2 = self.ledger.record_experiment(
            "az datafactory pipeline create-run --name p2",
            task_id=self.task, cwd=str(self.root), exit_code=0,
            stdout='{"runId":"r2"}')
        self.assertIsNone(_status_command(exp2))
        called = []
        summary = poll_once(self.ledger, runner=lambda c: called.append(c) or (0, "{}", ""))
        self.assertGreaterEqual(summary["missing_context"], 1)


class TestSearchRetention(HardeningCase):
    def test_mcp_claim_searchable_special_chars(self):
        out = call_tool(self.ledger, "ledger_create_claim",
                        {"statement": "watermark 100%_done claim",
                         "task_id": self.task})
        results = call_tool(self.ledger, "ledger_search",
                            {"query": "watermark"})["results"]
        self.assertTrue(any(r.get("claim_id") == out["claim_id"]
                            for r in results))
        for q in ('"watermark"', "watermark*", "a OR b", "%_", "NEAR("):
            self.assertIsInstance(self.ledger.search(q), list)

    def test_retention_cutoff_old_new_pinned(self):
        old = self.ledger.add_event("note", "oldzephyr", task_id=self.task)
        new = self.ledger.add_event("note", "newzephyr", task_id=self.task)
        old_ts = (datetime.now(timezone.utc) - timedelta(days=100)).isoformat()
        with self.ledger.conn:
            self.ledger.conn.execute(
                "UPDATE events SET created_at=? WHERE event_id=?",
                (old_ts, old))
        out = self.ledger.retention_run(days=90)
        self.assertEqual(out["events_removed"], 1)
        self.assertEqual(self.ledger.search("oldzephyr"), [])
        self.assertTrue(self.ledger.search("newzephyr"))


class TestShims(HardeningCase):
    def fake_tool(self, name, body):
        """A real executable for this OS: POSIX shebang script, or a
        Windows .cmd launcher (extensionless shebang files cannot be
        CreateProcess'd on Windows, which is what CI exposed)."""
        if os.name == "nt":
            script = self.root / f"{name}.py"
            script.write_text(body)
            real = self.root / f"{name}.cmd"
            real.write_text(
                f'@echo off\r\n"{sys.executable}" "{script}" %*\r\n'
                "exit /b %ERRORLEVEL%\r\n")
            return real
        real = self.root / name
        real.write_text(f"#!{sys.executable}\n" + body)
        real.chmod(0o755)
        return real

    def test_shim_import_fail_open_content(self):
        posix = posix_shim_content("pytest", "/real/pytest", "/no/python")
        self.assertIn("except Exception", posix)
        self.assertIn("os.execv", posix)
        win = windows_shim_content("az", r"C:\real\az.cmd", r"C:\py.exe")
        self.assertIn("import agent_work_ledger.shims", win)
        self.assertIn(":ledger_real", win)

    def test_shim_streaming_large_output_and_session_env(self):
        real = self.fake_tool(
            "faketool",
            "import sys\n"
            "sys.stdout.write('x'*2000000)\n"
            "print('done', flush=True)\n")
        proc = subprocess.run(
            [sys.executable, "-c",
             "import sys; sys.path.insert(0, 'src');"
             "from agent_work_ledger.shims import shim_main;"
             f"raise SystemExit(shim_main('faketool', {str(real)!r}, []))"],
            capture_output=True, text=True,
            cwd=Path(__file__).resolve().parents[1],
            env={**os.environ,
                 "AGENT_WORK_LEDGER_DB": str(self.root / "ledger.db"),
                 "LEDGER_SESSION_ID": "sess-1",
                 "LEDGER_ROOT_SESSION_ID": "root-1",
                 "LEDGER_TASK_ID": self.task})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("done", proc.stdout)
        exp = self.ledger.list_experiments(task_id=self.task)[0]
        self.assertEqual(exp["session_id"], "sess-1")
        self.assertEqual(exp["root_session_id"], "root-1")

    def test_shim_stdin_passthrough(self):
        real = self.fake_tool(
            "echotool", "import sys; print(sys.stdin.read())\n")
        proc = subprocess.run(
            [sys.executable, "-c",
             "import sys; sys.path.insert(0, 'src');"
             "from agent_work_ledger.shims import shim_main;"
             f"raise SystemExit(shim_main('echotool', {str(real)!r}, []))"],
            input="hello-stdin", capture_output=True, text=True,
            cwd=Path(__file__).resolve().parents[1],
            env={**os.environ,
                 "AGENT_WORK_LEDGER_DB": str(self.root / "ledger.db"),
                 "LEDGER_TASK_ID": self.task})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("hello-stdin", proc.stdout)


class TestWriterPollerDoctor(HardeningCase):
    def test_writer_socket_perms_and_poller_via_writer(self):
        if os.name == "nt":
            self.skipTest("POSIX socket")
        status = start_writer(self.ledger.path)
        try:
            self.assertTrue(status["running"])
            mode = stat.S_IMODE(Path(status["endpoint"]).stat().st_mode)
            self.assertEqual(mode, 0o600)
            self.ledger.record_experiment(
                "databricks jobs submit --no-wait", task_id=self.task,
                cwd=str(self.root), exit_code=0, stdout='{"run_id": 9}')
            summary = poll_once(
                self.ledger,
                runner=lambda cmd: (0, '{"state":{"life_cycle_state":'
                                    '"TERMINATED","result_state":"SUCCESS"}}', ""))
            self.assertTrue(summary["writer_routed"])
            self.assertEqual(summary["completed"], 1)
        finally:
            stop_writer(self.ledger.path)

    def test_guard_delay_gated(self):
        self.ledger.record_experiment("pytest test_x.py -q",
                                      task_id=self.task, cwd=str(self.root),
                                      exit_code=0)
        payload = {"hook_event_name": "PreToolUse", "session_id": "s",
                   "cwd": str(self.root), "task_id": self.task,
                   "tool_name": "Bash",
                   "tool_input": {"command": "pytest -q test_x.py"},
                   "_simulate_guard_delay_ms": 500}
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("LEDGER_TEST_HOOKS", None)
            result = handle_hook(payload, self.ledger)
        self.assertEqual(
            result["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_metrics_and_verify_profiles(self):
        self.supported_claim()
        metrics = self.ledger.metrics()
        self.assertIn("identity_coverage", metrics)
        self.assertTrue(metrics["poller"]["unvalidated_profiles"])
        self.assertTrue(verify_profiles()["ok"])


if __name__ == "__main__":
    unittest.main()


class TestMigrationDoctor(HardeningCase):
    def test_migration_v2_to_v3_additive(self):
        import sqlite3
        path = self.root / "v2.db"
        conn = sqlite3.connect(path)
        conn.executescript(
            "CREATE TABLE overrides(override_id TEXT PRIMARY KEY);"
            "CREATE TABLE claim_versions(claim_version_id TEXT PRIMARY KEY);"
            "CREATE TABLE claim_tests(claim_test_id TEXT PRIMARY KEY);"
            "CREATE TABLE experiments(experiment_id TEXT PRIMARY KEY);"
            "PRAGMA user_version=2;")
        conn.commit(); conn.close()
        migrated = Ledger(path)
        try:
            version = migrated.conn.execute(
                "PRAGMA user_version").fetchone()[0]
            self.assertEqual(version, 3)
            cols = [r[1] for r in migrated.conn.execute(
                "PRAGMA table_info(claim_versions)")]
            self.assertIn("evidence_experiment_id", cols)
        finally:
            migrated.close()

    def test_doctor_deeper_checks(self):
        from agent_work_ledger.cli import _doctor
        result = _doctor(self.ledger, str(self.root / ".ledger.yaml"))
        names = {c["name"] for c in result["checks"]}
        self.assertTrue({"shim_targets", "writer_socket_perms",
                         "poller_credentials_presence",
                         "remote_profiles"} <= names)
