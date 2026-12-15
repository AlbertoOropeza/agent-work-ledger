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
from .pilot import pilot_report, setup_project, why_blocked
from . import __version__


def _print(obj) -> None:
    if isinstance(obj, str):
        print(obj)
    else:
        print(json.dumps(obj, indent=2, default=str))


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
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init")
    p = sub.add_parser("setup", help="one-command safe-profile setup")
    p.add_argument("--agent", default="claude",
                   choices=["claude", "cline", "opencode"])
    p.add_argument("--project", default=".")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--json", action="store_true")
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
            ledger = Ledger(args.db)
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
    try:
        ledger = Ledger(args.db)
    except (sqlite3.DatabaseError, OSError) as exc:
        if want_json:
            print(json.dumps({"error": str(exc), "ok": False}))
        else:
            print(f"error: cannot open ledger DB: {exc}", file=sys.stderr)
        return 2
    try:
        return _dispatch(args, ledger)
    except (KeyError, ValueError) as exc:
        if want_json:
            print(json.dumps({"error": str(exc), "ok": False}))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 1
    except (sqlite3.DatabaseError, OSError) as exc:
        if want_json:
            print(json.dumps({"error": str(exc), "ok": False}))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 2
    finally:
        ledger.close()


def _dispatch(args, ledger: Ledger) -> int:
    cmd = args.command
    if cmd == "setup":
        result = setup_project(ledger, args.agent, project=args.project,
                               dry_run=args.dry_run)
        result["doctor"] = _doctor(ledger, str(Path(args.project) / ".ledger.yaml"))
        _print(result)
    elif cmd == "pilot-report":
        task_id = ledger.resolve_task(args.task, cwd=str(Path.cwd())) \
            if args.task else None
        _print(pilot_report(ledger, task_id=task_id, days=args.days))
    elif cmd == "why-blocked":
        task_id = ledger.resolve_task(args.task, cwd=str(Path.cwd()))
        _print(why_blocked(ledger, args.command_text, task_id=task_id,
                           cwd=str(Path.cwd())))
    elif cmd == "init":
        _print({"db_path": str(ledger.path), "status": "initialized"})
    elif cmd == "status":
        _print(ledger.status(args.task))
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
            return 1
        return _interactive_confirm(ledger, "claim", args.claim_id,
                                    claim["statement"])
    elif cmd == "confirm-correction":
        row = ledger.conn.execute(
            "SELECT text FROM correction_candidates WHERE candidate_id=?",
            (args.candidate_id,)).fetchone()
        if not row:
            print(f"error: unknown candidate {args.candidate_id}", file=sys.stderr)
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
        _print(_doctor(ledger, args.config))
    elif cmd == "writer":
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
