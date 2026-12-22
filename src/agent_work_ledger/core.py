"""Ledger core: capture, claims, experiments, guard decisions, search."""
from __future__ import annotations

import hashlib
import json
import os
import random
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
from .remote import (detect_async_submit, extract_remote_context,
                     parse_adf_create_run, parse_bigquery_submit,
                     parse_databricks_submit)

DEFAULT_USER = "user_local"

# Atomic-write budgets: hook/guard maintenance must fail open fast,
# while exactly-one-winner paths (override consumption, pending claim)
# may wait out spawn contention. See Ledger._atomic_write.
FAST_ATOMIC_DEADLINE_SECONDS = 0.25
LONG_ATOMIC_DEADLINE_SECONDS = 3.0


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def default_db_path() -> Path:
    env = os.environ.get("AGENT_WORK_LEDGER_DB") or os.environ.get("LEDGER_DB")
    if env:
        return Path(env)
    return Path.cwd() / ".agent-work-ledger" / "ledger.db"


SCOPE_RANK = {"none": 0, "unit": 1, "integration": 2, "production": 3}


def scope_rank(scope: str | None) -> int:
    return SCOPE_RANK.get(str(scope or "none").lower(), 0)


def parse_matcher(matcher: str | None, matcher_type: str | None = None,
                  matcher_json: str | dict | None = None) -> dict:
    """Parse legacy and structured claim matchers.

    Supported: plain argv token (legacy), ``tool:pytest``,
    ``argv_contains:a,b``, ``argv_regex:pattern``, or a JSON object such as
    ``{"tool":"pytest","argv_contains":["test_x"],"argv_regex":"..."}``.
    Plain matchers match argv tokens/basename/stem, never substrings, so
    ``test`` does not match ``contest.py``.
    """
    if isinstance(matcher_json, dict):
        data = dict(matcher_json)
    elif matcher_json:
        try:
            data = json.loads(matcher_json)
            if not isinstance(data, dict):
                data = {}
        except (json.JSONDecodeError, TypeError):
            data = {}
    else:
        data = {}
    text = str(matcher or "").strip()
    if text.startswith("{"):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                data = {**parsed, **data}
                text = ""
        except json.JSONDecodeError:
            pass
    for prefix, key in (("tool:", "tool"), ("argv_contains:", "argv_contains"),
                        ("argv_regex:", "argv_regex")):
        if text.lower().startswith(prefix):
            value = text[len(prefix):].strip()
            data[key] = ([v.strip() for v in value.split(",") if v.strip()]
                         if key == "argv_contains" else value)
            text = ""
            break
    if matcher_type and text:
        if matcher_type == "argv_contains":
            data["argv_contains"] = [v.strip() for v in text.split(",") if v.strip()]
        elif matcher_type in ("tool", "argv_regex"):
            data[matcher_type] = text
        else:
            data.setdefault("argv_contains", [text])
    elif text:
        data.setdefault("argv_contains", [text])
    contains = data.get("argv_contains") or []
    if isinstance(contains, str):
        contains = [contains]
    data["argv_contains"] = [str(v) for v in contains]
    return data


def _token_matches(token: str, wanted: str) -> bool:
    token = str(token).replace("\\", "/")
    wanted = str(wanted).replace("\\", "/")
    base = token.rsplit("/", 1)[-1].split("::")[0]
    stem = base.rsplit(".", 1)[0] if "." in base else base
    wanted_base = wanted.rsplit("/", 1)[-1]
    wanted_stem = wanted_base.rsplit(".", 1)[0] if "." in wanted_base else wanted_base
    return (token == wanted or base == wanted_base or stem == wanted_stem
            or wanted in token.split("/") or token.endswith("/" + wanted))


def matcher_matches(matcher: str | None, command: str,
                    cwd: str | None = None, matcher_type: str | None = None,
                    matcher_json: str | dict | None = None) -> bool:
    spec = parse_matcher(matcher, matcher_type, matcher_json)
    if not spec:
        return False
    norm = normalize_command(command or "", cwd)
    tokens = [tok for seg in norm.segments for tok in seg] or norm.canonical_argv
    if spec.get("tool") and (norm.tool or "").lower() != str(spec["tool"]).lower():
        return False
    for wanted in spec.get("argv_contains") or []:
        if not any(_token_matches(tok, wanted) for tok in tokens):
            return False
    pattern = spec.get("argv_regex")
    if pattern:
        try:
            if not re.search(str(pattern), " ".join(tokens)):
                return False
        except re.error:
            return False
    return bool(spec.get("tool") or spec.get("argv_contains") or pattern)


