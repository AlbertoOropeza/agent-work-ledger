"""ledger CLI. Confirmation commands are TTY-only interactive user actions."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

from .config import check_config, parse_ledger_yaml
from .core import Ledger, default_db_path
from .adapters import handle_adapter_hook
from .hooks import handle_hook
from .mcp_server import serve as mcp_serve
from .resume import build_overflow_brief, build_reduced_index, build_resume_pack
from .pilot import pilot_report, why_blocked
from .product import (doctor_fix, error_hint, render_doctor, render_export_summary,
                      render_import, render_pilot_report, render_setup,
                      render_status, render_uninstall, render_version,
                      render_why_blocked, setup_with_profile, uninstall_agent)
from .templates import PROFILES
from .transfer import EXPORT_FORMATS, IMPORT_SOURCES, export_ledger, import_items
from .completions import SHELLS, completion_script
from . import maintenance
from .db import SCHEMA_VERSION
from . import __version__


def _hook_db_path(args_db: str | None, payload: dict) -> str | None:
    """Resolve DB path for hook: --db > env > payload dir > None (default)."""
    if args_db:
        return args_db
    env = os.environ.get("AGENT_WORK_LEDGER_DB") or os.environ.get("LEDGER_DB")
    if env:
        return env
    if not isinstance(payload, dict):
        payload = {}
    candidates: list[Path] = []
    for key in ("directory", "cwd", "workspaceRoot", "worktree"):
        val = payload.get(key)
        if isinstance(val, str) and val:
            candidates.append(Path(val))
    roots = payload.get("workspaceRoots") or payload.get("workspace_roots")
    if isinstance(roots, list):
        for r in roots:
            if isinstance(r, str) and r:
                candidates.append(Path(r))
    candidates.append(Path.cwd())
    for cand in candidates:
        if cand.is_dir():
            current = cand
            while current != current.parent:
                if (current / ".agent-work-ledger").is_dir():
                    return str(current / ".agent-work-ledger" / "ledger.db")
                current = current.parent
            return str(cand / ".agent-work-ledger" / "ledger.db")
    return None


def _print(obj) -> None:
    # Flush: JSON consumers must never see empty stdout because a
    # buffered print was lost to an abrupt exit.
    if isinstance(obj, str):
        print(obj, flush=True)
    else:
        print(json.dumps(obj, indent=2, default=str), flush=True)


def _interactive_confirm(ledger: Ledger, kind: str, item_id: str,
                         statement: str) -> int:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        from .platform_support import confirm_hint
        print("error: confirmation requires an interactive TTY; "
              "non-interactive invocation, piped stdin, environment-variable "
              f"tokens, and MCP calls cannot confirm. Please {confirm_hint()}.",
              file=sys.stderr)
        return 2
    code = ledger.confirmation_code(item_id)
    print(f"Confirm {kind} {item_id}:\n  {statement}\n"
          f"Type the confirmation code {code} to confirm, anything else to abort.")
    typed = input("> ").strip()
    if typed != code:
        print("aborted: code mismatch, nothing changed.")
        return 1
    if kind == "claim":
        _print(ledger.confirm_claim(item_id))
    else:
        _print(ledger.confirm_correction(item_id))
    return 0


def _doctor(ledger: Ledger, config_path: str = ".ledger.yaml") -> dict:
    checks = []
    def add(name, ok, detail):
        checks.append({"name": name, "ok": bool(ok), "detail": str(detail)})
    add("python", sys.version_info >= (3, 11), sys.version.split()[0])
    add("version", True, __version__)
    try:
        integrity = ledger.conn.execute("PRAGMA integrity_check").fetchone()[0]
    except Exception as exc:
        integrity = str(exc)
    add("db_integrity", integrity == "ok", integrity)
    try:
        ledger.conn.execute(
            "SELECT COUNT(*) FROM events_fts WHERE events_fts MATCH 'doctorprobe'")
        add("fts5", True, "events_fts queryable")
    except Exception as exc:
        add("fts5", False, exc)
    cfg = Path(config_path)
    if cfg.exists():
        result = check_config(cfg)
        add("config", result["ok"], result["errors"] or "valid")
    else:
        add("config", True, f"no {config_path} (optional)")
    hooks_example = Path("examples/claude-code-settings.json")
    add("hooks_example", True,
        str(hooks_example) if hooks_example.exists()
        else "not in cwd; see repo examples/claude-code-settings.json")
    add("kill_switch", True, "on" if ledger.kill_switch_on else "off")
    from .platform_support import (default_shim_dir, path_hint,
                                   platform_label, shim_filename,
                                   venv_python, writer_transport)
    add("platform", True,
        f"{platform_label()} ({sys.platform}); writer transport="
        f"{writer_transport()}; shim file example={shim_filename('pytest')}; "
        f"venv python={venv_python()}; shim dir={default_shim_dir()}; "
        f"PATH hint: {path_hint(default_shim_dir())}")
    db_dir = Path(ledger.path).parent
    add("db_writable", os.access(db_dir, os.W_OK), str(db_dir))
    from .writer import writer_status
    ws = writer_status(ledger.path)
    add("writer", True, ws)
    # Deeper checks: shim targets, socket perms, poller credentials
    # presence (never values), unvalidated remote profiles.
    try:
        from .shims import shim_status
        shims = shim_status()
        broken = [tool for tool, info in (shims.get("tools") or {}).items()
                  if isinstance(info, dict) and info.get("real_path")
                  and not Path(info["real_path"]).exists()]
        add("shim_targets", not broken,
            f"broken={broken}" if broken else
            f"{len(shims.get('tools') or {})} shim(s), targets exist")
    except Exception as exc:
        add("shim_targets", False, exc)
    endpoint = Path(ws.get("endpoint") or "")
    if endpoint.exists() and os.name != "nt" and endpoint.suffix == ".sock":
        mode = oct(endpoint.stat().st_mode & 0o777)
        add("writer_socket_perms", mode == "0o600", mode)
    else:
        add("writer_socket_perms", True,
            "no POSIX socket present (TCP token endpoint on Windows)")
    creds = {name: bool(os.environ.get(name)) for name in (
        "DATABRICKS_HOST", "DATABRICKS_TOKEN", "AZURE_CLIENT_ID",
        "AZURE_TENANT_ID", "AZURE_SUBSCRIPTION_ID")}
    add("poller_credentials_presence", True,
        f"present={sorted(k for k, v in creds.items() if v)} "
        "(presence only, values never read)")
    add("remote_profiles", True,
        "Databricks/ADF profiles UNVALIDATED against real environments; "
        "run `ledger verify-profiles --json` for fixture dry-run")
    add("safe_profile", True,
        "default = hooks+resume+guard only; writer/shims/poller/"
        "consolidator are opt-in experimental")
    if ws.get("running"):
        add("writer_opt_in_warning", False,
            "writer daemon running (opt-in, experimental); "
            "`ledger writer stop` returns to safe profile")
    if shims.get("tools"):
        add("shims_opt_in_warning", False,
            "PATH shims installed (opt-in, experimental); "
            "`ledger shim uninstall` returns to safe profile")
    try:
        from .consolidator import consolidator_status
        if consolidator_status(ledger).get("enabled"):
            add("consolidator_opt_in_warning", False,
                "consolidator enabled (opt-in, proposals only); "
                "`ledger consolidate disable` returns to safe profile")
    except Exception:
        pass
    return {"ok": all(c["ok"] for c in checks), "db_path": str(ledger.path),
            "checks": checks}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ledger",
                                     description="Agent Work Ledger")
    parser.add_argument("--db", default=None, help="SQLite DB path")
    parser.add_argument("--json", action="store_true", dest="json_global",
                        help="JSON output (also accepted after subcommand)")
    parser.add_argument("--version", "-V", action="version",
                        version=f"agent-work-ledger {__version__}",
                        help="print version and exit")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init")
    p = sub.add_parser("version", help="print version (same as --version)")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("setup", help="one-command safe-profile setup")
    p.add_argument("--agent", default="claude",
                   choices=["claude", "cline", "opencode"])
    p.add_argument("--project", default=".")
    p.add_argument("--profile", default="generic", choices=list(PROFILES),
                   help="project template for .ledger.yaml")
    p.add_argument("--force-profile", action="store_true",
                   help="rewrite existing .ledger.yaml from the profile "
                        "(with backup)")
    p.add_argument("--dry-run", action="store_true",
                   help="print the plan; write nothing, create no task")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("uninstall",
                       help="remove only ledger hooks/MCP entries "
                            "(database and .ledger.yaml are kept)")
    p.add_argument("--agent", default="claude",
                   choices=["claude", "cline", "opencode"])
    p.add_argument("--project", default=".")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("import",
                       help="import decisions/rejected/next/tasks as "
                            "proposed claims/events with provenance")
    p.add_argument("--from", dest="source", required=True,
                   choices=list(IMPORT_SOURCES))
    p.add_argument("--path", default=None,
                   help="file or directory to import from (default: cwd)")
    p.add_argument("--task", default=None)
    p.add_argument("--limit", type=int, default=50,
                   help="git source: maximum commits to scan")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("export",
                       help="export all data as redacted Markdown/JSON "
                            "(no lock-in)")
    p.add_argument("--format", default="markdown",
                   choices=list(EXPORT_FORMATS))
    p.add_argument("--output", default=None,
                   help="write to this file instead of stdout")
    p.add_argument("--task", default=None,
                   help="export only this task (default: everything)")
    p.add_argument("--force", action="store_true",
                   help="overwrite --output if it exists")
    p.add_argument("--json", action="store_true",
                   help="JSON summary (with --output) or JSON wrapper")
    p = sub.add_parser("completion",
                       help="print a shell completion script")
    p.add_argument("shell", choices=list(SHELLS))
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("backup", help="back up the ledger database")
    p.add_argument("destination", nargs="?", default=None)
    p.add_argument("--force", action="store_true"); p.add_argument("--json", action="store_true")
    p = sub.add_parser("restore", help="restore the ledger database from a backup")
    p.add_argument("backup"); p.add_argument("--force", action="store_true")
    p.add_argument("--allow-newer-schema", action="store_true"); p.add_argument("--json", action="store_true")
    p = sub.add_parser("integrity", help="database integrity report (read-only)")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("privacy", help="data age, retention preview, and secret audit")
    p.add_argument("--days", type=int, default=90); p.add_argument("--json", action="store_true")
    p = sub.add_parser("pilot-report", help="7-day pilot metrics")
    p.add_argument("--task", default=None)
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("why-blocked", help="explain a guard decision")
    p.add_argument("command_text")
    p.add_argument("--task", default=None)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("status"); p.add_argument("--task", default=None); p.add_argument("--json", action="store_true")

    p = sub.add_parser("task-create"); p.add_argument("title")
    p.add_argument("--objective", default=None)
    p.add_argument("--next", dest="next_action", default=None)
    p = sub.add_parser("task-list"); p.add_argument("--json", action="store_true")

    p = sub.add_parser("event-add"); p.add_argument("text")
    p.add_argument("--type", dest="event_type", default="note")
    p.add_argument("--task", default=None)

    p = sub.add_parser("search"); p.add_argument("query")
    p.add_argument("--limit", type=int, default=20); p.add_argument("--json", action="store_true")

    p = sub.add_parser("claim-add"); p.add_argument("statement")
    p.add_argument("--task", default=None)
    p.add_argument("--scope", default="none")
    p.add_argument("--status", default="proposed")
    p = sub.add_parser("claim-list"); p.add_argument("--task", default=None)
    p.add_argument("--status", default=None); p.add_argument("--json", action="store_true")
    p = sub.add_parser("confirm-claim"); p.add_argument("claim_id")
    p = sub.add_parser("confirm-correction"); p.add_argument("candidate_id")
    p = sub.add_parser("request-confirmation"); p.add_argument("claim_id")
    p = sub.add_parser("claim-link-test"); p.add_argument("claim_id")
    p.add_argument("experiment_matcher")
    p.add_argument("--relationship", default="refutes_if_fails")
    p.add_argument("--required-scope", default=None)
    p.add_argument("--matcher-type", default=None,
                   choices=["argv_contains", "argv_regex", "tool",
                            "structured", "legacy"])

    p = sub.add_parser("experiment-record"); p.add_argument("command_text")
    p.add_argument("--task", default=None)
    p.add_argument("--exit-code", type=int, default=None)
    p.add_argument("--stdout", default="")
    p.add_argument("--cost-class", default="medium")
    p = sub.add_parser("experiment-check"); p.add_argument("command_text")
    p.add_argument("--task", default=None)
    p.add_argument("--override-token", default=None); p.add_argument("--json", action="store_true")

    p = sub.add_parser("resume"); p.add_argument("--task", default=None)
    p.add_argument("--overflow", action="store_true")
    p.add_argument("--reduced", action="store_true"); p.add_argument("--json", action="store_true")

    p = sub.add_parser("sync-config")
    p.add_argument("--config", default=".ledger.yaml")
    p.add_argument("--task", default=None)
    p = sub.add_parser("override-issue"); p.add_argument("command_text")
    p.add_argument("--task", default=None)
    p.add_argument("--reason", default="")
    p = sub.add_parser("experiment-heartbeat"); p.add_argument("experiment_id")
    p = sub.add_parser("retention-run"); p.add_argument("--days", type=int, default=90)
    p = sub.add_parser("task-promote"); p.add_argument("task_id")
    p.add_argument("--title", default=None)

    p = sub.add_parser("hook")
    p.add_argument("--format", default="claude",
                   choices=["claude", "cline", "opencode"],
                   help="hook payload format (default claude, unchanged)")
    sub.add_parser("mcp")

    p = sub.add_parser("check-config")
    p.add_argument("--config", default=".ledger.yaml")
    p.add_argument("--root", default=None)

    p = sub.add_parser("delete-task"); p.add_argument("task_id")

    p = sub.add_parser("metrics"); p.add_argument("--json", action="store_true")
    p = sub.add_parser("verify-profiles"); p.add_argument("--json", action="store_true")
    p = sub.add_parser("doctor"); p.add_argument("--json", action="store_true")
    p.add_argument("--config", default=".ledger.yaml")
    p.add_argument("--fix", action="store_true",
                   help="apply safe fixes only: init DB, create "
                        ".ledger.yaml and missing declared dirs; "
                        "never deletes data or rewrites your config")
    p.add_argument("--dry-run", action="store_true",
                   help="with --fix: print planned fixes, change nothing")
    p.add_argument("--profile", default="generic", choices=list(PROFILES),
                   help="template used if --fix creates .ledger.yaml")

    p = sub.add_parser("writer")
    p.add_argument("action", choices=["start", "stop", "status", "serve"])
    p.add_argument("--socket", default=None)
    p.add_argument("--endpoint", default=None,
                   help="writer endpoint path (alias of --socket)")
    p.add_argument("--transport", choices=["auto", "unix", "tcp"],
                   default="auto",
                   help="auto = Unix socket on POSIX, TCP loopback on Windows")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("shim")
    p.add_argument("action", choices=["install", "uninstall", "status"])
    p.add_argument("--tools", default="databricks,az,pytest")
    p.add_argument("--dir", default=None)
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("poller")
    p.add_argument("action", choices=["run-once", "daemon"])
    p.add_argument("--interval", type=float, default=30.0)
    p.add_argument("--max-iterations", type=int, default=0)
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("consolidate")
    p.add_argument("action", nargs="?", default="run",
                   choices=["run", "status", "enable", "disable"],
                   help="run (default), status, enable, or disable")
    p.add_argument("--task", default=None)
    p.add_argument("--command", dest="consolidator_command", default=None)
    p.add_argument("--timeout", type=float, default=10.0)
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("kill-switch")
    p.add_argument("action", choices=["on", "off", "status"])
    p.add_argument("--observe-only", choices=["on", "off"], default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.command == "hook":
        # Fail open on any error, including malformed stdin.
        try:
            payload = json.loads(sys.stdin.read() or "{}")
            db_path = _hook_db_path(args.db, payload)
            ledger = Ledger(db_path)
            result = handle_adapter_hook(args.format, payload, ledger)
            ledger.close()
        except Exception:
            result = ({"cancel": False, "contextModification": None,
                       "errorMessage": None} if args.format == "cline"
                      else {"decision": "allow", "reason": None,
                            "additionalContext": None}
                      if args.format == "opencode" else {})
        print(json.dumps(result))
        return 0

    want_json = getattr(args, "json_global", False) or getattr(args, "json", False)
    args.want_json = want_json
    planned_db = Path(args.db) if args.db else default_db_path()
    args.db_planned = planned_db
    args.db_existed = str(planned_db) == ":memory:" or planned_db.exists()

    def report_error(exc: Exception, prefix: str = "") -> None:
        message = f"{prefix}{exc}"
        hint = error_hint(message)
        if want_json:
            payload = {"error": message, "ok": False}
            if hint:
                payload["hint"] = hint
            print(json.dumps(payload))
        else:
            print(f"error: {message}", file=sys.stderr)
            if hint:
                print(f"hint: {hint}", file=sys.stderr)

    # Commands that must not create a database as a side effect.
    if args.command in ("version", "completion", "uninstall", "backup", "restore", "integrity", "privacy"):
        try:
            return _dispatch(args, None)
        except (KeyError, ValueError) as exc:
            report_error(exc)
            return 1
        except (sqlite3.DatabaseError, OSError) as exc:
            report_error(exc)
            return 2
        except Exception as exc:  # keep --json stdout parseable
            report_error(exc, prefix="internal error: ")
            return 2
    dry_run = bool(getattr(args, "dry_run", False)) and args.command in (
        "setup", "import", "doctor")
    try:
        if dry_run and not args.db_existed:
            # True dry-run: an in-memory ledger, nothing on disk.
            ledger = Ledger(":memory:")
            ledger.path = planned_db
        else:
            ledger = Ledger(args.db)
    except (sqlite3.DatabaseError, OSError) as exc:
        report_error(exc, prefix="cannot open ledger DB: ")
        return 2
    except Exception as exc:  # keep --json stdout parseable
        report_error(exc, prefix="internal error: ")
        return 2
    try:
        return _dispatch(args, ledger)
    except (KeyError, ValueError) as exc:
        report_error(exc)
        return 1
    except (sqlite3.DatabaseError, OSError) as exc:
        report_error(exc)
        return 2
    except Exception as exc:  # keep --json stdout parseable
        report_error(exc, prefix="internal error: ")
        return 2
    finally:
        ledger.close()


def _dispatch(args, ledger: Ledger | None) -> int:
    cmd = args.command
    want_json = getattr(args, "want_json", False)
    if cmd == "version":
        info = {"name": "agent-work-ledger", "version": __version__,
                "python": sys.version.split()[0],
                "schema_version": SCHEMA_VERSION}
        _print(info if want_json else render_version(info))
    elif cmd == "completion":
        script = completion_script(args.shell, build_parser())
        if want_json:
            _print({"shell": args.shell, "script": script})
        else:
            print(script, end="")
    elif cmd == "uninstall":
        result = uninstall_agent(args.agent, project=args.project,
                                 dry_run=args.dry_run)
        _print(result if want_json else render_uninstall(result))
    elif cmd in ("backup", "restore", "integrity", "privacy"):
        db_path = getattr(args, "db_planned", None) or default_db_path()
        try:
            if cmd == "backup":
                result = maintenance.backup_db(db_path, args.destination, force=args.force)
            elif cmd == "restore":
                result = maintenance.restore_db(args.backup, db_path, force=args.force, allow_newer_schema=args.allow_newer_schema)
            elif cmd == "integrity":
                result = maintenance.integrity_report(db_path)
            else:
                result = {"privacy": maintenance.privacy_report(db_path, retention_days=args.days),
                          "secret_audit": maintenance.secret_audit(db_path)}
        except maintenance.MaintenanceError as exc:
            if want_json:
                _print(exc.to_dict())
            else:
                print(f"error: {exc}", file=sys.stderr)
                if exc.guidance:
                    print(f"hint: {exc.guidance}", file=sys.stderr)
            return 2
        if want_json:
            _print(result)
        elif cmd == "backup":
            print(f"Backup written: {result['backup_path']} ({result['size_bytes']} bytes)")
        elif cmd == "restore":
            print(f"Restored from: {result['backup_path']}")
            if result.get("safety_backup_path"):
                print(f"Previous database kept at: {result['safety_backup_path']}")
        elif cmd == "integrity":
            print("Integrity: " + ("ok" if result.get("ok") else "problems found"))
            for warning in result.get("warnings") or []:
                print(f"- {warning}")
            for step in result.get("guidance") or []:
                print(f"hint: {step}")
        else:
            audit = result["secret_audit"]
            print(f"Privacy report for {db_path}")
            print(f"Secret-pattern findings: {audit.get('total_findings', 0)} (values never shown)")
            print("Run with --json for age buckets and retention preview.")
        return 0 if cmd != "integrity" or result.get("ok") else 1
    elif cmd == "setup":
        result = setup_with_profile(
            ledger, args.agent, project=args.project, profile=args.profile,
            dry_run=args.dry_run, force_profile=args.force_profile)
        result["doctor"] = (
            {"ok": None, "note": "dry-run; run `ledger doctor` after setup"}
            if args.dry_run else
            _doctor(ledger, str(Path(args.project) / ".ledger.yaml")))
        _print(result if want_json else render_setup(result))
    elif cmd == "import":
        result = import_items(ledger, args.source, path=args.path,
                              task_id=args.task, dry_run=args.dry_run,
                              limit=args.limit)
        _print(result if want_json else render_import(result))
    elif cmd == "export":
        text, summary = export_ledger(ledger, fmt=args.format,
                                      output=args.output, task_id=args.task,
                                      force=args.force)
        if args.output:
            _print(summary if want_json else render_export_summary(summary))
        elif want_json and args.format != "json":
            _print({**summary, "content": text})
        else:
            print(text, end="")
    elif cmd == "pilot-report":
        task_id = ledger.resolve_task(args.task, cwd=str(Path.cwd())) \
            if args.task else None
        result = pilot_report(ledger, task_id=task_id, days=args.days)
        _print(result if want_json else render_pilot_report(result))
    elif cmd == "why-blocked":
        task_id = ledger.resolve_task(args.task, cwd=str(Path.cwd()))
        result = why_blocked(ledger, args.command_text, task_id=task_id,
                             cwd=str(Path.cwd()))
        _print(result if want_json else render_why_blocked(result))
    elif cmd == "init":
        _print({"db_path": str(ledger.path), "status": "initialized"})
    elif cmd == "status":
        result = ledger.status(args.task)
        _print(result if want_json else render_status(result))
    elif cmd == "task-create":
        task_id = ledger.create_task(args.title, objective=args.objective,
                                     next_action=args.next_action,
                                     repo_path=str(Path.cwd()))
        _print({"task_id": task_id})
    elif cmd == "task-list":
        _print(ledger.list_tasks())
    elif cmd == "event-add":
        task_id = ledger.resolve_task(args.task, cwd=str(Path.cwd()))
        event_id = ledger.add_event(args.event_type, args.text, task_id=task_id)
        _print({"event_id": event_id, "task_id": task_id})
    elif cmd == "search":
        _print(ledger.search(args.query, args.limit))
    elif cmd == "claim-add":
        task_id = ledger.resolve_task(args.task, cwd=str(Path.cwd()))
        claim_id = ledger.create_claim(
            args.statement, task_id=task_id, origin_type="cli",
            status=args.status, confirmation_scope=args.scope,
            evidence_level="user_assertion", agent_actor_id="human")
        _print({"claim_id": claim_id, "task_id": task_id})
    elif cmd == "claim-list":
        _print(ledger.list_claims(task_id=args.task, status=args.status))
    elif cmd == "confirm-claim":
        claim = ledger.get_claim(args.claim_id)
        if not claim:
            print(f"error: unknown claim {args.claim_id}", file=sys.stderr)
            print(f"hint: {error_hint('unknown claim')}", file=sys.stderr)
            return 1
        return _interactive_confirm(ledger, "claim", args.claim_id,
                                    claim["statement"])
    elif cmd == "confirm-correction":
        row = ledger.conn.execute(
            "SELECT text FROM correction_candidates WHERE candidate_id=?",
            (args.candidate_id,)).fetchone()
        if not row:
            print(f"error: unknown candidate {args.candidate_id}", file=sys.stderr)
            print(f"hint: {error_hint('unknown candidate')}", file=sys.stderr)
            return 1
        return _interactive_confirm(ledger, "correction", args.candidate_id,
                                    row[0])
    elif cmd == "request-confirmation":
        _print(ledger.request_confirmation(args.claim_id))
    elif cmd == "claim-link-test":
        link_id = ledger.link_claim_test(
            args.claim_id, args.experiment_matcher, args.relationship,
            args.required_scope, matcher_type=args.matcher_type)
        _print({"claim_test_id": link_id})
    elif cmd == "experiment-record":
        task_id = ledger.resolve_task(args.task, cwd=str(Path.cwd()))
        _print(ledger.record_experiment(
            args.command_text, task_id=task_id, cwd=str(Path.cwd()),
            exit_code=args.exit_code, stdout=args.stdout,
            cost_class=args.cost_class))
    elif cmd == "experiment-check":
        task_id = ledger.resolve_task(args.task, cwd=str(Path.cwd()))
        _print(ledger.check_experiment(args.command_text, task_id=task_id,
                                       cwd=str(Path.cwd()),
                                       override_token=args.override_token))
    elif cmd == "resume":
        task_id = ledger.resolve_task(args.task, cwd=str(Path.cwd()))
        if getattr(args, "json", False) or getattr(args, "json_global", False):
            _print({"task_id": task_id,
                    "resume_pack": build_resume_pack(
                        ledger, task_id,
                        overflow_dir=Path(ledger.path).parent),
                    "overflow_brief": build_overflow_brief(ledger, task_id)
                    if args.overflow else None,
                    "reduced_index": build_reduced_index(ledger, task_id)
                    if args.reduced else None})
        elif args.overflow:
            print(build_overflow_brief(ledger, task_id))
        elif args.reduced:
            print(build_reduced_index(ledger, task_id))
        else:
            print(build_resume_pack(
                ledger, task_id,
                overflow_dir=Path(ledger.path).parent))
    elif cmd == "sync-config":
        config_path = Path(args.config)
        if not config_path.exists():
            print(f"error: config not found: {config_path}", file=sys.stderr)
            print(f"hint: {error_hint('config not found')}", file=sys.stderr)
            return 1
        config = parse_ledger_yaml(config_path.read_text(encoding="utf-8"))
        task_id = ledger.resolve_task(args.task, cwd=str(Path.cwd()))
        _print({"task_id": task_id,
                "synced": ledger.sync_config_claims(
                    config, task_id=task_id,
                    config_source_id=str(config_path))})
    elif cmd == "override-issue":
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            print("error: override issuance requires an interactive TTY; "
                  "the agent cannot issue its own override.", file=sys.stderr)
            return 2
        task_id = ledger.resolve_task(args.task, cwd=str(Path.cwd()))
        _print(ledger.issue_override(args.command_text, task_id=task_id,
                                     cwd=str(Path.cwd()), reason=args.reason))
    elif cmd == "experiment-heartbeat":
        _print(ledger.heartbeat_experiment(args.experiment_id))
    elif cmd == "retention-run":
        _print(ledger.retention_run(days=args.days))
    elif cmd == "task-promote":
        _print(ledger.promote_task(args.task_id, title=args.title))
    elif cmd == "mcp":
        mcp_serve(ledger)
    elif cmd == "check-config":
        known = {row[0] for row in ledger.conn.execute(
            "SELECT DISTINCT experiment_matcher FROM claim_tests"
            " WHERE experiment_matcher IS NOT NULL")}
        result = check_config(args.config, root=args.root,
                              known_matchers=known or None)
        _print(result)
        return 0 if result["ok"] else 1
    elif cmd == "delete-task":
        _print(ledger.delete_task(args.task_id))
    elif cmd == "metrics":
        _print(ledger.metrics())
    elif cmd == "verify-profiles":
        from .remote import verify_profiles
        result = verify_profiles()
        _print(result)
        return 0 if result["ok"] else 1
    elif cmd == "doctor":
        fixes = None
        if args.fix:
            fixes = doctor_fix(ledger, args.config, profile=args.profile,
                               dry_run=args.dry_run,
                               db_existed=getattr(args, "db_existed", True),
                               db_path=getattr(args, "db_planned", None))
        result = _doctor(ledger, args.config)
        if fixes is not None:
            result["fixes"] = fixes
            result["fix_dry_run"] = bool(args.dry_run)
        _print(result if want_json else render_doctor(result))
    elif cmd == "writer":
        # Frozen/deprecated: starting the writer daemon requires an
        # explicit experimental opt-in. Stop/status always allowed.
        if args.action in ("serve", "start") and \
                os.environ.get("LEDGER_EXPERIMENTAL_WRITER") != "1":
            _print({"ok": False, "frozen": True,
                    "error": "writer daemon is frozen/deprecated; set "
                             "LEDGER_EXPERIMENTAL_WRITER=1 to run it "
                             "anyway (safe profile does not need it)"})
            return 2
        from .writer import WriterServer, start_writer, stop_writer, writer_status
        endpoint = args.endpoint or args.socket
        if args.action == "serve":
            WriterServer(ledger.path, endpoint,
                         transport=args.transport).serve_forever()
        elif args.action == "start":
            _print(start_writer(ledger.path, endpoint,
                                transport=args.transport))
        elif args.action == "stop":
            _print(stop_writer(ledger.path, endpoint,
                               transport=args.transport))
        else:
            _print(writer_status(ledger.path, endpoint,
                                 transport=args.transport))
    elif cmd == "shim":
        from .shims import install_shims, shim_status, uninstall_shims
        if args.action == "install":
            _print(install_shims([t.strip() for t in args.tools.split(",") if t.strip()],
                                 shim_dir=args.dir, db_path=ledger.path))
        elif args.action == "uninstall":
            _print(uninstall_shims(shim_dir=args.dir))
        else:
            _print(shim_status(shim_dir=args.dir))
    elif cmd == "poller":
        from .poller import poll_once
        if args.action == "run-once":
            _print(poll_once(ledger))
        else:
            import time as _time
            iteration = 0
            while True:
                _print(poll_once(ledger))
                iteration += 1
                if args.max_iterations and iteration >= args.max_iterations:
                    break
                _time.sleep(args.interval)
    elif cmd == "consolidate":
        from .consolidator import (consolidator_status, disable_consolidator,
                                   enable_consolidator, run_consolidator)
        if args.action == "status":
            _print(consolidator_status(ledger))
        elif args.action == "enable":
            _print(enable_consolidator(ledger, args.consolidator_command))
        elif args.action == "disable":
            _print(disable_consolidator(ledger))
        else:
            task_id = ledger.resolve_task(args.task, cwd=str(Path.cwd()))
            _print(run_consolidator(
                ledger, task_id, command=args.consolidator_command,
                timeout=args.timeout))
    elif cmd == "kill-switch":
        if args.action == "status":
            _print({"kill_switch": "on" if ledger.kill_switch_on else "off",
                    "observe_only": ledger.observe_only})
        else:
            if args.observe_only:
                ledger.set_setting("observe_only", args.observe_only)
            ledger.set_kill_switch(args.action == "on")
            _print({"kill_switch": args.action,
                    "observe_only": ledger.observe_only})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
