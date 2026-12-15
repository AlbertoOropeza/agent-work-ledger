"""Adversarial stability regression tests (fuzz/concurrency/security)."""
import io
import json
import multiprocessing as mp
import os
import random
import sqlite3
import subprocess
import sys
import tempfile
import time
import traceback
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_work_ledger.classifier import classify
from agent_work_ledger.config import check_config, parse_ledger_yaml
from agent_work_ledger.consolidator import run_consolidator
from agent_work_ledger.core import Ledger
from agent_work_ledger.hooks import handle_hook
from agent_work_ledger.mcp_server import TOOLS, handle_request, serve
from agent_work_ledger.normalization import normalize_command, statements_equivalent
from agent_work_ledger.poller import poll_once
from agent_work_ledger.redaction import redact
from agent_work_ledger.resume import build_resume_pack
from agent_work_ledger.shims import install_shims, shim_status, uninstall_shims
from agent_work_ledger.writer import WriterClient, start_writer, stop_writer, writer_status


def _override_worker(q, db, task_id, cwd, token):
    """Top-level so spawn (Windows/macOS) can pickle it."""
    try:
        led = Ledger(db)
        try:
            q.put(("ok", led.check_experiment(
                "pytest -q test_a.py", task_id=task_id, cwd=cwd,
                override_token=token)["decision"]))
        finally:
            led.close()
    except BaseException:
        q.put(("error", traceback.format_exc()))


def _pending_worker(q, db):
    """Top-level so spawn (Windows/macOS) can pickle it."""
    try:
        led = Ledger(db)
        try:
            q.put(("ok", bool(led.claim_pending("hash123", "w"))))
        finally:
            led.close()
    except BaseException:
        q.put(("error", traceback.format_exc()))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cwd = os.getcwd()
        os.chdir(self.tmp)
        Path("test_a.py").write_text("def test_x(): assert True\n")
        self.ledger = Ledger(Path(self.tmp) / "l.db")
        self.task = self.ledger.create_task("T", repo_path=self.tmp)

    def tearDown(self):
        self.ledger.close()
        os.chdir(self.cwd)


