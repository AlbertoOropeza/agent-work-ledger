"""Import existing work context and export the ledger without lock-in.

Import sources:
- ``json``: generic nested JSON (for example a hand-rolled toolkit that
  maintains a structured state file).  Recognized keys anywhere in the
  tree -- decisions, rejected approaches, next actions, tasks, claims,
  notes -- become import items; unrelated scalars (ids, timestamps,
  paths) are ignored rather than turned into noise claims.
- ``memory-bank``: Cline Memory Bank markdown files.
- ``markdown``: ``CLAUDE.md`` / ``AGENTS.md`` style files; only bullets
  under decision/rejected/next/task headings, explicitly prefixed
  bullets, checkboxes, and ``/decision``-style markers are imported, so
  ordinary instruction bullets are not mistaken for decisions.
- ``git``: recent commit history as provenance events, plus
  ``Decision:`` / ``Rejected:`` / ``Next:`` lines in commit bodies.

Imported decisions and rejected approaches become *proposed* claims
(evidence ``model_assertion``, scope ``none``): importing a file never
confirms anything and never upgrades evidence.  Every item also leaves
an event carrying its provenance (source kind, path, key/heading), and
re-importing the same content is deduplicated.

Export is plain JSON or Markdown, redacted, with no override tokens or
other secrets, so the data stays usable without this tool.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .core import Ledger
from .normalization import normalize_statement
from .redaction import redact

IMPORT_SOURCES = ("json", "memory-bank", "markdown", "git")
EXPORT_FORMATS = ("markdown", "json")
MAX_ITEMS = 500
MAX_TEXT = 2000

# ---------------------------------------------------------------- items

_KIND_PREFIX = {
    "decision": "",
    "rejected": "Rejected approach (imported, unconfirmed): ",
    "claim": "",
}


def _clean(text) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip(" \t-•*")
    return redact(text)[:MAX_TEXT].strip()


def _item(kind: str, text, source: str, locator: str) -> dict | None:
    text = _clean(text)
    if len(text) < 3:
        return None
    return {"kind": kind, "text": text, "source": source,
            "locator": locator}


def _dedupe_items(items: list[dict]) -> list[dict]:
    seen: set[tuple[str, str]] = set()
    out = []
    for item in items:
        key = (item["kind"], normalize_statement(item["text"]))
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out[:MAX_ITEMS]


# ------------------------------------------------------------------ JSON

_KEY_KINDS = {
    "decision": "decision", "decisions": "decision",
    "decided": "decision", "conclusion": "decision",
    "conclusions": "decision", "finding": "decision",
    "findings": "decision", "result": "decision", "results": "decision",
    "rejected": "rejected", "rejected_approach": "rejected",
    "rejected_approaches": "rejected", "rejections": "rejected",
    "alternatives_rejected": "rejected", "ruled_out": "rejected",
    "next": "next", "next_action": "next", "next_actions": "next",
    "next_step": "next", "next_steps": "next", "todo": "next",
    "todos": "next", "remaining": "next", "open_items": "next",
    "task": "task", "tasks": "task",
    "claim": "claim", "claims": "claim", "hypothesis": "claim",
    "hypotheses": "claim",
    "note": "note", "notes": "note", "blocker": "note",
    "blockers": "note", "open_question": "note",
    "open_questions": "note",
}
_TEXT_FIELDS = ("statement", "text", "title", "name", "decision", "action",
                "summary", "description", "objective", "approach")
_REASON_FIELDS = ("reason", "rationale", "why", "because", "detail",
                  "details", "evidence")


def _norm_key(key) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(key).strip().lower()).strip("_")


def _dict_text(obj: dict) -> str | None:
    for field in _TEXT_FIELDS:
        value = obj.get(field)
        if isinstance(value, str) and value.strip():
            text = value.strip()
            for reason_field in _REASON_FIELDS:
                reason = obj.get(reason_field)
                if isinstance(reason, str) and reason.strip() \
                        and reason.strip() not in text:
                    text += f" ({reason_field}: {reason.strip()})"
                    break
            return text
    return None


def _walk_json(node, kind: str | None, locator: str, source: str,
               items: list[dict], depth: int = 0) -> None:
    if depth > 12 or len(items) >= MAX_ITEMS:
        return
    if isinstance(node, str):
        if kind:
            item = _item(kind, node, source, locator)
            if item:
                items.append(item)
        return
    if isinstance(node, list):
        for index, child in enumerate(node):
            _walk_json(child, kind, f"{locator}[{index}]", source, items,
                       depth + 1)
        return
    if not isinstance(node, dict):
        return
    declared = _norm_key(node.get("kind") or node.get("type") or "")
    own_kind = _KEY_KINDS.get(declared, kind)
    text = _dict_text(node)
    consumed: set[str] = set()
    if own_kind and text:
        item = _item(own_kind, text, source, locator)
        if item:
            if own_kind == "task" and isinstance(node.get("objective"), str):
                item["objective"] = _clean(node["objective"])
            items.append(item)
        # The text/reason fields were folded into the item; do not also
        # walk them as nested content.
        consumed = {k for k in node
                    if _norm_key(k) in _TEXT_FIELDS + _REASON_FIELDS}
    for key, value in node.items():
        if key in consumed:
            continue
        child_kind = _KEY_KINDS.get(_norm_key(key), own_kind if text is None
                                    else None)
        _walk_json(value, child_kind, f"{locator}.{key}", source, items,
                   depth + 1)


def parse_json_import(path: Path) -> list[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(
            f"cannot read JSON import file {path}: {exc} "
            f"(hint: check the path, or use --from markdown for notes)"
        ) from exc
    items: list[dict] = []
    _walk_json(data, None, "$", str(path), items)
    return _dedupe_items(items)


# -------------------------------------------------------------- markdown

_HEADING_KINDS = (
    (re.compile(r"reject|ruled out|alternatives?\b.*\b(no|not|reject)",
                re.I), "rejected"),
    (re.compile(r"decision|decided|conclusion|finding", re.I), "decision"),
    (re.compile(r"next step|next action|to-?do|remaining|upcoming|"
                r"what'?s left|follow-?up", re.I), "next"),
    (re.compile(r"\btasks?\b", re.I), "task"),
    (re.compile(r"blocker|open question|note", re.I), "note"),
)
_PREFIX_KINDS = (
    (re.compile(r"^(?:decision|decided)\s*:\s*(.+)$", re.I), "decision"),
    (re.compile(r"^(?:rejected|reject|ruled out)\s*:\s*(.+)$", re.I),
     "rejected"),
    (re.compile(r"^(?:next|todo|next step|next action)\s*:\s*(.+)$", re.I),
     "next"),
    (re.compile(r"^task\s*:\s*(.+)$", re.I), "task"),
    (re.compile(r"^/(decision|reject|next)\s+(.+)$"),
     None),  # marker kind resolved below
)
_MARKER_KINDS = {"decision": "decision", "reject": "rejected",
                 "next": "next"}
_BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.*\S)\s*$")
_CHECKBOX = re.compile(r"^\[( |x|X)\]\s+(.*\S)\s*$")
_HEADING = re.compile(r"^#{1,6}\s+(.*\S)\s*$")


def _heading_kind(heading: str) -> str | None:
    for pattern, kind in _HEADING_KINDS:
        if pattern.search(heading):
            return kind
    return None


def parse_markdown_text(text: str, source: str,
                        default_kind: str | None = None) -> list[dict]:
    items: list[dict] = []
    heading = ""
    kind = default_kind
    for line in text.splitlines():
        heading_match = _HEADING.match(line)
        if heading_match:
            heading = heading_match.group(1)
            kind = _heading_kind(heading) or default_kind
            continue
        bullet = _BULLET.match(line)
        body = bullet.group(1) if bullet else line.strip()
        if not body or body.startswith("```"):
            continue
        checkbox = _CHECKBOX.match(body)
        if checkbox:
            done = checkbox.group(1).lower() == "x"
            item = _item("note" if done else "next", checkbox.group(2),
                         source, heading or "checkbox")
            if item:
                items.append(item)
            continue
        prefixed = False
        for pattern, prefix_kind in _PREFIX_KINDS:
            match = pattern.match(body)
            if match:
                if prefix_kind is None:
                    item_kind = _MARKER_KINDS[match.group(1)]
                    item_text = match.group(2)
                else:
                    item_kind, item_text = prefix_kind, match.group(1)
                item = _item(item_kind, item_text, source,
                             heading or "prefix")
                if item:
                    items.append(item)
                prefixed = True
                break
        if prefixed or not bullet or kind is None:
            continue
        # Strip markdown emphasis/links for a readable statement.
        cleaned = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", body)
        cleaned = cleaned.replace("**", "").replace("`", "")
        item = _item(kind, cleaned, source, heading)
        if item:
            items.append(item)
    return _dedupe_items(items)


def _markdown_files(path: Path, names: tuple[str, ...]) -> list[Path]:
    if path.is_file():
        return [path]
    if path.is_dir():
        found = [path / name for name in names if (path / name).is_file()]
        return found
    return []


def parse_markdown_import(path: Path) -> list[dict]:
    files = _markdown_files(path, ("CLAUDE.md", "AGENTS.md"))
    if not files:
        raise ValueError(
            f"no CLAUDE.md or AGENTS.md found at {path} "
            f"(hint: pass --path FILE.md, or run from the project root)")
    items: list[dict] = []
    for file in files:
        items.extend(parse_markdown_text(
            file.read_text(encoding="utf-8", errors="replace"), str(file)))
    return _dedupe_items(items)


_MEMORY_BANK_FILES = ("projectbrief.md", "productContext.md",
                      "activeContext.md", "systemPatterns.md",
                      "techContext.md", "progress.md")


def parse_memory_bank_import(path: Path) -> list[dict]:
    root = path
    if root.is_dir() and (root / "memory-bank").is_dir():
        root = root / "memory-bank"
    if root.is_file():
        files = [root]
    elif root.is_dir():
        files = [root / name for name in _MEMORY_BANK_FILES
                 if (root / name).is_file()]
        if not files:
            files = sorted(root.glob("*.md"))
    else:
        files = []
    if not files:
        raise ValueError(
            f"no Memory Bank markdown found at {path} "
            f"(hint: pass --path memory-bank or the project root "
            f"containing memory-bank/)")
    items: list[dict] = []
    for file in files:
        # activeContext/progress carry current focus and remaining work;
        # their unheaded bullets default to next/note respectively.
        default = {"activeContext.md": "next",
                   "progress.md": "note"}.get(file.name)
        items.extend(parse_markdown_text(
            file.read_text(encoding="utf-8", errors="replace"), str(file),
            default_kind=default))
    return _dedupe_items(items)


# ------------------------------------------------------------------- git

def parse_git_import(path: Path, limit: int = 50) -> list[dict]:
    limit = max(1, min(int(limit or 50), 500))
    fmt = "%H%x1f%ad%x1f%s%x1f%b%x1e"
    try:
        proc = subprocess.run(
            ["git", "-C", str(path), "log", f"--max-count={limit}",
             "--date=short", f"--pretty=format:{fmt}"],
            capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(
            f"cannot run git log in {path}: {exc} "
            f"(hint: install git, or use --from markdown)") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip().splitlines()
        raise ValueError(
            f"git log failed in {path}: {detail[0] if detail else 'unknown'} "
            f"(hint: pass --path REPO for a git working tree with commits)")
    items: list[dict] = []
    for record in proc.stdout.split("\x1e"):
        parts = record.strip("\n").split("\x1f")
        if len(parts) < 3 or not parts[0].strip():
            continue
        commit, date, subject = (p.strip() for p in parts[:3])
        body = parts[3] if len(parts) > 3 else ""
        item = _item("note", f"commit {commit[:12]} ({date}): {subject}",
                     str(path), f"git:{commit}")
        if item:
            item["commit"] = commit
            items.append(item)
        for line in body.splitlines():
            for pattern, kind in _PREFIX_KINDS[:3]:
                match = pattern.match(line.strip())
                if match:
                    extra = _item(kind, match.group(1), str(path),
                                  f"git:{commit[:12]}")
                    if extra:
                        items.append(extra)
                    break
    return _dedupe_items(items)


def collect_import_items(source: str, path: str | Path | None,
                         limit: int = 50) -> tuple[list[dict], str]:
    source = (source or "").strip().lower()
    if source not in IMPORT_SOURCES:
        raise ValueError(
            f"unknown import source {source!r}; use one of "
            f"{', '.join(IMPORT_SOURCES)} (hint: ledger import --help)")
    root = Path(path) if path else Path.cwd()
    if source == "json":
        if path is None:
            candidates = [Path.cwd() / name for name in
                          ("ledger-state.json", "state.json", "work.json")]
            root = next((c for c in candidates if c.is_file()),
                        candidates[0])
        if not root.is_file():
            raise ValueError(
                f"JSON import file not found: {root} "
                f"(hint: ledger import --from json --path state.json)")
        return parse_json_import(root), str(root)
    if source == "markdown":
        return parse_markdown_import(root), str(root)
    if source == "memory-bank":
        return parse_memory_bank_import(root), str(root)
    return parse_git_import(root, limit=limit), str(root)


# ----------------------------------------------------------------- apply

def _existing_keys(ledger: Ledger, task_id: str) -> set[tuple[str, str]]:
    keys: set[tuple[str, str]] = set()
    for (statement,) in ledger.conn.execute(
            "SELECT v.statement FROM claims c JOIN claim_versions v"
            " ON v.claim_version_id=c.current_version_id"
            " WHERE c.task_id=?", (task_id,)):
        keys.add(("claim", normalize_statement(statement)))
    for (text,) in ledger.conn.execute(
            "SELECT text FROM events WHERE task_id=? AND"
            " event_type LIKE 'imported_%'", (task_id,)):
        keys.add(("event", normalize_statement(text)))
    for (title,) in ledger.conn.execute("SELECT title FROM tasks"):
        keys.add(("task", normalize_statement(title or "")))
    return keys


def import_items(ledger: Ledger, source: str, path: str | Path | None = None,
                 task_id: str | None = None, dry_run: bool = False,
                 limit: int = 50) -> dict:
    """Import items as proposed claims/events with provenance, deduped."""
    items, resolved_path = collect_import_items(source, path, limit=limit)
    if task_id is None:
        info = ledger.resolve_task_info(None, cwd=str(Path.cwd()))
        if info.get("ambiguous"):
            raise ValueError(
                "ambiguous task resolution for import; pass --task TASK_ID "
                f"(hint: ledger task-list --json). Candidates: "
                f"{info['candidates']}")
        task_id = info["task_id"]
        if info.get("provisional") and not dry_run:
            ledger.promote_task(task_id, title="Imported work context")
    elif not ledger.get_task(task_id):
        raise ValueError(
            f"unknown task {task_id} (hint: ledger task-list --json)")

    existing = _existing_keys(ledger, task_id)
    task = ledger.get_task(task_id) or {}
    created_claims: list[dict] = []
    created_tasks: list[dict] = []
    created_events = 0
    skipped = 0
    next_set = None
    preview: list[dict] = []

    for item in items:
        kind, text = item["kind"], item["text"]
        statement = _KIND_PREFIX.get(kind, "") + text
        claim_key = ("claim", normalize_statement(statement))
        event_text = f"Imported {kind} from {source} ({item['locator']}): {text}"
        event_key = ("event", normalize_statement(event_text))
        duplicate = claim_key in existing or event_key in existing or (
            kind == "task"
            and ("task", normalize_statement(text)) in existing)
        preview.append({**item, "action": "skip_duplicate" if duplicate
                        else "would_import" if dry_run else "imported"})
        if duplicate:
            skipped += 1
            continue
        existing.add(claim_key)
        existing.add(event_key)
        if dry_run:
            continue
        provenance = {"import": {"source": source, "path": resolved_path,
                                 "item_source": item["source"],
                                 "locator": item["locator"], "kind": kind}}
        if kind in ("decision", "rejected", "claim"):
            claim_id = ledger.create_claim(
                statement, task_id=task_id, origin_type="import",
                status="proposed", confirmation_scope="none",
                evidence_level="model_assertion", agent_actor_id="import",
                evidence_identity=provenance)
            created_claims.append({"claim_id": claim_id, "kind": kind,
                                   "statement": statement})
        elif kind == "task":
            new_task = ledger.create_task(
                text[:200], objective=item.get("objective"),
                status="provisional", repo_path=str(Path.cwd()))
            existing.add(("task", normalize_statement(text)))
            created_tasks.append({"task_id": new_task, "title": text[:200]})
        elif kind == "next" and next_set is None \
                and not (task.get("next_action") or "").strip():
            ledger.set_next_action(task_id, text)
            next_set = text
            task = {**task, "next_action": text}
        ledger.add_event(f"imported_{kind}", event_text, task_id=task_id,
                         agent_actor_id="import", payload=provenance)
        created_events += 1

    if not dry_run:
        ledger.add_event(
            "import",
            f"Imported {len(items) - skipped} item(s) from {source} "
            f"{resolved_path}; {skipped} duplicate(s) skipped. "
            f"Imported claims are proposed, not confirmed.",
            task_id=task_id, agent_actor_id="import",
            payload={"source": source, "path": resolved_path,
                     "items": len(items), "skipped": skipped})
    return {
        "source": source, "path": resolved_path, "task_id": task_id,
        "dry_run": dry_run, "found": len(items),
        "imported": 0 if dry_run else len(items) - skipped,
        "would_import": len(items) - skipped if dry_run else None,
        "skipped_duplicates": skipped,
        "claims": created_claims, "tasks_created": created_tasks,
        "events_created": created_events, "next_action_set": next_set,
        "items": preview,
        "note": "Imported claims are proposed (scope none, "
                "model_assertion); importing never confirms anything.",
        "next": ["ledger resume",
                 "ledger claim-list --json  # review imported proposals"],
    }


# ---------------------------------------------------------------- export

def _redact_obj(node):
    if isinstance(node, str):
        return redact(node)
    if isinstance(node, dict):
        return {k: _redact_obj(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_redact_obj(v) for v in node]
    return node


def export_data(ledger: Ledger, task_id: str | None = None) -> dict:
    """Full redacted export.  Override tokens/settings secrets excluded."""
    if task_id and not ledger.get_task(task_id):
        raise ValueError(
            f"unknown task {task_id} (hint: ledger task-list --json)")
    where = " WHERE task_id=?" if task_id else ""
    params = (task_id,) if task_id else ()

    def rows(sql, args=params):
        return [dict(r) for r in ledger.conn.execute(sql, args)]

    tasks = rows(f"SELECT * FROM tasks{where} ORDER BY created_at")
    claims = rows(
        "SELECT c.claim_id, c.task_id, c.origin_type, c.created_at,"
        " v.statement, v.status, v.confirmation_scope, v.evidence_level,"
        " v.staleness_policy, v.version, v.evidence_identity_json"
        " FROM claims c JOIN claim_versions v"
        " ON v.claim_version_id=c.current_version_id"
        + (" WHERE c.task_id=?" if task_id else "")
        + " ORDER BY c.created_at")
    experiments = rows(
        "SELECT experiment_id, task_id, command, identity_confidence,"
        " status, outcome_class, exit_code, cost_class, started_at,"
        " completed_at, remote_system, remote_run_id, remote_state"
        f" FROM experiments{where} ORDER BY started_at")
    events = rows(
        "SELECT event_id, task_id, event_type, text, created_at"
        f" FROM events{where} ORDER BY created_at")
    data = {
        "format": "agent-work-ledger-export",
        "format_version": 1,
        "ledger_version": __version__,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "redacted": True,
        "note": "Plain JSON/Markdown export; no lock-in. Override tokens "
                "and secrets are excluded/redacted. Proposed claims are "
                "not confirmed facts.",
        "tasks": tasks, "claims": claims, "experiments": experiments,
        "events": events,
        "counts": {"tasks": len(tasks), "claims": len(claims),
                   "experiments": len(experiments), "events": len(events)},
    }
    return _redact_obj(data)


def render_export_markdown(data: dict) -> str:
    lines = ["# Agent Work Ledger export", "",
             f"Exported: {data['exported_at']}  "
             f"Ledger version: {data['ledger_version']}  Redacted: yes",
             "", f"> {data['note']}", ""]
    claims_by_task: dict[str, list[dict]] = {}
    for claim in data["claims"]:
        claims_by_task.setdefault(claim.get("task_id") or "", []).append(claim)
    exps_by_task: dict[str, list[dict]] = {}
    for exp in data["experiments"]:
        exps_by_task.setdefault(exp.get("task_id") or "", []).append(exp)
    events_by_task: dict[str, list[dict]] = {}
    for event in data["events"]:
        events_by_task.setdefault(event.get("task_id") or "", []).append(event)

    def claim_lines(claims):
        return [f"- [{c['status']}, scope={c['confirmation_scope']}, "
                f"evidence={c['evidence_level']}] {c['statement']}"
                for c in claims] or ["- (none)"]

    seen_tasks = set()
    for task in data["tasks"]:
        tid = task["task_id"]
        seen_tasks.add(tid)
        lines += [f"## Task: {task.get('title') or tid}", "",
                  f"- ID: `{tid}`  Status: {task.get('status')}"]
        if task.get("objective"):
            lines.append(f"- Objective: {task['objective']}")
        if task.get("next_action"):
            lines.append(f"- Next action: {task['next_action']}")
        lines += ["", "### Claims", *claim_lines(claims_by_task.get(tid, [])),
                  "", "### Experiments"]
        lines += [f"- [{e['status']}/{e.get('outcome_class') or '-'} "
                  f"confidence={e.get('identity_confidence')}] "
                  f"`{e.get('command') or ''}`"
                  for e in exps_by_task.get(tid, [])] or ["- (none)"]
        lines += ["", "### Events"]
        lines += [f"- {e['created_at']} {e['event_type']}: {e['text']}"
                  for e in events_by_task.get(tid, [])] or ["- (none)"]
        lines.append("")
    orphan_claims = [c for tid, cs in claims_by_task.items()
                     if tid not in seen_tasks for c in cs]
    if orphan_claims:
        lines += ["## Claims without a task", *claim_lines(orphan_claims), ""]
    return redact("\n".join(lines).rstrip() + "\n")


def export_ledger(ledger: Ledger, fmt: str = "markdown",
                  output: str | Path | None = None,
                  task_id: str | None = None,
                  force: bool = False) -> tuple[str, dict]:
    """Return (rendered_text, summary); writes *output* when given."""
    fmt = (fmt or "markdown").strip().lower()
    if fmt not in EXPORT_FORMATS:
        raise ValueError(
            f"unknown export format {fmt!r}; use markdown or json "
            f"(hint: ledger export --format markdown --output ledger.md)")
    data = export_data(ledger, task_id=task_id)
    text = (json.dumps(data, indent=2, default=str) + "\n"
            if fmt == "json" else render_export_markdown(data))
    summary = {"format": fmt, "task_id": task_id, "counts": data["counts"],
               "redacted": True, "output": None, "bytes": len(text.encode())}
    if output:
        dest = Path(output)
        if dest.exists() and not force:
            raise ValueError(
                f"export output already exists: {dest} "
                f"(hint: pass --force to overwrite, or choose another "
                f"--output path)")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
        summary["output"] = str(dest)
    return text, summary


def import_fingerprint(items: list[dict]) -> str:
    """Stable fingerprint of an item set (diagnostics/tests)."""
    blob = json.dumps([(i["kind"], normalize_statement(i["text"]))
                       for i in items], sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]
