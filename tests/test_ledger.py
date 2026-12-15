import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_work_ledger.classifier import classify
from agent_work_ledger.config import check_config
from agent_work_ledger.core import Ledger
from agent_work_ledger.hooks import handle_hook
from agent_work_ledger.mcp_server import TOOLS, call_tool, handle_request
from agent_work_ledger.normalization import (normalize_command,
                                             statements_equivalent)
from agent_work_ledger.redaction import redact
from agent_work_ledger.remote import (parse_adf_create_run,
                                      parse_adf_pipeline_run,
                                      parse_databricks_get_run,
                                      parse_databricks_submit)
from agent_work_ledger.resume import build_resume_pack

SRC = str(Path(__file__).resolve().parents[1] / "src")


class LedgerTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "ledger.db"
        self.ledger = Ledger(self.db)
        self.task = self.ledger.create_task("Test task", objective="Ship it",
                                            next_action="Run tests")

    def tearDown(self):
        self.ledger.close()
        self.tmp.cleanup()


class TestAuthorization(LedgerTestCase):
    def test_mcp_has_no_confirm_tools(self):
        names = {t["name"] for t in TOOLS}
        self.assertNotIn("ledger_confirm_claim", names)
        self.assertNotIn("ledger_confirm_correction", names)
        resp = handle_request(self.ledger, {"jsonrpc": "2.0", "id": 1,
                                            "method": "tools/list"})
        listed = {t["name"] for t in resp["result"]["tools"]}
        self.assertNotIn("ledger_confirm_claim", listed)

    def test_agent_claim_is_proposal_and_request_does_not_confirm(self):
        out = call_tool(self.ledger, "ledger_create_claim",
                        {"statement": "Agent claim", "task_id": self.task})
        claim = self.ledger.get_claim(out["claim_id"])
        self.assertEqual(claim["evidence_level"], "model_assertion")
        req = call_tool(self.ledger, "ledger_request_confirmation",
                        {"claim_id": out["claim_id"]})
        self.assertIn("confirm-claim", req["command"])
        claim = self.ledger.get_claim(out["claim_id"])
        self.assertEqual(claim["evidence_level"], "model_assertion")

    def test_non_tty_confirm_fails_and_env_token_fails(self):
        claim_id = self.ledger.create_claim("Needs confirm", task_id=self.task,
                                            origin_type="mcp",
                                            evidence_level="model_assertion",
                                            user_id=None, agent_actor_id="agent")
        env = dict(os.environ, PYTHONPATH=SRC, LEDGER_USER_TOKEN="forged",
                   AGENT_WORK_LEDGER_DB=str(self.db))
        proc = subprocess.run(
            [sys.executable, "-m", "agent_work_ledger", "confirm-claim", claim_id],
            input="whatever\n", capture_output=True, text=True, env=env)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("interactive TTY", proc.stderr)
        claim = self.ledger.get_claim(claim_id)
        self.assertEqual(claim["evidence_level"], "model_assertion")
        self.assertEqual(claim["version"], 1)


class TestFailOpenAndKillSwitch(LedgerTestCase):
    def test_malformed_payload_fails_open(self):
        self.assertEqual(handle_hook({"hook_event_name": "PreToolUse",
                                      "tool_name": "Bash",
                                      "tool_input": "not-a-dict"}, self.ledger), {})

    def test_guard_internal_error_fails_open(self):
        class Broken(Ledger):
            def check_experiment(self, *a, **k):
                raise RuntimeError("boom")
        broken = Broken(Path(self.tmp.name) / "broken.db")
        try:
            result = handle_hook(
                {"hook_event_name": "PreToolUse", "session_id": "s1",
                 "tool_name": "Bash",
                 "tool_input": {"command": "pytest tests -q"}}, broken)
            self.assertEqual(result, {})
            events = broken.recent_events(event_types=["degraded_coverage"])
            self.assertTrue(events)
        finally:
            broken.close()

    def test_kill_switch_disables_injection_and_blocking(self):
        self.ledger.record_experiment("pytest tests -q", task_id=self.task,
                                      exit_code=0, cwd=self.tmp.name)
        self.ledger.set_kill_switch(True)
        start = handle_hook({"hook_event_name": "SessionStart",
                             "session_id": "s1"}, self.ledger)
        self.assertEqual(start, {})
        pre = handle_hook({"hook_event_name": "PreToolUse", "session_id": "s1",
                           "tool_name": "Bash",
                           "tool_input": {"command": "pytest tests -q"}},
                          self.ledger)
        self.assertEqual(pre, {})
        # Data intact, deactivation restores injection.
        self.assertTrue(self.ledger.list_experiments(task_id=self.task))
        self.ledger.set_kill_switch(False)
        start = handle_hook({"hook_event_name": "SessionStart",
                             "session_id": "s2"}, self.ledger)
        self.assertIn("Resume pack",
                      start["hookSpecificOutput"]["additionalContext"])