class TestFuzz(Base):
    def test_normalization_idempotent_and_ledger_vars(self):
        rng = random.Random(7)
        base = normalize_command("pytest -q test_a.py", self.tmp)
        for _ in range(200):
            flags = ["-q", "-x", "--tb=short", "-k foo"]
            rng.shuffle(flags)
            n = normalize_command("pytest " + " ".join(flags) + " test_a.py", self.tmp)
            n2 = normalize_command(" ".join(n.canonical_argv), self.tmp)
            self.assertEqual(n.segments, n2.segments)
        for var in ("LEDGER_OVERRIDE=x", "LEDGER_TASK_ID=t",
                    "LEDGER_EXPERIMENT_TOKEN=y"):
            self.assertEqual(
                normalize_command(f"{var} pytest -q test_a.py", self.tmp).identity_hash,
                base.identity_hash)

    def test_unknown_never_exact(self):
        for cmd in ("for i in 1; do pytest; done", "pytest $(echo x)",
                    "pytest ${FOO}", "mycmd --flag v", "make test",
                    "pytest " + "x" * 30000):
            self.assertNotEqual(normalize_command(cmd, self.tmp).confidence, "exact", cmd)

    def test_statement_normalization(self):
        self.assertTrue(statements_equivalent("  Late  Partitions\nDo X",
                                              "late partitions do x"))
        self.assertTrue(statements_equivalent("don’t", "don't"))
        self.assertFalse(statements_equivalent("do not advance.", "do not advance"))

    def test_redaction_corpus_and_no_quadratic_blowup(self):
        secrets = ["x-api-key: abc123", "refresh_token=abc123",
                   "client_secret: abc123", "password=hunter2",
                   "postgres://u:p4ss@h/db", "AccountKey=abc123==;x=1",
                   "Authorization: Bearer abcdefghijklmnop"]
        for secret in secrets:
            out = redact(f"pre {secret} post")
            for leaked in ("abc123", "hunter2", "p4ss"):
                if leaked in secret:
                    self.assertNotIn(leaked, out, secret)
        start = time.time()
        redact("/decision " + "x" * 200000)
        self.assertLess(time.time() - start, 2.0)

    def test_classifier_matrix(self):
        self.assertEqual(classify(0, "pytest").outcome_class, "passed")
        self.assertEqual(classify(1, "pytest", "1 failed").outcome_class, "failed_assertion")
        self.assertEqual(classify(4, "pytest").outcome_class, "failed_configuration")
        self.assertEqual(classify(5, "pytest").outcome_class, "failed_configuration")
        self.assertEqual(classify(137).outcome_class, "unknown")
        self.assertEqual(classify(None).status, "completed_unclassified")
        self.assertEqual(classify(1, None, "connection refused").outcome_class,
                         "failed_infrastructure")

    def test_fts_fuzz_and_claim_search(self):
        self.ledger.create_claim("watermark claim here", task_id=self.task)
        self.assertTrue(self.ledger.search("watermark"))
        for query in ('"', "*", "AND OR NEAR", "☃", "a" * 5000, "", "NEAR(x y)"):
            self.assertIsInstance(self.ledger.search(query), list)
        self.assertIsInstance(self.ledger.search("watermark", limit="x"), list)

    def test_hook_fuzz_fail_open(self):
        payloads = [{}, {"hook_event_name": 123},
                    {"hook_event_name": "PreToolUse", "tool_name": "Bash",
                     "tool_input": "string"},
                    {"hook_event_name": "PreToolUse", "tool_name": "Bash",
                     "tool_input": {"command": 123}},
                    {"hook_event_name": "UserPromptSubmit", "prompt": 123},
                    {"hook_event_name": "SessionStart", "session_id": 123, "cwd": 123},
                    {"hook_event_name": "Bogus", "x": "y" * 100000},
                    {"hook_event_name": "UserPromptSubmit",
                     "prompt": "/decision " + "x" * 100000}]
        for payload in payloads:
            self.assertIsInstance(handle_hook(payload, self.ledger), dict)
        self.assertIsInstance(handle_hook([], self.ledger), dict)

    def test_duplicate_post_tool_use_idempotent(self):
        for event in ("PreToolUse", "PostToolUse", "PostToolUse"):
            handle_hook({"hook_event_name": event, "session_id": "s1",
                         "cwd": self.tmp, "task_id": self.task,
                         "tool_name": "Bash",
                         "tool_input": {"command": "pytest -q test_a.py"},
                         "tool_response": {"exit_code": 0, "stdout": "1 passed"}},
                        self.ledger)
        completed = [e for e in self.ledger.list_experiments(task_id=self.task)
                     if e["status"] == "completed"]
        self.assertEqual(len(completed), 1)

    def test_mcp_fuzz(self):
        for req in ({}, [], 123, {"method": "tools/call"},
                    {"method": "tools/call", "params": {"name": "nope"}},
                    {"method": "tools/call", "params": {
                        "name": "ledger_search", "arguments": {"query": 123}}},
                    {"method": "tools/call", "params": {
                        "name": "ledger_create_claim", "arguments": {}}}):
            self.assertIsInstance(handle_request(self.ledger, req), dict)
        out = io.StringIO()
        serve(self.ledger, io.StringIO('not json\n[]\n{"id":1,"method":"tools/list"}\n'), out)
        self.assertIn("tools", out.getvalue())
        self.assertTrue(all("confirm" not in t["name"] or "request" in t["name"]
                            for t in TOOLS))

    def test_config_traversal_and_inline_list(self):
        Path(".ledger.yaml").write_text(
            "declared_paths: [test_a.py]\nwatch_paths:\n  - ../escape.py\n")
        result = check_config(".ledger.yaml", root=self.tmp)
        self.assertFalse(result["ok"])
        self.assertTrue(any("escapes" in e for e in result["errors"]))
        self.assertEqual(parse_ledger_yaml("declared_paths: [a, b]")["declared_paths"],
                         ["a", "b"])

    def test_confirm_and_override_replay(self):
        cid = self.ledger.create_claim("claim x", task_id=self.task,
                                       origin_type="mcp",
                                       evidence_level="model_assertion")
        self.ledger.confirm_claim(cid)
        version = self.ledger.get_claim(cid)["version"]
        self.ledger.confirm_claim(cid)
        self.assertEqual(self.ledger.get_claim(cid)["version"], version)


