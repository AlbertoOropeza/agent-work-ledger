"""Phase 4 optional consolidator interface (experimental, disabled default).

Why disabled by default: (1) the deterministic core must work with no LLM,
no network, and no extra cost; (2) an external command is arbitrary code
receiving task context, so enabling it is a user trust/cost decision, not
a default; (3) LLM interpretation is probabilistic and must never become
fact silently. Enable explicitly:
``ledger consolidate enable --command "<cmd>"`` then
``ledger consolidate --task <id>``; disable with
``ledger consolidate disable``. No built-in LLM. An external command
receives bounded JSON on stdin and returns
{"proposals": [{"statement": ..., "kind": ...}]} on stdout. Proposals are
stored ONLY as proposed claims with model_assertion evidence;
consolidation can never create facts or confirm claims. Timeout or
failure = fail open, nothing stored.
"""
from __future__ import annotations

import json
import subprocess

from .core import Ledger
from .platform_support import split_command

MAX_INPUT_CHARS = 20000
MAX_PROPOSALS = 10


def run_consolidator(ledger: Ledger, task_id: str,
                     command: str | None = None,
                     timeout: float = 10.0) -> dict:
    command = command or ledger.get_setting("consolidator_command")
    if not command:
        return {"enabled": False, "proposals_stored": 0,
                "note": "Consolidator disabled by default. Pass --command "
                        "or set consolidator_command. Proposals only."}
    payload = {
        "task_id": task_id,
        "task": ledger.get_task(task_id),
        "recent_events": [
            {"event_type": e["event_type"], "text": e["text"][:500]}
            for e in ledger.recent_events(task_id=task_id, limit=50)],
        "claims": ledger.list_claims(task_id=task_id, limit=50),
        "instruction": "Return JSON {\"proposals\": [{\"statement\": str}]}. "
                       "Proposals only; they will not be treated as facts.",
    }
    text = json.dumps(payload, default=str)[:MAX_INPUT_CHARS]
    try:
        proc = subprocess.run(split_command(command), input=text,
                              capture_output=True, text=True,
                              timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"enabled": True, "proposals_stored": 0,
                "error": f"consolidator failed open: {exc}"}
    if proc.returncode != 0:
        return {"enabled": True, "proposals_stored": 0,
                "error": f"consolidator exit {proc.returncode}: "
                         f"{proc.stderr[:300]}"}
    try:
        output = json.loads(proc.stdout)
        proposals = output.get("proposals", [])
        if not isinstance(proposals, list):
            raise ValueError("proposals must be a list")
    except (json.JSONDecodeError, ValueError, AttributeError) as exc:
        return {"enabled": True, "proposals_stored": 0,
                "error": f"invalid consolidator output: {exc}"}
    stored = []
    for proposal in proposals[:MAX_PROPOSALS]:
        statement = (proposal.get("statement")
                     if isinstance(proposal, dict) else None)
        if not isinstance(statement, str) or not statement.strip():
            continue
        claim_id = ledger.create_claim(
            statement, task_id=task_id, origin_type="consolidator",
            status="proposed", confirmation_scope="none",
            evidence_level="model_assertion",
            staleness_policy="manual", user_id=None,
            agent_actor_id="consolidator")
        stored.append(claim_id)
    ledger.add_event("consolidation_proposals",
                     f"Consolidator stored {len(stored)} proposal(s); "
                     "none are facts until user confirmation/evidence.",
                     task_id=task_id, agent_actor_id="consolidator")
    return {"enabled": True, "proposals_stored": len(stored),
            "claim_ids": stored, "evidence_level": "model_assertion"}


WHY_DISABLED = (
    "Disabled by default: deterministic core needs no LLM/network/cost; "
    "the external command receives task context, so enabling is an "
    "explicit user trust decision; LLM output is probabilistic and is "
    "stored only as proposals, never facts.")


def consolidator_status(ledger: Ledger) -> dict:
    command = ledger.get_setting("consolidator_command")
    return {"enabled": bool(command), "command_configured": bool(command),
            "proposals_only": True, "evidence_level": "model_assertion",
            "why_disabled_by_default": WHY_DISABLED,
            "enable": 'ledger consolidate enable --command "<external command>"',
            "disable": "ledger consolidate disable"}


def enable_consolidator(ledger: Ledger, command: str | None) -> dict:
    if not command or not command.strip():
        raise ValueError(
            'enable requires --command "<external command>" '
            "(it receives bounded JSON on stdin, returns proposals JSON)")
    ledger.set_setting("consolidator_command", command.strip())
    return {**consolidator_status(ledger),
            "note": "Enabled. Output is proposals only, never facts."}


def disable_consolidator(ledger: Ledger) -> dict:
    ledger.set_setting("consolidator_command", "")
    # get_setting returns "" which run_consolidator treats as disabled.
    return consolidator_status(ledger)
