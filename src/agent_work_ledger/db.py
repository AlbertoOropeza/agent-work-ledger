"""SQLite schema and migration framework.

Schema version is tracked with PRAGMA user_version plus a schema_migrations
table. Migrations are additive and preserve existing data; a failed migration
rolls back its transaction.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_VERSION = 4

_SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY,
    display_name TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY,
    user_id TEXT,
    title TEXT,
    objective TEXT,
    status TEXT NOT NULL DEFAULT 'active',   -- provisional|active|blocked|done|archived
    repo_path TEXT,
    branch TEXT,
    next_action TEXT,
    pinned INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    user_id TEXT,
    parent_session_id TEXT,
    root_session_id TEXT,
    task_id TEXT,
    actor_type TEXT,          -- main|subagent|scheduled|external
    agent_actor_id TEXT,      -- haiku|opus|sonnet|human|system
    started_at TEXT,
    ended_at TEXT
);
CREATE TABLE IF NOT EXISTS events (
    event_id TEXT PRIMARY KEY,
    task_id TEXT,
    user_id TEXT,
    session_id TEXT,
    root_session_id TEXT,
    agent_actor_id TEXT,
    event_type TEXT NOT NULL,
    text TEXT NOT NULL DEFAULT '',
    payload_json TEXT,
    created_at TEXT NOT NULL,
    ingest_seq INTEGER,
    source_event_id TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_events_ingest_seq
    ON events(ingest_seq) WHERE ingest_seq IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_events_source_event_id
    ON events(source_event_id) WHERE source_event_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_events_task ON events(task_id, created_at);
CREATE INDEX IF NOT EXISTS idx_events_type ON events(event_type, created_at);
CREATE VIRTUAL TABLE IF NOT EXISTS events_fts USING fts5(
    event_id UNINDEXED, task_id UNINDEXED, text
);
CREATE TABLE IF NOT EXISTS claims (
    claim_id TEXT PRIMARY KEY,
    task_id TEXT,
    current_version_id TEXT,
    origin_type TEXT,          -- config|mcp|cli|marker
    config_source_id TEXT,
    config_claim_id TEXT,
    config_link_active INTEGER,
    config_removed_at TEXT,
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_claims_config
    ON claims(config_source_id, config_claim_id)
    WHERE config_source_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS claim_versions (
    claim_version_id TEXT PRIMARY KEY,
    claim_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    statement TEXT NOT NULL,
    status TEXT NOT NULL,      -- proposed|testing|supported|rejected|blocked|
                               -- needs_interpretation|stale|superseded
    confirmation_scope TEXT NOT NULL DEFAULT 'none',
    evidence_level TEXT NOT NULL DEFAULT 'model_assertion',
    evidence_identity_json TEXT,
    evidence_event_ids_json TEXT,
    evidence_experiment_id TEXT,
    staleness_policy TEXT NOT NULL DEFAULT 'manual',
    valid_from TEXT NOT NULL,
    valid_to TEXT,
    superseded_by_version_id TEXT,
    transition_reason TEXT,
    created_by_user_id TEXT,
    created_by_agent_actor_id TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(claim_id, version)
);
CREATE TABLE IF NOT EXISTS claim_tests (
    claim_test_id TEXT PRIMARY KEY,
    claim_id TEXT NOT NULL,
    experiment_matcher TEXT,
    matcher_type TEXT,
    matcher_json TEXT,
    relationship TEXT,         -- supports_if_passes|refutes_if_fails|
                               -- supports_if_fails|refutes_if_passes|informational
    required_scope TEXT,
    experiment_id TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS experiments (
    experiment_id TEXT PRIMARY KEY,
    task_id TEXT,
    user_id TEXT,
    session_id TEXT,
    root_session_id TEXT,
    agent_actor_id TEXT,
    prior_experiment_id TEXT,
    command TEXT,
    identity_hash TEXT,
    identity_json TEXT,
    identity_confidence TEXT,  -- exact|probable|unknown
    status TEXT NOT NULL DEFAULT 'in_flight',
    completion_source TEXT,    -- process_exit|remote_state|wrapper_report|manual
    cost_class TEXT NOT NULL DEFAULT 'medium',
    started_at TEXT,
    heartbeat_at TEXT,
    expires_at TEXT,
    completed_at TEXT,
    exit_code INTEGER,
    outcome_class TEXT,
    cancelled_reason TEXT,
    remote_system TEXT,
    remote_run_id TEXT,
    remote_run_metadata_json TEXT,
    remote_context_json TEXT,
    remote_state TEXT,         -- submitted|running|succeeded|failed|cancelled|unknown
    remote_state_checked_at TEXT,
    last_successful_remote_check_at TEXT,
    run_id_extraction_failed INTEGER NOT NULL DEFAULT 0,
    poller_error TEXT,
    consecutive_poller_failures INTEGER NOT NULL DEFAULT 0,
    next_poll_at TEXT,
    abandoned_reason TEXT,
    superseded_by_experiment_id TEXT,
    reconciled_from_experiment_id TEXT,
    downgrade_reason TEXT,
    downgrade_paths_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_experiments_identity
    ON experiments(identity_hash, status);
CREATE INDEX IF NOT EXISTS idx_experiments_task
    ON experiments(task_id, started_at);
CREATE TABLE IF NOT EXISTS session_pending_experiment (
    pending_id TEXT PRIMARY KEY,
    experiment_id TEXT,
    task_id TEXT,
    user_id TEXT,
    session_id TEXT,
    root_session_id TEXT,
    identity_hash TEXT,
    repository_context TEXT,
    created_at TEXT NOT NULL,
    expires_at TEXT,
    claimed_at TEXT,
    claimed_by TEXT
);
CREATE TABLE IF NOT EXISTS correction_candidates (
    candidate_id TEXT PRIMARY KEY,
    task_id TEXT,
    user_id TEXT,
    session_id TEXT,
    text TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'candidate',  -- candidate|confirmed|dismissed
    source_event_id TEXT,
    created_at TEXT NOT NULL,
    resolved_at TEXT,
    resolved_by TEXT
);
CREATE TABLE IF NOT EXISTS overrides (
    override_id TEXT PRIMARY KEY,
    task_id TEXT,
    user_id TEXT,
    agent_actor_id TEXT,
    root_session_id TEXT,
    prior_experiment_id TEXT,
    identity_hash TEXT,
    reason TEXT,
    token_hash TEXT,
    created_at TEXT NOT NULL,
    expires_at TEXT,
    used_at TEXT
);
"""


