"""Deterministic resume pack with explicit quotas and omission counts."""
from __future__ import annotations

from pathlib import Path

from .core import Ledger
from .redaction import redact

MAX_BLOCKERS = 3
MAX_REJECTED = 3
MAX_HYPOTHESES = 3
MAX_EVIDENCE = 5


def _section(title: str, items: list[str], total: int) -> tuple[list[str], int]:
    omitted = max(0, total - len(items))
    if not items and total == 0:
        return [], 0
    lines = [f"## {title}"]
    lines.extend(f"- {item}" for item in items)
    if omitted:
        lines.append(f"- (+{omitted} more in overflow brief)")
    return lines, omitted


def build_resume_pack(ledger: Ledger, task_id: str,
                      overflow_dir: str | Path | None = None) -> str:
    task = ledger.get_task(task_id)
    if not task:
        return f"# Resume pack\n\nUnknown task {task_id}."
    claims = ledger.list_claims(task_id=task_id, limit=200)
    experiments = ledger.list_experiments(task_id=task_id, limit=200)
    events = ledger.recent_events(task_id=task_id, limit=100)

    blockers = [c for c in claims if c["status"] == "blocked"]
    blocker_events = [e for e in events if e["event_type"] == "blocker"]
    blocker_items = ([f"[claim {c['claim_id']}] {c['statement']}" for c in blockers]
                     + [e["text"] for e in blocker_events])
    rejected = [c for c in claims if c["status"] == "rejected"]
    hypotheses = [c for c in claims if c["status"] in ("proposed", "testing",
                                                       "needs_interpretation")]
    decisions = [c for c in claims
                 if c["origin_type"] == "marker" and c["status"] != "rejected"]
    supported = [c for c in claims if c["status"] == "supported"]
    in_flight = [e for e in experiments
                 if e["status"] in ("in_flight", "submitted")]
    completed = [e for e in experiments
                 if e["status"] in ("completed", "failed")
                 and e["identity_confidence"] == "exact"]

    lines = [f"# Resume pack: {task['title']}",
             f"Task: {task_id}  Status: {task['status']}"]
    if task.get("objective"):
        lines.append(f"Objective: {task['objective']}")
    lines.append(f"Primary next action: {task.get('next_action') or '(none recorded)'}")
    lines.append("")

    omissions: dict[str, int] = {}
    for title, items, total in [
        ("Blockers", blocker_items[:MAX_BLOCKERS], len(blocker_items)),
        ("Rejected approaches (do not repropose unchanged)",
         [f"[{c['claim_id']}] {c['statement']}" for c in rejected[:MAX_REJECTED]],
         len(rejected)),
        ("Active hypotheses / claims needing evidence",
         [f"[{c['claim_id']}] ({c['status']}, scope={c['confirmation_scope']}, "
          f"evidence={c['evidence_level']}) {c['statement']}"
          for c in hypotheses[:MAX_HYPOTHESES]], len(hypotheses)),
        ("User decisions",
         [f"[{c['claim_id']}] {c['statement']}" for c in decisions[:MAX_EVIDENCE]],
         len(decisions)),
        ("Supported results (scope shown; scope=none is never evidence)",
         [f"[{c['claim_id']}] scope={c['confirmation_scope']} "
          f"evidence={c['evidence_level']}: {c['statement']}"
          for c in supported[:MAX_EVIDENCE]], len(supported)),
        ("In-flight / submitted experiments",
         [f"[{e['experiment_id']}] {e['status']}"
          f"{' remote=' + str(e['remote_state']) if e['remote_state'] else ''}"
          f"{' run=' + str(e['remote_run_id']) if e['remote_run_id'] else ''}: "
          f"{e['command']}" for e in in_flight], len(in_flight)),
        ("Exact experiments not to repeat unchanged",
         [f"[{e['experiment_id']}] {e['outcome_class']}: {e['command']}"
          for e in completed[:MAX_EVIDENCE]], len(completed)),
    ]:
        section, omitted = _section(title, items, total)
        if omitted:
            omissions[title] = omitted
        lines.extend(section)
        if section:
            lines.append("")

    overflow_path = None
    if overflow_dir is not None:
        overflow_path = Path(overflow_dir) / f"overflow-{task_id}.md"
        overflow_path.parent.mkdir(parents=True, exist_ok=True)
        overflow_path.write_text(build_overflow_brief(ledger, task_id),
                                 encoding="utf-8")

    if omissions:
        summary = ", ".join(f"{k}: {v} omitted" for k, v in omissions.items())
        lines.append(f"Omissions: {summary}.")
    else:
        lines.append("Omissions: none.")
    if overflow_path:
        lines.append(f"Overflow brief: {overflow_path}")
    else:
        lines.append("Overflow brief: run `ledger resume --overflow` to generate.")
    lines.append("")
    lines.append("Ledger tools: ledger_status, ledger_search, "
                 "ledger_experiment_check, ledger_create_claim (propose only). "
                 "Claim confirmation is CLI-only by the user.")
    return redact("\n".join(lines))


def build_overflow_brief(ledger: Ledger, task_id: str) -> str:
    task = ledger.get_task(task_id)
    lines = [f"# Overflow brief: {task['title'] if task else task_id}", ""]
    lines.append("## Claims")
    for claim in ledger.list_claims(task_id=task_id, limit=200):
        lines.append(f"- [{claim['claim_id']}] {claim['status']} "
                     f"scope={claim['confirmation_scope']} "
                     f"evidence={claim['evidence_level']}: {claim['statement']}")
    lines.append("\n## Experiments")
    for exp in ledger.list_experiments(task_id=task_id, limit=200):
        lines.append(f"- [{exp['experiment_id']}] {exp['status']} "
                     f"{exp['outcome_class'] or ''} "
                     f"confidence={exp['identity_confidence']}: {exp['command']}")
    lines.append("\n## Recent events")
    for event in ledger.recent_events(task_id=task_id, limit=100):
        lines.append(f"- {event['created_at']} {event['event_type']}: {event['text']}")
    return redact("\n".join(lines))
