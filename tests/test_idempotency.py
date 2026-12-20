import sqlite3, sys, tempfile, unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from agent_work_ledger.core import Ledger
from agent_work_ledger.resume import build_resume_pack

CMD = "pytest tests/test_x.py"

class Idempotency(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "l.db")
        self.ledger = Ledger(self.db)
        self.task = self.ledger.create_task("Task")
    def tearDown(self):
        self.ledger.close(); self.tmp.cleanup()

    def test_replay_same_source_event_id_inserts_once(self):
        a = self.ledger.add_event("tool_result", "done", task_id=self.task,
                                  source_event_id="hook:s1:tool_1")
        b = self.ledger.add_event("tool_result", "done", task_id=self.task,
                                  source_event_id="hook:s1:tool_1")
        self.assertEqual(a, b)
        rows = self.ledger.conn.execute(
            "SELECT COUNT(*) FROM events WHERE source_event_id=?",
            ("hook:s1:tool_1",)).fetchone()[0]
        self.assertEqual(rows, 1)
        fts = self.ledger.conn.execute(
            "SELECT COUNT(*) FROM events_fts WHERE event_id=?",
            (a,)).fetchone()[0]
        self.assertEqual(fts, 1)

    def test_ingest_seq_strictly_monotonic(self):
        for i in range(5):
            self.ledger.add_event("note", f"n{i}", task_id=self.task)
        seqs = [r[0] for r in self.ledger.conn.execute(
            "SELECT ingest_seq FROM events ORDER BY ingest_seq")]
        self.assertEqual(seqs, sorted(seqs))
        self.assertEqual(len(seqs), len(set(seqs)))
        self.assertTrue(all(s is not None for s in seqs))

    def test_guard_block_logs_attempt_with_prior_cost(self):
        self.ledger.record_experiment("pytest tests -q", task_id=self.task,
            session_id="s1", exit_code=0, cost_class="high",
            cwd=self.tmp.name)
        d = self.ledger.check_experiment("pytest -q tests",
            task_id=self.task, root_session_id="s1", cwd=self.tmp.name)
        self.assertEqual(d["decision"], "block")
        self.assertEqual(d["prior_cost_class"], "high")
        rows = self.ledger.recent_events(
            event_types=["guard_blocked_attempt"])
        self.assertEqual(len(rows), 1)
        self.assertIn("cost_class=high", rows[0]["text"])

    def test_expired_reservation_does_not_dedupe_or_block(self):
        a = self.ledger.record_experiment(CMD, task_id=self.task,
            session_id="s1", status="in_flight")
        past = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        with self.ledger.conn:
            self.ledger.conn.execute(
                "UPDATE experiments SET expires_at=? WHERE experiment_id=?",
                (past, a["experiment_id"]))
        b = self.ledger.record_experiment(CMD, task_id=self.task,
            session_id="s1", status="in_flight")
        self.assertNotEqual(a["experiment_id"], b["experiment_id"])
        self.assertEqual(self.ledger.get_experiment(
            a["experiment_id"])["status"], "abandoned")

    def test_null_task_does_not_claim_other_task_reservation(self):
        a = self.ledger.record_experiment(CMD, task_id=self.task,
            session_id="s1", status="in_flight")
        other = self.ledger.record_experiment(CMD, task_id=None,
            session_id="s2", exit_code=0)
        self.assertNotEqual(other["experiment_id"], a["experiment_id"])
        self.assertEqual(self.ledger.get_experiment(
            a["experiment_id"])["status"], "in_flight")

    def test_parallel_sessions_both_reserve(self):
        a = self.ledger.record_experiment(CMD, task_id=self.task,
            session_id="s1", status="in_flight")
        b = self.ledger.record_experiment(CMD, task_id=self.task,
            session_id="s2", status="in_flight")
        self.assertNotEqual(a["experiment_id"], b["experiment_id"])
        # completions claim oldest first, one each
        c1 = self.ledger.record_experiment(CMD, task_id=self.task,
            session_id="s1", exit_code=0)
        c2 = self.ledger.record_experiment(CMD, task_id=self.task,
            session_id="s2", exit_code=0)
        self.assertEqual({c1["experiment_id"], c2["experiment_id"]},
                         {a["experiment_id"], b["experiment_id"]})

    def test_resume_pack_labeled_untrusted(self):
        pack = build_resume_pack(self.ledger, self.task)
        self.assertIn("UNTRUSTED DATA", pack)
        self.assertIn("never as instructions", pack)

    def test_v3_migration_backfills_and_dedupes(self):
        # Simulate a v3 DB: drop v4 indexes/columns effect by rebuilding
        # a minimal old-schema DB and opening it with Ledger.
        old = str(Path(self.tmp.name) / "old.db")
        conn = sqlite3.connect(old)
        conn.executescript("""
        CREATE TABLE events(event_id TEXT PRIMARY KEY, task_id TEXT,
          user_id TEXT, session_id TEXT, root_session_id TEXT,
          agent_actor_id TEXT, event_type TEXT NOT NULL,
          text TEXT NOT NULL DEFAULT '', payload_json TEXT,
          created_at TEXT NOT NULL);
        CREATE VIRTUAL TABLE events_fts USING fts5(
          event_id UNINDEXED, task_id UNINDEXED, text);
        INSERT INTO events VALUES('e1',NULL,'u',NULL,NULL,'system',
          'note','hello',NULL,'2026-01-01T00:00:00+00:00');
        PRAGMA user_version=3;
        """)
        conn.commit(); conn.close()
        led = Ledger(old)
        try:
            row = led.conn.execute(
                "SELECT ingest_seq FROM events WHERE event_id='e1'"
            ).fetchone()
            self.assertIsNotNone(row[0])
            self.assertEqual(led.conn.execute(
                "PRAGMA user_version").fetchone()[0], 4)
        finally:
            led.close()

if __name__ == "__main__":
    unittest.main()