def connect(path: str | Path) -> sqlite3.Connection:
    path = Path(path)
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=1.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=250")
    try:
        conn.execute("PRAGMA journal_mode=WAL")
    except sqlite3.DatabaseError:
        pass  # locked DB: reads/fail-open still possible
    conn.execute("PRAGMA foreign_keys=ON")
    migrate(conn)
    return conn


def _table_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]


def _apply_v4(conn: sqlite3.Connection) -> None:
    """v4: event idempotency + in_flight uniqueness.

    Backfills ingest_seq in insertion (rowid) order, abandons duplicate
    in_flight reservations (keeping the earliest per identity/task/session,
    NULLs coalesced) so the partial unique index can be created, then
    creates the idempotency indexes. Idempotent itself.
    """
    cols = _table_columns(conn, "events")
    if cols and "ingest_seq" in cols:
        conn.execute(
            "UPDATE events SET ingest_seq=rowid WHERE ingest_seq IS NULL")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_events_ingest_seq"
            " ON events(ingest_seq) WHERE ingest_seq IS NOT NULL")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_events_source_event_id"
            " ON events(source_event_id) WHERE source_event_id IS NOT NULL")
    exp_cols = _table_columns(conn, "experiments")
    if {"status", "identity_hash", "task_id", "session_id"} <= set(exp_cols):
        conn.execute(
            "UPDATE experiments SET status='abandoned',"
            " abandoned_reason='duplicate in_flight reservation (v4 migration)'"
            " WHERE status='in_flight' AND rowid NOT IN ("
            "  SELECT MIN(rowid) FROM experiments"
            "  WHERE status='in_flight'"
            "  GROUP BY identity_hash, COALESCE(task_id,''),"
            "           COALESCE(session_id,''))")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_experiments_inflight_unique"
            " ON experiments(identity_hash, COALESCE(task_id,''),"
            "                COALESCE(session_id,''))"
            " WHERE status='in_flight'")


def migrate(conn: sqlite3.Connection) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version >= SCHEMA_VERSION:
        return
    if version in (1, 2, 3):
        additions = {
            "overrides": [("token_hash", "TEXT")],
            "claim_versions": [("evidence_event_ids_json", "TEXT"),
                               ("evidence_experiment_id", "TEXT")],
            "claim_tests": [("matcher_type", "TEXT"),
                            ("matcher_json", "TEXT")],
            "experiments": [("remote_context_json", "TEXT")],
        }
        with conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations"
                " (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS users (user_id TEXT PRIMARY KEY,"
                " display_name TEXT, created_at TEXT NOT NULL)")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS settings"
                " (key TEXT PRIMARY KEY, value TEXT)")
            additions.setdefault("events", []).extend(
                [("ingest_seq", "INTEGER"), ("source_event_id", "TEXT")])
            for table, columns in additions.items():
                existing = _table_columns(conn, table)
                for name, kind in columns:
                    if existing and name not in existing:
                        conn.execute(
                            f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
            _apply_v4(conn)
            conn.execute(
                "INSERT OR IGNORE INTO schema_migrations(version, applied_at)"
                " VALUES (?, datetime('now'))", (SCHEMA_VERSION,))
            conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        return
    with conn:
        # v0 legacy handling: an old events(id, text) table is preserved and
        # its rows copied into the v1 events table.
        legacy_rows: list[tuple] = []
        cols = _table_columns(conn, "events")
        if cols and "event_id" not in cols:
            legacy_rows = conn.execute(
                "SELECT * FROM events").fetchall()
            conn.execute("ALTER TABLE events RENAME TO legacy_events_v0")
        conn.executescript(_SCHEMA_V1)
        for row in legacy_rows:
            values = dict(row)
            text = str(values.get("text") or values.get("body") or "")
            event_id = f"evt_legacy_{values.get('id', len(text))}"
            conn.execute(
                "INSERT OR IGNORE INTO events(event_id, event_type, text, created_at)"
                " VALUES (?, 'legacy', ?, datetime('now'))",
                (event_id, text))
            conn.execute(
                "INSERT INTO events_fts(event_id, task_id, text) VALUES (?, NULL, ?)",
                (event_id, text))
        _apply_v4(conn)
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations(version, applied_at)"
            " VALUES (?, datetime('now'))", (SCHEMA_VERSION,))
        conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
