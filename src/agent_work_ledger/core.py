"""Ledger core: capture, claims, experiments, guard decisions, search."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import secrets
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import db as dbmod
from .classifier import classify
from .normalization import normalize_command, normalize_statement, statements_equivalent
from .redaction import redact
from .remote import (detect_async_submit, parse_adf_create_run,
                     parse_databricks_submit)

DEFAULT_USER = "user_local"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def default_db_path() -> Path:
    env = os.environ.get("AGENT_WORK_LEDGER_DB") or os.environ.get("LEDGER_DB")
    if env:
        return Path(env)
    return Path.cwd() / ".agent-work-ledger" / "ledger.db"


class Ledger:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else default_db_path()
        self.conn: sqlite3.Connection = dbmod.connect(self.path)
        self._norm_cache: dict[tuple[str, str], tuple[float, object]] = {}
        self.ensure_user(DEFAULT_USER)

    def close(self) -> None:
        self.conn.close()

    # -- settings / kill switch -------------------------------------------
    def get_setting(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute(
            "SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO settings(key, value) VALUES (?,?)"
                " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value))

    @property
    def kill_switch_on(self) -> bool:
        return self.get_setting("kill_switch", "off") == "on"

    def set_kill_switch(self, on: bool, task_id: str | None = None) -> None:
        self.set_setting("kill_switch", "on" if on else "off")
        self.add_event("kill_switch_on" if on else "kill_switch_off",
                       f"Kill switch {'activated' if on else 'deactivated'}",
                       task_id=task_id)

    @property
    def observe_only(self) -> bool:
        return self.get_setting("observe_only", "on") == "on"

    # -- users / sessions / tasks -----------------------------------------
    def ensure_user(self, user_id: str, display_name: str | None = None) -> str:
        row = self.conn.execute(
            "SELECT 1 FROM users WHERE user_id=?", (user_id,)).fetchone()
        if row:
            return user_id
        with self.conn:
            self.conn.execute(
                "INSERT OR IGNORE INTO users(user_id, display_name, created_at)"
                " VALUES (?,?,?)", (user_id, display_name or user_id, now_iso()))
        return user_id

    def ensure_session(self, session_id: str, user_id: str = DEFAULT_USER,
                       parent_session_id: str | None = None,
                       root_session_id: str | None = None,
                       task_id: str | None = None,
                       actor_type: str = "main",
                       agent_actor_id: str = "system") -> str:
        root = root_session_id
        if not root and parent_session_id:
            row = self.conn.execute(
                "SELECT root_session_id FROM sessions WHERE session_id=?",
                (parent_session_id,)).fetchone()
            root = row[0] if row and row[0] else parent_session_id
        root = root or session_id
        with self.conn:
            self.conn.execute(
                "INSERT OR IGNORE INTO sessions(session_id, user_id,"
                " parent_session_id, root_session_id, task_id, actor_type,"
                " agent_actor_id, started_at) VALUES (?,?,?,?,?,?,?,?)",
                (session_id, user_id, parent_session_id, root, task_id,
                 actor_type, agent_actor_id, now_iso()))
        return session_id

    def create_task(self, title: str, objective: str | None = None,
                    user_id: str = DEFAULT_USER, status: str = "active",
                    repo_path: str | None = None, branch: str | None = None,
                    next_action: str | None = None) -> str:
        task_id = new_id("task")
        ts = now_iso()
        with self.conn:
            self.conn.execute(
                "INSERT INTO tasks(task_id, user_id, title, objective, status,"
                " repo_path, branch, next_action, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (task_id, user_id, redact(title), redact(objective or ""),
                 status, repo_path, branch, redact(next_action or ""), ts, ts))
        return task_id

    def get_task(self, task_id: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
        return dict(row) if row else None

    def list_tasks(self, limit: int = 50) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM tasks ORDER BY updated_at DESC LIMIT ?",
            (limit,)).fetchall()
        return [dict(r) for r in rows]

    def resolve_task(self, task_id: str | None = None,
                     cwd: str | None = None) -> str:
        if task_id and self.get_task(task_id):
            return task_id
        env_task = os.environ.get("LEDGER_TASK_ID")
        if env_task and self.get_task(env_task):
            return env_task
        if cwd:
            row = self.conn.execute(
                "SELECT task_id FROM tasks WHERE repo_path=? AND status='active'"
                " ORDER BY updated_at DESC LIMIT 1", (cwd,)).fetchone()
            if row:
                return row[0]
        row = self.conn.execute(
            "SELECT task_id FROM tasks WHERE status='active'"
            " ORDER BY updated_at DESC LIMIT 1").fetchone()
        if row:
            return row[0]
        return self.create_task("Default task", status="provisional",
                                repo_path=cwd)

    def resolve_task_info(self, task_id: str | None = None,
                          cwd: str | None = None) -> dict:
        if task_id and self.get_task(task_id):
            return {"task_id": task_id, "ambiguous": False, "candidates": [task_id]}
        env_task = os.environ.get("LEDGER_TASK_ID")
        if env_task and self.get_task(env_task):
            return {"task_id": env_task, "ambiguous": False, "candidates": [env_task]}
        candidates: list[str] = []
        if cwd:
            candidates = [r[0] for r in self.conn.execute(
                "SELECT task_id FROM tasks WHERE repo_path=? AND status='active'"
                " ORDER BY updated_at DESC", (cwd,))]
        if not candidates:
            candidates = [r[0] for r in self.conn.execute(
                "SELECT task_id FROM tasks WHERE status='active'"
                " ORDER BY updated_at DESC")]
        if candidates:
            return {"task_id": candidates[0], "ambiguous": len(candidates) > 1,
                    "candidates": candidates}
        provisional = self.create_task("Default task", status="provisional",
                                       repo_path=cwd)
        return {"task_id": provisional, "ambiguous": False,
                "candidates": [provisional], "provisional": True}

    def archive_stale_provisional_tasks(self, days: int = 14) -> int:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        with self.conn:
            cur = self.conn.execute(
                "UPDATE tasks SET status='archived', updated_at=?"
                " WHERE status='provisional' AND pinned=0 AND updated_at<?",
                (now_iso(), cutoff))
        return cur.rowcount

    def promote_task(self, task_id: str, title: str | None = None) -> dict:
        with self.conn:
            if title:
                self.conn.execute(
                    "UPDATE tasks SET status='active', title=?, updated_at=?"
                    " WHERE task_id=?", (redact(title), now_iso(), task_id))
            else:
                self.conn.execute(
                    "UPDATE tasks SET status='active', updated_at=? WHERE task_id=?",
                    (now_iso(), task_id))
        return self.get_task(task_id)

    def retention_run(self, days: int = 90) -> dict:
        """Archive-by-deletion of old events for unpinned tasks.

        Claims/experiments (the proof) are retained; raw events older than the
        window are removed from events+FTS. Pinned tasks are exempt.
        """
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        with self.conn:
            ids = [r[0] for r in self.conn.execute(
                "SELECT e.event_id FROM events e LEFT JOIN tasks t"
                " ON t.task_id=e.task_id WHERE e.created_at<?"
                " AND COALESCE(t.pinned,0)=0", (cutoff,))]
            for eid in ids:
                self.conn.execute("DELETE FROM events_fts WHERE event_id=?", (eid,))
                self.conn.execute("DELETE FROM events WHERE event_id=?", (eid,))
        archived = self.archive_stale_provisional_tasks()
        return {"events_removed": len(ids), "provisional_archived": archived,
                "cutoff": cutoff}

    def set_next_action(self, task_id: str, text: str) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE tasks SET next_action=?, updated_at=? WHERE task_id=?",
                (redact(text), now_iso(), task_id))

    def delete_task(self, task_id: str) -> dict:
        counts = {}
        with self.conn:
            event_ids = [r[0] for r in self.conn.execute(
                "SELECT event_id FROM events WHERE task_id=?", (task_id,))]
            for eid in event_ids:
                self.conn.execute("DELETE FROM events_fts WHERE event_id=?", (eid,))
            for table in ("events", "experiments", "correction_candidates",
                          "session_pending_experiment", "overrides"):
                cur = self.conn.execute(
                    f"DELETE FROM {table} WHERE task_id=?", (task_id,))
                counts[table] = cur.rowcount
            claim_ids = [r[0] for r in self.conn.execute(
                "SELECT claim_id FROM claims WHERE task_id=?", (task_id,))]
            for cid in claim_ids:
                self.conn.execute("DELETE FROM claim_tests WHERE claim_id=?", (cid,))
                self.conn.execute("DELETE FROM claim_versions WHERE claim_id=?", (cid,))
            cur = self.conn.execute("DELETE FROM claims WHERE task_id=?", (task_id,))
            counts["claims"] = cur.rowcount
            cur = self.conn.execute("DELETE FROM tasks WHERE task_id=?", (task_id,))
            counts["tasks"] = cur.rowcount
        # Audit without retaining deleted content.
        self.add_event("task_deleted", f"Task {task_id} deleted", task_id=None)
        return counts

    # -- events ------------------------------------------------------------
    def add_event(self, event_type: str, text: str, task_id: str | None = None,
                  user_id: str = DEFAULT_USER, session_id: str | None = None,
                  root_session_id: str | None = None,
                  agent_actor_id: str = "system",
                  payload: dict | None = None) -> str:
        event_id = new_id("evt")
        clean = redact(str(text))[:20000]
        payload_json = redact(json.dumps(payload, default=str))[:20000] if payload else None
        with self.conn:
            self.conn.execute(
                "INSERT INTO events(event_id, task_id, user_id, session_id,"
                " root_session_id, agent_actor_id, event_type, text,"
                " payload_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (event_id, task_id, user_id, session_id, root_session_id,
                 agent_actor_id, event_type, clean, payload_json, now_iso()))
            self.conn.execute(
                "INSERT INTO events_fts(event_id, task_id, text) VALUES (?,?,?)",
                (event_id, task_id, clean))
            if task_id:
                self.conn.execute(
                    "UPDATE tasks SET updated_at=? WHERE task_id=?",
                    (now_iso(), task_id))
        return event_id

    def recent_events(self, task_id: str | None = None, limit: int = 20,
                      event_types: list[str] | None = None) -> list[dict]:
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = 20
        limit = max(1, min(limit, 100))
        query = "SELECT * FROM events WHERE 1=1"
        params: list = []
        if task_id:
            query += " AND task_id=?"; params.append(task_id)
        if event_types:
            query += f" AND event_type IN ({','.join('?' * len(event_types))})"
            params.extend(event_types)
        query += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
        params.append(limit)
        return [dict(r) for r in self.conn.execute(query, params)]

    def search(self, query: str, limit: int = 20) -> list[dict]:
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = 20
        limit = max(1, min(limit, 50))
        terms = re.findall(r"[\w][\w.-]*", query or "", re.UNICODE)
        if not terms:
            return []
        fts_query = " AND ".join('"' + t.replace('"', '""') + '"' for t in terms)
        try:
            rows = self.conn.execute(
                "SELECT e.event_id, e.task_id, e.event_type, e.text, e.created_at,"
                " bm25(events_fts) AS rank"
                " FROM events_fts JOIN events e ON e.event_id = events_fts.event_id"
                " WHERE events_fts MATCH ? ORDER BY rank LIMIT ?",
                (fts_query, limit)).fetchall()
        except sqlite3.OperationalError:
            return []
        results = []
        for row in rows:
            item = dict(row)
            item["excerpt"] = redact(item.pop("text"))[:300]
            results.append(item)
        # Claims are searchable too (README quick-start searches a claim).
        if len(results) < limit:
            like = "%" + "%".join(terms) + "%"
            for row in self.conn.execute(
                    "SELECT c.claim_id, c.task_id, v.statement, v.status,"
                    " c.created_at FROM claims c JOIN claim_versions v"
                    " ON v.claim_version_id=c.current_version_id"
                    " WHERE v.statement LIKE ? ORDER BY c.created_at DESC LIMIT ?",
                    (like, limit - len(results))):
                results.append({
                    "event_id": row[0], "task_id": row[1],
                    "event_type": "claim", "created_at": row[4],
                    "rank": None, "excerpt": redact(row[2])[:300],
                    "status": row[3]})
        return results

    # -- claims ------------------------------------------------------------
    def create_claim(self, statement: str, task_id: str | None = None,
                     origin_type: str = "cli", status: str = "proposed",
                     confirmation_scope: str = "none",
                     evidence_level: str = "user_assertion",
                     staleness_policy: str = "manual",
                     user_id: str | None = DEFAULT_USER,
                     agent_actor_id: str = "human",
                     config_source_id: str | None = None,
                     config_claim_id: str | None = None) -> str:
        claim_id = new_id("claim")
        version_id = new_id("cv")
        ts = now_iso()
        with self.conn:
            self.conn.execute(
                "INSERT INTO claims(claim_id, task_id, current_version_id,"
                " origin_type, config_source_id, config_claim_id,"
                " config_link_active, created_at) VALUES (?,?,?,?,?,?,?,?)",
                (claim_id, task_id, version_id, origin_type, config_source_id,
                 config_claim_id, 1 if origin_type == "config" else None, ts))
            self.conn.execute(
                "INSERT INTO claim_versions(claim_version_id, claim_id, version,"
                " statement, status, confirmation_scope, evidence_level,"
                " staleness_policy, valid_from, created_by_user_id,"
                " created_by_agent_actor_id, created_at)"
                " VALUES (?,?,1,?,?,?,?,?,?,?,?,?)",
                (version_id, claim_id, redact(statement), status,
                 confirmation_scope, evidence_level, staleness_policy, ts,
                 user_id, agent_actor_id, ts))
        return claim_id

    def get_claim(self, claim_id: str) -> dict | None:
        row = self.conn.execute(
            "SELECT c.*, v.statement, v.status, v.confirmation_scope,"
            " v.evidence_level, v.staleness_policy, v.version"
            " FROM claims c JOIN claim_versions v"
            " ON v.claim_version_id = c.current_version_id"
            " WHERE c.claim_id=?", (claim_id,)).fetchone()
        return dict(row) if row else None

    def list_claims(self, task_id: str | None = None,
                    status: str | None = None, limit: int = 100) -> list[dict]:
        query = ("SELECT c.claim_id, c.task_id, c.origin_type, v.statement,"
                 " v.status, v.confirmation_scope, v.evidence_level,"
                 " v.staleness_policy, v.version FROM claims c"
                 " JOIN claim_versions v ON v.claim_version_id=c.current_version_id"
                 " WHERE 1=1")
        params: list = []
        if task_id:
            query += " AND c.task_id=?"; params.append(task_id)
        if status:
            query += " AND v.status=?"; params.append(status)
        query += " ORDER BY c.created_at LIMIT ?"
        params.append(max(1, min(limit, 200)))
        return [dict(r) for r in self.conn.execute(query, params)]

    def _new_claim_version(self, claim_id: str, *, statement=None, status=None,
                           evidence_level=None, confirmation_scope=None,
                           staleness_policy=None, reason=None,
                           user_id=None, agent_actor_id="system") -> str:
        current = self.get_claim(claim_id)
        if not current:
            raise KeyError(f"unknown claim {claim_id}")
        version_id = new_id("cv")
        ts = now_iso()
        with self.conn:
            self.conn.execute(
                "UPDATE claim_versions SET valid_to=?, superseded_by_version_id=?"
                " WHERE claim_version_id=?",
                (ts, version_id, current["current_version_id"]))
            self.conn.execute(
                "INSERT INTO claim_versions(claim_version_id, claim_id, version,"
                " statement, status, confirmation_scope, evidence_level,"
                " staleness_policy, valid_from, transition_reason,"
                " created_by_user_id, created_by_agent_actor_id, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (version_id, claim_id, current["version"] + 1,
                 redact(statement if statement is not None else current["statement"]),
                 status or current["status"],
                 confirmation_scope or current["confirmation_scope"],
                 evidence_level or current["evidence_level"],
                 staleness_policy or current["staleness_policy"],
                 ts, reason, user_id, agent_actor_id, ts))
            self.conn.execute(
                "UPDATE claims SET current_version_id=? WHERE claim_id=?",
                (version_id, claim_id))
        return version_id

    def confirm_claim(self, claim_id: str, user_id: str = DEFAULT_USER) -> dict:
        """Promotion to user_assertion. CLI layer enforces TTY authorization."""
        claim = self.get_claim(claim_id)
        if not claim:
            raise KeyError(f"unknown claim {claim_id}")
        if claim["evidence_level"] == "user_assertion":
            return claim  # idempotent replay: no spurious version
        try:
            self._new_claim_version(
                claim_id, evidence_level="user_assertion",
                reason="user confirmation via interactive CLI",
                user_id=user_id, agent_actor_id="human")
        except Exception:
            # Concurrent confirm race: another process created the
            # version first. Idempotent if now user_assertion.
            self.conn.rollback()
            current = self.get_claim(claim_id)
            if current and current["evidence_level"] == "user_assertion":
                return current
            raise
        self.add_event("claim_confirmed",
                       f"Claim {claim_id} confirmed by user: {claim['statement']}",
                       task_id=claim["task_id"], user_id=user_id,
                       agent_actor_id="human")
        return self.get_claim(claim_id)

    def confirmation_code(self, claim_id: str) -> str:
        return hashlib.sha256(claim_id.encode()).hexdigest()[:6]

    def request_confirmation(self, claim_id: str) -> dict:
        claim = self.get_claim(claim_id)
        if not claim:
            raise KeyError(f"unknown claim {claim_id}")
        return {
            "claim_id": claim_id,
            "statement": claim["statement"],
            "status": claim["status"],
            "evidence_level": claim["evidence_level"],
            "command": f"ledger confirm-claim {claim_id}",
            "note": "Confirmation is CLI-only and requires an interactive TTY. "
                    "This request does not confirm anything.",
        }

    def link_claim_test(self, claim_id: str, experiment_matcher: str,
                        relationship: str = "refutes_if_fails",
                        required_scope: str | None = None,
                        experiment_id: str | None = None) -> str:
        if not self.get_claim(claim_id):
            raise KeyError(f"unknown claim {claim_id}")
        link_id = new_id("ct")
        with self.conn:
            self.conn.execute(
                "INSERT INTO claim_tests(claim_test_id, claim_id,"
                " experiment_matcher, relationship, required_scope,"
                " experiment_id, created_at) VALUES (?,?,?,?,?,?,?)",
                (link_id, claim_id, experiment_matcher, relationship,
                 required_scope, experiment_id, now_iso()))
        return link_id

    def sync_config_claim(self, config_source_id: str, config_claim_id: str,
                          statement: str, task_id: str | None = None,
                          confirmation_scope: str = "none") -> tuple[str, bool]:
        """Create/update a config claim. Cosmetic reformatting: no new version."""
        row = self.conn.execute(
            "SELECT claim_id FROM claims WHERE config_source_id=?"
            " AND config_claim_id=?", (config_source_id, config_claim_id)).fetchone()
        if not row:
            claim_id = self.create_claim(
                statement, task_id=task_id, origin_type="config",
                confirmation_scope=confirmation_scope,
                evidence_level="user_assertion",
                staleness_policy="identity_tracked",
                user_id=None, agent_actor_id="system",
                config_source_id=config_source_id,
                config_claim_id=config_claim_id)
            return claim_id, True
        claim_id = row[0]
        current = self.get_claim(claim_id)
        with self.conn:
            self.conn.execute(
                "UPDATE claims SET config_link_active=1, config_removed_at=NULL"
                " WHERE claim_id=?", (claim_id,))
        if statements_equivalent(current["statement"], statement):
            return claim_id, False
        self._new_claim_version(claim_id, statement=statement,
                                reason="config statement changed",
                                agent_actor_id="system")
        return claim_id, True

    def sync_config_claims(self, config: dict, task_id: str | None = None,
                           config_source_id: str = ".ledger.yaml") -> list[dict]:
        results = []
        seen = set()
        for entry in config.get("claim_tests", []):
            config_claim_id = entry.get("id")
            if not config_claim_id or not entry.get("statement"):
                continue
            seen.add(config_claim_id)
            claim_id, changed = self.sync_config_claim(
                config_source_id, config_claim_id, entry["statement"],
                task_id=task_id,
                confirmation_scope=entry.get("confirmation_scope", "none"))
            matcher = entry.get("experiment_matcher")
            if matcher:
                exists = self.conn.execute(
                    "SELECT 1 FROM claim_tests WHERE claim_id=?"
                    " AND experiment_matcher=?", (claim_id, matcher)).fetchone()
                if not exists:
                    self.link_claim_test(
                        claim_id, matcher,
                        entry.get("relationship", "refutes_if_fails"),
                        entry.get("required_scope"))
            results.append({"claim_id": claim_id,
                            "config_claim_id": config_claim_id,
                            "changed": changed})
        # Removed declarations: mark inactive, preserve history.
        rows = self.conn.execute(
            "SELECT claim_id, config_claim_id FROM claims"
            " WHERE config_source_id=? AND config_link_active=1",
            (config_source_id,)).fetchall()
        for claim_id, config_claim_id in rows:
            if config_claim_id not in seen:
                with self.conn:
                    self.conn.execute(
                        "UPDATE claims SET config_link_active=0,"
                        " config_removed_at=? WHERE claim_id=?",
                        (now_iso(), claim_id))
        return results

    def _transition_claim_in_place(self, claim_id: str, status: str) -> None:
        claim = self.get_claim(claim_id)
        if claim:
            with self.conn:
                self.conn.execute(
                    "UPDATE claim_versions SET status=? WHERE claim_version_id=?",
                    (status, claim["current_version_id"]))

    def apply_experiment_outcome_to_claims(self, experiment: dict) -> None:
        """Deterministic claim transitions from linked experiment outcomes."""
        links = self.conn.execute(
            "SELECT * FROM claim_tests WHERE experiment_id=?"
            " OR (experiment_matcher IS NOT NULL AND ? LIKE '%' || experiment_matcher || '%')",
            (experiment["experiment_id"], experiment.get("command") or "")).fetchall()
        outcome = experiment.get("outcome_class")
        for link in links:
            claim = self.get_claim(link["claim_id"])
            if not claim or claim["status"] not in ("testing", "proposed"):
                continue
            rel = link["relationship"]
            if rel in (None, "informational"):
                continue
            if outcome in ("failed_infrastructure", "failed_configuration",
                           "failed_timeout", "unknown"):
                self._transition_claim_in_place(claim["claim_id"],
                                                "needs_interpretation")
            elif outcome == "cancelled":
                continue
            elif rel == "supports_if_passes" and outcome in ("passed", "succeeded"):
                self._new_claim_version(claim["claim_id"], status="supported",
                                        evidence_level="test_result",
                                        reason="linked experiment passed")
            elif rel == "refutes_if_fails" and outcome == "failed_assertion":
                self._new_claim_version(claim["claim_id"], status="rejected",
                                        evidence_level="test_result",
                                        reason="linked experiment failed assertion")
            elif rel == "supports_if_fails" and outcome == "failed_assertion":
                self._new_claim_version(claim["claim_id"], status="supported",
                                        evidence_level="test_result",
                                        reason="linked experiment failed as predicted")
            elif rel == "refutes_if_passes" and outcome in ("passed", "succeeded"):
                self._new_claim_version(claim["claim_id"], status="rejected",
                                        evidence_level="test_result",
                                        reason="linked experiment passed")
            elif outcome in ("passed", "succeeded", "failed_assertion"):
                self._transition_claim_in_place(claim["claim_id"],
                                                "needs_interpretation")

    # -- correction candidates ---------------------------------------------
    def add_correction_candidate(self, text: str, task_id: str | None = None,
                                 session_id: str | None = None,
                                 source_event_id: str | None = None) -> str:
        candidate_id = new_id("corr")
        with self.conn:
            self.conn.execute(
                "INSERT INTO correction_candidates(candidate_id, task_id,"
                " user_id, session_id, text, source_event_id, created_at)"
                " VALUES (?,?,?,?,?,?,?)",
                (candidate_id, task_id, DEFAULT_USER, session_id, redact(text),
                 source_event_id, now_iso()))
        return candidate_id

    def confirm_correction(self, candidate_id: str,
                           user_id: str = DEFAULT_USER) -> dict:
        row = self.conn.execute(
            "SELECT * FROM correction_candidates WHERE candidate_id=?",
            (candidate_id,)).fetchone()
        if not row:
            raise KeyError(f"unknown correction candidate {candidate_id}")
        if row["status"] == "confirmed":
            return dict(row)
        with self.conn:
            self.conn.execute(
                "UPDATE correction_candidates SET status='confirmed',"
                " resolved_at=?, resolved_by=? WHERE candidate_id=?",
                (now_iso(), user_id, candidate_id))
        self.add_event("correction_confirmed", row["text"],
                       task_id=row["task_id"], user_id=user_id,
                       agent_actor_id="human")
        return dict(self.conn.execute(
            "SELECT * FROM correction_candidates WHERE candidate_id=?",
            (candidate_id,)).fetchone())

    # -- experiments / guard ------------------------------------------------
    def _normalize(self, command: str, cwd: str | None = None):
        # No caching: identity includes file contents, and a stale cache
        # entry after a code edit causes false exact-duplicate blocks.
        # Normalization is ~0.05ms for typical commands.
        return normalize_command(command, cwd)

    def record_experiment(self, command: str, task_id: str | None = None,
                          user_id: str = DEFAULT_USER,
                          session_id: str | None = None,
                          root_session_id: str | None = None,
                          agent_actor_id: str = "system",
                          cwd: str | None = None,
                          exit_code: int | None = None,
                          stdout: str = "", stderr: str = "",
                          status: str | None = None,
                          cost_class: str = "medium") -> dict:
        norm = self._normalize(command, cwd)
        experiment_id = new_id("exp")
        ts = now_iso()
        remote_system = detect_async_submit(command)
        remote_run_id = None
        remote_state = None
        extraction_failed = 0
        outcome_class = None
        completion_source = None
        completed_at = None

        if remote_system and exit_code in (0, None) and stdout:
            submit = (parse_databricks_submit(stdout)
                      if remote_system == "databricks"
                      else parse_adf_create_run(stdout))
            remote_run_id = submit.remote_run_id
            extraction_failed = 1 if submit.extraction_failed else 0
            remote_state = "submitted" if remote_run_id else "unknown"
            status = status or "submitted"
            completion_source = "remote_state"
            metadata = json.dumps(submit.metadata)
        elif exit_code is not None:
            cls = classify(exit_code, norm.tool, str(stdout)[:50000], str(stderr)[:50000])
            status = status or cls.status
            outcome_class = cls.outcome_class
            completion_source = "process_exit"
            completed_at = ts
            metadata = None
        else:
            status = status or "in_flight"
            metadata = None

        # PostToolUse completes the PreToolUse reservation instead of
        # creating a duplicate in-flight + completed pair.
        if status in ("completed", "failed", "cancelled",
                      "completed_unclassified", "submitted"):
            row = self.conn.execute(
                "SELECT experiment_id FROM experiments WHERE identity_hash=?"
                " AND status='in_flight' AND (task_id IS ? OR task_id=?)"
                " ORDER BY started_at DESC LIMIT 1",
                (norm.identity_hash, task_id, task_id)).fetchone()
            if not row and session_id:
                # Duplicate hook delivery (same session, same identity,
                # same terminal outcome, recent) is idempotent.
                dup = self.conn.execute(
                    "SELECT experiment_id FROM experiments WHERE identity_hash=?"
                    " AND session_id=? AND status=? AND exit_code IS ?"
                    " ORDER BY started_at DESC LIMIT 1",
                    (norm.identity_hash, session_id, status, exit_code)).fetchone()
                if dup:
                    return self.get_experiment(dup[0])
            if row:
                experiment_id = row[0]
                with self.conn:
                    self.conn.execute(
                        "UPDATE experiments SET status=?, completion_source=?,"
                        " completed_at=?, exit_code=?, outcome_class=?,"
                        " remote_system=?, remote_run_id=?,"
                        " remote_run_metadata_json=?, remote_state=?,"
                        " run_id_extraction_failed=?, heartbeat_at=?"
                        " WHERE experiment_id=?",
                        (status, completion_source, completed_at, exit_code,
                         outcome_class, remote_system, remote_run_id, metadata,
                         remote_state, extraction_failed, ts, experiment_id))
                    self.conn.execute(
                        "UPDATE session_pending_experiment SET claimed_at=?,"
                        " claimed_by='post_tool_use' WHERE experiment_id=?"
                        " AND claimed_at IS NULL", (ts, experiment_id))
                experiment = self.get_experiment(experiment_id)
                if status in ("completed", "failed", "cancelled",
                              "completed_unclassified"):
                    self.apply_experiment_outcome_to_claims(experiment)
                return experiment
        expires = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat()
        with self.conn:
            self.conn.execute(
                "INSERT INTO experiments(experiment_id, task_id, user_id,"
                " session_id, root_session_id, agent_actor_id, command,"
                " identity_hash, identity_json, identity_confidence, status,"
                " completion_source, cost_class, started_at, heartbeat_at,"
                " expires_at, completed_at, exit_code, outcome_class,"
                " remote_system, remote_run_id, remote_run_metadata_json,"
                " remote_state, run_id_extraction_failed)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (experiment_id, task_id, user_id, session_id,
                 root_session_id or session_id, agent_actor_id, redact(str(command))[:5000],
                 norm.identity_hash, norm.to_json(), norm.confidence, status,
                 completion_source, cost_class, ts, ts, expires, completed_at,
                 exit_code, outcome_class, remote_system, remote_run_id,
                 metadata, remote_state, extraction_failed))
        experiment = self.get_experiment(experiment_id)
        if status == "in_flight":
            self.transition_linked_claims(command, experiment)
        if status in ("completed", "failed", "cancelled", "completed_unclassified"):
            self.apply_experiment_outcome_to_claims(experiment)
        return experiment

    def transition_linked_claims(self, command: str, experiment: dict) -> None:
        links = self.conn.execute(
            "SELECT claim_id, experiment_matcher FROM claim_tests").fetchall()
        for claim_id, matcher in links:
            if matcher and matcher in command:
                claim = self.get_claim(claim_id)
                if claim and claim["status"] == "proposed":
                    self._transition_claim_in_place(claim_id, "testing")
                    with self.conn:
                        self.conn.execute(
                            "UPDATE claim_tests SET experiment_id=?"
                            " WHERE claim_id=? AND experiment_matcher=?",
                            (experiment["experiment_id"], claim_id, matcher))

    def get_experiment(self, experiment_id: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM experiments WHERE experiment_id=?",
            (experiment_id,)).fetchone()
        return dict(row) if row else None

    def list_experiments(self, task_id: str | None = None,
                         limit: int = 50) -> list[dict]:
        query = "SELECT * FROM experiments WHERE 1=1"
        params: list = []
        if task_id:
            query += " AND task_id=?"; params.append(task_id)
        query += " ORDER BY started_at DESC LIMIT ?"
        params.append(max(1, min(limit, 200)))
        return [dict(r) for r in self.conn.execute(query, params)]

    def expire_reservations(self) -> int:
        ts = now_iso()
        with self.conn:
            cur = self.conn.execute(
                "UPDATE experiments SET status='abandoned',"
                " abandoned_reason='reservation TTL expired'"
                " WHERE status='in_flight' AND expires_at IS NOT NULL"
                " AND expires_at<?", (ts,))
        return cur.rowcount

    def heartbeat_experiment(self, experiment_id: str,
                             ttl_seconds: int = 1800) -> dict | None:
        ts = datetime.now(timezone.utc)
        with self.conn:
            self.conn.execute(
                "UPDATE experiments SET heartbeat_at=?, expires_at=?"
                " WHERE experiment_id=? AND status IN ('in_flight','submitted')",
                (ts.isoformat(), (ts + timedelta(seconds=ttl_seconds)).isoformat(),
                 experiment_id))
        return self.get_experiment(experiment_id)

    def issue_override(self, command: str, task_id: str | None = None,
                       user_id: str = DEFAULT_USER,
                       root_session_id: str | None = None,
                       cwd: str | None = None, reason: str = "",
                       ttl_seconds: int = 900) -> dict:
        """Issue a one-time override bound to identity+task. CLI enforces TTY."""
        norm = self._normalize(command, cwd)
        token = secrets.token_urlsafe(18)
        override_id = new_id("ovr")
        ts = datetime.now(timezone.utc)
        with self.conn:
            self.conn.execute(
                "INSERT INTO overrides(override_id, task_id, user_id,"
                " agent_actor_id, root_session_id, identity_hash, reason,"
                " token_hash, created_at, expires_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (override_id, task_id, user_id, "human", root_session_id,
                 norm.identity_hash, redact(reason),
                 hashlib.sha256(token.encode()).hexdigest(), ts.isoformat(),
                 (ts + timedelta(seconds=ttl_seconds)).isoformat()))
        return {"override_id": override_id, "token": token,
                "identity_hash": norm.identity_hash, "task_id": task_id,
                "expires_at": (ts + timedelta(seconds=ttl_seconds)).isoformat(),
                "usage": f"LEDGER_OVERRIDE={token} <command>"}

    def _consume_override(self, token: str | None, identity_hash: str,
                          task_id: str | None) -> bool:
        if not token:
            return False
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        with self.conn:
            row = self.conn.execute(
                "SELECT override_id, task_id FROM overrides WHERE token_hash=?"
                " AND identity_hash=? AND used_at IS NULL AND expires_at>?",
                (token_hash, identity_hash, now_iso())).fetchone()
            if not row or (row[1] is not None and task_id is not None
                           and row[1] != task_id):
                return False
            cur = self.conn.execute(
                "UPDATE overrides SET used_at=? WHERE override_id=?"
                " AND used_at IS NULL", (now_iso(), row[0]))
            return cur.rowcount == 1

    def check_experiment(self, command: str, task_id: str | None = None,
                         user_id: str = DEFAULT_USER,
                         root_session_id: str | None = None,
                         cwd: str | None = None,
                         override_token: str | None = None) -> dict:
        """Guard decision: allow | warn | block. Unknown means unknown."""
        started = time.perf_counter()
        # Extract LEDGER_OVERRIDE=<token> if embedded in the command.
        if override_token is None:
            m = re.search(r"(?:^|\s)LEDGER_OVERRIDE=([^\s]+)", command or "")
            if m:
                override_token = m.group(1)
        norm = self._normalize(command, cwd)
        base = {"identity_hash": norm.identity_hash,
                "confidence": norm.confidence, "tool": norm.tool,
                "canonical_argv": norm.canonical_argv}
        def finish(decision: dict) -> dict:
            decision["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
            return decision
        if norm.confidence == "unknown":
            return finish({**base, "decision": "allow",
                    "reason": "unknown identity; not claiming new or already done"})
        self.expire_reservations()
        priors = [dict(r) for r in self.conn.execute(
            "SELECT * FROM experiments WHERE identity_hash=?"
            " ORDER BY started_at DESC", (norm.identity_hash,))]
        priors = [p for p in priors if p["status"] != "abandoned"]
        if not priors:
            return finish({**base, "decision": "allow", "reason": "no prior experiment"})
        prior = priors[0]
        base["prior_experiment_id"] = prior["experiment_id"]
        base["prior_status"] = prior["status"]
        base["prior_outcome"] = prior["outcome_class"]

        decision = None
        if prior["status"] in ("in_flight", "submitted"):
            same_family = (root_session_id is not None
                           and prior["root_session_id"] == root_session_id)
            same_task = task_id is not None and prior["task_id"] == task_id
            if same_family:
                decision = {**base, "decision": "block",
                        "reason": "exact experiment already in flight in this session family",
                        "override_available": True}
            elif same_task and prior["user_id"] == user_id:
                decision = {**base, "decision": "block",
                        "reason": "exact experiment already in flight/submitted "
                                  "for same user/task (cross-family)",
                        "override_available": True}
            else:
                decision = {**base, "decision": "warn",
                    "reason": "exact experiment in flight in another session family/task"}
        elif prior["status"] in ("completed", "failed"):
            if norm.confidence == "exact":
                decision = {**base, "decision": "block",
                        "reason": f"exact duplicate of {prior['experiment_id']} "
                                  f"({prior['status']}, {prior['outcome_class']})",
                        "override_available": True}
            else:
                decision = {**base, "decision": "warn",
                    "reason": "probable duplicate of prior experiment"}
        elif prior["status"] == "completed_unclassified":
            if norm.confidence == "exact" and prior["exit_code"] == 0:
                decision = {**base, "decision": "block",
                        "reason": "exact duplicate; prior exit code 0, outcome unclassified",
                        "override_available": True}
            else:
                decision = {**base, "decision": "warn",
                    "reason": "prior experiment outcome unknown"}
        else:
            decision = {**base, "decision": "allow",
                "reason": f"prior experiment status {prior['status']}"}
        if decision["decision"] == "block" and override_token:
            if self._consume_override(override_token, norm.identity_hash, task_id):
                self.add_event("guard_override",
                               f"Override consumed for {command}",
                               task_id=task_id, user_id=user_id,
                               root_session_id=root_session_id)
                return finish({**decision, "decision": "allow",
                               "reason": "one-time user override consumed",
                               "override_consumed": True})
            decision["reason"] += "; override token invalid, expired, used, or bound to another identity/task"
        return finish(decision)

    def create_pending(self, experiment_id: str, identity_hash: str,
                       task_id: str | None = None,
                       session_id: str | None = None,
                       root_session_id: str | None = None,
                       ttl_seconds: int = 30) -> str:
        pending_id = new_id("pend")
        ts = datetime.now(timezone.utc)
        with self.conn:
            self.conn.execute(
                "INSERT INTO session_pending_experiment(pending_id,"
                " experiment_id, task_id, user_id, session_id, root_session_id,"
                " identity_hash, created_at, expires_at)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (pending_id, experiment_id, task_id, DEFAULT_USER, session_id,
                 root_session_id, identity_hash, ts.isoformat(),
                 (ts + timedelta(seconds=ttl_seconds)).isoformat()))
        return pending_id

    def claim_pending(self, identity_hash: str, claimed_by: str) -> dict | None:
        """Atomically claim the oldest unclaimed, unexpired pending record."""
        ts = now_iso()
        with self.conn:
            row = self.conn.execute(
                "SELECT pending_id FROM session_pending_experiment"
                " WHERE identity_hash=? AND claimed_at IS NULL AND expires_at>?"
                " ORDER BY created_at LIMIT 1", (identity_hash, ts)).fetchone()
            if not row:
                return None
            cur = self.conn.execute(
                "UPDATE session_pending_experiment SET claimed_at=?, claimed_by=?"
                " WHERE pending_id=? AND claimed_at IS NULL",
                (ts, claimed_by, row[0]))
            if cur.rowcount != 1:
                return None
            claimed = self.conn.execute(
                "SELECT * FROM session_pending_experiment WHERE pending_id=?",
                (row[0],)).fetchone()
            return dict(claimed) if claimed else None

    def status(self, task_id: str | None = None) -> dict:
        counts = {}
        for table in ("tasks", "events", "claims", "experiments"):
            counts[table] = self.conn.execute(
                f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        metrics = {}
        for event_type in ("guard_block", "guard_warn", "guard_override",
                           "degraded_coverage", "kill_switch_on"):
            metrics[event_type] = self.conn.execute(
                "SELECT COUNT(*) FROM events WHERE event_type=?",
                (event_type,)).fetchone()[0]
        metrics["in_flight"] = self.conn.execute(
            "SELECT COUNT(*) FROM experiments WHERE status IN"
            " ('in_flight','submitted')").fetchone()[0]
        metrics["unknown_remote"] = self.conn.execute(
            "SELECT COUNT(*) FROM experiments WHERE status='submitted'"
            " AND remote_state='unknown'").fetchone()[0]
        return {
            "db_path": str(self.path),
            "kill_switch": "on" if self.kill_switch_on else "off",
            "observe_only": self.observe_only,
            "counts": counts,
            "metrics": metrics,
            "task_id": task_id,
        }