class Ledger:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else default_db_path()
        self.conn: sqlite3.Connection = dbmod.connect(self.path)
        self._norm_cache: dict[tuple[str, str], tuple[float, object]] = {}
        self._refreshing_staleness = False
        self.ensure_user(DEFAULT_USER)

    def close(self) -> None:
        self.conn.close()

    @staticmethod
    def _is_sqlite_locked(exc: sqlite3.OperationalError) -> bool:
        code = getattr(exc, "sqlite_errorcode", None)
        # SQLITE_BUSY=5, SQLITE_LOCKED=6; extended codes keep low byte.
        if code is not None and (code & 0xFF) in (5, 6):
            return True
        message = str(exc).lower()
        return "locked" in message or "busy" in message

    def _atomic_write(self, operation, *,
                      deadline_seconds: float = LONG_ATOMIC_DEADLINE_SECONDS,
                      busy_timeout_ms: int | None = None):
        """Run a conditional write under BEGIN IMMEDIATE with bounded retry.

        SELECT-then-UPDATE in a deferred WAL transaction can fail with
        SQLITE_BUSY_SNAPSHOT when another process commits first, and
        busy_timeout does not retry that upgrade. Taking the reserved
        lock before reading preserves exactly-one-winner semantics;
        jittered retry only absorbs lock waits, never replays a commit.

        Callers pick the budget: hook/guard paths pass the fast deadline
        so a locked DB fails open quickly; exactly-one-winner paths keep
        the long deadline. busy_timeout is capped well under the
        deadline on fast paths so a single BEGIN IMMEDIATE cannot
        overshoot the budget by a full second.
        """
        if self.conn.in_transaction:
            return operation()  # caller owns the transaction
        if busy_timeout_ms is None:
            busy_timeout_ms = (1000 if deadline_seconds >= 1.0
                               else max(10, int(deadline_seconds * 200)))
        deadline = time.monotonic() + deadline_seconds
        delay = 0.005
        while True:
            try:
                self.conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
                self.conn.execute("BEGIN IMMEDIATE")
                try:
                    result = operation()
                    self.conn.commit()
                    return result
                except BaseException:
                    self.conn.rollback()
                    raise
            except sqlite3.OperationalError as exc:
                self.conn.rollback()
                if not self._is_sqlite_locked(exc) or time.monotonic() >= deadline:
                    raise
                remaining = deadline - time.monotonic()
                time.sleep(min(remaining, delay * random.uniform(0.5, 1.5)))
                delay = min(delay * 2, 0.1)
            finally:
                if not self.conn.in_transaction:
                    try:
                        self.conn.execute("PRAGMA busy_timeout=250")
                    except sqlite3.Error:
                        pass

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

    def end_session(self, session_id: str) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE sessions SET ended_at=? WHERE session_id=?"
                " AND ended_at IS NULL", (now_iso(), session_id))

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

    @staticmethod
    def _norm_repo_path(value: str | None) -> str:
        if not value:
            return ""
        text = str(value).replace("\\", "/").rstrip("/")
        return text.casefold() if os.name == "nt" else text

    @classmethod
    def _repo_matches(cls, repo_path: str | None, cwd: str | None) -> bool:
        repo, here = cls._norm_repo_path(repo_path), cls._norm_repo_path(cwd)
        return bool(repo and here and (here == repo
                                       or here.startswith(repo + "/")))

    @staticmethod
    def _detect_branch(cwd: str | None) -> str | None:
        if not cwd:
            return None
        current = Path(cwd)
        for parent in [current, *current.parents]:
            head = parent / ".git" / "HEAD"
            try:
                text = head.read_text(encoding="utf-8").strip()
            except OSError:
                continue
            return text.rsplit("/", 1)[-1] if text.startswith("ref:") else text[:12]
        return None

    def resolve_task(self, task_id: str | None = None,
                     cwd: str | None = None,
                     branch: str | None = None) -> str:
        info = self.resolve_task_info(task_id, cwd=cwd, branch=branch)
        if info.get("ambiguous"):
            raise ValueError(
                "ambiguous task resolution; set LEDGER_TASK_ID or pass "
                f"task_id explicitly. Candidates: {info['candidates']}")
        return info["task_id"]

    def resolve_task_info(self, task_id: str | None = None,
                          cwd: str | None = None,
                          branch: str | None = None) -> dict:
        """Repo/branch-scoped resolution.

        A wrong resume pack is worse than none: multiple active tasks in
        scope (or globally, when cwd matches none) are ambiguous and no
        task is guessed. Global fallback applies only to a single active
        task.
        """
        if task_id and self.get_task(task_id):
            return {"task_id": task_id, "ambiguous": False, "candidates": [task_id]}
        env_task = os.environ.get("LEDGER_TASK_ID")
        if env_task and self.get_task(env_task):
            return {"task_id": env_task, "ambiguous": False, "candidates": [env_task]}
        active = [dict(r) for r in self.conn.execute(
            "SELECT * FROM tasks WHERE status='active'"
            " ORDER BY updated_at DESC")]
        candidates: list[dict] = []
        if cwd:
            candidates = [t for t in active
                          if self._repo_matches(t.get("repo_path"), cwd)]
            if candidates:
                longest = max(len(self._norm_repo_path(t.get("repo_path")))
                              for t in candidates)
                candidates = [t for t in candidates
                              if len(self._norm_repo_path(t.get("repo_path"))) == longest]
                effective_branch = branch or self._detect_branch(cwd)
                if effective_branch:
                    branch_matches = [t for t in candidates
                                      if t.get("branch") == effective_branch]
                    if branch_matches:
                        candidates = branch_matches
        if not candidates:
            candidates = active  # global fallback, single-active only below
        ids = [t["task_id"] for t in candidates]
        if len(ids) == 1:
            return {"task_id": ids[0], "ambiguous": False, "candidates": ids}
        if len(ids) > 1:
            return {"task_id": None, "ambiguous": True, "candidates": ids}
        # Reuse the provisional default task for this repo: creating a
        # fresh one per hook call fragments events/experiments across
        # tasks and prevents PostToolUse closing PreToolUse reservations
        # (live Claude Code harness, 2026-12-21).
        prov = [dict(r) for r in self.conn.execute(
            "SELECT * FROM tasks WHERE status='provisional'"
            " ORDER BY updated_at DESC")]
        if cwd:
            scoped = [t for t in prov
                      if self._repo_matches(t.get("repo_path"), cwd)]
            if scoped:
                return {"task_id": scoped[0]["task_id"],
                        "ambiguous": False,
                        "candidates": [scoped[0]["task_id"]],
                        "provisional": True}
        elif len(prov) == 1:
            return {"task_id": prov[0]["task_id"], "ambiguous": False,
                    "candidates": [prov[0]["task_id"]],
                    "provisional": True}
        provisional = self.create_task("Default task", status="provisional",
                                       repo_path=cwd, branch=branch)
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
                  payload: dict | None = None,
                  source_event_id: str | None = None,
                  deadline_seconds: float = LONG_ATOMIC_DEADLINE_SECONDS) -> str:
        """Single append path for events.

        Idempotent when source_event_id is given: replaying the same
        hook delivery returns the original event_id and inserts nothing.
        ingest_seq is allocated inside the BEGIN IMMEDIATE transaction,
        so it is strictly monotonic per database.
        """
        event_id = new_id("evt")
        clean = redact(str(text))[:20000]
        payload_json = redact(json.dumps(payload, default=str))[:20000] if payload else None
        def insert_event() -> str:
            if source_event_id:
                row = self.conn.execute(
                    "SELECT event_id FROM events WHERE source_event_id=?",
                    (source_event_id,)).fetchone()
                if row:
                    return row[0]
            self.conn.execute(
                "INSERT INTO events(event_id, task_id, user_id, session_id,"
                " root_session_id, agent_actor_id, event_type, text,"
                " payload_json, created_at, ingest_seq, source_event_id)"
                " VALUES (?,?,?,?,?,?,?,?,?, ?,"
                " (SELECT COALESCE(MAX(ingest_seq),0)+1 FROM events), ?)",
                (event_id, task_id, user_id, session_id, root_session_id,
                 agent_actor_id, event_type, clean, payload_json, now_iso(),
                 source_event_id))
            self.conn.execute(
                "INSERT INTO events_fts(event_id, task_id, text) VALUES (?,?,?)",
                (event_id, task_id, clean))
            if task_id:
                self.conn.execute(
                    "UPDATE tasks SET updated_at=? WHERE task_id=?",
                    (now_iso(), task_id))
            return event_id
        return self._atomic_write(insert_event,
                                  deadline_seconds=deadline_seconds)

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
        query += " ORDER BY ingest_seq DESC, rowid DESC LIMIT ?"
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
        # Claims are searchable too, including MCP-created proposals that
        # never produced an event. Token-AND with escaped LIKE wildcards;
        # FTS special characters in the query are already stripped to terms.
        if len(results) < limit:
            clauses, params = [], []
            for term in terms:
                clauses.append("v.statement LIKE ? ESCAPE '\\'")
                params.append("%" + term.replace("\\", "\\\\")
                              .replace("%", "\\%").replace("_", "\\_") + "%")
            seen = {r["event_id"] for r in results}
            for row in self.conn.execute(
                    "SELECT c.claim_id, c.task_id, v.statement, v.status,"
                    " c.created_at FROM claims c JOIN claim_versions v"
                    " ON v.claim_version_id=c.current_version_id WHERE "
                    + " AND ".join(clauses)
                    + " ORDER BY c.created_at DESC LIMIT ?",
                    (*params, limit)):
                if row[0] in seen:
                    continue
                results.append({
                    "event_id": row[0], "claim_id": row[0],
                    "task_id": row[1], "event_type": "claim",
                    "created_at": row[4], "rank": None,
                    "excerpt": redact(row[2])[:300], "status": row[3]})
                if len(results) >= limit:
                    break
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
                     config_claim_id: str | None = None,
                     evidence_identity: dict | str | None = None,
                     evidence_event_ids: list[str] | None = None,
                     evidence_experiment_id: str | None = None) -> str:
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
                " evidence_identity_json, evidence_event_ids_json,"
                " evidence_experiment_id, staleness_policy, valid_from,"
                " created_by_user_id, created_by_agent_actor_id, created_at)"
                " VALUES (?,?,1,?,?,?,?,?,?,?,?,?,?,?,?)",
                (version_id, claim_id, redact(statement), status,
                 confirmation_scope, evidence_level,
                 evidence_identity if isinstance(evidence_identity, str)
                 else json.dumps(evidence_identity) if evidence_identity else None,
                 json.dumps(evidence_event_ids) if evidence_event_ids else None,
                 evidence_experiment_id, staleness_policy, ts,
                 user_id, agent_actor_id, ts))
        return claim_id

    def get_claim(self, claim_id: str, refresh_staleness: bool = True) -> dict | None:
        if refresh_staleness:
            self.refresh_claim_staleness(claim_id=claim_id)
        row = self.conn.execute(
            "SELECT c.*, v.statement, v.status, v.confirmation_scope,"
            " v.evidence_level, v.evidence_identity_json,"
            " v.evidence_event_ids_json, v.evidence_experiment_id,"
            " v.staleness_policy, v.version"
            " FROM claims c JOIN claim_versions v"
            " ON v.claim_version_id = c.current_version_id"
            " WHERE c.claim_id=?", (claim_id,)).fetchone()
        return dict(row) if row else None

    def list_claims(self, task_id: str | None = None,
                    status: str | None = None, limit: int = 100) -> list[dict]:
        self.refresh_claim_staleness(task_id=task_id)
        query = ("SELECT c.claim_id, c.task_id, c.origin_type, v.statement,"
                 " v.status, v.confirmation_scope, v.evidence_level,"
                 " v.evidence_identity_json, v.evidence_event_ids_json,"
                 " v.evidence_experiment_id, v.staleness_policy, v.version"
                 " FROM claims c"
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
                           user_id=None, agent_actor_id="system",
                           evidence_identity=None, evidence_event_ids=None,
                           evidence_experiment_id=None) -> str:
        current = self.get_claim(claim_id, refresh_staleness=False)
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
                " evidence_identity_json, evidence_event_ids_json,"
                " evidence_experiment_id, staleness_policy, valid_from,"
                " transition_reason, created_by_user_id,"
                " created_by_agent_actor_id, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (version_id, claim_id, current["version"] + 1,
                 redact(statement if statement is not None else current["statement"]),
                 status or current["status"],
                 confirmation_scope or current["confirmation_scope"],
                 evidence_level or current["evidence_level"],
                 (evidence_identity if isinstance(evidence_identity, str)
                  else json.dumps(evidence_identity) if evidence_identity is not None
                  else current.get("evidence_identity_json")),
                 (json.dumps(evidence_event_ids) if evidence_event_ids is not None
                  else current.get("evidence_event_ids_json")),
                 (evidence_experiment_id if evidence_experiment_id is not None
                  else current.get("evidence_experiment_id")),
                 staleness_policy or current["staleness_policy"],
                 ts, reason, user_id, agent_actor_id, ts))
            self.conn.execute(
                "UPDATE claims SET current_version_id=? WHERE claim_id=?",
                (version_id, claim_id))
        return version_id

    def refresh_claim_staleness(self, claim_id: str | None = None,
                                task_id: str | None = None) -> list[str]:
        """Supported -> stale when evidence file identity changes.

        Checked on read (get/list/resume via list) and on change (Edit/Write
        hook). Only identity_tracked claims with recorded file hashes can
        go stale automatically; manual claims are untouched.
        """
        if self._refreshing_staleness:
            return []
        self._refreshing_staleness = True
        changed: list[str] = []
        try:
            query = ("SELECT c.claim_id, v.evidence_identity_json FROM claims c"
                     " JOIN claim_versions v"
                     " ON v.claim_version_id=c.current_version_id"
                     " WHERE v.status='supported'"
                     " AND v.staleness_policy='identity_tracked'"
                     " AND v.evidence_identity_json IS NOT NULL")
            params: list = []
            if claim_id:
                query += " AND c.claim_id=?"; params.append(claim_id)
            if task_id:
                query += " AND c.task_id=?"; params.append(task_id)
            for cid, identity_json in self.conn.execute(query, params).fetchall():
                try:
                    identity = json.loads(identity_json or "{}")
                except json.JSONDecodeError:
                    continue
                files = identity.get("files") or {}
                stale_reason = None
                for path, expected in files.items():
                    try:
                        actual = hashlib.sha256(
                            Path(path).read_bytes()).hexdigest()[:16]
                    except OSError:
                        stale_reason = f"evidence file missing: {path}"
                        break
                    if actual != expected:
                        stale_reason = f"evidence file changed: {path}"
                        break
                if stale_reason:
                    self._new_claim_version(
                        cid, status="stale",
                        reason=f"staleness check: {stale_reason}",
                        agent_actor_id="system")
                    changed.append(cid)
        finally:
            self._refreshing_staleness = False
        return changed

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
                        experiment_id: str | None = None,
                        matcher_type: str | None = None,
                        matcher_json: str | dict | None = None) -> str:
        if not self.get_claim(claim_id, refresh_staleness=False):
            raise KeyError(f"unknown claim {claim_id}")
        spec = parse_matcher(experiment_matcher, matcher_type, matcher_json)
        resolved_type = matcher_type or (
            "structured" if len(spec) > 1 or "tool" in spec
            or "argv_regex" in spec else "argv_contains")
        link_id = new_id("ct")
        with self.conn:
            self.conn.execute(
                "INSERT INTO claim_tests(claim_test_id, claim_id,"
                " experiment_matcher, matcher_type, matcher_json, relationship,"
                " required_scope, experiment_id, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (link_id, claim_id, experiment_matcher, resolved_type,
                 json.dumps(spec, sort_keys=True), relationship,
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
                    matcher_spec = {}
                    if entry.get("tool"):
                        matcher_spec["tool"] = entry["tool"]
                    if entry.get("argv_contains"):
                        matcher_spec["argv_contains"] = [
                            v.strip() for v in entry["argv_contains"].split(",")
                            if v.strip()]
                    if entry.get("argv_regex"):
                        matcher_spec["argv_regex"] = entry["argv_regex"]
                    self.link_claim_test(
                        claim_id, matcher,
                        entry.get("relationship", "refutes_if_fails"),
                        entry.get("required_scope"),
                        matcher_type=entry.get("matcher_type"),
                        matcher_json=matcher_spec or None)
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
        """Deterministic claim transitions from linked experiment outcomes.

        Scope rule: evidence scope is the link required_scope, defaulting to
        the claim scope. A supported claim is rejected only by contrary
        assertion evidence at equal/greater scope (none<unit<integration<
        production); weaker-scope evidence leaves it supported and records
        needs_interpretation only for proposed/testing claims. Infra/config/
        timeout outcomes never contradict a supported claim.
        """
        links = [dict(r) for r in self.conn.execute("SELECT * FROM claim_tests")]
        outcome = experiment.get("outcome_class")
        command = experiment.get("command") or ""
        try:
            identity = json.loads(experiment.get("identity_json") or "{}")
        except json.JSONDecodeError:
            identity = {}
        identity = {**identity, "experiment_id": experiment["experiment_id"],
                    "identity_hash": experiment.get("identity_hash"),
                    "command": command}
        for link in links:
            linked = (link.get("experiment_id") == experiment["experiment_id"]
                      or matcher_matches(link.get("experiment_matcher"), command,
                                         matcher_type=link.get("matcher_type"),
                                         matcher_json=link.get("matcher_json")))
            if not linked:
                continue
            claim = self.get_claim(link["claim_id"], refresh_staleness=False)
            if not claim or claim["status"] in ("blocked", "superseded"):
                continue
            rel = link["relationship"]
            if rel in (None, "informational"):
                continue
            evidence_scope = link.get("required_scope") or claim["confirmation_scope"]
            sufficient = scope_rank(evidence_scope) >= scope_rank(
                claim["confirmation_scope"])
            supports = ((rel == "supports_if_passes" and outcome in ("passed", "succeeded"))
                        or (rel == "supports_if_fails" and outcome == "failed_assertion"))
            refutes = ((rel == "refutes_if_fails" and outcome == "failed_assertion")
                       or (rel == "refutes_if_passes" and outcome in ("passed", "succeeded")))
            if outcome in ("failed_infrastructure", "failed_configuration",
                           "failed_timeout", "unknown"):
                if claim["status"] in ("testing", "proposed"):
                    self._transition_claim_in_place(claim["claim_id"],
                                                    "needs_interpretation")
                continue
            if outcome == "cancelled":
                continue
            if supports and claim["status"] in ("testing", "proposed", "stale",
                                                "needs_interpretation", "rejected"):
                if claim["status"] == "rejected" and not sufficient:
                    continue
                event_id = self.add_event(
                    "claim_supported",
                    f"Claim {claim['claim_id']} supported by experiment "
                    f"{experiment['experiment_id']}: {claim['statement']}",
                    task_id=claim["task_id"])
                self._new_claim_version(
                    claim["claim_id"], status="supported",
                    evidence_level="test_result",
                    confirmation_scope=evidence_scope,
                    staleness_policy="identity_tracked",
                    evidence_identity=identity,
                    evidence_event_ids=[event_id],
                    evidence_experiment_id=experiment["experiment_id"],
                    reason="linked experiment evidence supports claim")
            elif refutes and claim["status"] in ("testing", "proposed",
                                                 "needs_interpretation", "supported",
                                                 "stale"):
                if claim["status"] in ("supported", "stale") and not sufficient:
                    continue
                event_id = self.add_event(
                    "claim_rejected",
                    f"Claim {claim['claim_id']} rejected by experiment "
                    f"{experiment['experiment_id']} at scope {evidence_scope}: "
                    f"{claim['statement']}", task_id=claim["task_id"])
                self._new_claim_version(
                    claim["claim_id"], status="rejected",
                    evidence_level="test_result",
                    evidence_identity=identity,
                    evidence_event_ids=[event_id],
                    evidence_experiment_id=experiment["experiment_id"],
                    reason="linked experiment evidence refutes claim")
            elif outcome in ("passed", "succeeded", "failed_assertion") \
                    and claim["status"] in ("testing", "proposed"):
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

        remote_context: dict = {}
        if remote_system:
            config = {}
            if cwd:
                cfg_path = Path(cwd) / ".ledger.yaml"
                if cfg_path.is_file():
                    try:
                        from .config import parse_ledger_yaml
                        config = parse_ledger_yaml(
                            cfg_path.read_text(encoding="utf-8"))
                    except OSError:
                        config = {}
            remote_context = extract_remote_context(command, config=config)
        if remote_system and exit_code in (0, None):
            # Empty/unparseable stdout is still a submit, never completed.
            submit = {"databricks": parse_databricks_submit,
                      "adf": parse_adf_create_run,
                      "bigquery": parse_bigquery_submit}[remote_system](stdout)
            remote_run_id = submit.remote_run_id
            extraction_failed = 1 if submit.extraction_failed else 0
            remote_state = "submitted" if remote_run_id else "unknown"
            status = status or "submitted"
            completion_source = "remote_state"
            metadata = json.dumps({**submit.metadata,
                                   "remote_context": remote_context})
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
            if status in ("completed", "failed", "cancelled",
                          "completed_unclassified"):
                completion_source = "post_tool_use"
                completed_at = ts

        # PostToolUse completes the PreToolUse reservation instead of
        # creating a duplicate in-flight + completed pair.
        if status in ("completed", "failed", "cancelled",
                      "completed_unclassified", "submitted"):
            # Exact NULL matching (task_id IS ? works for NULL and value):
            # a NULL task must not claim another task's reservation.
            # Oldest first so parallel identical runs complete in order;
            # expired reservations are not completable.
            row = self.conn.execute(
                "SELECT experiment_id FROM experiments WHERE identity_hash=?"
                " AND status='in_flight' AND task_id IS ?"
                " AND (expires_at IS NULL OR expires_at>?)"
                " ORDER BY started_at ASC, rowid ASC LIMIT 1",
                (norm.identity_hash, task_id, ts)).fetchone()
            if not row and session_id:
                row = self.conn.execute(
                    "SELECT experiment_id FROM experiments"
                    " WHERE identity_hash=? AND status='in_flight'"
                    " AND session_id=?"
                    " AND (expires_at IS NULL OR expires_at>?)"
                    " ORDER BY started_at ASC, rowid ASC LIMIT 1",
                    (norm.identity_hash, session_id, ts)).fetchone()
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
                    cur = self.conn.execute(
                        "UPDATE experiments SET status=?, completion_source=?,"
                        " completed_at=?, exit_code=?, outcome_class=?,"
                        " remote_system=?, remote_run_id=?,"
                        " remote_run_metadata_json=?, remote_context_json=?,"
                        " remote_state=?, run_id_extraction_failed=?,"
                        " heartbeat_at=?"
                        " WHERE experiment_id=? AND status='in_flight'",
                        (status, completion_source, completed_at, exit_code,
                         outcome_class, remote_system, remote_run_id, metadata,
                         json.dumps(remote_context) if remote_context else None,
                         remote_state, extraction_failed, ts, experiment_id))
                    # cur checked below via status guard in WHERE
                    self.conn.execute(
                        "UPDATE session_pending_experiment SET claimed_at=?,"
                        " claimed_by='post_tool_use' WHERE experiment_id=?"
                        " AND claimed_at IS NULL", (ts, experiment_id))
                experiment = self.get_experiment(experiment_id)
                if status in ("completed", "failed", "cancelled",
                              "completed_unclassified"):
                    self.apply_experiment_outcome_to_claims(experiment)
                return experiment
        if status == "in_flight":
            # Idempotent reservation: duplicate PreToolUse delivery (or a
            # PostToolUse with unknown exit that reached here) must not
            # create a second never-closed in_flight row.
            # Expired reservations never dedupe a new run (no zombies);
            # NULL task/session match only NULL, not any value.
            self.expire_reservations()
            dup = self.conn.execute(
                "SELECT experiment_id FROM experiments WHERE identity_hash=?"
                " AND status='in_flight' AND task_id IS ?"
                " AND session_id IS ?"
                " AND (expires_at IS NULL OR expires_at>?)"
                " ORDER BY started_at ASC, rowid ASC LIMIT 1",
                (norm.identity_hash, task_id, session_id, ts)).fetchone()
            if dup:
                return self.get_experiment(dup[0])
        expires = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat()
        try:
            with self.conn:
                self.conn.execute(
                    "INSERT INTO experiments(experiment_id, task_id, user_id,"
                " session_id, root_session_id, agent_actor_id, command,"
                " identity_hash, identity_json, identity_confidence, status,"
                " completion_source, cost_class, started_at, heartbeat_at,"
                " expires_at, completed_at, exit_code, outcome_class,"
                " remote_system, remote_run_id, remote_run_metadata_json,"
                " remote_context_json, remote_state, run_id_extraction_failed)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (experiment_id, task_id, user_id, session_id,
                 root_session_id or session_id, agent_actor_id, redact(str(command))[:5000],
                 norm.identity_hash, norm.to_json(), norm.confidence, status,
                 completion_source, cost_class, ts, ts, expires, completed_at,
                 exit_code, outcome_class, remote_system, remote_run_id,
                 metadata, json.dumps(remote_context) if remote_context else None,
                 remote_state, extraction_failed))
        except sqlite3.IntegrityError:
            # Lost the in_flight reservation race (partial unique index):
            # return the winner instead of a duplicate zombie.
            if status != "in_flight":
                raise
            dup = self.conn.execute(
                "SELECT experiment_id FROM experiments WHERE identity_hash=?"
                " AND status='in_flight' AND task_id IS ?"
                " AND session_id IS ?"
                " ORDER BY started_at ASC, rowid ASC LIMIT 1",
                (norm.identity_hash, task_id, session_id)).fetchone()
            if not dup:
                raise
            return self.get_experiment(dup[0])
        experiment = self.get_experiment(experiment_id)
        if status == "in_flight":
            self.transition_linked_claims(command, experiment)
        if status in ("completed", "failed", "cancelled", "completed_unclassified"):
            self.apply_experiment_outcome_to_claims(experiment)
        return experiment

    def transition_linked_claims(self, command: str, experiment: dict) -> None:
        links = [dict(r) for r in self.conn.execute("SELECT * FROM claim_tests")]
        for link in links:
            if matcher_matches(link.get("experiment_matcher"), command,
                               matcher_type=link.get("matcher_type"),
                               matcher_json=link.get("matcher_json")):
                claim = self.get_claim(link["claim_id"], refresh_staleness=False)
                if claim and claim["status"] == "proposed":
                    self._transition_claim_in_place(link["claim_id"], "testing")
                    with self.conn:
                        self.conn.execute(
                            "UPDATE claim_tests SET experiment_id=?"
                            " WHERE claim_test_id=?",
                            (experiment["experiment_id"], link["claim_test_id"]))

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

    def expire_reservations(
            self, deadline_seconds: float = FAST_ATOMIC_DEADLINE_SECONDS) -> int:
        # Guard maintenance: fast budget, a locked DB must not stall
        # the hook; expiry simply retries on the next check.
        ts = now_iso()
        # Read first: the common no-expired-reservations path must not
        # take a write lock on every guard check under contention.
        # NULL expires_at (legacy rows) expires 30m after start, never
        # lives forever as a zombie reservation.
        stale_before = (datetime.now(timezone.utc)
                        - timedelta(minutes=30)).isoformat()
        cond = ("status='in_flight' AND ((expires_at IS NOT NULL"
                " AND expires_at<?) OR (expires_at IS NULL"
                " AND started_at IS NOT NULL AND started_at<?))")
        exists = self.conn.execute(
            f"SELECT 1 FROM experiments WHERE {cond} LIMIT 1",
            (ts, stale_before)).fetchone()
        if not exists:
            return 0
        def expire() -> int:
            cur = self.conn.execute(
                "UPDATE experiments SET status='abandoned',"
                " abandoned_reason='reservation TTL expired'"
                f" WHERE {cond}", (ts, stale_before))
            return cur.rowcount
        return self._atomic_write(expire, deadline_seconds=deadline_seconds)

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
        # Prefix guarantees the token never starts with '-': a bare
        # token_urlsafe value can, and argparse then reads
        # `--override-token -GSr...` as a missing argument.
        token = "ovr_" + secrets.token_urlsafe(18)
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
                          task_id: str | None,
                          deadline_seconds: float = LONG_ATOMIC_DEADLINE_SECONDS
                          ) -> bool:
        # Exactly-one-winner: long budget survives spawn contention.
        if not token:
            return False
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        def consume() -> bool:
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
        return self._atomic_write(consume, deadline_seconds=deadline_seconds)

    def _semantic_warning(self, command: str, identity_hash: str) -> dict | None:
        """Optional JEPA semantic-repeat warning; None unless explicitly enabled.

        Enabled only when AGENT_WORK_LEDGER_SEMANTIC_WEIGHTS points at a
        weights artifact. Loads experimental/semantic/semantic.py dynamically
        so the stdlib-only core gains no dependency. Any failure -> None.
        """
        weights = os.environ.get("AGENT_WORK_LEDGER_SEMANTIC_WEIGHTS")
        if not weights:
            return None
        try:
            import importlib.util
            candidates = [
                os.environ.get("AGENT_WORK_LEDGER_SEMANTIC_MODULE"),
                str(Path(__file__).resolve().parents[2]
                    / "experimental" / "semantic" / "semantic.py"),
            ]
            module = None
            for cand in candidates:
                if cand and Path(cand).is_file():
                    spec = importlib.util.spec_from_file_location(
                        "ledger_semantic", cand)
                    module = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(module)
                    break
            if module is None:
                return None
            priors = [(r[0], r[1]) for r in self.conn.execute(
                "SELECT experiment_id, command FROM experiments "
                "WHERE identity_hash != ? AND command IS NOT NULL "
                "AND status != 'abandoned' ORDER BY started_at DESC LIMIT 200",
                (identity_hash,))]
            return module.semantic_warning(command, priors, weights)
        except Exception:
            return None

    def check_experiment(self, command: str, task_id: str | None = None,
                         user_id: str = DEFAULT_USER,
                         root_session_id: str | None = None,
                         cwd: str | None = None,
                         override_token: str | None = None,
                         guard_deadline_seconds: float = FAST_ATOMIC_DEADLINE_SECONDS,
                         override_deadline_seconds: float = LONG_ATOMIC_DEADLINE_SECONDS
                         ) -> dict:
        """Guard decision: allow | warn | block. Unknown means unknown.

        Guard maintenance (reservation expiry, audit event) uses the
        fast budget so a locked DB fails open quickly; override
        consumption is exactly-one-winner and keeps the long budget.
        """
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
            # Optional experimental semantic layer: may upgrade allow -> warn,
            # never blocks, disabled unless weights env var is set, and any
            # failure is a silent no-op (deterministic guard is authority).
            if decision.get("decision") == "allow":
                warn = self._semantic_warning(command, norm.identity_hash)
                if warn:
                    decision = {**decision, "decision": "warn",
                                "reason": "possible semantic repeat of prior "
                                          f"experiment {warn['experiment_id']} "
                                          f"(score {warn['score']})",
                                "semantic": warn}
            decision["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
            return decision
        if norm.confidence == "unknown":
            return finish({**base, "decision": "allow",
                    "reason": "unknown identity; not claiming new or already done"})
        self.expire_reservations(deadline_seconds=guard_deadline_seconds)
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

        # A verification rerun after an intervening file edit is a new
        # experiment even when the command names no files (e.g.
        # `python3 -m unittest -v`), so code identity cannot change.
        # Edit hooks record file_edit events scoped to the task; an edit
        # after the prior run completed re-arms only via a new failure.
        edit_since_prior = False
        if prior["status"] in ("completed", "failed",
                               "completed_unclassified"):
            prior_ts = prior.get("completed_at") or prior.get("started_at")
            if prior_ts:
                edit_since_prior = self.conn.execute(
                    "SELECT 1 FROM events WHERE event_type='file_edit'"
                    " AND created_at>? AND (task_id IS ? OR task_id IS ?)"
                    " LIMIT 1",
                    (prior_ts, task_id, prior.get("task_id"))).fetchone() \
                    is not None
        decision = None
        if edit_since_prior:
            decision = {**base, "decision": "allow",
                    "reason": "rerun after intervening file edit since "
                              f"prior experiment {prior['experiment_id']}"}
        elif prior["status"] in ("in_flight", "submitted"):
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
            if self._consume_override(
                    override_token, norm.identity_hash, task_id,
                    deadline_seconds=override_deadline_seconds):
                try:
                    self.add_event(
                        "guard_override",
                        f"Override consumed for {command}",
                        task_id=task_id, user_id=user_id,
                        root_session_id=root_session_id,
                        deadline_seconds=guard_deadline_seconds)
                except sqlite3.OperationalError as exc:
                    if not self._is_sqlite_locked(exc):
                        raise
                    # Token already consumed exactly once; a locked DB
                    # must not turn that into a spurious block.
                    pass
                return finish({**decision, "decision": "allow",
                               "reason": "one-time user override consumed",
                               "override_consumed": True})
            decision["reason"] += "; override token invalid, expired, used, or bound to another identity/task"
        if decision["decision"] == "block":
            # Value blocked attempts at prior-run cost for pilot metrics;
            # otherwise guard-on shows zero duplicates by construction.
            prior_duration = None
            try:
                if prior.get("started_at") and prior.get("completed_at"):
                    prior_duration = round((
                        datetime.fromisoformat(prior["completed_at"])
                        - datetime.fromisoformat(prior["started_at"])
                    ).total_seconds(), 3)
            except ValueError:
                prior_duration = None
            decision["prior_cost_class"] = prior.get("cost_class")
            decision["prior_duration_seconds"] = prior_duration
            try:
                self.add_event(
                    "guard_blocked_attempt",
                    f"Blocked duplicate attempt: {command} "
                    f"(prior {prior['experiment_id']}, "
                    f"cost_class={prior.get('cost_class')}, "
                    f"prior_duration_s={prior_duration})",
                    task_id=task_id, user_id=user_id,
                    root_session_id=root_session_id,
                    payload={"prior_experiment_id": prior["experiment_id"],
                             "prior_status": prior["status"],
                             "prior_cost_class": prior.get("cost_class"),
                             "prior_duration_seconds": prior_duration,
                             "identity_hash": norm.identity_hash},
                    deadline_seconds=guard_deadline_seconds)
            except sqlite3.OperationalError as exc:
                if not self._is_sqlite_locked(exc):
                    raise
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

    def claim_pending(self, identity_hash: str, claimed_by: str,
                      deadline_seconds: float = LONG_ATOMIC_DEADLINE_SECONDS
                      ) -> dict | None:
        """Atomically claim the oldest unclaimed, unexpired pending record.

        Exactly-one-winner: long budget survives spawn contention.
        """
        def claim() -> dict | None:
            ts = now_iso()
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
        return self._atomic_write(claim, deadline_seconds=deadline_seconds)

    def metrics(self) -> dict:
        def count(sql, params=()):
            return self.conn.execute(sql, params).fetchone()[0]
        total_exp = count("SELECT COUNT(*) FROM experiments")
        by_confidence = {r[0] or "unknown": r[1] for r in self.conn.execute(
            "SELECT identity_confidence, COUNT(*) FROM experiments"
            " GROUP BY identity_confidence")}
        downgrades = {r[0]: r[1] for r in self.conn.execute(
            "SELECT downgrade_reason, COUNT(*) FROM experiments"
            " WHERE downgrade_reason IS NOT NULL GROUP BY downgrade_reason")}
        if not downgrades:
            # Probable identity without explicit reason still counts.
            probable = by_confidence.get("probable", 0)
            if probable:
                downgrades = {"probable_identity": probable}
        blocks = count(
            "SELECT COUNT(*) FROM events WHERE event_type='guard_block'")
        overrides_consumed = count(
            "SELECT COUNT(*) FROM events WHERE event_type='guard_override'")
        claims_by_status = {r[0]: r[1] for r in self.conn.execute(
            "SELECT v.status, COUNT(*) FROM claims c JOIN claim_versions v"
            " ON v.claim_version_id=c.current_version_id GROUP BY v.status")}
        return {
            "identity_coverage": {
                "total_experiments": total_exp,
                "by_confidence": by_confidence,
                "exact_ratio": (by_confidence.get("exact", 0) / total_exp
                                if total_exp else None)},
            "guard": {
                "blocks": blocks,
                "warnings": count("SELECT COUNT(*) FROM events WHERE event_type='guard_warn'"),
                "overrides_consumed": overrides_consumed,
                "override_rate": (overrides_consumed / blocks
                                  if blocks else None),
                "overrides_issued": count("SELECT COUNT(*) FROM overrides"),
                "degraded_coverage": count("SELECT COUNT(*) FROM events WHERE event_type='degraded_coverage'")},
            "poller": {
                "submitted": count("SELECT COUNT(*) FROM experiments WHERE status='submitted'"),
                "unknown_remote": count("SELECT COUNT(*) FROM experiments WHERE status='submitted' AND remote_state='unknown'"),
                "extraction_failures": count("SELECT COUNT(*) FROM experiments WHERE run_id_extraction_failed=1"),
                "failures": count("SELECT COALESCE(SUM(consecutive_poller_failures),0) FROM experiments"),
                "experiments_with_poller_error": count("SELECT COUNT(*) FROM experiments WHERE poller_error IS NOT NULL"),
                "unvalidated_profiles": True},
            "downgrade_reasons": downgrades,
            "claims_by_status": claims_by_status,
            "stale_claims": claims_by_status.get("stale", 0),
        }

    def poller_update_experiment(self, experiment_id: str,
                                 fields: dict) -> dict | None:
        """Low-priority writer op: poller state/error updates only."""
        allowed = {"remote_state", "remote_state_checked_at",
                   "last_successful_remote_check_at", "poller_error",
                   "consecutive_poller_failures", "next_poll_at", "status",
                   "outcome_class", "completion_source", "completed_at"}
        updates = {k: v for k, v in (fields or {}).items() if k in allowed}
        if updates:
            assignments = ", ".join(f"{k}=?" for k in updates)
            with self.conn:
                self.conn.execute(
                    f"UPDATE experiments SET {assignments} WHERE experiment_id=?",
                    (*updates.values(), experiment_id))
        return self.get_experiment(experiment_id)

    def poller_complete_experiment(self, experiment_id: str, state: str,
                                   status: str, outcome_class: str,
                                   checked_at: str) -> dict | None:
        """Terminal poller transition + claim outcome + event, atomically
        routed through the writer when the daemon is present."""
        self.poller_update_experiment(experiment_id, {
            "remote_state": state, "remote_state_checked_at": checked_at,
            "last_successful_remote_check_at": checked_at,
            "poller_error": None, "consecutive_poller_failures": 0,
            "next_poll_at": None, "status": status,
            "outcome_class": outcome_class,
            "completion_source": "remote_state", "completed_at": checked_at})
        updated = self.get_experiment(experiment_id)
        if updated:
            self.apply_experiment_outcome_to_claims(updated)
            self.add_event(
                "remote_completed",
                f"{updated.get('remote_system')} run "
                f"{updated.get('remote_run_id')} -> {state}",
                task_id=updated.get("task_id"))
        return updated

    def status(self, task_id: str | None = None) -> dict:
        counts = {}
        for table in ("tasks", "events", "claims", "experiments"):
            counts[table] = self.conn.execute(
                f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        metrics = {}
        for event_type in ("guard_block", "guard_blocked_attempt",
                           "guard_warn", "guard_override",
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
        if task_id is None:
            active = [row[0] for row in self.conn.execute(
                "SELECT task_id FROM tasks WHERE status='active'")]
            if len(active) == 1:
                task_id = active[0]
        return {
            "db_path": str(self.path),
            "kill_switch": "on" if self.kill_switch_on else "off",
            # observe_only is the capture preference that applies when
            # the kill switch is on; it is not effective otherwise.
            "observe_only": self.observe_only,
            "observe_only_effective": bool(
                self.kill_switch_on and self.observe_only),
            "counts": counts,
            "metrics": metrics,
            "task_id": task_id,
        }