class TestNormalization(unittest.TestCase):
    def test_pytest_flag_reorder_same_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "test_x.py").write_text("def test_x(): pass\n")
            a = normalize_command("pytest test_x.py -q", cwd=tmp)
            b = normalize_command("pytest -q test_x.py", cwd=tmp)
            self.assertEqual(a.identity_hash, b.identity_hash)
            self.assertEqual(a.confidence, "exact")

    def test_unknown_tool_preserves_order(self):
        a = normalize_command("mytool alpha beta")
        b = normalize_command("mytool beta alpha")
        self.assertNotEqual(a.identity_hash, b.identity_hash)
        self.assertEqual(a.confidence, "probable")

    def test_ledger_env_vars_excluded(self):
        a = normalize_command("LEDGER_OVERRIDE=1 pytest tests -q")
        b = normalize_command("pytest tests -q")
        self.assertEqual(a.identity_hash, b.identity_hash)

    def test_shell_loop_and_substitution_unknown(self):
        self.assertEqual(normalize_command(
            "for f in *.py; do pytest $f; done").confidence, "unknown")
        self.assertEqual(normalize_command(
            "pytest $(cat list.txt)").confidence, "unknown")

    def test_statement_normalization(self):
        self.assertTrue(statements_equivalent(
            "Late  partitions\ndo not advance", "late partitions do not advance"))
        self.assertTrue(statements_equivalent("It\u2019s fine", "it's fine"))
        self.assertFalse(statements_equivalent(
            "Watermark advances", "Watermark does not advance"))


class TestGuardAndClassifier(LedgerTestCase):
    def test_unknown_identity_allows_without_novelty_claim(self):
        decision = self.ledger.check_experiment(
            "for f in *.py; do pytest $f; done", task_id=self.task)
        self.assertEqual(decision["decision"], "allow")
        self.assertIn("unknown", decision["reason"])

    def test_exact_duplicate_blocks(self):
        self.ledger.record_experiment("pytest tests -q", task_id=self.task,
                                      exit_code=0, cwd=self.tmp.name)
        decision = self.ledger.check_experiment(
            "pytest -q tests", task_id=self.task, cwd=self.tmp.name)
        self.assertEqual(decision["decision"], "block")
        self.assertTrue(decision["override_available"])

    def test_classifier(self):
        self.assertEqual(classify(0, "pytest").outcome_class, "passed")
        self.assertEqual(classify(1, "pytest", stderr="AssertionError").outcome_class,
                         "failed_assertion")
        self.assertEqual(classify(1, "databricks",
                                  stderr="connection refused").outcome_class,
                         "failed_infrastructure")
        self.assertEqual(classify(137, "pytest").status, "completed_unclassified")
        self.assertEqual(classify(None, "pytest").outcome_class, "unknown")
        self.assertEqual(classify(0, remote_state="succeeded").status, "completed")


class TestMarkersAndResume(LedgerTestCase):
    def test_markers_create_claims_and_next_action(self):
        handle_hook({"hook_event_name": "UserPromptSubmit", "session_id": "s1",
                     "prompt": "/decision Use Delta merge\n"
                               "/reject Full table reload\n"
                               "/next Run integration test"},
                    self.ledger)
        claims = self.ledger.list_claims()
        statuses = {c["statement"]: c["status"] for c in claims}
        self.assertEqual(statuses["Use Delta merge"], "proposed")
        self.assertEqual(statuses["Full table reload"], "rejected")
        task = self.ledger.resolve_task()
        pack = build_resume_pack(self.ledger, task)
        self.assertIn("Use Delta merge", pack)
        self.assertIn("Full table reload", pack)
        self.assertIn("Run integration test", pack)

    def test_resume_quotas_and_omissions(self):
        for i in range(5):
            self.ledger.create_claim(f"Rejected approach {i}",
                                     task_id=self.task, origin_type="marker",
                                     status="rejected")
        pack = build_resume_pack(self.ledger, self.task,
                                 overflow_dir=self.tmp.name)
        shown = [ln for ln in pack.splitlines()
                 if ln.startswith("- [claim") and "Rejected approach" in ln]
        self.assertEqual(len(shown), 3)
        self.assertIn("2 omitted", pack)
        self.assertIn("Overflow brief:", pack)
        self.assertTrue(Path(self.tmp.name, f"overflow-{self.task}.md").exists())

    def test_scope_none_never_supported_evidence(self):
        self.ledger.create_claim("A decision", task_id=self.task,
                                 origin_type="marker", status="proposed",
                                 confirmation_scope="none")
        pack = build_resume_pack(self.ledger, self.task)
        self.assertNotIn("Supported results", pack)


