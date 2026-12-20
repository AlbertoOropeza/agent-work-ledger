import sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from agent_work_ledger.adapters import handle_adapter_hook
from agent_work_ledger.core import Ledger

CMD = "find . -name '*.kt'"

class InFlightRegressions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = Ledger(str(Path(self.tmp.name) / "l.db"))
        self.task = self.ledger.create_task("Active task")
    def tearDown(self):
        self.ledger.close(); self.tmp.cleanup()

    def test_opencode_post_without_exit_code_closes_reservation(self):
        handle_adapter_hook("opencode", {"event": "tool.execute.before",
            "sessionID": "s1", "tool": "bash", "args": {"command": CMD},
            "directory": self.tmp.name}, self.ledger)
        handle_adapter_hook("opencode", {"event": "tool.execute.after",
            "sessionID": "s1", "tool": "bash", "args": {"command": CMD},
            "output": {"output": "Main.kt"}, "directory": self.tmp.name},
            self.ledger)
        exps = self.ledger.list_experiments()
        self.assertEqual(len(exps), 1, exps)
        self.assertEqual(exps[0]["status"], "completed_unclassified")
        self.assertIsNotNone(exps[0]["completed_at"])
        self.assertEqual(self.ledger.status()["metrics"]["in_flight"], 0)

    def test_duplicate_in_flight_reservation_is_idempotent(self):
        a = self.ledger.record_experiment(CMD, task_id=self.task,
            session_id="s1", status="in_flight")
        b = self.ledger.record_experiment(CMD, task_id=self.task,
            session_id="s1", status="in_flight")
        self.assertEqual(a["experiment_id"], b["experiment_id"])
        self.assertEqual(len(self.ledger.list_experiments()), 1)

    def test_status_resolves_single_active_task_and_observe_effective(self):
        st = self.ledger.status()
        self.assertEqual(st["task_id"], self.task)
        self.assertTrue(st["observe_only"])  # armed preference (default)
        self.assertFalse(st["observe_only_effective"])  # kill switch off
        self.ledger.set_kill_switch(True, task_id=self.task)
        self.assertTrue(self.ledger.status()["observe_only_effective"])

if __name__ == "__main__":
    unittest.main()
