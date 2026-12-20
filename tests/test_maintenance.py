"""Tests for maintenance: backup/restore, integrity, privacy, migration."""
import hashlib
import json
import os
import sqlite3
import stat
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_work_ledger import db as dbmod
from agent_work_ledger.core import Ledger
from agent_work_ledger.maintenance import (
    CorruptDatabaseError,
    DatabaseNotFoundError,
    DestinationExistsError,
    InvalidLedgerDatabaseError,
    MaintenanceError,
    SchemaVersionError,
    backup_db,
    compare_snapshots,
    database_snapshot,
    default_backup_path,
    export_ledger,
    fail_open_call,
    integrity_report,
    migration_safety_report,
    open_checked,
    privacy_report,
    restore_db,
    retention_report,
    secret_audit,
    try_open_checked,
)

NOW = datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc)


def make_ledger(path: Path) -> tuple[Ledger, str]:
    ledger = Ledger(path)
    task = ledger.create_task("Maintenance task", objective="Ship safely",
                              next_action="Run tests")
    ledger.add_event("note", "hello searchable world", task_id=task)
    ledger.create_claim("The backup restores cleanly", task_id=task)
    return ledger, task


def raw_insert_event(path: Path, event_id: str, text: str,
                     created_at: str, task_id=None, payload=None) -> None:
    conn = sqlite3.connect(str(path))
    try:
        with conn:
            conn.execute(
                "INSERT INTO events(event_id, task_id, event_type, text,"
                " payload_json, created_at) VALUES (?,?,?,?,?,?)",
                (event_id, task_id, "note", text, payload, created_at))
            conn.execute(
                "INSERT INTO events_fts(event_id, task_id, text)"
                " VALUES (?,?,?)", (event_id, task_id, text))
    finally:
        conn.close()


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class MaintenanceTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / "ledger.db"
        self.ledger, self.task = make_ledger(self.db)
        self.ledger.close()

    def tearDown(self):
        self.tmp.cleanup()

    def assert_no_temp_files(self):
        leftovers = [p.name for p in self.root.rglob("*.tmp")]
        self.assertEqual(leftovers, [])