class TestSearchAndSecrets(LedgerTestCase):
    # Synthetic secret-shaped fixtures are assembled at runtime so repository
    # secret scanners do not mistake test data for real credentials.
    SECRETS = [
        "DATABRICKS_TOKEN=" + "da" + "pi" + "0123456789abcdef" * 2,
        "AWS_ACCESS_KEY_ID=" + "AK" + "IA" + "IOSFODNN7EXAMPLE",
        "AZURE_CLIENT_SECRET=super-secret-value",
        "DATABASE_URL=postgres://user:hunter2@db.example.com/app",
        "Authorization: Bearer " + "ey" + "JhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.signaturepart",
        "-----BEGIN " + "PRIVATE KEY-----\nMIIBsecret\n-----END PRIVATE KEY-----",
        "password=hunter2",
        "AccountKey=abc123==;EndpointSuffix=core.windows.net",
    ]

    def test_secret_corpus_redacted_everywhere(self):
        for secret in self.SECRETS:
            self.assertNotIn("hunter2", redact(secret))
            self.ledger.add_event("note", f"config {secret} watermark",
                                  task_id=self.task)
        pack = build_resume_pack(self.ledger, self.task)
        results = self.ledger.search("watermark")
        blob = json.dumps(results) + pack
        for leaked in ("hunter2", "da" + "pi0123", "AK" + "IAIOSFODNN7EXAMPLE",
                       "super-secret-value", "MIIBsecret", "abc123=="):
            self.assertNotIn(leaked, blob)
        raw = self.ledger.conn.execute(
            "SELECT text FROM events_fts").fetchall()
        self.assertNotIn("hunter2", " ".join(r[0] for r in raw))

    def test_fts_special_chars_do_not_crash(self):
        self.ledger.add_event("note", "watermark late partition", task_id=self.task)
        self.assertTrue(self.ledger.search("watermark"))
        for query in ('"watermark"', "watermark*", "watermark AND partition",
                      "NEAR(watermark)", "((((", ""):
            self.ledger.search(query)  # must not raise
        self.assertEqual(self.ledger.search("nonexistentterm"), [])


class TestConfigClaimsAndCheck(LedgerTestCase):
    def test_config_claim_cosmetic_vs_content_change(self):
        claim_id, created = self.ledger.sync_config_claim(
            "cfg1", "c1", "Late partitions do not advance the watermark",
            task_id=self.task)
        self.assertTrue(created)
        again, created = self.ledger.sync_config_claim(
            "cfg1", "c1", "late  partitions\ndo not advance the watermark",
            task_id=self.task)
        self.assertEqual(again, claim_id)
        self.assertFalse(created)
        self.assertEqual(self.ledger.get_claim(claim_id)["version"], 1)
        _, created = self.ledger.sync_config_claim(
            "cfg1", "c1", "Late partitions advance the watermark",
            task_id=self.task)
        self.assertTrue(created)
        self.assertEqual(self.ledger.get_claim(claim_id)["version"], 2)

    def test_check_config_missing_path(self):
        cfg = Path(self.tmp.name, ".ledger.yaml")
        cfg.write_text("declared_paths:\n  - src\n  - missing_dir\n")
        Path(self.tmp.name, "src").mkdir()
        result = check_config(cfg, root=self.tmp.name)
        self.assertFalse(result["ok"])
        self.assertTrue(any("missing_dir" in e for e in result["errors"]))


