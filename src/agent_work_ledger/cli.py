"""ledger CLI. Confirmation commands are TTY-only interactive user actions."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import check_config, parse_ledger_yaml
from .core import Ledger, default_db_path
from .hooks import handle_hook
from .mcp_server import serve as mcp_serve
from .resume import build_overflow_brief, build_reduced_index, build_resume_pack


def _print(obj) -> None:
    if isinstance(obj, str):
        print(obj)
    else:
        print(json.dumps(obj, indent=2, default=str))


def _interactive_confirm(ledger: Ledger, kind: str, item_id: str,
                         statement: str) -> int:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("error: confirmation requires an interactive TTY; "
              "non-interactive invocation, piped stdin, environment-variable "
              "tokens, and MCP calls cannot confirm.", file=sys.stderr)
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ledger",
                                     description="Agent Work Ledger")
    parser.add_argument("--db", default=None, help="SQLite DB path")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init")
    p = sub.add_parser("status"); p.add_argument("--task", default=None)

    p = sub.add_parser("task-create"); p.add_argument("title")
    p.add_argument("--objective", default=None)
    p.add_argument("--next", dest="next_action", default=None)
    sub.add_parser("task-list")

    p = sub.add_parser("event-add"); p.add_argument("text")
    p.add_argument("--type", dest="event_type", default="note")
    p.add_argument("--task", default=None)

    p = sub.add_parser("search"); p.add_argument("query")
    p.add_argument("--limit", type=int, default=20)

    p = sub.add_parser("claim-add"); p.add_argument("statement")
    p.add_argument("--task", default=None)
    p.add_argument("--scope", default="none")
    p.add_argument("--status", default="proposed")
    p = sub.add_parser("claim-list"); p.add_argument("--task", default=None)
    p.add_argument("--status", default=None)
    p = sub.add_parser("confirm-claim"); p.add_argument("claim_id")
    p = sub.add_parser("confirm-correction"); p.add_argument("candidate_id")
    p = sub.add_parser("request-confirmation"); p.add_argument("claim_id")
    p = sub.add_parser("claim-link-test"); p.add_argument("claim_id")
    p.add_argument("experiment_matcher")
    p.add_argument("--relationship", default="refutes_if_fails")
    p.add_argument("--required-scope", default=None)

    p = sub.add_parser("experiment-record"); p.add_argument("command_text")
    p.add_argument("--task", default=None)
    p.add_argument("--exit-code", type=int, default=None)
    p.add_argument("--stdout", default="")
    p.add_argument("--cost-class", default="medium")
    p = sub.add_parser("experiment-check"); p.add_argument("command_text")
    p.add_argument("--task", default=None)
    p.add_argument("--override-token", default=None)

    p = sub.add_parser("resume"); p.add_argument("--task", default=None)
    p.add_argument("--overflow", action="store_true")
    p.add_argument("--reduced", action="store_true")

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

    sub.add_parser("hook")
    sub.add_parser("mcp")

    p = sub.add_parser("check-config")
    p.add_argument("--config", default=".ledger.yaml")
    p.add_argument("--root", default=None)

    p = sub.add_parser("delete-task"); p.add_argument("task_id")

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
            result = handle_hook(payload, ledger)
            ledger.close()
        except Exception:
            result = {}
        print(json.dumps(result))
        return 0

    ledger = Ledger(args.db)
    try:
        return _dispatch(args, ledger)
    finally:
        ledger.close()


def _dispatch(args, ledger: Ledger) -> int:
    cmd = args.command
    if cmd == "init":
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
        link_id = ledger.link_claim_test(args.claim_id, args.experiment_matcher,
                                         args.relationship, args.required_scope)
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
        if args.overflow:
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