class TestBackupRestore(MaintenanceTestCase):
    def test_backup_restore_roundtrip(self):
        backup = self.root / "copy.db"
        result = backup_db(self.db, backup, now=NOW)
        self.assertTrue(result["ok"])
        self.assertEqual(result["backup_path"], str(backup))
        self.assertEqual(result["integrity_check"], "ok")
        self.assertEqual(result["schema_version"], dbmod.SCHEMA_VERSION)
        self.assertGreater(result["size_bytes"], 0)
        self.assert_no_temp_files()

        restored = self.root / "restored.db"
        out = restore_db(backup, restored, now=NOW)
        self.assertTrue(out["ok"])
        self.assertFalse(out["overwritten"])
        self.assertIsNone(out["safety_backup_path"])
        ledger = Ledger(restored)
        try:
            self.assertEqual(ledger.get_task(self.task)["title"],
                             "Maintenance task")
            self.assertTrue(ledger.search("searchable"))
            self.assertEqual(len(ledger.list_claims(task_id=self.task)), 1)
        finally:
            ledger.close()

    def test_backup_default_and_directory_timestamp_naming(self):
        expected = default_backup_path(self.db, now=NOW)
        self.assertEqual(expected.name, "ledger-backup-20261220T120000Z.db")
        result = backup_db(self.db, now=NOW)
        self.assertEqual(result["backup_path"], str(expected))
        self.assertTrue(expected.exists())
        # Same-second auto-named backup picks a fresh name, never overwrites.
        again = backup_db(self.db, now=NOW)
        self.assertNotEqual(again["backup_path"], str(expected))
        self.assertTrue(Path(again["backup_path"]).exists())

        dest_dir = self.root / "backups"
        in_dir = backup_db(self.db, dest_dir, now=NOW)
        self.assertEqual(Path(in_dir["backup_path"]).parent, dest_dir)
        self.assertIn("20261220T120000Z", Path(in_dir["backup_path"]).name)

    def test_backup_refuses_overwrite_without_force(self):
        dest = self.root / "copy.db"
        dest.write_bytes(b"sentinel")
        with self.assertRaises(DestinationExistsError):
            backup_db(self.db, dest)
        self.assertEqual(dest.read_bytes(), b"sentinel")
        result = backup_db(self.db, dest, force=True)
        self.assertTrue(result["overwritten"])
        self.assertEqual(integrity_report(dest)["ok"], True)
        self.assert_no_temp_files()

    def test_backup_rejects_same_file_missing_and_corrupt(self):
        with self.assertRaises(MaintenanceError):
            backup_db(self.db, self.db, force=True)
        with self.assertRaises(DatabaseNotFoundError):
            backup_db(self.root / "nope.db", self.root / "x.db")
        corrupt = self.root / "corrupt.db"
        corrupt.write_bytes(b"this is not sqlite at all, just text......")
        dest = self.root / "should-not-exist.db"
        with self.assertRaises(CorruptDatabaseError) as ctx:
            backup_db(corrupt, dest)
        self.assertTrue(ctx.exception.guidance)
        self.assertFalse(dest.exists())
        self.assert_no_temp_files()

    def test_backup_captures_uncheckpointed_wal_data(self):
        ledger = Ledger(self.db)
        try:
            ledger.add_event("note", "wal-only event marker", task_id=self.task)
            # Deliberately no checkpoint/close: backup must still see it.
            backup = self.root / "wal-copy.db"
            backup_db(self.db, backup)
        finally:
            ledger.close()
        restored = self.root / "wal-restored.db"
        restore_db(backup, restored)
        check = Ledger(restored)
        try:
            self.assertTrue(check.search("wal-only"))
        finally:
            check.close()

    @unittest.skipIf(os.name == "nt", "POSIX permission bits")
    def test_backup_permissions_owner_only(self):
        backup = self.root / "private.db"
        backup_db(self.db, backup)
        mode = stat.S_IMODE(backup.stat().st_mode)
        self.assertEqual(mode & 0o077, 0)

    def test_restore_refuses_overwrite_without_force(self):
        backup = self.root / "copy.db"
        backup_db(self.db, backup)
        before = file_hash(self.db)
        with self.assertRaises(DestinationExistsError):
            restore_db(backup, self.db)
        self.assertEqual(file_hash(self.db), before)

    def test_forced_restore_keeps_safety_backup_of_current(self):
        backup = self.root / "copy.db"
        backup_db(self.db, backup, now=NOW)
        # Diverge the live database after the backup.
        ledger = Ledger(self.db)
        ledger.add_event("note", "post-backup divergence", task_id=self.task)
        ledger.close()

        out = restore_db(backup, self.db, force=True, now=NOW)
        self.assertTrue(out["overwritten"])
        safety = Path(out["safety_backup_path"])
        self.assertTrue(safety.exists())
        self.assertIn("pre-restore", safety.name)
        # Live DB is back to backup state; safety copy kept the divergence.
        live = Ledger(self.db)
        try:
            self.assertFalse(live.search("divergence"))
        finally:
            live.close()
        kept = Ledger(safety)
        try:
            self.assertTrue(kept.search("divergence"))
        finally:
            kept.close()
        self.assert_no_temp_files()

    def test_corrupt_backup_leaves_target_untouched(self):
        corrupt = self.root / "corrupt-backup.db"
        corrupt.write_bytes(b"\x00\x01\x02 garbage" * 64)
        before = file_hash(self.db)
        with self.assertRaises(CorruptDatabaseError):
            restore_db(corrupt, self.db, force=True)
        self.assertEqual(file_hash(self.db), before)
        # And a fresh target is not created from a corrupt backup.
        fresh = self.root / "fresh.db"
        with self.assertRaises(CorruptDatabaseError):
            restore_db(corrupt, fresh)
        self.assertFalse(fresh.exists())
        self.assert_no_temp_files()

    def test_restore_rejects_non_ledger_and_newer_schema(self):
        plain = self.root / "plain.db"
        conn = sqlite3.connect(str(plain))
        conn.execute("CREATE TABLE t (x INTEGER)")
        conn.commit()
        conn.close()
        with self.assertRaises(InvalidLedgerDatabaseError):
            restore_db(plain, self.root / "target.db")

        newer = self.root / "newer.db"
        backup_db(self.db, newer)
        conn = sqlite3.connect(str(newer))
        conn.execute(f"PRAGMA user_version={dbmod.SCHEMA_VERSION + 5}")
        conn.commit()
        conn.close()
        with self.assertRaises(SchemaVersionError):
            restore_db(newer, self.root / "target2.db")
        out = restore_db(newer, self.root / "target2.db",
                         allow_newer_schema=True)
        self.assertEqual(out["schema_version"], dbmod.SCHEMA_VERSION + 5)

    def test_restore_removes_stale_sidecars_and_preserves_corrupt_target(self):
        backup = self.root / "copy.db"
        backup_db(self.db, backup)
        # Corrupt the live target and leave garbage sidecars behind.
        self.db.write_bytes(b"corrupt current database contents........")
        Path(str(self.db) + "-wal").write_bytes(b"stale wal")
        Path(str(self.db) + "-shm").write_bytes(b"stale shm")
        out = restore_db(backup, self.db, force=True, now=NOW)
        self.assertTrue(out["ok"])
        self.assertFalse(Path(str(self.db) + "-wal").exists())
        self.assertFalse(Path(str(self.db) + "-shm").exists())
        safety = Path(out["safety_backup_path"])
        self.assertTrue(safety.exists())  # raw copy of the corrupt file
        self.assertTrue(Path(str(safety) + "-wal").exists())
        self.assertTrue(integrity_report(self.db)["ok"])


