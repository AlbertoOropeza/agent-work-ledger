import json
import os
import unittest
from pathlib import Path
from unittest import mock

from agent_work_ledger.poller import poll_once
from agent_work_ledger.core import Ledger
from agent_work_ledger.remote import (detect_async_submit,
    parse_bigquery_job, parse_bigquery_submit, parse_databricks_get_run,
    parse_databricks_submit)
import tempfile

FIXTURE = Path(__file__).parent / "fixtures" / "minilake-databricks-shapes.json"


class MiniLakeFixtureTests(unittest.TestCase):
    """Shapes captured from MiniLake 1.9.3 + Databricks CLI v1.31.0."""

    @classmethod
    def setUpClass(cls):
        cls.data = json.loads(FIXTURE.read_text())

    def test_submit_shapes_extract_run_id(self):
        for key in ("jobs_submit_no_wait", "jobs_run_now_no_wait"):
            result = parse_databricks_submit(json.dumps(self.data[key]))
            self.assertFalse(result.extraction_failed, key)
            self.assertEqual(result.remote_run_id,
                             str(self.data[key]["run_id"]))

    def test_get_run_states(self):
        expected = {"jobs_get_run_success": "succeeded",
                    "jobs_get_run_failed": "failed",
                    "jobs_get_run_running": "running",
                    "jobs_get_run_cancelled": "cancelled"}
        for key, state in expected.items():
            self.assertEqual(
                parse_databricks_get_run(json.dumps(self.data[key])),
                state, key)

    def test_poller_does_not_record_through_shim(self):
        """Poller status calls must set LEDGER_SHIM_ACTIVE=1 so a PATH
        shim stays transparent instead of recording get-run experiments.
        Found by MiniLake harness design (shim dir first on PATH)."""
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Ledger(Path(tmp) / "ledger.db")
            task = ledger.create_task("t")
            exp = ledger.record_experiment(
                "databricks jobs submit --no-wait --json @x.json -o json",
                task_id=task, exit_code=0, stdout='{"run_id": 42}')
            self.assertEqual(exp["status"], "submitted")
            captured = {}

            def fake_run(cmd, **kwargs):
                captured["env"] = kwargs.get("env") or {}
                class P:
                    returncode = 0
                    stdout = json.dumps(self.data["jobs_get_run_success"])
                    stderr = ""
                return P()

            with mock.patch("agent_work_ledger.poller.subprocess.run",
                            side_effect=fake_run), \
                 mock.patch("agent_work_ledger.poller.shutil.which",
                            return_value="/fake/databricks"):
                summary = poll_once(ledger)
            self.assertEqual(summary["completed"], 1)
            self.assertEqual(captured["env"].get("LEDGER_SHIM_ACTIVE"), "1")
            ledger.close()

    def test_cloudemu_bigquery_shapes(self):
        data = json.loads((Path(__file__).parent / "fixtures" /
                           "cloudemu-bigquery-shapes.json").read_text())
        self.assertEqual(data["cloudemu_adf_factory"]["properties"]
                         ["provisioningState"], "Succeeded")
        self.assertIn("sub-resource is not supported",
                      data["cloudemu_adf_subresource_404"]["error"]["message"])
        self.assertEqual(parse_bigquery_job(
            json.dumps(data["goccy_job_done_success"])), "succeeded")
        self.assertEqual(parse_bigquery_job(
            json.dumps(data["goccy_job_done_failed"])), "failed")
        self.assertEqual(parse_bigquery_submit(
            json.dumps(data["goccy_query_success"])).remote_run_id, "emu-job")
        self.assertEqual(detect_async_submit(
            "bq query --nosync --project_id=p 'SELECT 1'"), "bigquery")
        self.assertIsNone(detect_async_submit("bq query 'SELECT 1'"))


if __name__ == "__main__":
    unittest.main()
