"""Reliability and privacy maintenance for the ledger database.

This module is deliberately independent of the CLI.  It provides backup and
restore, read-only integrity/privacy reporting, a redacted JSON export,
typed corruption errors, fail-open helpers for hooks, and small migration
safety helpers that a CLI (or a test) can compose.

Safety rules enforced here:

* Reports never migrate, repair, or otherwise mutate the database.
* Backup/restore use SQLite's online backup API (WAL-safe), verify the
  result with ``PRAGMA integrity_check``, and publish via a temporary file
  in the destination directory followed by an atomic rename/link.
* Existing destinations are never overwritten unless ``force=True``.
  A forced restore first preserves the current database as a timestamped
  pre-restore backup.
* Secret auditing reports counts and pattern categories only.  Matched
  values, row contents, and excerpts are never returned.
* No destructive auto-repair is performed anywhere in this module.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, TypeVar

from .db import SCHEMA_VERSION
from .redaction import contains_secret, redact

__all__ = [
    "MaintenanceError",
    "DatabaseNotFoundError",
    "CorruptDatabaseError",
    "InvalidLedgerDatabaseError",
    "DestinationExistsError",
    "SchemaVersionError",
    "default_backup_path",
    "backup_db",
    "restore_db",
    "open_checked",
    "try_open_checked",
    "fail_open_call",
    "integrity_report",
    "privacy_report",
    "retention_report",
    "secret_audit",
    "export_ledger",
    "database_snapshot",
    "compare_snapshots",
    "migration_safety_report",
]

PathLike = str | Path
T = TypeVar("T")

_SQLITE_HEADER = b"SQLite format 3\x00"
_REQUIRED_TABLES = (
    "tasks",
    "sessions",
    "events",
    "events_fts",
    "claims",
    "claim_versions",
    "experiments",
)
_FTS_SHADOW_SUFFIXES = ("data", "idx", "content", "docsize", "config")
_DB_SUFFIXES = {".db", ".sqlite", ".sqlite3", ".bak"}

_CORRUPT_GUIDANCE = (
    "Stop writers, hooks, and the poller before touching the file.",
    "Preserve the database file together with any -wal/-shm sidecars; "
    "copy them aside before attempting recovery.",
    "Restore a known-good backup with restore_db (force=True keeps a "
    "pre-restore copy of the current file).",
    "Do not delete the corrupt file until a restored database has been "
    "verified with integrity_report.",
)


# ---------------------------------------------------------------------------
# Typed errors
# ---------------------------------------------------------------------------

class MaintenanceError(Exception):
    """Base class for maintenance failures, carrying actionable guidance."""

    def __init__(self, message: str, *, path: PathLike | None = None,
                 guidance: Iterable[str] = ()) -> None:
        super().__init__(message)
        self.path = str(path) if path is not None else None
        self.guidance = list(guidance)

    def to_dict(self) -> dict[str, Any]:
        return {
            "error_type": type(self).__name__,
            "error": str(self),
            "path": self.path,
            "guidance": list(self.guidance),
        }


class DatabaseNotFoundError(MaintenanceError, FileNotFoundError):
    """The database (or backup) file does not exist."""


class CorruptDatabaseError(MaintenanceError):
    """The file is not a readable, structurally sound SQLite database."""


class InvalidLedgerDatabaseError(MaintenanceError):
    """The file is SQLite (or empty) but not a recognizable ledger database."""


class DestinationExistsError(MaintenanceError, FileExistsError):
    """Refusing to overwrite an existing destination without force=True."""


class SchemaVersionError(MaintenanceError):
    """The database schema is newer than this build understands."""


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _coerce_now(now: datetime | None) -> datetime:
    if now is None:
        return _utcnow()
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _timestamp_slug(now: datetime) -> str:
    return now.strftime("%Y%m%dT%H%M%SZ")


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _restrict_permissions(path: Path) -> None:
    """Best-effort owner-only permissions; backups/exports hold private data."""
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass  # e.g. some Windows filesystems; not fatal


def _fsync_file(path: Path) -> None:
    try:
        with open(path, "rb+") as handle:
            os.fsync(handle.fileno())
    except OSError:
        pass


def _fsync_dir(path: Path) -> None:
    if os.name == "nt":
        return
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _unique_path(path: Path) -> Path:
    """Return ``path`` or the first unused ``stem-2``/``stem-3`` variant."""
    if not path.exists():
        return path
    for index in range(2, 1000):
        candidate = path.with_name(f"{path.stem}-{index}{path.suffix}")
        if not candidate.exists():
            return candidate
    raise MaintenanceError(f"could not find an unused filename near {path}",
                           path=path)


def default_backup_path(db_path: PathLike, *, now: datetime | None = None) -> Path:
    """Timestamped backup path beside the database (not created)."""
    db = Path(db_path)
    suffix = db.suffix if db.suffix.lower() in _DB_SUFFIXES else ".db"
    stamp = _timestamp_slug(_coerce_now(now))
    return db.parent / f"{db.stem}-backup-{stamp}{suffix}"


def _resolve_destination(db_path: Path, dest: PathLike | None, *,
                         now: datetime, kind: str) -> tuple[Path, bool]:
    """Resolve a user destination to an exact file path.

    Returns ``(path, auto_named)``.  ``dest=None``, an existing directory, a
    trailing separator, or a suffix-less path all mean "directory; generate
    a timestamped name inside it".  Anything else is an exact file path.
    """
    if dest is None:
        if kind == "export":
            stamp = _timestamp_slug(now)
            return db_path.parent / f"{db_path.stem}-export-{stamp}.json", True
        return default_backup_path(db_path, now=now), True
    raw = str(dest)
    target = Path(dest)
    looks_like_dir = (
        target.is_dir()
        or raw.endswith(("/", os.sep))
        or target.suffix == ""
    )
    if looks_like_dir:
        stamp = _timestamp_slug(now)
        if kind == "export":
            name = f"{db_path.stem}-export-{stamp}.json"
        else:
            suffix = db_path.suffix if db_path.suffix.lower() in _DB_SUFFIXES else ".db"
            name = f"{db_path.stem}-backup-{stamp}{suffix}"
        return target / name, True
    return target, False


def _publish(temp_path: Path, dest: Path, *, force: bool) -> None:
    """Atomically move a verified temp file to its destination."""
    _restrict_permissions(temp_path)
    _fsync_file(temp_path)
    if force:
        os.replace(temp_path, dest)
    else:
        try:
            # link+unlink fails rather than overwriting if dest appeared
            # after our existence check (same directory, so same volume).
            os.link(temp_path, dest)
        except FileExistsError:
            raise DestinationExistsError(
                f"destination already exists: {dest} "
                "(pass force=True to overwrite)", path=dest) from None
        except OSError:
            if dest.exists():
                raise DestinationExistsError(
                    f"destination already exists: {dest} "
                    "(pass force=True to overwrite)", path=dest) from None
            os.replace(temp_path, dest)
        else:
            temp_path.unlink(missing_ok=True)
    _fsync_dir(dest.parent)


def _same_file(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return os.path.abspath(a) == os.path.abspath(b)


# ---------------------------------------------------------------------------
# Opening / verification
# ---------------------------------------------------------------------------

def _connect_raw(path: Path, *, read_only: bool) -> sqlite3.Connection:
    if read_only:
        uri = f"{path.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    else:
        conn = sqlite3.connect(str(path), timeout=5.0)
        conn.execute("PRAGMA query_only=ON")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=2000")
    return conn


def _connect_readonly(path: Path) -> sqlite3.Connection:
    """Read-only connection; falls back to query-only if WAL needs recovery.

    A read-only open can fail when a hot WAL exists without a usable -shm.
    The fallback opens read/write but sets ``query_only`` and never migrates
    or writes, so reports stay side-effect free apart from WAL recovery.
    """
    try:
        conn = _connect_raw(path, read_only=True)
        conn.execute("SELECT name FROM sqlite_master LIMIT 1").fetchone()
        return conn
    except sqlite3.Error:
        try:
            conn.close()  # type: ignore[possibly-undefined]
        except Exception:
            pass
        return _connect_raw(path, read_only=False)


def _check_header(path: Path) -> None:
    size = path.stat().st_size
    if size == 0:
        raise InvalidLedgerDatabaseError(
            f"database file is empty (not an initialized ledger): {path}",
            path=path,
            guidance=("Run ledger init to create a database, or restore a "
                      "known-good backup.",))
    with open(path, "rb") as handle:
        header = handle.read(len(_SQLITE_HEADER))
    if header != _SQLITE_HEADER:
        raise CorruptDatabaseError(
            f"file is not a SQLite database (bad header): {path}",
            path=path, guidance=_CORRUPT_GUIDANCE)


def _table_names(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type IN ('table','view')"
        " ORDER BY name").fetchall()
    virtual = [r[0] for r in rows
               if r[1] and r[1].lstrip().upper().startswith("CREATE VIRTUAL TABLE")]
    shadows = {f"{vt}_{suffix}" for vt in virtual
               for suffix in _FTS_SHADOW_SUFFIXES}
    return [r[0] for r in rows
            if not r[0].startswith("sqlite_") and r[0] not in shadows]


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [row[1] for row in conn.execute(
        f"PRAGMA table_info({_quote_ident(table)})")]


def _integrity_messages(conn: sqlite3.Connection, *, quick: bool = False,
                        limit: int = 20) -> list[str]:
    pragma = "quick_check" if quick else "integrity_check"
    rows = conn.execute(f"PRAGMA {pragma}({int(limit) + 1})").fetchall()
    return [str(row[0]) for row in rows]


def _verify_file(path: Path, *, require_ledger: bool = True,
                 full_check: bool = True,
                 skip_integrity: bool = False) -> dict[str, Any]:
    """Verify a database file, raising typed errors on failure.

    Returns schema/table facts on success.  Foreign-key violations and FTS
    drift are reported by :func:`integrity_report` but do not block backup
    or restore: refusing to back up an imperfect database would make
    recovery harder, not safer.
    """
    if not path.exists():
        raise DatabaseNotFoundError(f"database not found: {path}", path=path,
                                    guidance=("Check the --db path and "
                                              "AGENT_WORK_LEDGER_DB.",))
    if path.is_dir():
        raise InvalidLedgerDatabaseError(
            f"database path is a directory: {path}", path=path)
    _check_header(path)
    try:
        conn = _connect_readonly(path)
    except sqlite3.Error as exc:
        raise CorruptDatabaseError(
            f"cannot open database {path}: {exc}", path=path,
            guidance=_CORRUPT_GUIDANCE) from exc
    try:
        try:
            messages = (["ok"] if skip_integrity else
                        _integrity_messages(conn, quick=not full_check))
            schema_version = int(
                conn.execute("PRAGMA user_version").fetchone()[0])
            tables = _table_names(conn)
        except sqlite3.Error as exc:
            raise CorruptDatabaseError(
                f"database is corrupt or unreadable {path}: {exc}",
                path=path, guidance=_CORRUPT_GUIDANCE) from exc
    finally:
        conn.close()
    if messages != ["ok"]:
        raise CorruptDatabaseError(
            f"SQLite integrity check failed for {path}: "
            + "; ".join(messages[:5]),
            path=path, guidance=_CORRUPT_GUIDANCE)
    missing = [t for t in _REQUIRED_TABLES if t not in tables]
    if require_ledger and missing:
        raise InvalidLedgerDatabaseError(
            f"not a ledger database {path}: missing tables "
            f"{', '.join(missing)}",
            path=path,
            guidance=("Initialize with ledger init, migrate a legacy "
                      "database by opening it with the ledger once, or "
                      "restore a known-good backup.",))
    return {"schema_version": schema_version, "tables": tables,
            "missing_tables": missing, "integrity_check": "ok"}


def open_checked(db_path: PathLike, *, read_only: bool = False,
                 check: str = "quick") -> sqlite3.Connection:
    """Open a ledger database, raising a typed error if it is corrupt.

    Unlike ``db.connect`` this never migrates.  ``check`` is ``"quick"``
    (default), ``"full"`` (integrity_check), or ``"none"`` (header and
    schema probe only).  The caller owns and must close the connection.
    """
    if check not in ("quick", "full", "none"):
        raise ValueError(f"check must be 'quick', 'full', or 'none', got {check!r}")
    path = Path(db_path)
    if str(db_path) == ":memory:":
        raise ValueError("open_checked requires a filesystem database path")
    _verify_file(path, require_ledger=True, full_check=(check == "full"),
                 skip_integrity=(check == "none"))
    try:
        conn = _connect_raw(path, read_only=read_only)
        if not read_only:
            conn.execute("PRAGMA query_only=OFF")
            conn.execute("PRAGMA foreign_keys=ON")
            try:
                conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.DatabaseError:
                pass
        return conn
    except sqlite3.Error as exc:
        raise CorruptDatabaseError(
            f"cannot open database {path}: {exc}", path=path,
            guidance=_CORRUPT_GUIDANCE) from exc


def try_open_checked(db_path: PathLike, *, read_only: bool = False,
                     check: str = "quick",
                     ) -> tuple[sqlite3.Connection | None, dict[str, Any] | None]:
    """Fail-open variant of :func:`open_checked` for hooks.

    Returns ``(connection, None)`` on success and ``(None, error_dict)`` on
    any maintenance/OS/SQLite failure, so a hook can allow execution and
    record degraded coverage instead of breaking the user's work.
    """
    try:
        return open_checked(db_path, read_only=read_only, check=check), None
    except MaintenanceError as exc:
        return None, exc.to_dict()
    except (sqlite3.Error, OSError) as exc:  # pragma: no cover - defensive
        return None, {"error_type": type(exc).__name__, "error": str(exc),
                      "path": str(db_path), "guidance": list(_CORRUPT_GUIDANCE)}


def fail_open_call(fn: Callable[[], T], *, default: T | None = None,
                   ) -> tuple[T | None, dict[str, Any] | None]:
    """Run ``fn`` fail-open: ``(result, None)`` or ``(default, error_dict)``.

    Intended for hook paths where a ledger failure must allow the user's
    command to proceed.  KeyboardInterrupt/SystemExit are not swallowed.
    """
    try:
        return fn(), None
    except MaintenanceError as exc:
        return default, exc.to_dict()
    except Exception as exc:  # fail open, always (mirrors hooks.handle_hook)
        return default, {"error_type": type(exc).__name__, "error": str(exc),
                         "path": None, "guidance": list(_CORRUPT_GUIDANCE)}


# ---------------------------------------------------------------------------
# Backup / restore
# ---------------------------------------------------------------------------

def _sqlite_backup(source: Path, temp_dest: Path) -> None:
    """Copy ``source`` to ``temp_dest`` via the SQLite online backup API."""
    src = _connect_readonly(source)
    try:
        dst = sqlite3.connect(str(temp_dest), timeout=5.0)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def _temp_sibling(dest: Path, prefix: str) -> Path:
    fd, name = tempfile.mkstemp(dir=str(dest.parent), prefix=prefix,
                                suffix=".tmp")
    os.close(fd)
    return Path(name)


def backup_db(db_path: PathLike, dest: PathLike | None = None, *,
              force: bool = False,
              now: datetime | None = None) -> dict[str, Any]:
    """Back up the ledger database, verifying integrity before and after.

    ``dest=None`` creates a timestamped file beside the database.  A
    directory (existing, trailing separator, or suffix-less) receives a
    timestamped file inside it; auto-generated names never overwrite.  An
    exact file destination that already exists is refused unless
    ``force=True``.  Raises typed :class:`MaintenanceError` subclasses and
    leaves no partial destination on failure.
    """
    source = Path(db_path)
    moment = _coerce_now(now)
    _verify_file(source, require_ledger=True, full_check=True)
    dest_path, auto_named = _resolve_destination(
        source, dest, now=moment, kind="backup")
    if _same_file(source, dest_path):
        raise MaintenanceError(
            "backup destination must differ from the source database",
            path=dest_path)
    if auto_named:
        dest_path = _unique_path(dest_path)
        force = False
    elif dest_path.exists() and not force:
        raise DestinationExistsError(
            f"backup destination already exists: {dest_path} "
            "(pass force=True to overwrite)", path=dest_path)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = _temp_sibling(dest_path, ".ledger-backup-")
    try:
        try:
            _sqlite_backup(source, temp_path)
        except sqlite3.Error as exc:
            raise CorruptDatabaseError(
                f"backup failed while reading {source}: {exc}",
                path=source, guidance=_CORRUPT_GUIDANCE) from exc
        verified = _verify_file(temp_path, require_ledger=True,
                                full_check=True)
        _publish(temp_path, dest_path, force=force)
    finally:
        temp_path.unlink(missing_ok=True)
    warnings: list[str] = []
    if verified["schema_version"] > SCHEMA_VERSION:
        warnings.append(
            f"schema version {verified['schema_version']} is newer than "
            f"supported version {SCHEMA_VERSION}; restore will require "
            "allow_newer_schema=True or a newer build")
    elif verified["schema_version"] < SCHEMA_VERSION:
        warnings.append(
            f"schema version {verified['schema_version']} is older than "
            f"current version {SCHEMA_VERSION}; it will migrate on next open")
    return {
        "ok": True,
        "source": str(source),
        "backup_path": str(dest_path),
        "destination": str(dest_path),
        "size_bytes": dest_path.stat().st_size,
        "schema_version": verified["schema_version"],
        "expected_schema_version": SCHEMA_VERSION,
        "integrity_check": "ok",
        "created_at": moment.isoformat(),
        "overwritten": bool(force),
        "warnings": warnings,
    }


def _preserve_current(target: Path, *, now: datetime) -> Path:
    """Preserve the current target before a forced restore.

    Uses a verified SQLite backup when the current file is readable;
    otherwise falls back to a raw byte copy (plus -wal/-shm sidecars) so a
    corrupt current database is still preserved for forensics.
    """
    stamp = _timestamp_slug(now)
    suffix = target.suffix if target.suffix.lower() in _DB_SUFFIXES else ".db"
    safety = _unique_path(
        target.parent / f"{target.stem}-pre-restore-{stamp}{suffix}")
    try:
        backup_db(target, safety, now=now)
        return safety
    except MaintenanceError:
        pass
    shutil.copyfile(target, safety)
    _restrict_permissions(safety)
    for sidecar in ("-wal", "-shm", "-journal"):
        extra = Path(str(target) + sidecar)
        if extra.exists():
            shutil.copyfile(extra, Path(str(safety) + sidecar))
    return safety


def restore_db(backup: PathLike, db_path: PathLike, *,
               force: bool = False,
               allow_newer_schema: bool = False,
               now: datetime | None = None) -> dict[str, Any]:
    """Restore ``backup`` onto ``db_path`` after verifying the backup.

    Refuses to overwrite an existing database unless ``force=True``; a
    forced restore first writes a timestamped pre-restore backup beside
    the target.  A corrupt/invalid backup raises a typed error and leaves
    the target untouched.  Backups with a schema newer than this build are
    refused unless ``allow_newer_schema=True``.  The restored file is not
    migrated here; an older schema migrates on next normal open.  Stop
    writers/hooks before restoring: stale -wal/-shm/-journal sidecars of
    the replaced database are removed after a successful restore.
    """
    backup_path = Path(backup)
    target = Path(db_path)
    moment = _coerce_now(now)
    if _same_file(backup_path, target):
        raise MaintenanceError(
            "backup and target database are the same file", path=target)
    if target.is_dir():
        raise InvalidLedgerDatabaseError(
            f"target database path is a directory: {target}", path=target)
    if target.exists() and not force:
        raise DestinationExistsError(
            f"target database already exists: {target} "
            "(pass force=True to replace it; a pre-restore backup is kept)",
            path=target)
    info = _verify_file(backup_path, require_ledger=True, full_check=True)
    if info["schema_version"] > SCHEMA_VERSION and not allow_newer_schema:
        raise SchemaVersionError(
            f"backup schema version {info['schema_version']} is newer than "
            f"supported version {SCHEMA_VERSION}: {backup_path}",
            path=backup_path,
            guidance=("Upgrade agent-work-ledger, or pass "
                      "allow_newer_schema=True only if you accept that "
                      "this build may not understand the data.",))
    target.parent.mkdir(parents=True, exist_ok=True)
    temp_path = _temp_sibling(target, ".ledger-restore-")
    safety_path: Path | None = None
    try:
        try:
            _sqlite_backup(backup_path, temp_path)
        except sqlite3.Error as exc:
            raise CorruptDatabaseError(
                f"restore failed while reading backup {backup_path}: {exc}",
                path=backup_path, guidance=_CORRUPT_GUIDANCE) from exc
        verified = _verify_file(temp_path, require_ledger=True,
                                full_check=True)
        if target.exists():
            safety_path = _preserve_current(target, now=moment)
        _publish(temp_path, target, force=True)
    finally:
        temp_path.unlink(missing_ok=True)
    warnings: list[str] = []
    for sidecar in ("-wal", "-shm", "-journal"):
        stale = Path(str(target) + sidecar)
        if stale.exists():
            try:
                stale.unlink()
            except OSError as exc:
                warnings.append(
                    f"could not remove stale sidecar {stale}: {exc}; "
                    "remove it manually before opening the database")
    if verified["schema_version"] < SCHEMA_VERSION:
        warnings.append(
            f"restored schema version {verified['schema_version']} is older "
            f"than current version {SCHEMA_VERSION}; it will migrate on "
            "next open (back up again first if you need the old format)")
    return {
        "ok": True,
        "backup_path": str(backup_path),
        "db_path": str(target),
        "destination": str(target),
        "size_bytes": target.stat().st_size,
        "schema_version": verified["schema_version"],
        "expected_schema_version": SCHEMA_VERSION,
        "integrity_check": "ok",
        "restored_at": moment.isoformat(),
        "overwritten": safety_path is not None,
        "safety_backup_path": str(safety_path) if safety_path else None,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Integrity report
# ---------------------------------------------------------------------------

def _fts_consistency(conn: sqlite3.Connection, tables: list[str],
                     sample_limit: int) -> dict[str, Any]:
    result: dict[str, Any] = {
        "present": "events_fts" in tables,
        "events_count": None,
        "fts_count": None,
        "missing_fts_rows": None,
        "orphan_fts_rows": None,
        "duplicate_fts_event_ids": None,
        "sample_checked": 0,
        "sample_text_mismatches": 0,
        "consistent": False,
    }
    if "events" not in tables or "events_fts" not in tables:
        return result
    result["events_count"] = conn.execute(
        "SELECT COUNT(*) FROM events").fetchone()[0]
    result["fts_count"] = conn.execute(
        "SELECT COUNT(*) FROM events_fts").fetchone()[0]
    result["missing_fts_rows"] = conn.execute(
        "SELECT COUNT(*) FROM events e WHERE NOT EXISTS"
        " (SELECT 1 FROM events_fts f WHERE f.event_id = e.event_id)"
    ).fetchone()[0]
    result["orphan_fts_rows"] = conn.execute(
        "SELECT COUNT(*) FROM events_fts f WHERE NOT EXISTS"
        " (SELECT 1 FROM events e WHERE e.event_id = f.event_id)"
    ).fetchone()[0]
    result["duplicate_fts_event_ids"] = conn.execute(
        "SELECT COUNT(*) FROM (SELECT event_id FROM events_fts"
        " GROUP BY event_id HAVING COUNT(*) > 1)").fetchone()[0]
    rows = conn.execute(
        "SELECT e.text, f.text FROM events e"
        " JOIN events_fts f ON f.event_id = e.event_id"
        " ORDER BY e.event_id LIMIT ?", (sample_limit,)).fetchall()
    result["sample_checked"] = len(rows)
    result["sample_text_mismatches"] = sum(
        1 for event_text, fts_text in rows if event_text != fts_text)
    result["consistent"] = (
        result["missing_fts_rows"] == 0
        and result["orphan_fts_rows"] == 0
        and result["duplicate_fts_event_ids"] == 0
        and result["sample_text_mismatches"] == 0)
    return result


def integrity_report(db_path: PathLike, *,
                     fts_sample_limit: int = 100) -> dict[str, Any]:
    """Read-only structural health report; never raises for a bad database.

    Covers SQLite ``integrity_check`` and ``foreign_key_check``, schema
    version versus this build, per-table row counts, missing required
    tables, and FTS5 consistency (missing/orphan/duplicate rows plus a
    deterministic text-comparison sample).  ``guidance`` is actionable and
    non-destructive: this function never repairs anything itself.
    """
    if fts_sample_limit < 0:
        raise ValueError("fts_sample_limit must be >= 0")
    path = Path(db_path)
    report: dict[str, Any] = {
        "ok": False,
        "db_path": str(path),
        "exists": path.exists(),
        "size_bytes": path.stat().st_size if path.exists() and path.is_file() else None,
        "schema_version": None,
        "expected_schema_version": SCHEMA_VERSION,
        "schema_status": "unknown",
        "integrity_check": {"ok": False, "messages": [], "truncated": False},
        "foreign_key_check": {"ok": False, "violation_count": None,
                              "sample": []},
        "table_counts": {},
        "missing_tables": list(_REQUIRED_TABLES),
        "fts": {"present": False, "consistent": False},
        "journal_mode": None,
        "page_count": None,
        "freelist_count": None,
        "warnings": [],
        "guidance": [],
        "error": None,
    }
    if not path.exists():
        report["schema_status"] = "missing"
        report["error"] = f"database not found: {path}"
        report["guidance"] = [
            "Check the --db path and AGENT_WORK_LEDGER_DB.",
            "Run ledger init to create a database, or restore a backup.",
        ]
        return report
    if path.is_dir():
        report["error"] = f"database path is a directory: {path}"
        report["guidance"] = ["Point --db at the ledger.db file itself."]
        return report
    try:
        _check_header(path)
    except MaintenanceError as exc:
        report["error"] = str(exc)
        report["guidance"] = list(exc.guidance)
        if isinstance(exc, InvalidLedgerDatabaseError):
            report["schema_status"] = "missing"
        return report
    try:
        conn = _connect_readonly(path)
    except sqlite3.Error as exc:
        report["error"] = f"cannot open database: {exc}"
        report["guidance"] = list(_CORRUPT_GUIDANCE)
        return report
    try:
        try:
            messages = _integrity_messages(conn, limit=20)
            report["integrity_check"] = {
                "ok": messages == ["ok"],
                "messages": messages[:20],
                "truncated": len(messages) > 20,
            }
            fk_rows = conn.execute("PRAGMA foreign_key_check").fetchall()
            report["foreign_key_check"] = {
                "ok": not fk_rows,
                "violation_count": len(fk_rows),
                "sample": [
                    {"table": r[0], "rowid": r[1], "parent_table": r[2],
                     "fk_index": r[3]}
                    for r in fk_rows[:20]
                ],
            }
            schema_version = int(
                conn.execute("PRAGMA user_version").fetchone()[0])
            report["schema_version"] = schema_version
            if schema_version == SCHEMA_VERSION:
                report["schema_status"] = "current"
            elif schema_version == 0:
                report["schema_status"] = "missing"
            elif schema_version < SCHEMA_VERSION:
                report["schema_status"] = "older"
            else:
                report["schema_status"] = "newer"
            tables = _table_names(conn)
            report["missing_tables"] = [
                t for t in _REQUIRED_TABLES if t not in tables]
            counts: dict[str, int | None] = {}
            for table in tables:
                try:
                    counts[table] = conn.execute(
                        f"SELECT COUNT(*) FROM {_quote_ident(table)}"
                    ).fetchone()[0]
                except sqlite3.Error:
                    counts[table] = None
            report["table_counts"] = counts
            report["fts"] = _fts_consistency(conn, tables, fts_sample_limit)
            for key, pragma in (("journal_mode", "journal_mode"),
                                ("page_count", "page_count"),
                                ("freelist_count", "freelist_count")):
                try:
                    report[key] = conn.execute(
                        f"PRAGMA {pragma}").fetchone()[0]
                except sqlite3.Error:
                    report[key] = None
        except sqlite3.Error as exc:
            report["error"] = f"database is corrupt or unreadable: {exc}"
            report["guidance"] = list(_CORRUPT_GUIDANCE)
            return report
    finally:
        conn.close()

    guidance: list[str] = []
    warnings: list[str] = []
    if not report["integrity_check"]["ok"]:
        guidance.extend(_CORRUPT_GUIDANCE)
    if not report["foreign_key_check"]["ok"]:
        guidance.append(
            "Foreign-key violations exist; back up first, then inspect the "
            "named tables and restore a known-good backup if the rows "
            "cannot be explained. No automatic repair was attempted.")
    if report["missing_tables"]:
        guidance.append(
            "Required ledger tables are missing "
            f"({', '.join(report['missing_tables'])}); initialize a new "
            "database or restore a known-good backup instead of writing "
            "to this file.")
    if report["schema_status"] == "older":
        warnings.append(
            f"schema version {report['schema_version']} predates current "
            f"version {SCHEMA_VERSION}")
        guidance.append(
            "Back up with backup_db, then open the database with the "
            "ledger once to run the additive migration.")
    elif report["schema_status"] == "newer":
        guidance.append(
            f"Schema version {report['schema_version']} is newer than "
            f"supported version {SCHEMA_VERSION}; upgrade "
            "agent-work-ledger instead of downgrading the database.")
    elif report["schema_status"] == "missing" and not report["missing_tables"]:
        warnings.append("user_version is 0 although ledger tables exist")
        guidance.append(
            "Back up first, then open the database with the ledger once so "
            "the schema version is stamped by migration.")
    fts = report["fts"]
    if fts.get("present") and not fts.get("consistent"):
        guidance.append(
            "FTS index disagrees with events (missing/orphan/duplicate "
            "rows or sampled text mismatch). Back up first, then rebuild "
            "events_fts from events in a maintenance window or restore a "
            "known-good backup; search results may be incomplete until "
            "then. No automatic repair was attempted.")
    if report["freelist_count"]:
        warnings.append(
            f"{report['freelist_count']} freelist pages; VACUUM is "
            "optional and should only run after a verified backup")
    report["warnings"] = warnings
    report["guidance"] = guidance
    report["ok"] = bool(
        report["integrity_check"]["ok"]
        and report["foreign_key_check"]["ok"]
        and not report["missing_tables"]
        and report["schema_status"] in ("current", "older")
        and fts.get("consistent"))
    return report


# ---------------------------------------------------------------------------
# Privacy / retention reporting and secret audit
# ---------------------------------------------------------------------------

# Category patterns mirror redaction.py but are named and exclude the
# "[REDACTED]" placeholder so already-redacted text is not flagged.  The
# authoritative per-field verdict also consults redaction.contains_secret.
_SECRET_CATEGORIES: list[tuple[str, re.Pattern[str]]] = [
    ("private_key", re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----", re.S)),
    ("authorization_header", re.compile(
        r"(?i)\bauthorization\s*:\s*(?:bearer|basic)\s+"
        r"(?!\s*\[REDACTED\])[A-Za-z0-9._\-+/=]+")),
    ("bearer_token", re.compile(
        r"(?i)\bbearer\s+(?!\s*\[REDACTED\])[A-Za-z0-9._\-]{10,}")),
    ("jwt", re.compile(
        r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")),
    ("aws_access_key_id", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
    ("databricks_token", re.compile(r"\bdapi[0-9a-f]{16,}\b")),
    ("github_token", re.compile(
        r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{10,}\b")),
    ("prefixed_api_key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b")),
    ("connection_string_password", re.compile(
        r"[a-zA-Z][a-zA-Z0-9+.-]{0,31}://[^/\s:@]{1,128}:"
        r"(?!\[REDACTED\]@)[^@\s]{1,256}@")),
    ("azure_connection_string", re.compile(
        r"(?i)\b(?:AccountKey|SharedAccessKey|SharedAccessSignature|"
        r"Password|Pwd)\s*=\s*(?!\s*\[REDACTED\])[^;\s]+")),
    ("secret_assignment", re.compile(
        r"(?i)\b[A-Z0-9_]{0,64}?(?:TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|"
        r"ACCESS_KEY|PRIVATE_KEY|CLIENT_SECRET|SESSION|COOKIE|CREDENTIAL)"
        r"[A-Z0-9_]{0,64}\s*[=:]\s*"
        r"(?:\"(?!\[REDACTED\]\")[^\"]*\"|'(?!\[REDACTED\]')[^']*'"
        r"|(?!\s*\[REDACTED\](?:\s|,|;|$))[^\s,;]+)")),
    ("api_key_header", re.compile(
        r"(?i)\b(?:x-)?api[-_]?key\s*[:=]\s*(?!\s*\[REDACTED\])[^\s,;]+")),
    ("auth_token_assignment", re.compile(
        r"(?i)\b(?:auth|access|refresh|id)[-_]?token\s*[:=]\s*"
        r"(?!\s*\[REDACTED\])[^\s,;]+")),
    ("cookie_header", re.compile(
        r"(?i)\bcookie\s*:\s*(?!\s*\[REDACTED\](?:\s|$))[^\n]+")),
]

# Text-bearing columns scanned for leaked secrets.  Columns that do not
# exist in an older schema are skipped and reported.
_SECRET_SCAN_COLUMNS: dict[str, tuple[str, ...]] = {
    "events": ("text", "payload_json"),
    "events_fts": ("text",),
    "claim_versions": ("statement", "evidence_identity_json",
                       "evidence_event_ids_json", "transition_reason"),
    "tasks": ("title", "objective", "next_action", "repo_path"),
    "experiments": ("command", "identity_json", "remote_run_metadata_json",
                    "remote_context_json", "poller_error",
                    "abandoned_reason", "cancelled_reason"),
    "correction_candidates": ("text",),
    "settings": ("value",),
}

_AGE_COLUMNS: dict[str, str] = {
    "events": "created_at",
    "claims": "created_at",
    "claim_versions": "created_at",
    "experiments": "started_at",
    "tasks": "created_at",
    "sessions": "started_at",
    "correction_candidates": "created_at",
    "overrides": "created_at",
}


def _parse_timestamp(value: Any) -> datetime | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _open_for_report(path: Path) -> sqlite3.Connection:
    """Verified read-only connection for privacy/export/snapshot reads."""
    _verify_file(path, require_ledger=True, full_check=True)
    try:
        return _connect_readonly(path)
    except sqlite3.Error as exc:
        raise CorruptDatabaseError(
            f"cannot open database {path}: {exc}", path=path,
            guidance=_CORRUPT_GUIDANCE) from exc


def secret_audit(db_path: PathLike) -> dict[str, Any]:
    """Scan stored text for secret patterns; report counts only.

    Matched values are never returned, logged, or included in errors.
    ``category_hits`` counts pattern occurrences and categories may overlap
    (one credential can match two patterns); ``fields_with_secrets`` and
    per-table ``rows_with_secrets`` are the distinct counts.  Already
    redacted ``[REDACTED]`` placeholders do not count as findings.
    Raises typed errors for a missing/corrupt/non-ledger database.
    """
    path = Path(db_path)
    conn = _open_for_report(path)
    try:
        tables = _table_names(conn)
        per_table: dict[str, Any] = {}
        category_hits: dict[str, int] = {}
        total_fields = 0
        total_rows = 0
        scanned_rows = 0
        skipped: list[str] = []
        for table, wanted in _SECRET_SCAN_COLUMNS.items():
            if table not in tables:
                skipped.append(table)
                continue
            existing = _columns(conn, table)
            columns = [c for c in wanted if c in existing]
            skipped.extend(f"{table}.{c}" for c in wanted if c not in existing)
            if not columns:
                continue
            column_fields = {c: 0 for c in columns}
            table_categories: dict[str, int] = {}
            rows_scanned = 0
            rows_with = 0
            select = ", ".join(_quote_ident(c) for c in columns)
            cursor = conn.execute(
                f"SELECT {select} FROM {_quote_ident(table)}")
            while True:
                batch = cursor.fetchmany(500)
                if not batch:
                    break
                for row in batch:
                    rows_scanned += 1
                    row_flagged = False
                    for column, value in zip(columns, row):
                        if value is None:
                            continue
                        text = value if isinstance(value, str) else str(value)
                        hits = 0
                        for category, pattern in _SECRET_CATEGORIES:
                            found = len(pattern.findall(text))
                            if found:
                                hits += found
                                category_hits[category] = (
                                    category_hits.get(category, 0) + found)
                                table_categories[category] = (
                                    table_categories.get(category, 0) + found)
                        # contains_secret is a drift safety net, but it
                        # cannot distinguish a "[REDACTED]" placeholder
                        # followed by more text (e.g. a redacted Cookie
                        # header) from a live secret; in fields that
                        # contain placeholders, rely on the categories,
                        # which exclude placeholders but still catch real
                        # secrets elsewhere in the same field.
                        if hits or ("[REDACTED]" not in text
                                    and contains_secret(text)):
                            if not hits:
                                category_hits["uncategorized"] = (
                                    category_hits.get("uncategorized", 0) + 1)
                                table_categories["uncategorized"] = (
                                    table_categories.get("uncategorized", 0) + 1)
                            column_fields[column] += 1
                            total_fields += 1
                            row_flagged = True
                    if row_flagged:
                        rows_with += 1
            per_table[table] = {
                "rows_scanned": rows_scanned,
                "rows_with_secrets": rows_with,
                "fields_with_secrets_by_column": column_fields,
                "category_hits": table_categories,
            }
            scanned_rows += rows_scanned
            total_rows += rows_with
    finally:
        conn.close()
    findings = total_fields > 0
    return {
        "ok": not findings,
        "db_path": str(path),
        "rows_scanned": scanned_rows,
        "rows_with_secrets": total_rows,
        "fields_with_secrets": total_fields,
        "category_hits": category_hits,
        "tables": per_table,
        "skipped": skipped,
        "values_included": False,
        "guidance": ([
            "Treat every flagged credential as exposed: rotate or revoke "
            "it at the provider first.",
            "Backups and exports made from this database may contain the "
            "same values; protect or destroy them accordingly.",
            "Remove or redact the flagged rows (counts above identify the "
            "table/column, never the value), then re-run the audit until "
            "it reports zero findings.",
        ] if findings else []),
    }


def _age_buckets(conn: sqlite3.Connection, tables: list[str], *,
                 now: datetime,
                 bucket_days: tuple[int, ...]) -> dict[str, Any]:
    labels: list[str] = []
    lower = 0
    for bound in bucket_days:
        labels.append(f"{lower}_{bound}d" if lower == 0
                      else f"{lower + 1}_{bound}d")
        lower = bound
    labels.append(f"over_{bucket_days[-1]}d" if bucket_days else "any_age")
    result: dict[str, Any] = {}
    for table, column in _AGE_COLUMNS.items():
        if table not in tables or column not in _columns(conn, table):
            result[table] = {"total": None, "buckets": {}, "oldest": None,
                             "newest": None}
            continue
        buckets = {label: 0 for label in labels}
        buckets["future"] = 0
        buckets["unknown"] = 0
        total = 0
        oldest: datetime | None = None
        newest: datetime | None = None
        cursor = conn.execute(
            f"SELECT {_quote_ident(column)} FROM {_quote_ident(table)}")
        while True:
            batch = cursor.fetchmany(1000)
            if not batch:
                break
            for (value,) in batch:
                total += 1
                parsed = _parse_timestamp(value)
                if parsed is None:
                    buckets["unknown"] += 1
                    continue
                oldest = parsed if oldest is None else min(oldest, parsed)
                newest = parsed if newest is None else max(newest, parsed)
                age_days = (now - parsed).total_seconds() / 86400.0
                if age_days < 0:
                    buckets["future"] += 1
                    continue
                placed = False
                for bound, label in zip(bucket_days, labels):
                    if age_days <= bound:
                        buckets[label] += 1
                        placed = True
                        break
                if not placed:
                    buckets[labels[-1]] += 1
        result[table] = {
            "total": total,
            "buckets": buckets,
            "oldest": oldest.isoformat() if oldest else None,
            "newest": newest.isoformat() if newest else None,
        }
    return result


def _retention_preview(conn: sqlite3.Connection, *, days: int,
                       now: datetime) -> dict[str, Any]:
    """Mirror core.Ledger.retention_run eligibility without deleting."""
    cutoff = now - timedelta(days=days)
    cutoff_iso = cutoff.isoformat()
    eligible = conn.execute(
        "SELECT COUNT(*) FROM events e LEFT JOIN tasks t"
        " ON t.task_id = e.task_id WHERE e.created_at < ?"
        " AND COALESCE(t.pinned, 0) = 0", (cutoff_iso,)).fetchone()[0]
    pinned_exempt = conn.execute(
        "SELECT COUNT(*) FROM events e JOIN tasks t ON t.task_id = e.task_id"
        " WHERE e.created_at < ? AND COALESCE(t.pinned, 0) != 0",
        (cutoff_iso,)).fetchone()[0]
    pinned_tasks = conn.execute(
        "SELECT COUNT(*) FROM tasks WHERE COALESCE(pinned, 0) != 0"
    ).fetchone()[0]
    return {
        "retention_days": days,
        "cutoff": cutoff_iso,
        "events_eligible_for_deletion": eligible,
        "old_events_on_pinned_tasks_exempt": pinned_exempt,
        "pinned_tasks": pinned_tasks,
        "note": ("Preview only; nothing was deleted. Claims and "
                 "experiments are retained by retention. Deletion stays "
                 "with the existing retention_run/delete_task core paths "
                 "so this module does not duplicate destructive logic."),
    }


def retention_report(db_path: PathLike, *, days: int = 90,
                     now: datetime | None = None) -> dict[str, Any]:
    """Non-destructive retention preview (see core retention for deletion)."""
    if days < 0:
        raise ValueError("days must be >= 0")
    path = Path(db_path)
    moment = _coerce_now(now)
    conn = _open_for_report(path)
    try:
        preview = _retention_preview(conn, days=days, now=moment)
    finally:
        conn.close()
    return {"ok": True, "db_path": str(path),
            "generated_at": moment.isoformat(), **preview}


def privacy_report(db_path: PathLike, *, retention_days: int = 90,
                   age_bucket_days: tuple[int, ...] = (7, 30, 90, 365),
                   now: datetime | None = None) -> dict[str, Any]:
    """Age/retention counts plus the secret audit, values never included.

    Read-only and non-migrating.  ``ok`` is False only when secret-pattern
    findings exist; old data alone is reported, not treated as a failure.
    Raises typed errors for a missing/corrupt/non-ledger database (use
    :func:`integrity_report` for a non-raising diagnosis of those).
    """
    if retention_days < 0:
        raise ValueError("retention_days must be >= 0")
    if any(b < 0 for b in age_bucket_days) or list(age_bucket_days) != sorted(
            set(age_bucket_days)):
        raise ValueError("age_bucket_days must be strictly increasing, >= 0")
    path = Path(db_path)
    moment = _coerce_now(now)
    conn = _open_for_report(path)
    try:
        tables = _table_names(conn)
        ages = _age_buckets(conn, tables, now=moment,
                            bucket_days=tuple(age_bucket_days))
        retention = _retention_preview(conn, days=retention_days, now=moment)
        schema_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()
    audit = secret_audit(path)
    guidance: list[str] = list(audit["guidance"])
    if retention["events_eligible_for_deletion"]:
        guidance.append(
            f"{retention['events_eligible_for_deletion']} events are older "
            f"than {retention_days} days on unpinned tasks; back up first, "
            "then use the existing retention command if you want them "
            "deleted. This report deleted nothing.")
    return {
        "ok": audit["ok"],
        "db_path": str(path),
        "generated_at": moment.isoformat(),
        "schema_version": schema_version,
        "age": ages,
        "retention": retention,
        "secret_audit": audit,
        "guidance": guidance,
    }


# ---------------------------------------------------------------------------
# Redacted export
# ---------------------------------------------------------------------------

# Columns never exported even in redacted form.
_EXPORT_DROP_COLUMNS = {"overrides": {"token_hash"}}


def export_ledger(db_path: PathLike, dest: PathLike | None = None, *,
                  force: bool = False,
                  now: datetime | None = None) -> dict[str, Any]:
    """Export all ledger tables to JSON with every string redacted.

    ``dest`` semantics match :func:`backup_db` (``None``/directory gets a
    timestamped ``.json`` name; exact files refuse overwrite without
    ``force=True``).  FTS shadow tables and the redundant ``events_fts``
    copy are omitted; ``overrides.token_hash`` is dropped.  Redaction is
    always on: there is deliberately no plaintext-secret export mode.
    The file is written atomically with owner-only permissions.
    """
    source = Path(db_path)
    moment = _coerce_now(now)
    conn = _open_for_report(source)
    dest_path, auto_named = _resolve_destination(
        source, dest, now=moment, kind="export")
    if _same_file(source, dest_path):
        conn.close()
        raise MaintenanceError(
            "export destination must differ from the source database",
            path=dest_path)
    if auto_named:
        dest_path = _unique_path(dest_path)
        force = False
    elif dest_path.exists() and not force:
        conn.close()
        raise DestinationExistsError(
            f"export destination already exists: {dest_path} "
            "(pass force=True to overwrite)", path=dest_path)
    counts: dict[str, int] = {}
    try:
        schema_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        tables = [t for t in _table_names(conn) if t != "events_fts"]
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = _temp_sibling(dest_path, ".ledger-export-")
        try:
            with open(temp_path, "w", encoding="utf-8") as handle:
                handle.write("{\n")
                handle.write(f'"exported_at": {json.dumps(moment.isoformat())},\n')
                handle.write(f'"schema_version": {schema_version},\n')
                handle.write('"redacted": true,\n"tables": {')
                for table_index, table in enumerate(tables):
                    columns = [c for c in _columns(conn, table)
                               if c not in _EXPORT_DROP_COLUMNS.get(table, set())]
                    select = ", ".join(_quote_ident(c) for c in columns)
                    cursor = conn.execute(
                        f"SELECT {select} FROM {_quote_ident(table)}")
                    if table_index:
                        handle.write(",")
                    handle.write(f"\n{json.dumps(table)}: [")
                    count = 0
                    while True:
                        batch = cursor.fetchmany(500)
                        if not batch:
                            break
                        for row in batch:
                            record = {
                                column: (redact(value)
                                         if isinstance(value, str) else value)
                                for column, value in zip(columns, row)
                            }
                            if count:
                                handle.write(",")
                            handle.write("\n" + json.dumps(
                                record, ensure_ascii=False, default=str))
                            count += 1
                    handle.write("\n]" if count else "]")
                    counts[table] = count
                handle.write("\n}}\n")
            _publish(temp_path, dest_path, force=force)
        finally:
            temp_path.unlink(missing_ok=True)
    finally:
        conn.close()
    return {
        "ok": True,
        "source": str(source),
        "export_path": str(dest_path),
        "destination": str(dest_path),
        "size_bytes": dest_path.stat().st_size,
        "schema_version": schema_version,
        "table_counts": counts,
        "redacted": True,
        "exported_at": moment.isoformat(),
        "overwritten": bool(force),
    }


# ---------------------------------------------------------------------------
# Migration safety helpers
# ---------------------------------------------------------------------------

def database_snapshot(db_path: PathLike) -> dict[str, Any]:
    """Schema version + per-table counts, for before/after comparisons."""
    path = Path(db_path)
    conn = _open_for_report(path)
    try:
        tables = _table_names(conn)
        counts = {
            table: conn.execute(
                f"SELECT COUNT(*) FROM {_quote_ident(table)}").fetchone()[0]
            for table in tables
        }
        schema_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()
    return {"db_path": str(path), "schema_version": schema_version,
            "table_counts": counts}


def compare_snapshots(before: Mapping[str, Any],
                      after: Mapping[str, Any]) -> dict[str, Any]:
    """Compare two :func:`database_snapshot` dicts.

    Migrations in this project are additive, so a decreased row count or a
    vanished table is flagged in ``problems``; growth and new tables are
    reported neutrally.  Pure function: suitable for tests and CLI checks.
    """
    before_counts = dict(before.get("table_counts") or {})
    after_counts = dict(after.get("table_counts") or {})
    deltas: dict[str, int] = {}
    problems: list[str] = []
    for table in sorted(set(before_counts) | set(after_counts)):
        old = before_counts.get(table)
        new = after_counts.get(table)
        if old is None:
            deltas[table] = int(new or 0)
            continue
        if new is None:
            problems.append(f"table {table} disappeared")
            deltas[table] = -int(old)
            continue
        deltas[table] = int(new) - int(old)
        if int(new) < int(old):
            problems.append(
                f"table {table} lost rows: {old} -> {new}")
    return {
        "ok": not problems,
        "schema_version_before": before.get("schema_version"),
        "schema_version_after": after.get("schema_version"),
        "table_count_deltas": deltas,
        "added_tables": sorted(set(after_counts) - set(before_counts)),
        "removed_tables": sorted(set(before_counts) - set(after_counts)),
        "problems": problems,
    }


def migration_safety_report(db_path: PathLike) -> dict[str, Any]:
    """Pre-migration checklist data; never migrates or raises for bad DBs."""
    report = integrity_report(db_path)
    pending = report["schema_status"] == "older"
    steps = [
        "Stop writers/hooks so no process holds the database open.",
        "Create a verified backup with backup_db and keep it until the "
        "migrated database passes integrity_report.",
        "Snapshot counts with database_snapshot before migrating.",
        "Open the database with the ledger once to run the additive "
        "migration, then compare_snapshots(before, after) and confirm "
        "no table lost rows.",
        "If anything looks wrong, restore_db the backup with force=True "
        "(the migrated file is preserved as a pre-restore backup).",
    ]
    if report["schema_status"] == "newer":
        steps = [
            "Do not migrate or downgrade: upgrade agent-work-ledger to a "
            "build that understands this schema version.",
            "Back up the file as-is before changing anything.",
        ]
    elif not report["exists"] or report["error"]:
        steps = [
            "Resolve the integrity problem first; do not migrate a "
            "missing or corrupt database.",
            *report["guidance"],
        ]
    return {
        "ok": bool(report["ok"] and report["schema_status"] != "newer"),
        "db_path": report["db_path"],
        "schema_version": report["schema_version"],
        "expected_schema_version": SCHEMA_VERSION,
        "schema_status": report["schema_status"],
        "migration_pending": pending,
        "backup_recommended": bool(pending or not report["ok"]),
        "integrity_ok": report["integrity_check"]["ok"],
        "table_counts": report["table_counts"],
        "steps": steps,
        "guidance": report["guidance"],
    }