class TestConcurrency(Base):
    def test_override_double_spend_and_pending_race(self):
        db = str(Path(self.tmp) / "l.db")
        self.ledger.record_experiment("pytest -q test_a.py", task_id=self.task,
                                      cwd=self.tmp, exit_code=0)
        token = self.ledger.issue_override(
            "pytest -q test_a.py", task_id=self.task, cwd=self.tmp)["token"]
        self.ledger.create_pending("exp_x", "hash123", task_id=self.task)
        self.ledger.close()

        cases = ((_override_worker, (db, self.task, self.tmp, token), "allow"),
                 (_pending_worker, (db,), True))
        for fn, extra, winner in cases:
            q = mp.Queue()
            procs = [mp.Process(target=fn, args=(q, *extra))
                     for _ in range(8)]
            [p.start() for p in procs]
            reports = [q.get(timeout=30) for _ in range(8)]
            [p.join(30) for p in procs]
            self.assertEqual([p.exitcode for p in procs], [0] * 8, reports)
            errors = [value for status, value in reports if status != "ok"]
            self.assertEqual(errors, [], "\n".join(errors))
            results = [value for status, value in reports]
            self.assertEqual(results.count(winner), 1, results)
        self.ledger = Ledger(db)

    def test_locked_db_hook_fails_open_fast(self):
        db = str(Path(self.tmp) / "l.db")
        self.ledger.conn.execute("BEGIN IMMEDIATE")
        self.ledger.conn.execute(
            "INSERT INTO settings(key,value) VALUES('x','1')"
            " ON CONFLICT(key) DO UPDATE SET value='1'")
        start = time.time()
        try:
            other = Ledger(db)
            result = handle_hook(
                {"hook_event_name": "PreToolUse", "session_id": "sx",
                 "cwd": self.tmp, "task_id": self.task, "tool_name": "Bash",
                 "tool_input": {"command": "pytest -q test_a.py"}}, other)
            self.assertIsInstance(result, dict)
            other.close()
        except Exception:
            pass  # CLI hook layer converts this to {} (fail open)
        # Fast atomic budget: hook/guard writes must not inherit the
        # 3 s exactly-one-winner retry (CI run 6 macOS took 4.116 s).
        # Locally ~0.55 s; 2 s leaves CI headroom while catching that
        # regression class.
        self.assertLess(time.time() - start, 2.0)
        self.ledger.conn.rollback()


