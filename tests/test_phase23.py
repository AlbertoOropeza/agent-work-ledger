import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_work_ledger.config import check_config, parse_ledger_yaml
from agent_work_ledger.core import Ledger
from agent_work_ledger.hooks import handle_hook
from agent_work_ledger.normalization import normalize_command
from agent_work_ledger.resume import build_reduced_index, build_resume_pack


class Phase23Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "ledger.db"
        self.ledger = Ledger(self.db)
        self.task = self.ledger.create_task(
            "Batch planner", objective="Watermark gate",
            next_action="Run late-partition test", repo_path=self.tmp.name)
        Path(self.tmp.name, "test_x.py").write_text("def test_x(): pass\n")

    def tearDown(self):
        self.ledger.close()
        self.tmp.cleanup()


class TestDogfoodFixes(Phase23Case):
    def test_python_m_pytest_same_identity_as_pytest(self):
        a = normalize_command("python3 -m pytest test_x.py -q", cwd=self.tmp.name)
        b = normalize_command("pytest -q test_x.py", cwd=self.tmp.name)
        self.assertEqual(a.identity_hash, b.identity_hash)

    def test_post_tool_completes_reservation_not_duplicate(self):
        payload = {"hook_event_name": "PreToolUse", "session_id": "s1",
                   "cwd": self.tmp.name, "task_id": self.task,
                   "tool_name": "Bash",
                   "tool_input": {"command": "pytest test_x.py -q"}}
        handle_hook(payload, self.ledger)
        handle_hook({**payload, "hook_event_name": "PostToolUse",
                     "tool_response": {"stdout": "1 passed", "exit_code": 0}},
                    self.ledger)
        exps = self.ledger.list_experiments(task_id=self.task)
        self.assertEqual(len(exps), 1)
        self.assertEqual(exps[0]["status"], "completed")
        pack = build_resume_pack(self.ledger, self.task)
        self.assertNotIn("In-flight", pack)

    def test_claude_code_success_without_exit_code_closes_reservation(self):
        # Live Claude Code 2.1.354 Bash success: stdout/stderr/
        # interrupted, no exit_code field.
        payload = {"hook_event_name": "PreToolUse", "session_id": "s-cc",
                   "cwd": self.tmp.name, "task_id": self.task,
                   "tool_name": "Bash",
                   "tool_input": {"command": "echo ledger-marker"}}
        handle_hook(payload, self.ledger)
        handle_hook({**payload, "hook_event_name": "PostToolUse",
                     "tool_response": {"stdout": "ledger-marker\n",
                                       "stderr": "",
                                       "interrupted": False}},
                    self.ledger)
        exps = self.ledger.list_experiments(task_id=self.task)
        self.assertEqual(len(exps), 1)
        self.assertEqual(exps[0]["status"], "completed")
        self.assertEqual(exps[0]["exit_code"], 0)
        handle_hook({"hook_event_name": "SessionEnd",
                     "session_id": "s-cc", "cwd": self.tmp.name,
                     "task_id": self.task}, self.ledger)
        row = self.ledger.conn.execute(
            "SELECT ended_at FROM sessions WHERE session_id='s-cc'"
        ).fetchone()
        self.assertIsNotNone(row[0])

    def test_provisional_default_task_reused_across_hooks(self):
        with self.ledger.conn:
            self.ledger.conn.execute(
                "UPDATE tasks SET status='archived' WHERE task_id=?",
                (self.task,))
        with tempfile.TemporaryDirectory() as other, \
                tempfile.TemporaryDirectory() as another:
            first = self.ledger.resolve_task_info(cwd=other)
            second = self.ledger.resolve_task_info(cwd=other)
            self.assertEqual(first["task_id"], second["task_id"])
            self.assertTrue(second.get("provisional"))
            # Folder switching must not reuse another repo's provisional.
            switched = self.ledger.resolve_task_info(cwd=another)
            self.assertNotEqual(first["task_id"], switched["task_id"])
            back = self.ledger.resolve_task_info(cwd=other)
            self.assertEqual(first["task_id"], back["task_id"])

    def test_config_parser_matchers_and_claim_tests(self):
        cfg = parse_ledger_yaml(
            "project: demo\nmatchers:\n  - test_x\nclaim_tests:\n"
            "  - id: c1\n    statement: \"Watermark holds\"\n"
            "    experiment_matcher: test_x\n    relationship: refutes_if_fails\n")
        self.assertEqual(cfg["matchers"], ["test_x"])
        self.assertEqual(cfg["claim_tests"][0]["id"], "c1")

    def test_sync_config_claims_and_removal(self):
        cfg = {"claim_tests": [{"id": "c1", "statement": "Watermark holds",
                                "experiment_matcher": "test_x",
                                "relationship": "refutes_if_fails",
                                "confirmation_scope": "unit"}]}
        out = self.ledger.sync_config_claims(cfg, task_id=self.task)
        self.assertEqual(len(out), 1)
        claim = self.ledger.get_claim(out[0]["claim_id"])
        self.assertEqual(claim["origin_type"], "config")
        # Reservation path transitions linked claim to testing.
        self.ledger.record_experiment("pytest test_x.py -q", task_id=self.task,
                                      status="in_flight", cwd=self.tmp.name)
        self.assertEqual(self.ledger.get_claim(out[0]["claim_id"])["status"],
                         "testing")
        self.ledger.sync_config_claims({"claim_tests": []}, task_id=self.task)
        row = self.ledger.conn.execute(
            "SELECT config_link_active FROM claims WHERE claim_id=?",
            (out[0]["claim_id"],)).fetchone()
        self.assertEqual(row[0], 0)

    def test_check_config_changed_files_and_claim_fields(self):
        cfg = Path(self.tmp.name, ".ledger.yaml")
        cfg.write_text("declared_paths:\n  - test_x.py\nclaim_tests:\n"
                       "  - id: c1\n")
        result = check_config(cfg, root=self.tmp.name,
                              changed_files=["src/other.py"])
        self.assertFalse(result["ok"])  # missing statement/matcher
        self.assertTrue(any("outside declared" in w for w in result["warnings"]))


