"""Wiring regression tests from the external end-to-end review.

These assert mechanisms are not merely implemented but connected:
hook/adapter -> reservation -> claim transition, experiment outcome ->
evidence identity -> staleness, sync-config provenance/versioning,
metrics surface, and normalizer equivalence for bq/databricks.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_work_ledger.adapters import handle_adapter_hook
from agent_work_ledger.core import Ledger
from agent_work_ledger.hooks import handle_hook
from agent_work_ledger.normalization import normalize_command
from agent_work_ledger.pilot import pilot_report


class WiringCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "test_x.py").write_text("def test_x(): assert True\n")
        self.ledger = Ledger(self.root / "ledger.db")
        self.task = self.ledger.create_task(
            "Wiring", repo_path=str(self.root), branch="main")

    def tearDown(self):
        self.ledger.close()
        self.tmp.cleanup()

    def proposed_claim(self, relationship="supports_if_passes"):
        cid = self.ledger.create_claim(
            "watermark holds", task_id=self.task, confirmation_scope="unit",
            evidence_level="model_assertion",
            staleness_policy="identity_tracked", user_id=None,
            agent_actor_id="agent")
        self.ledger.link_claim_test(cid, "test_x", relationship, "unit")
        return cid

    def degraded(self):
        return self.ledger.conn.execute(
            "SELECT COUNT(*) FROM events WHERE event_type='degraded_coverage'"
        ).fetchone()[0]


class TestTransitionWiring(WiringCase):
    def test_claude_hook_proposed_to_testing_no_degraded(self):
        cid = self.proposed_claim()
        result = handle_hook(
            {"hook_event_name": "PreToolUse", "session_id": "s1",
             "cwd": str(self.root), "tool_name": "Bash",
             "tool_input": {"command": "pytest test_x.py -q"}}, self.ledger)
        self.assertNotIn("permissionDecision", json.dumps(result))
        self.assertEqual(self.ledger.get_claim(cid)["status"], "testing")
        self.assertEqual(self.degraded(), 0)

    def test_cline_adapter_proposed_to_testing_no_degraded(self):
        cid = self.proposed_claim()
        result = handle_adapter_hook(
            "cline",
            {"hookName": "PreToolUse", "taskId": "t1", "cwd": str(self.root),
             "toolName": "execute_command",
             "parameters": {"command": "pytest test_x.py -q"}}, self.ledger)
        self.assertFalse(result["cancel"])
        self.assertEqual(self.ledger.get_claim(cid)["status"], "testing")
        self.assertEqual(self.degraded(), 0)

    def test_opencode_adapter_proposed_to_testing_no_degraded(self):
        cid = self.proposed_claim()
        result = handle_adapter_hook(
            "opencode",
            {"event": "tool.execute.before", "sessionID": "s1",
             "directory": str(self.root), "tool": "bash",
             "args": {"command": "pytest test_x.py -q"}}, self.ledger)
        self.assertEqual(result["decision"], "allow")
        self.assertEqual(self.ledger.get_claim(cid)["status"], "testing")
        self.assertEqual(self.degraded(), 0)


class TestEvidenceWiring(WiringCase):
    def test_supported_evidence_identity_then_stale_on_edit(self):
        cid = self.proposed_claim()
        exp = self.ledger.record_experiment(
            "pytest test_x.py -q", task_id=self.task, cwd=str(self.root),
            exit_code=0, stdout="1 passed")
        claim = self.ledger.get_claim(cid)
        self.assertEqual(claim["status"], "supported")
        self.assertEqual(claim["evidence_experiment_id"],
                         exp["experiment_id"])
        identity = json.loads(claim["evidence_identity_json"])
        self.assertTrue(identity["files"])
        self.assertTrue(any(k.endswith("test_x.py")
                            for k in identity["files"]))
        self.assertEqual(identity["experiment_id"], exp["experiment_id"])
        (self.root / "test_x.py").write_text("def test_x(): assert False\n")
        self.assertEqual(self.ledger.get_claim(cid)["status"], "stale")

    def test_rejected_evidence_identity_populated(self):
        cid = self.proposed_claim(relationship="refutes_if_fails")
        exp = self.ledger.record_experiment(
            "pytest test_x.py -q", task_id=self.task, cwd=str(self.root),
            exit_code=1, stdout="FAILED test_x assert")
        claim = self.ledger.get_claim(cid)
        self.assertEqual(claim["status"], "rejected")
        self.assertEqual(claim["evidence_experiment_id"],
                         exp["experiment_id"])
        identity = json.loads(claim["evidence_identity_json"])
        self.assertTrue(identity["files"])
        self.assertTrue(json.loads(claim["evidence_event_ids_json"]))


class TestSyncConfigWiring(WiringCase):
    def test_origin_source_and_versioning(self):
        cfg = {"claim_tests": [{"id": "c1", "statement": "Watermark holds",
                                "experiment_matcher": "test_x",
                                "relationship": "refutes_if_fails",
                                "confirmation_scope": "unit"}]}
        out = self.ledger.sync_config_claims(
            cfg, task_id=self.task, config_source_id=".ledger.yaml")
        claim = self.ledger.get_claim(out[0]["claim_id"])
        self.assertEqual(claim["origin_type"], "config")
        self.assertEqual(claim["config_source_id"], ".ledger.yaml")
        self.assertEqual(claim["config_claim_id"], "c1")
        self.assertEqual(claim["version"], 1)
        # Cosmetic reformat: no new version.
        cfg["claim_tests"][0]["statement"] = "watermark   holds"
        self.ledger.sync_config_claims(
            cfg, task_id=self.task, config_source_id=".ledger.yaml")
        self.assertEqual(self.ledger.get_claim(out[0]["claim_id"])["version"], 1)
        # Content change: new version.
        cfg["claim_tests"][0]["statement"] = "Watermark does not hold"
        self.ledger.sync_config_claims(
            cfg, task_id=self.task, config_source_id=".ledger.yaml")
        claim = self.ledger.get_claim(out[0]["claim_id"])
        self.assertEqual(claim["version"], 2)
        self.assertEqual(claim["statement"], "Watermark does not hold")


class TestMetricsWiring(WiringCase):
    def test_metrics_fields_and_pilot_includes_metrics(self):
        self.ledger.record_experiment(
            "pytest test_x.py -q", task_id=self.task, cwd=str(self.root),
            exit_code=0, stdout="1 passed")
        self.ledger.add_event("guard_block", "blocked", task_id=self.task)
        self.ledger.add_event("guard_override", "override", task_id=self.task)
        cid = self.proposed_claim()
        self.ledger.record_experiment(
            "pytest test_x.py -q", task_id=self.task, cwd=str(self.root),
            exit_code=0, stdout="1 passed")
        (self.root / "test_x.py").write_text("def test_x(): assert 2\n")
        self.assertEqual(self.ledger.get_claim(cid)["status"], "stale")
        metrics = self.ledger.metrics()
        self.assertIn("identity_coverage", metrics)
        self.assertEqual(metrics["guard"]["override_rate"], 1.0)
        self.assertEqual(metrics["stale_claims"], 1)
        self.assertIn("downgrade_reasons", metrics)
        report = pilot_report(self.ledger, task_id=self.task)
        self.assertEqual(report["metrics"]["stale_claims"], 1)
        self.assertIn("override_rate", report["metrics"]["guard"])


class TestNormalizerEquivalence(unittest.TestCase):
    def test_bigquery_flag_reorder_same_identity(self):
        a = normalize_command(
            'bq query --nosync --use_legacy_sql=false "SELECT 1"')
        b = normalize_command(
            'bq query --use_legacy_sql=false --nosync "SELECT 1"')
        self.assertEqual(a.identity_hash, b.identity_hash)
        self.assertEqual(a.confidence, "exact")

    def test_bigquery_different_query_differs(self):
        a = normalize_command('bq query --nosync "SELECT 1"')
        b = normalize_command('bq query --nosync "SELECT 2"')
        self.assertNotEqual(a.identity_hash, b.identity_hash)

    def test_databricks_json_key_reorder_same_identity(self):
        a = normalize_command(
            "databricks jobs submit --json '{\"name\":\"orders\",\"tasks\":[]}'")
        b = normalize_command(
            "databricks jobs submit --json '{\"tasks\":[],\"name\":\"orders\"}'")
        self.assertEqual(a.identity_hash, b.identity_hash)

    def test_databricks_json_different_value_differs(self):
        a = normalize_command(
            "databricks jobs submit --json '{\"name\":\"orders\"}'")
        b = normalize_command(
            "databricks jobs submit --json '{\"name\":\"billing\"}'")
        self.assertNotEqual(a.identity_hash, b.identity_hash)

    def test_json_equals_form_and_nested(self):
        a = normalize_command(
            "az datafactory pipeline create-run --parameters '{\"a\":{\"y\":1,\"x\":2}}'")
        b = normalize_command(
            "az datafactory pipeline create-run --parameters='{\"a\":{\"x\":2,\"y\":1}}'")
        self.assertEqual(a.identity_hash, b.identity_hash)



class TestNormalizerWindowsQuoting(unittest.TestCase):
    """Simulated Windows parsing: single-quoted JSON must canonicalize
    exactly like POSIX shell quoting (real CI failure)."""

    def test_json_key_reorder_windows(self):
        a = normalize_command(
            "databricks jobs submit --json '{\"name\":\"orders\",\"tasks\":[]}'",
            platform_name="win32")
        b = normalize_command(
            "databricks jobs submit --json '{\"tasks\":[],\"name\":\"orders\"}'",
            platform_name="win32")
        self.assertEqual(a.identity_hash, b.identity_hash)
        self.assertEqual(a.canonical_argv, b.canonical_argv)

    def test_json_equals_nested_windows(self):
        a = normalize_command(
            "az datafactory pipeline create-run --parameters '{\"a\":{\"y\":1,\"x\":2}}'",
            platform_name="win32")
        b = normalize_command(
            "az datafactory pipeline create-run --parameters='{\"a\":{\"x\":2,\"y\":1}}'",
            platform_name="win32")
        self.assertEqual(a.identity_hash, b.identity_hash)

    def test_windows_and_posix_identity_match(self):
        cmd = "databricks jobs submit --json '{\"name\":\"orders\"}'"
        self.assertEqual(
            normalize_command(cmd, platform_name="win32").identity_hash,
            normalize_command(cmd, platform_name="linux").identity_hash)

    def test_windows_path_case_and_separators(self):
        a = normalize_command(r"pytest -q C:\\Proj\\Tests\\Test_X.py",
                              cwd=r"C:\\Proj", platform_name="win32")
        b = normalize_command("pytest -q c:/proj/tests/test_x.py",
                              cwd=r"C:\\Proj", platform_name="win32")
        self.assertEqual(a.identity_hash, b.identity_hash)

    def test_windows_different_json_differs(self):
        a = normalize_command(
            "databricks jobs submit --json '{\"name\":\"orders\"}'",
            platform_name="win32")
        b = normalize_command(
            "databricks jobs submit --json '{\"name\":\"billing\"}'",
            platform_name="win32")
        self.assertNotEqual(a.identity_hash, b.identity_hash)


if __name__ == "__main__":
    unittest.main()