class TestPhase35(Base):
    def test_writer_daemon_priority_and_stale_socket(self):
        db = str(Path(self.tmp) / "l.db")
        sock = Path(self.tmp) / "writer.sock"
        sock.write_text("stale")
        status = start_writer(db, sock)
        try:
            self.assertTrue(status["running"], status)
            client = WriterClient(sock)
            self.assertTrue(client.call("ping")["ok"])
            event_id = client.call("add_event", {
                "event_type": "note", "text": "via writer",
                "task_id": self.task}, priority="poller")
            self.assertTrue(event_id.startswith("evt_"))
            decision = client.call("check_experiment", {
                "command": "pytest -q test_a.py", "task_id": self.task,
                "cwd": self.tmp}, priority="guard")
            self.assertIn(decision["decision"], ("allow", "warn", "block"))
        finally:
            stop_writer(db, sock)
        self.assertFalse(writer_status(db, sock)["running"])

    def test_shims_passthrough_and_recording(self):
        fakebin = Path(self.tmp) / "fakebin"; fakebin.mkdir()
        if sys.platform.startswith("win"):
            fake = fakebin / "databricks.cmd"
            fake.write_text('@echo off\r\necho {"run_id": 4242}\r\nexit /b 3\r\n')
            shim_name = "databricks.cmd"
        else:
            fake = fakebin / "databricks"
            fake.write_text("#!/bin/sh\necho '{\"run_id\": 4242}'\nexit 3\n")
            fake.chmod(0o755)
            shim_name = "databricks"
        shim_dir = Path(self.tmp) / "shims"
        old_path = os.environ["PATH"]
        os.environ["PATH"] = f"{fakebin}{os.pathsep}{old_path}"
        try:
            result = install_shims(["databricks"], shim_dir=shim_dir,
                                   db_path=self.ledger.path)
            self.assertIn("databricks", result["installed"])
            env = dict(os.environ)
            env["AGENT_WORK_LEDGER_DB"] = str(self.ledger.path)
            env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
            from agent_work_ledger.platform_support import command_for_real
            proc = subprocess.run(
                command_for_real(str(shim_dir / shim_name),
                                 ["jobs", "submit", "--no-wait"]),
                capture_output=True, text=True, env=env, cwd=self.tmp)
            self.assertEqual(proc.returncode, 3)
            self.assertIn("4242", proc.stdout)
            exps = self.ledger.list_experiments(task_id=self.task)
            self.assertTrue(any(e["remote_run_id"] == "4242" or
                                e["status"] in ("submitted", "failed")
                                for e in exps), exps)
            # kill switch passthrough
            self.ledger.set_kill_switch(True)
            proc = subprocess.run(
                command_for_real(str(shim_dir / shim_name), ["jobs", "submit"]),
                                  capture_output=True, text=True, env=env,
                                  cwd=self.tmp)
            self.assertEqual(proc.returncode, 3)
            self.assertTrue(uninstall_shims(shim_dir)["removed"])
            self.assertEqual(shim_status(shim_dir)["tools"], {})
        finally:
            os.environ["PATH"] = old_path

    def test_poller_transitions_and_backoff(self):
        self.ledger.record_experiment(
            "databricks jobs submit --no-wait --json @s.json",
            task_id=self.task, cwd=self.tmp, exit_code=0,
            stdout='{"run_id": 777}')
        states = iter([
            (0, '{"state": {"life_cycle_state": "RUNNING"}}', ""),
            (0, '{"state": {"life_cycle_state": "TERMINATED",'
                ' "result_state": "SUCCESS"}}', "")])
        summary = poll_once(self.ledger, runner=lambda cmd: next(states))
        self.assertEqual(summary["still_running"], 1)
        summary = poll_once(self.ledger, runner=lambda cmd: next(states))
        self.assertEqual(summary["completed"], 1)
        exp = self.ledger.list_experiments(task_id=self.task)[0]
        self.assertEqual(exp["status"], "completed")
        # throttling backoff
        self.ledger.record_experiment(
            "az datafactory pipeline create-run --factory-name f --resource-group rg --name p",
            task_id=self.task, cwd=self.tmp, exit_code=0,
            stdout='{"runId": "abc-123"}')
        summary = poll_once(self.ledger,
                            runner=lambda cmd: (1, "", "429 throttled"))
        self.assertEqual(summary["errors"], 1)
        exp = [e for e in self.ledger.list_experiments(task_id=self.task)
               if e["remote_system"] == "adf"][0]
        self.assertEqual(exp["status"], "submitted")
        self.assertIsNotNone(exp["next_poll_at"])

    def test_consolidator_proposals_only(self):
        self.assertFalse(run_consolidator(self.ledger, self.task)["enabled"])
        fake = Path(self.tmp) / "consolidator.py"
        fake.write_text(
            "import json,sys; json.load(sys.stdin); "
            "print(json.dumps({'proposals':[{'statement':'Maybe cache X'}]}))\n")
        result = run_consolidator(
            self.ledger, self.task,
            command=f"{sys.executable} {fake}")
        self.assertEqual(result["proposals_stored"], 1)
        claim = self.ledger.get_claim(result["claim_ids"][0])
        self.assertEqual(claim["status"], "proposed")
        self.assertEqual(claim["evidence_level"], "model_assertion")
        bad = run_consolidator(self.ledger, self.task,
                               command=f"{sys.executable} -c 'raise SystemExit(1)'")
        self.assertEqual(bad["proposals_stored"], 0)


class TestLongSimulation(Base):
    def test_thirty_days_bounded_resume(self):
        blocked = allowed = 0
        for day in range(30):
            if day % 3 == 0:
                Path("test_a.py").write_text(f"# day {day}\ndef test_x(): assert True\n")
            decision = self.ledger.check_experiment(
                "pytest -q test_a.py", task_id=self.task, cwd=self.tmp)
            if decision["decision"] == "block":
                blocked += 1
            else:
                allowed += 1
                self.ledger.record_experiment(
                    "pytest -q test_a.py", task_id=self.task, cwd=self.tmp,
                    exit_code=0, stdout="1 passed")
            pack = build_resume_pack(self.ledger, self.task)
            self.assertLess(len(pack), 6000)
        self.assertGreater(blocked, 0)
        self.assertGreater(allowed, 0)

    def test_determinism(self):
        def sequence(name):
            led = Ledger(Path(self.tmp) / name)
            task = led.create_task("Det", repo_path=self.tmp, next_action="n1")
            led.create_claim("Decision A", task_id=task, origin_type="marker",
                             evidence_level="user_assertion")
            led.add_event("note", "watermark alpha", task_id=task)
            import re
            pack = re.sub(r"(task|claim|exp)_[0-9a-f]+", r"\1_X",
                          build_resume_pack(led, task))
            search = [r["excerpt"] for r in led.search("watermark")]
            led.close()
            return pack, search
        self.assertEqual(sequence("d1.db"), sequence("d2.db"))


if __name__ == "__main__":
    unittest.main()
