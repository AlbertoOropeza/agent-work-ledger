"""MCP stdio server (JSON-RPC). Query/create/link/request-confirmation only.

There are deliberately NO confirm tools: who confirms cannot be who proposes.
"""
from __future__ import annotations

import json
import sys
from typing import TextIO

from .core import Ledger
from .redaction import redact

TOOLS = [
    {"name": "ledger_status", "description": "Ledger status and counts.",
     "inputSchema": {"type": "object", "properties": {
         "task_id": {"type": "string"}}}},
    {"name": "ledger_search", "description": "Search ledger history (FTS5).",
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string"}, "limit": {"type": "integer"}},
         "required": ["query"]}},
    {"name": "ledger_experiment_check",
     "description": "Check whether a command duplicates a prior experiment.",
     "inputSchema": {"type": "object", "properties": {
         "command": {"type": "string"}, "task_id": {"type": "string"}},
         "required": ["command"]}},
    {"name": "ledger_recent_events", "description": "Recent event references.",
     "inputSchema": {"type": "object", "properties": {
         "task_id": {"type": "string"}, "limit": {"type": "integer"}}}},
    {"name": "ledger_open_items",
     "description": "Blockers, hypotheses, in-flight experiments, next action.",
     "inputSchema": {"type": "object", "properties": {
         "task_id": {"type": "string"}}}},
    {"name": "ledger_create_claim",
     "description": "Propose a claim (model_assertion). Cannot confirm.",
     "inputSchema": {"type": "object", "properties": {
         "statement": {"type": "string"}, "task_id": {"type": "string"},
         "confirmation_scope": {"type": "string"}},
         "required": ["statement"]}},
    {"name": "ledger_link_claim_test",
     "description": "Link a claim to an experiment matcher.",
     "inputSchema": {"type": "object", "properties": {
         "claim_id": {"type": "string"},
         "experiment_matcher": {"type": "string"},
         "relationship": {"type": "string"},
         "required_scope": {"type": "string"},
         "matcher_type": {"type": "string"}},
         "required": ["claim_id", "experiment_matcher"]}},
    {"name": "ledger_request_confirmation",
     "description": "Return the CLI command for the user to confirm a claim. "
                    "Does not confirm anything.",
     "inputSchema": {"type": "object", "properties": {
         "claim_id": {"type": "string"}}, "required": ["claim_id"]}},
]

MAX_RESPONSE_CHARS = 8000


def _cap(obj) -> str:
    text = redact(json.dumps(obj, default=str))
    if len(text) > MAX_RESPONSE_CHARS:
        text = text[:MAX_RESPONSE_CHARS] + '... [truncated]'
    return text


def call_tool(ledger: Ledger, name: str, args: dict) -> dict:
    if not isinstance(args, dict):
        raise ValueError("arguments must be an object")
    args = args or {}
    if name == "ledger_status":
        return ledger.status(args.get("task_id"))
    if name == "ledger_search":
        if not isinstance(args.get("query", ""), str):
            raise ValueError("query must be a string")
        return {"results": ledger.search(args.get("query", "")[:2000],
                                         args.get("limit", 20))}
    if name == "ledger_experiment_check":
        task_id = ledger.resolve_task(args.get("task_id"))
        return ledger.check_experiment(args.get("command", ""), task_id=task_id)
    if name == "ledger_recent_events":
        events = ledger.recent_events(args.get("task_id"),
                                      args.get("limit", 20))
        return {"events": [{"event_id": e["event_id"],
                            "event_type": e["event_type"],
                            "excerpt": e["text"][:200],
                            "created_at": e["created_at"]} for e in events]}
    if name == "ledger_open_items":
        task_id = ledger.resolve_task(args.get("task_id"))
        task = ledger.get_task(task_id)
        claims = ledger.list_claims(task_id=task_id)
        experiments = ledger.list_experiments(task_id=task_id)
        return {
            "task_id": task_id,
            "next_action": task.get("next_action") if task else None,
            "blockers": [c for c in claims if c["status"] == "blocked"][:3],
            "hypotheses": [c for c in claims if c["status"] in
                           ("proposed", "testing", "needs_interpretation")][:3],
            "in_flight": [e for e in experiments
                          if e["status"] in ("in_flight", "submitted")][:10],
        }
    if name == "ledger_create_claim":
        if not isinstance(args.get("statement"), str) or not args["statement"].strip():
            raise ValueError("statement must be a non-empty string")
        task_id = ledger.resolve_task(args.get("task_id"))
        claim_id = ledger.create_claim(
            args["statement"], task_id=task_id, origin_type="mcp",
            status="proposed",
            confirmation_scope=args.get("confirmation_scope", "none"),
            evidence_level="model_assertion",
            staleness_policy="identity_tracked",
            user_id=None, agent_actor_id="agent")
        return {"claim_id": claim_id, "status": "proposed",
                "evidence_level": "model_assertion",
                "note": "Proposal only. User confirms via CLI."}
    if name == "ledger_link_claim_test":
        link_id = ledger.link_claim_test(
            args["claim_id"], args["experiment_matcher"],
            args.get("relationship", "refutes_if_fails"),
            args.get("required_scope"),
            matcher_type=args.get("matcher_type"))
        return {"claim_test_id": link_id}
    if name == "ledger_request_confirmation":
        return ledger.request_confirmation(args["claim_id"])
    raise ValueError(f"unknown tool {name}")


def handle_request(ledger: Ledger, request: dict) -> dict | None:
    if not isinstance(request, dict):
        return {"jsonrpc": "2.0", "id": None,
                "error": {"code": -32600, "message": "invalid request: not an object"}}
    method = request.get("method")
    req_id = request.get("id")
    if method == "initialize":
        result = {"protocolVersion": "2024-11-05",
                  "capabilities": {"tools": {}},
                  "serverInfo": {"name": "agent-work-ledger", "version": "0.1.0"}}
    elif method == "notifications/initialized":
        return None
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        params = request.get("params") or {}
        if not isinstance(params, dict):
            params = {}
        try:
            output = call_tool(ledger, params.get("name", ""),
                               params.get("arguments") or {})
            structured = output if isinstance(output, dict) else {"value": output}
            if len(json.dumps(structured, default=str)) > MAX_RESPONSE_CHARS:
                structured = {"truncated": True,
                              "preview": _cap(output)}
            result = {"content": [{"type": "text", "text": _cap(output)}],
                      "structuredContent": structured,
                      "isError": False}
        except Exception as exc:
            result = {"content": [{"type": "text", "text": f"error: {exc}"}],
                      "isError": True}
    else:
        return {"jsonrpc": "2.0", "id": req_id,
                "error": {"code": -32601, "message": f"method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def serve(ledger: Ledger, stdin: TextIO = sys.stdin,
          stdout: TextIO = sys.stdout) -> None:
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        if len(line) > 1_000_000:
            continue
        try:
            request = json.loads(line)
        except json.JSONDecodeError:
            continue
        response = handle_request(ledger, request)
        if response is not None:
            stdout.write(json.dumps(response) + "\n")
            stdout.flush()