class TestIntegrityReport(MaintenanceTestCase):
    def test_healthy_report(self):
        report = integrity_report(self.db)
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["schema_status"], "current")
        self.assertEqual(report["schema_version"], dbmod.SCHEMA_VERSION)
        self.assertTrue(report["integrity_check"]["ok"])
        self.assertTrue(report["foreign_key_check"]["ok"])
        self.assertEqual(report["missing_tables"], [])
        self.assertGreaterEqual(report["table_counts"]["events"], 1)
        self.assertGreaterEqual(report["table_counts"]["claims"], 1)
        self.assertNotIn("events_fts_data", report["table_counts"])
        self.assertTrue(report["fts"]["consistent"])
        self.assertEqual(report["fts"]["events_count"],
                         report["fts"]["fts_count"])
        json.dumps(report)  # CLI-ready

    def test_missing_empty_and_garbage_do_not_raise(self):
        missing = integrity_report(self.root / "nope.db")
        self.assertFalse(missing["ok"])
        self.assertFalse(missing["exists"])
        self.assertTrue(missing["guidance"])

        empty = self.root / "empty.db"
        empty.write_bytes(b"")
        report = integrity_report(empty)
        self.assertFalse(report["ok"])
        self.assertEqual(report["schema_status"], "missing")

        garbage = self.root / "garbage.db"
        garbage.write_bytes(b"definitely not a database header......")
        report = integrity_report(garbage)
        self.assertFalse(report["ok"])
        self.assertIn("not a SQLite", report["error"])
        self.assertTrue(any("Restore" in g for g in report["guidance"]))

    def test_truncated_database_reported_corrupt(self):
        backup = self.root / "full.db"
        backup_db(self.db, backup)
        data = backup.read_bytes()
        truncated = self.root / "truncated.db"
        truncated.write_bytes(data[: len(data) // 3])
        report = integrity_report(truncated)
        self.assertFalse(report["ok"])
        with self.assertRaises(CorruptDatabaseError):
            open_checked(truncated, check="full")

    def test_fts_drift_detected(self):
        conn = sqlite3.connect(str(self.db))
        with conn:
            conn.execute("DELETE FROM events_fts WHERE event_id IN"
                         " (SELECT event_id FROM events LIMIT 1)")
            conn.execute("INSERT INTO events_fts(event_id, task_id, text)"
                         " VALUES ('evt_orphan', NULL, 'orphan text')")
        conn.close()
        report = integrity_report(self.db)
        self.assertFalse(report["ok"])
        self.assertEqual(report["fts"]["missing_fts_rows"], 1)
        self.assertEqual(report["fts"]["orphan_fts_rows"], 1)
        self.assertTrue(any("FTS" in g for g in report["guidance"]))
        # Report is read-only: drift is still there, nothing auto-repaired.
        self.assertEqual(integrity_report(self.db)["fts"]["orphan_fts_rows"], 1)

    def test_fts_sample_text_mismatch(self):
        conn = sqlite3.connect(str(self.db))
        with conn:
            conn.execute("UPDATE events_fts SET text='tampered text'")
        conn.close()
        report = integrity_report(self.db, fts_sample_limit=10)
        self.assertFalse(report["fts"]["consistent"])
        self.assertGreaterEqual(report["fts"]["sample_text_mismatches"], 1)

    def test_foreign_key_violation_detected(self):
        conn = sqlite3.connect(str(self.db))
        conn.execute("PRAGMA foreign_keys=OFF")
        with conn:
            conn.execute("CREATE TABLE parent_t (id INTEGER PRIMARY KEY)")
            conn.execute(
                "CREATE TABLE child_t (id INTEGER PRIMARY KEY,"
                " parent_id INTEGER REFERENCES parent_t(id))")
            conn.execute("INSERT INTO child_t VALUES (1, 999)")
        conn.close()
        report = integrity_report(self.db)
        self.assertFalse(report["ok"])
        self.assertFalse(report["foreign_key_check"]["ok"])
        self.assertEqual(report["foreign_key_check"]["violation_count"], 1)
        self.assertEqual(report["foreign_key_check"]["sample"][0]["table"],
                         "child_t")

    def test_older_and_newer_schema_status(self):
        older = self.root / "older.db"
        backup_db(self.db, older)
        conn = sqlite3.connect(str(older))
        conn.execute("PRAGMA user_version=2")
        conn.commit()
        conn.close()
        report = integrity_report(older)
        self.assertEqual(report["schema_status"], "older")
        self.assertTrue(report["ok"])  # structurally sound, migration pending
        self.assertTrue(any("Back up" in g for g in report["guidance"]))
        # Reporting must not migrate it.
        conn = sqlite3.connect(str(older))
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 2)
        conn.close()

        conn = sqlite3.connect(str(older))
        conn.execute(f"PRAGMA user_version={dbmod.SCHEMA_VERSION + 1}")
        conn.commit()
        conn.close()
        report = integrity_report(older)
        self.assertEqual(report["schema_status"], "newer")
        self.assertFalse(report["ok"])


class TestOpenCheckedAndFailOpen(MaintenanceTestCase):
    def test_open_checked_read_only_and_writable(self):
        conn = open_checked(self.db, read_only=True)
        try:
            self.assertGreaterEqual(
                conn.execute("SELECT COUNT(*) FROM events").fetchone()[0], 1)
            with self.assertRaises(sqlite3.Error):
                conn.execute("INSERT INTO settings(key, value) VALUES ('x','y')")
        finally:
            conn.close()
        conn = open_checked(self.db)
        try:
            with conn:
                conn.execute(
                    "INSERT INTO settings(key, value) VALUES ('probe','1')")
        finally:
            conn.close()

    def test_open_checked_corrupt_raises_typed_with_guidance(self):
        corrupt = self.root / "corrupt.db"
        corrupt.write_bytes(b"not sqlite, not sqlite, not sqlite....")
        with self.assertRaises(CorruptDatabaseError) as ctx:
            open_checked(corrupt)
        self.assertEqual(ctx.exception.path, str(corrupt))
        self.assertTrue(ctx.exception.guidance)
        payload = ctx.exception.to_dict()
        self.assertEqual(payload["error_type"], "CorruptDatabaseError")
        json.dumps(payload)

        with self.assertRaises(DatabaseNotFoundError):
            open_checked(self.root / "missing.db")
        empty = self.root / "empty.db"
        empty.write_bytes(b"")
        with self.assertRaises(InvalidLedgerDatabaseError):
            open_checked(empty)

    def test_try_open_checked_fails_open_for_hooks(self):
        corrupt = self.root / "corrupt.db"
        corrupt.write_bytes(b"garbage garbage garbage garbage.......")
        conn, error = try_open_checked(corrupt)
        self.assertIsNone(conn)
        self.assertEqual(error["error_type"], "CorruptDatabaseError")
        self.assertTrue(error["guidance"])

        conn, error = try_open_checked(self.db, read_only=True)
        self.assertIsNotNone(conn)
        self.assertIsNone(error)
        conn.close()

    def test_fail_open_call(self):
        result, error = fail_open_call(lambda: 42)
        self.assertEqual((result, error), (42, None))

        def boom():
            raise RuntimeError("guard exploded")

        result, error = fail_open_call(boom, default={})
        self.assertEqual(result, {})
        self.assertEqual(error["error_type"], "RuntimeError")


class TestPrivacyAndSecrets(MaintenanceTestCase):
    SECRETS = [
        "ghp_1234567890abcdefghij",
        "sk-1234567890abcdefghijklmnop",
        "AKIA1234567890ABCDEF",
        "dapi0123456789abcdef0123",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.signaturepart123",
        "postgres://user:sup3rs3cretpw@db.example.com/app",
        "MY_API_TOKEN=tokvalue123456",
        "Authorization: Bearer bearertokenvalue123",
        "Cookie: session=cookievalue123",
        "-----BEGIN RSA PRIVATE KEY-----",
    ]

    def _plant_secrets(self):
        for index, secret in enumerate(self.SECRETS):
            raw_insert_event(
                self.db, f"evt_secret_{index}", f"leaked {secret} here",
                NOW.isoformat(), task_id=self.task)
        conn = sqlite3.connect(str(self.db))
        with conn:
            conn.execute(
                "INSERT INTO claim_versions(claim_version_id, claim_id,"
                " version, statement, status, valid_from, created_at)"
                " SELECT 'cv_secret', claim_id, 99, ?, 'proposed', ?, ?"
                " FROM claims LIMIT 1",
                (f"claim mentions {self.SECRETS[0]}", NOW.isoformat(),
                 NOW.isoformat()))
        conn.close()

    def test_secret_audit_counts_only_never_values(self):
        self._plant_secrets()
        audit = secret_audit(self.db)
        self.assertFalse(audit["ok"])
        self.assertFalse(audit["values_included"])
        self.assertGreaterEqual(audit["fields_with_secrets"], len(self.SECRETS))
        self.assertGreaterEqual(
            audit["tables"]["events"]["rows_with_secrets"], len(self.SECRETS))
        self.assertGreaterEqual(
            audit["tables"]["claim_versions"]["rows_with_secrets"], 1)
        for category in ("github_token", "aws_access_key_id", "jwt",
                         "private_key", "connection_string_password"):
            self.assertIn(category, audit["category_hits"])
        serialized = json.dumps(audit)
        for secret in self.SECRETS:
            self.assertNotIn(secret, serialized)
            # Distinctive fragments must not leak either.
            self.assertNotIn(secret[4:16], serialized)

    def test_redacted_placeholders_are_not_findings(self):
        raw_insert_event(
            self.db, "evt_redacted",
            "MY_API_TOKEN=[REDACTED] Authorization: Bearer [REDACTED]"
            " Cookie: [REDACTED] api_key: [REDACTED]",
            NOW.isoformat(), task_id=self.task)
        audit = secret_audit(self.db)
        self.assertTrue(audit["ok"], audit)
        self.assertEqual(audit["fields_with_secrets"], 0)

    def test_mixed_redacted_and_real_secret_still_flagged(self):
        raw_insert_event(
            self.db, "evt_mixed",
            "Cookie: [REDACTED] but ghp_1234567890abcdefghij leaked",
            NOW.isoformat(), task_id=self.task)
        audit = secret_audit(self.db)
        self.assertFalse(audit["ok"])
        self.assertIn("github_token", audit["category_hits"])
        self.assertNotIn("ghp_1234567890abcdefghij", json.dumps(audit))

    def test_privacy_report_age_retention_and_no_values(self):
        self._plant_secrets()
        # Derive test time from actual now to avoid date-bomb failures
        test_now = datetime.now(timezone.utc)
        old = (test_now - timedelta(days=400)).isoformat()
        recent = (test_now - timedelta(days=2)).isoformat()
        future = (test_now + timedelta(days=3)).isoformat()
        raw_insert_event(self.db, "evt_old", "ancient event", old,
                         task_id=self.task)
        raw_insert_event(self.db, "evt_recent", "fresh event", recent,
                         task_id=self.task)
        raw_insert_event(self.db, "evt_future", "future event", future,
                         task_id=self.task)
        raw_insert_event(self.db, "evt_bad_ts", "bad timestamp", "not-a-date",
                         task_id=self.task)
        conn = sqlite3.connect(str(self.db))
        with conn:
            conn.execute("UPDATE tasks SET pinned=1 WHERE task_id=?",
                         (self.task,))
        conn.close()
        raw_insert_event(self.db, "evt_old_pinned", "old but pinned", old,
                         task_id=self.task)

        report = privacy_report(self.db, retention_days=90, now=test_now)
        self.assertFalse(report["ok"])  # secret findings
        events_age = report["age"]["events"]
        self.assertGreaterEqual(events_age["buckets"]["over_365d"], 2)
        self.assertGreaterEqual(events_age["buckets"]["0_7d"], 1)
        self.assertEqual(events_age["buckets"]["future"], 1)
        self.assertEqual(events_age["buckets"]["unknown"], 1)
        self.assertIsNotNone(events_age["oldest"])
        # Pinned task's old events are exempt from retention deletion.
        self.assertEqual(
            report["retention"]["events_eligible_for_deletion"], 0)
        self.assertGreaterEqual(
            report["retention"]["old_events_on_pinned_tasks_exempt"], 2)
        self.assertEqual(report["retention"]["pinned_tasks"], 1)
        serialized = json.dumps(report)
        for secret in self.SECRETS:
            self.assertNotIn(secret, serialized)

    def test_retention_report_preview_matches_core_eligibility(self):
        old = (NOW - timedelta(days=120)).isoformat()
        raw_insert_event(self.db, "evt_old1", "old one", old,
                         task_id=self.task)
        raw_insert_event(self.db, "evt_old2", "old two", old, task_id=None)
        before = integrity_report(self.db)["table_counts"]["events"]
        preview = retention_report(self.db, days=90, now=NOW)
        self.assertEqual(preview["events_eligible_for_deletion"], 2)
        # Preview deleted nothing.
        self.assertEqual(
            integrity_report(self.db)["table_counts"]["events"], before)
        with self.assertRaises(ValueError):
            retention_report(self.db, days=-1)

    def test_privacy_report_clean_database_ok(self):
        report = privacy_report(self.db, now=NOW)
        self.assertTrue(report["ok"], report["secret_audit"])
        self.assertEqual(report["secret_audit"]["fields_with_secrets"], 0)
        json.dumps(report)

    def test_privacy_and_audit_raise_typed_on_corrupt(self):
        corrupt = self.root / "corrupt.db"
        corrupt.write_bytes(b"junk junk junk junk junk junk junk....")
        with self.assertRaises(CorruptDatabaseError):
            secret_audit(corrupt)
        with self.assertRaises(CorruptDatabaseError):
            privacy_report(corrupt)


class TestExport(MaintenanceTestCase):
    def test_export_redacts_and_counts(self):
        secret = "ghp_1234567890abcdefghij"
        raw_insert_event(self.db, "evt_leak", f"token {secret} leaked",
                         NOW.isoformat(), task_id=self.task)
        dest = self.root / "export.json"
        result = export_ledger(self.db, dest, now=NOW)
        self.assertTrue(result["ok"])
        self.assertTrue(result["redacted"])
        payload = json.loads(dest.read_text(encoding="utf-8"))
        self.assertTrue(payload["redacted"])
        self.assertEqual(payload["schema_version"], dbmod.SCHEMA_VERSION)
        self.assertIn("events", payload["tables"])
        self.assertNotIn("events_fts", payload["tables"])
        self.assertEqual(result["table_counts"]["events"],
                         len(payload["tables"]["events"]))
        self.assertNotIn(secret, dest.read_text(encoding="utf-8"))
        if payload["tables"].get("overrides"):
            for row in payload["tables"]["overrides"]:
                self.assertNotIn("token_hash", row)
        self.assert_no_temp_files()

    def test_export_refuses_overwrite_and_auto_names(self):
        dest = self.root / "export.json"
        dest.write_text("sentinel", encoding="utf-8")
        with self.assertRaises(DestinationExistsError):
            export_ledger(self.db, dest)
        self.assertEqual(dest.read_text(encoding="utf-8"), "sentinel")
        auto = export_ledger(self.db, now=NOW)
        self.assertIn("ledger-export-20261220T120000Z.json",
                      auto["export_path"])
        forced = export_ledger(self.db, dest, force=True)
        self.assertTrue(forced["overwritten"])


class TestMigrationSafety(MaintenanceTestCase):
    def _downgrade_to_v2(self, path: Path) -> None:
        conn = sqlite3.connect(str(path))
        conn.execute("PRAGMA user_version=2")
        conn.commit()
        conn.close()

    def test_snapshot_compare_and_migration_preserves_rows(self):
        self._downgrade_to_v2(self.db)
        safety = migration_safety_report(self.db)
        self.assertTrue(safety["migration_pending"])
        self.assertTrue(safety["backup_recommended"])
        self.assertEqual(safety["schema_status"], "older")
        self.assertTrue(any("backup" in step.lower()
                            for step in safety["steps"]))

        backup = backup_db(self.db, self.root / "pre-migration.db", now=NOW)
        self.assertTrue(any("older" in w for w in backup["warnings"]))
        before = database_snapshot(self.db)
        self.assertEqual(before["schema_version"], 2)

        conn = dbmod.connect(self.db)  # normal open runs the migration
        conn.close()
        after = database_snapshot(self.db)
        self.assertEqual(after["schema_version"], dbmod.SCHEMA_VERSION)
        comparison = compare_snapshots(before, after)
        self.assertTrue(comparison["ok"], comparison)
        self.assertEqual(comparison["problems"], [])
        self.assertTrue(integrity_report(self.db)["ok"])
        # Pre-migration backup still restores the v2 database.
        restored = self.root / "v2-restored.db"
        out = restore_db(backup["backup_path"], restored)
        self.assertEqual(out["schema_version"], 2)
        self.assertTrue(any("older" in w for w in out["warnings"]))

    def test_compare_snapshots_flags_row_loss(self):
        before = {"schema_version": 2,
                  "table_counts": {"events": 10, "claims": 3}}
        after = {"schema_version": 3,
                 "table_counts": {"events": 9, "settings": 1}}
        comparison = compare_snapshots(before, after)
        self.assertFalse(comparison["ok"])
        self.assertTrue(any("events" in p for p in comparison["problems"]))
        self.assertTrue(any("claims" in p for p in comparison["problems"]))
        self.assertEqual(comparison["added_tables"], ["settings"])
        self.assertEqual(comparison["removed_tables"], ["claims"])
        self.assertEqual(comparison["table_count_deltas"]["events"], -1)

    def test_migration_safety_report_current_and_corrupt(self):
        current = migration_safety_report(self.db)
        self.assertTrue(current["ok"])
        self.assertFalse(current["migration_pending"])
        self.assertFalse(current["backup_recommended"])

        corrupt = self.root / "corrupt.db"
        corrupt.write_bytes(b"broken broken broken broken broken....")
        report = migration_safety_report(corrupt)
        self.assertFalse(report["ok"])
        self.assertTrue(report["backup_recommended"])
        self.assertTrue(report["steps"])


if __name__ == "__main__":
    unittest.main()