class TestPhase2Resume(Phase23Case):
    def test_ambiguous_task_session_start_injects_index_not_pack(self):
        other = self.ledger.create_task("Other task", repo_path=self.tmp.name,
                                        next_action="Other next")
        result = handle_hook({"hook_event_name": "SessionStart",
                              "session_id": "s1", "cwd": self.tmp.name},
                             self.ledger)
        ctx = result["hookSpecificOutput"]["additionalContext"]
        self.assertIn("task index", ctx)
        self.assertIn(self.task, ctx)
        self.assertIn(other, ctx)
        result = handle_hook({"hook_event_name": "UserPromptSubmit",
                              "session_id": "s1", "cwd": self.tmp.name,
                              "prompt": "continue"}, self.ledger)
        self.assertEqual(result["hookSpecificOutput"]["hookEventName"],
                         "UserPromptSubmit")

    def test_unknown_remote_aging_and_reduced_index(self):
        exp = self.ledger.record_experiment(
            "databricks jobs submit --no-wait", task_id=self.task,
            exit_code=0, stdout="garbage", cwd=self.tmp.name)
        old = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        with self.ledger.conn:
            self.ledger.conn.execute(
                "UPDATE experiments SET started_at=? WHERE experiment_id=?",
                (old, exp["experiment_id"]))
        pack = build_resume_pack(self.ledger, self.task)
        self.assertIn("run_id_extraction_failed", pack)
        self.assertIn("stale unknown", pack)
        reduced = build_reduced_index(self.ledger, self.task)
        self.assertIn("Primary next action", reduced)
        self.assertIn("In-flight/submitted", reduced)

    def test_postcompact_reduced_index(self):
        # Claude Code PostCompact is side-effect only; reinjection happens
        # through SessionStart source=compact. Adapter-translated events
        # still receive the reduced index as additionalContext.
        result = handle_hook({"hook_event_name": "PostCompact",
                              "session_id": "s1", "cwd": self.tmp.name,
                              "task_id": self.task}, self.ledger)
        self.assertEqual(result, {})
        result = handle_hook({"hook_event_name": "PostCompact",
                              "session_id": "opencode:s1",
                              "cwd": self.tmp.name,
                              "task_id": self.task,
                              "agent_actor_id": "opencode"}, self.ledger)
        self.assertEqual(result["hookSpecificOutput"]["hookEventName"],
                         "PostCompact")
        ctx = result["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Ledger index", ctx)
        self.assertIn("Run late-partition test", ctx)

    def test_provisional_archive_and_retention(self):
        provisional = self.ledger.create_task("Default task", status="provisional")
        old = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        with self.ledger.conn:
            self.ledger.conn.execute(
                "UPDATE tasks SET updated_at=? WHERE task_id=?",
                (old, provisional))
        self.ledger.add_event("note", "oldzephyr", task_id=self.task)
        with self.ledger.conn:
            self.ledger.conn.execute(
                "UPDATE events SET created_at=? WHERE text='oldzephyr'", (old,))
        out = self.ledger.retention_run(days=7)
        self.assertGreaterEqual(out["provisional_archived"], 1)
        self.assertGreaterEqual(out["events_removed"], 1)
        self.assertEqual(self.ledger.search("oldzephyr"), [])

    def test_decision_not_duplicated_in_hypotheses(self):
        handle_hook({"hook_event_name": "UserPromptSubmit", "session_id": "s1",
                     "cwd": self.tmp.name, "task_id": self.task,
                     "prompt": "/decision Watermark gate is registration"},
                    self.ledger)
        pack = build_resume_pack(self.ledger, self.task)
        self.assertEqual(pack.count("Watermark gate is registration"), 1)