class TestRemoteParsing(LedgerTestCase):
    def test_databricks_submit_is_not_completed(self):
        submit = parse_databricks_submit('{"run_id": 12345}')
        self.assertEqual(submit.remote_run_id, "12345")
        self.assertFalse(submit.extraction_failed)
        exp = self.ledger.record_experiment(
            "databricks jobs submit --no-wait --json @s.json",
            task_id=self.task, exit_code=0, stdout='{"run_id": 12345}')
        self.assertEqual(exp["status"], "submitted")
        self.assertEqual(exp["remote_state"], "submitted")
        self.assertEqual(exp["remote_run_id"], "12345")

    def test_extraction_failure(self):
        self.assertTrue(parse_databricks_submit("not json").extraction_failed)
        exp = self.ledger.record_experiment(
            "databricks jobs submit --no-wait", task_id=self.task,
            exit_code=0, stdout="garbage")
        self.assertEqual(exp["status"], "submitted")
        self.assertEqual(exp["remote_state"], "unknown")
        self.assertEqual(exp["run_id_extraction_failed"], 1)

    def test_adf_parsing(self):
        submit = parse_adf_create_run(
            '{"runId": "2f7fdb90-5df1-4b8e-ac2f-064cfa58202b"}')
        self.assertEqual(submit.remote_run_id,
                         "2f7fdb90-5df1-4b8e-ac2f-064cfa58202b")
        self.assertEqual(parse_adf_pipeline_run('{"status": "InProgress"}'),
                         "running")
        self.assertEqual(parse_adf_pipeline_run('{"status": "Succeeded"}'),
                         "succeeded")
        self.assertEqual(parse_databricks_get_run(
            '{"state": {"life_cycle_state": "TERMINATED",'
            ' "result_state": "SUCCESS"}}'), "succeeded")


class TestMigrationDeleteConcurrency(LedgerTestCase):
    def test_migration_from_v0(self):
        legacy = Path(self.tmp.name, "legacy.db")
        conn = sqlite3.connect(legacy)
        conn.execute("CREATE TABLE events (id INTEGER PRIMARY KEY, text TEXT)")
        conn.execute("INSERT INTO events(text) VALUES ('legacy watermark note')")
        conn.commit(); conn.close()
        migrated = Ledger(legacy)
        try:
            self.assertTrue(migrated.search("watermark"))
            version = migrated.conn.execute("PRAGMA user_version").fetchone()[0]
            self.assertEqual(version, 1)
        finally:
            migrated.close()

    def test_delete_task_removes_fts(self):
        self.ledger.add_event("note", "uniquezephyr term", task_id=self.task)
        self.assertTrue(self.ledger.search("uniquezephyr"))
        counts = self.ledger.delete_task(self.task)
        self.assertEqual(counts["tasks"], 1)
        self.assertEqual(self.ledger.search("uniquezephyr"), [])

    def test_pending_claim_race_exactly_one_wins(self):
        exp = self.ledger.record_experiment("pytest tests -q",
                                            task_id=self.task, status="in_flight")
        self.ledger.create_pending(exp["experiment_id"], exp["identity_hash"],
                                   task_id=self.task)
        results = []

        def claim(name):
            other = Ledger(self.db)
            try:
                results.append(other.claim_pending(exp["identity_hash"], name))
            finally:
                other.close()

        threads = [threading.Thread(target=claim, args=(f"shim-{i}",))
                   for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        winners = [r for r in results if r is not None]
        self.assertEqual(len(winners), 1)


class TestClaimLifecycle(LedgerTestCase):
    def test_linked_claim_testing_then_rejected(self):
        claim_id = self.ledger.create_claim(
            "Watermark holds", task_id=self.task, origin_type="mcp",
            evidence_level="model_assertion", user_id=None,
            agent_actor_id="agent")
        self.ledger.link_claim_test(claim_id, "test_watermark",
                                    "refutes_if_fails")
        handle_hook({"hook_event_name": "PreToolUse", "session_id": "s1",
                     "tool_name": "Bash",
                     "tool_input": {"command": "pytest test_watermark.py -q"}},
                    self.ledger)
        self.assertEqual(self.ledger.get_claim(claim_id)["status"], "testing")
        self.ledger.record_experiment(
            "pytest test_watermark.py -q", task_id=self.task, exit_code=1,
            stderr="AssertionError: watermark advanced")
        self.assertEqual(self.ledger.get_claim(claim_id)["status"], "rejected")


if __name__ == "__main__":
    unittest.main()