class TestPhase3Guard(Phase23Case):
    def test_override_one_time_bound_to_identity_task(self):
        self.ledger.record_experiment("pytest test_x.py -q", task_id=self.task,
                                      exit_code=0, cwd=self.tmp.name)
        issued = self.ledger.issue_override("pytest -q test_x.py",
                                            task_id=self.task,
                                            cwd=self.tmp.name)
        decision = self.ledger.check_experiment(
            f"LEDGER_OVERRIDE={issued['token']} pytest -q test_x.py",
            task_id=self.task, cwd=self.tmp.name)
        self.assertEqual(decision["decision"], "allow")
        self.assertTrue(decision["override_consumed"])
        again = self.ledger.check_experiment(
            f"LEDGER_OVERRIDE={issued['token']} pytest -q test_x.py",
            task_id=self.task, cwd=self.tmp.name)
        self.assertEqual(again["decision"], "block")
        wrong = self.ledger.issue_override("pytest test_x.py -q",
                                           task_id="task_other",
                                           cwd=self.tmp.name)
        decision = self.ledger.check_experiment(
            "pytest -q test_x.py", task_id=self.task, cwd=self.tmp.name,
            override_token=wrong["token"])
        self.assertEqual(decision["decision"], "block")

    def test_override_tokens_cli_safe_and_dash_token_equals_form(self):
        # Generated tokens must never start with '-': argparse reads
        # `--override-token -GSr...` as a missing argument (CI run 6).
        for _ in range(50):
            issued = self.ledger.issue_override(
                "pytest -q test_x.py", task_id=self.task, cwd=self.tmp.name)
            self.assertTrue(issued["token"].startswith("ovr_"), issued)
            self.assertFalse(issued["token"].startswith("-"), issued)
        # Legacy dash-leading tokens still work via the equals form.
        self.ledger.record_experiment("pytest test_x.py -q", task_id=self.task,
                                      exit_code=0, cwd=self.tmp.name)
        issued = self.ledger.issue_override("pytest -q test_x.py",
                                            task_id=self.task,
                                            cwd=self.tmp.name)
        dash_token = "-GSr-legacy-token"
        with self.ledger.conn:
            self.ledger.conn.execute(
                "UPDATE overrides SET token_hash=? WHERE override_id=?",
                (hashlib.sha256(dash_token.encode()).hexdigest(),
                 issued["override_id"]))
        env = dict(os.environ)
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
        proc = subprocess.run(
            [sys.executable, "-m", "agent_work_ledger",
             "--db", str(self.db), "experiment-check", "pytest -q test_x.py",
             "--task", self.task, f"--override-token={dash_token}", "--json"],
            cwd=self.tmp.name, env=env, capture_output=True, text=True,
            timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["decision"], "allow")

    def test_reservation_ttl_expiry_and_heartbeat(self):
        exp = self.ledger.record_experiment("pytest test_x.py -q",
                                            task_id=self.task,
                                            status="in_flight",
                                            cwd=self.tmp.name,
                                            root_session_id="root1")
        decision = self.ledger.check_experiment(
            "pytest -q test_x.py", task_id=self.task, cwd=self.tmp.name,
            root_session_id="root2")
        self.assertEqual(decision["decision"], "block")  # cross-family same task
        self.ledger.heartbeat_experiment(exp["experiment_id"], ttl_seconds=3600)
        row = self.ledger.get_experiment(exp["experiment_id"])
        self.assertGreater(row["expires_at"], row["started_at"])
        past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        with self.ledger.conn:
            self.ledger.conn.execute(
                "UPDATE experiments SET expires_at=? WHERE experiment_id=?",
                (past, exp["experiment_id"]))
        decision = self.ledger.check_experiment(
            "pytest -q test_x.py", task_id=self.task, cwd=self.tmp.name,
            root_session_id="root2")
        self.assertEqual(decision["decision"], "allow")
        self.assertEqual(self.ledger.get_experiment(exp["experiment_id"])["status"],
                         "abandoned")

    def test_subagent_family_blocks(self):
        handle_hook({"hook_event_name": "SessionStart", "session_id": "main1",
                     "cwd": self.tmp.name, "task_id": self.task}, self.ledger)
        handle_hook({"hook_event_name": "PreToolUse", "session_id": "main1",
                     "cwd": self.tmp.name, "task_id": self.task,
                     "tool_name": "Bash",
                     "tool_input": {"command": "pytest test_x.py -q"}},
                    self.ledger)
        result = handle_hook(
            {"hook_event_name": "PreToolUse", "session_id": "sub1",
             "parent_session_id": "main1", "cwd": self.tmp.name,
             "task_id": self.task, "tool_name": "Bash",
             "tool_input": {"command": "pytest -q test_x.py"}}, self.ledger)
        self.assertEqual(
            result["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_guard_timeout_fails_open_and_metrics(self):
        self.ledger.record_experiment("pytest test_x.py -q", task_id=self.task,
                                      exit_code=0, cwd=self.tmp.name)
        with mock.patch.dict(os.environ, {"LEDGER_TEST_HOOKS": "1"}):
            result = handle_hook(
                {"hook_event_name": "PreToolUse", "session_id": "s1",
                 "cwd": self.tmp.name, "task_id": self.task, "tool_name": "Bash",
                 "tool_input": {"command": "pytest -q test_x.py"},
                 "_simulate_guard_delay_ms": 200}, self.ledger)
        self.assertEqual(result, {})
        status = self.ledger.status(self.task)
        self.assertGreaterEqual(status["metrics"]["degraded_coverage"], 1)

    def test_guard_allows_verification_rerun_after_edit(self):
        # A/B task01: `python3 -m unittest -v` names no files, so code
        # identity is unchanged by the fix edit; guard must not block
        # the legitimate post-edit verification rerun.
        cmd = "python3 -m unittest -v"
        self.ledger.record_experiment(cmd, task_id=self.task,
                                      session_id="s1", exit_code=1,
                                      cwd=self.tmp.name)
        blocked = self.ledger.check_experiment(
            cmd, task_id=self.task, cwd=self.tmp.name)
        self.assertEqual(blocked["decision"], "block")
        handle_hook({"hook_event_name": "PostToolUse", "session_id": "s2",
                     "cwd": self.tmp.name, "task_id": self.task,
                     "tool_name": "Edit",
                     "tool_input": {"file_path": "pagination.py"}},
                    self.ledger)
        allowed = self.ledger.check_experiment(
            cmd, task_id=self.task, cwd=self.tmp.name)
        self.assertEqual(allowed["decision"], "allow")
        self.assertIn("intervening file edit", allowed["reason"])
        # A fresh failure on the rerun re-arms the guard: no further
        # edit, exact repeat blocks again.
        self.ledger.record_experiment(cmd, task_id=self.task,
                                      session_id="s2", exit_code=1,
                                      cwd=self.tmp.name)
        rearmed = self.ledger.check_experiment(
            cmd, task_id=self.task, cwd=self.tmp.name)
        self.assertEqual(rearmed["decision"], "block")

    def test_guard_edit_in_other_task_does_not_allow_rerun(self):
        cmd = "python3 -m unittest -v"
        self.ledger.record_experiment(cmd, task_id=self.task,
                                      session_id="s1", exit_code=1,
                                      cwd=self.tmp.name)
        other = self.ledger.create_task("Other", repo_path="/elsewhere")
        self.ledger.add_event("file_edit", "Edit other.py",
                              task_id=other, session_id="s9")
        decision = self.ledger.check_experiment(
            cmd, task_id=self.task, cwd=self.tmp.name)
        self.assertEqual(decision["decision"], "block")

    def test_completed_unclassified_policy(self):
        self.ledger.record_experiment("pytest test_x.py -q", task_id=self.task,
                                      exit_code=137, cwd=self.tmp.name)
        decision = self.ledger.check_experiment(
            "pytest -q test_x.py", task_id=self.task, cwd=self.tmp.name)
        self.assertEqual(decision["decision"], "warn")
        self.assertIn("latency_ms", decision)


if __name__ == "__main__":
    unittest.main()


class TestCodeIdentity(Phase23Case):
    def test_edit_changes_identity(self):
        before = normalize_command("pytest test_x.py -q", cwd=self.tmp.name)
        Path(self.tmp.name, "test_x.py").write_text("def test_x(): assert True\n")
        after = normalize_command("pytest -q test_x.py", cwd=self.tmp.name)
        self.assertNotEqual(before.identity_hash, after.identity_hash)
