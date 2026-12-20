"""Product UX layer: setup profiles, uninstall, doctor --fix, and
human-readable rendering.

This module wraps the safe-profile setup in :mod:`.pilot` (hooks +
resume + guard only; writer/shims/poller/consolidator stay opt-in) and
adds: profile templates, a true dry-run that writes nothing and creates
no task, uninstall that removes only ledger-owned hooks/MCP entries
(with backups), safe doctor fixes that never delete data, and plain
text output for the commands a human runs first.  ``--json`` output is
unchanged everywhere.
"""
from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path

from .config import check_config, parse_ledger_yaml
from .core import Ledger
from .pilot import setup_project
from .templates import render_ledger_yaml, validate_profile

AGENTS = ("claude", "cline", "opencode")


def backup_file(path: Path) -> str | None:
    if not path.exists():
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    dest = path.with_name(path.name + f".bak-{stamp}")
    counter = 1
    while dest.exists():
        dest = path.with_name(path.name + f".bak-{stamp}-{counter}")
        counter += 1
    shutil.copy2(path, dest)
    return str(dest)


def _validate_agent(agent: str) -> str:
    name = (agent or "").strip().lower()
    if name not in AGENTS:
        raise ValueError(
            f"unknown agent {agent!r}; use one of {', '.join(AGENTS)} "
            f"(hint: ledger setup --agent claude)")
    return name


# ------------------------------------------------------------------ setup

def _agent_files(agent: str, project: Path) -> list[Path]:
    if agent == "claude":
        return [project / ".claude" / "settings.json",
                project / ".mcp.json"]
    if agent == "cline":
        files = [project / "cline_mcp_settings.json"]
        for name in ("TaskStart", "UserPromptSubmit", "PreToolUse",
                     "PostToolUse", "TaskComplete"):
            files += [project / ".clinerules" / "hooks" / name,
                      project / ".clinerules" / "hooks" / f"{name}.ps1"]
        files.append(project / ".clinerules" / "agent-work-ledger.md")
        return files
    return [project / "opencode.json",
            project / ".opencode" / "plugins" / "agent-work-ledger.js"]


def _setup_plan(ledger: Ledger, agent: str, project: Path,
                profile: str) -> dict:
    """Dry-run plan: reads only, writes nothing, creates no task."""
    actions: list[dict] = []
    matching = [t for t in ledger.list_tasks(limit=200)
                if t.get("status") == "active"
                and Ledger._repo_matches(t.get("repo_path"), str(project))]
    actions.append({
        "path": str(ledger.path), "action": "db_ready",
        "task_id": matching[0]["task_id"] if len(matching) == 1 else None,
        "task_action": ("reused" if len(matching) == 1 else
                        "ambiguous_not_created" if matching else
                        "would_create_from_repo_branch")})
    config_path = project / ".ledger.yaml"
    actions.append({"path": str(config_path),
                    "action": "exists_kept" if config_path.exists()
                    else "would_write",
                    "profile": profile})
    for path in _agent_files(agent, project):
        actions.append({"path": str(path),
                        "action": "would_merge" if path.exists()
                        else "would_write"})
    return {"agent": agent, "project": str(project), "dry_run": True,
            "profile": profile,
            "safe_profile": "hooks+resume+guard only; writer/shims/"
                            "poller/consolidator opt-in, not enabled",
            "task_id": actions[0]["task_id"], "actions": actions,
            "backups": [],
            "config_check": {"ok": True, "note": "dry-run; nothing written"},
            "next": [f"ledger setup --agent {agent} --profile {profile}",
                     "ledger doctor"]}


def setup_with_profile(ledger: Ledger, agent: str = "claude",
                       project: str | Path = ".", profile: str = "generic",
                       dry_run: bool = False,
                       force_profile: bool = False) -> dict:
    agent = _validate_agent(agent)
    profile = validate_profile(profile)
    project = Path(project).resolve()
    if dry_run:
        return _setup_plan(ledger, agent, project, profile)
    project.mkdir(parents=True, exist_ok=True)
    config_path = project / ".ledger.yaml"
    profile_action = None
    if not config_path.exists() or force_profile:
        text = render_ledger_yaml(profile, project)
        if config_path.exists() \
                and config_path.read_text(encoding="utf-8") == text:
            profile_action = {"path": str(config_path),
                              "action": "unchanged", "profile": profile}
        else:
            backup = backup_file(config_path)
            config_path.write_text(text, encoding="utf-8")
            profile_action = {"path": str(config_path), "action": "written",
                              "profile": profile, "backup": backup}
    result = setup_project(ledger, agent, project=project, dry_run=False)
    if profile_action is not None:
        result["actions"] = [result["actions"][0], profile_action,
                             *result["actions"][2:]]
        result["profile_applied"] = True
    else:
        result["profile_applied"] = False
        result["profile_note"] = (
            f"existing .ledger.yaml kept; profile {profile!r} not applied "
            f"(hint: ledger setup --agent {agent} --profile {profile} "
            f"--force-profile rewrites it with a backup)")
    result["profile"] = profile
    result["backups"] = [a["backup"] for a in result["actions"]
                         if a.get("backup")]
    result["next"] = [
        "ledger doctor",
        "start your agent; the resume pack injects at session start",
        "ledger why-blocked \"<command>\"  # explain any guard block",
        "ledger kill-switch on  # stop blocking/injection anytime",
        f"ledger uninstall --agent {agent} --dry-run  # preview removal",
        "after 7 days: ledger pilot-report",
    ]
    return result


# -------------------------------------------------------------- uninstall

def _is_ledger_command(command) -> bool:
    if isinstance(command, list):
        return bool(command) and Path(str(command[0])).name in (
            "ledger", "ledger.exe") and "mcp" in [str(c) for c in command]
    return isinstance(command, str) and command.strip().startswith(
        ("ledger hook", "ledger mcp"))


def _is_ledger_mcp_entry(entry) -> bool:
    if not isinstance(entry, dict):
        return False
    command = entry.get("command")
    if isinstance(command, list):
        return _is_ledger_command(command)
    args = [str(a) for a in entry.get("args") or []]
    return (isinstance(command, str)
            and Path(command).name in ("ledger", "ledger.exe")
            and "mcp" in args)


def _strip_ledger_hooks(settings: dict) -> bool:
    """Remove only ledger hook commands in place; True if changed."""
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return False
    changed = False
    for event in list(hooks):
        entries = hooks[event]
        if not isinstance(entries, list):
            continue
        kept_entries = []
        for entry in entries:
            if not isinstance(entry, dict) \
                    or not isinstance(entry.get("hooks"), list):
                kept_entries.append(entry)
                continue
            kept_hooks = [h for h in entry["hooks"]
                          if not (isinstance(h, dict)
                                  and _is_ledger_command(h.get("command")))]
            if len(kept_hooks) != len(entry["hooks"]):
                changed = True
            if kept_hooks:
                kept_entries.append({**entry, "hooks": kept_hooks})
            elif len(kept_hooks) == len(entry["hooks"]):
                kept_entries.append(entry)
        if kept_entries:
            hooks[event] = kept_entries
        else:
            del hooks[event]
            changed = True
    if not hooks:
        settings.pop("hooks", None)
    return changed


def _strip_mcp_entry(settings: dict, container: str) -> bool:
    servers = settings.get(container)
    if not isinstance(servers, dict):
        return False
    entry = servers.get("agent-work-ledger")
    if entry is None or not _is_ledger_mcp_entry(entry):
        return False
    del servers["agent-work-ledger"]
    if not servers:
        settings.pop(container, None)
    return True


def _edit_json(path: Path, mutate, dry_run: bool) -> dict:
    if not path.exists():
        return {"path": str(path), "action": "not_present"}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return {"path": str(path), "action": "skipped_unparseable",
                "detail": "existing file is not valid JSON; not touched"}
    if not isinstance(data, dict) or not mutate(data):
        return {"path": str(path), "action": "unchanged",
                "detail": "no ledger entries found; other settings kept"}
    backup = None
    if not dry_run:
        backup = backup_file(path)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return {"path": str(path),
            "action": "would_update" if dry_run else "updated",
            "backup": backup}


def _remove_owned_file(path: Path, owned, dry_run: bool) -> dict:
    if not path.exists():
        return {"path": str(path), "action": "not_present"}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return {"path": str(path), "action": "skipped_unreadable",
                "detail": str(exc)}
    if not owned(text):
        return {"path": str(path), "action": "kept_not_ledger_owned",
                "detail": "content does not look ledger-generated; kept"}
    backup = None
    if not dry_run:
        backup = backup_file(path)
        path.unlink()
    return {"path": str(path),
            "action": "would_remove" if dry_run else "removed",
            "backup": backup}


def uninstall_agent(agent: str = "claude", project: str | Path = ".",
                    dry_run: bool = False) -> dict:
    """Remove only ledger hooks/MCP entries for *agent*, with backups.

    The database and ``.ledger.yaml`` are never deleted: uninstalling the
    agent wiring must not destroy recorded work.
    """
    agent = _validate_agent(agent)
    project = Path(project).resolve()
    actions: list[dict] = []
    if agent == "claude":
        actions.append(_edit_json(project / ".claude" / "settings.json",
                                  _strip_ledger_hooks, dry_run))
        actions.append(_edit_json(
            project / ".mcp.json",
            lambda d: _strip_mcp_entry(d, "mcpServers"), dry_run))
    elif agent == "cline":
        actions.append(_edit_json(
            project / "cline_mcp_settings.json",
            lambda d: _strip_mcp_entry(d, "mcpServers"), dry_run))
        hook_dir = project / ".clinerules" / "hooks"
        for name in ("TaskStart", "UserPromptSubmit", "PreToolUse",
                     "PostToolUse", "TaskComplete"):
            actions.append(_remove_owned_file(
                hook_dir / name,
                lambda t: "ledger hook --format cline" in t
                and len(t.strip().splitlines()) <= 4, dry_run))
            actions.append(_remove_owned_file(
                hook_dir / f"{name}.ps1",
                lambda t: t.strip() == "ledger hook --format cline",
                dry_run))
        actions.append(_remove_owned_file(
            project / ".clinerules" / "agent-work-ledger.md",
            lambda t: t.startswith("# Agent Work Ledger"), dry_run))
    else:  # opencode
        actions.append(_edit_json(
            project / "opencode.json",
            lambda d: _strip_mcp_entry(d, "mcp"), dry_run))
        actions.append(_remove_owned_file(
            project / ".opencode" / "plugins" / "agent-work-ledger.js",
            lambda t: "Agent Work Ledger" in t and "ledger" in t, dry_run))
    changed = [a for a in actions
               if a["action"] in ("updated", "removed", "would_update",
                                  "would_remove")]
    return {"agent": agent, "project": str(project), "dry_run": dry_run,
            "actions": actions, "changed": len(changed),
            "backups": [a["backup"] for a in actions if a.get("backup")],
            "kept": ["ledger database (recorded work is never deleted)",
                     ".ledger.yaml (delete it yourself if unwanted)"],
            "next": [f"ledger setup --agent {agent}  # reinstall anytime"]}


# ------------------------------------------------------------- doctor fix

def doctor_fix(ledger: Ledger, config_path: str | Path = ".ledger.yaml",
               profile: str = "generic", dry_run: bool = False,
               db_existed: bool = True,
               db_path: str | Path | None = None) -> list[dict]:
    """Safe fixes only: create what is missing, never delete or rewrite
    user content.  Returns the list of fix actions taken/planned."""
    profile = validate_profile(profile)
    fixes: list[dict] = []
    planned_db = Path(db_path) if db_path else Path(ledger.path)
    if not db_existed:
        fixes.append({"name": "init_db", "path": str(planned_db),
                      "action": "would_init" if dry_run else "initialized"})
    db_dir = planned_db.parent
    if str(planned_db) != ":memory:" and not db_dir.exists():
        if not dry_run:
            db_dir.mkdir(parents=True, exist_ok=True)
        fixes.append({"name": "db_dir", "path": str(db_dir),
                      "action": "would_create" if dry_run else "created"})
    config = Path(config_path)
    project = config.parent if str(config.parent) else Path(".")
    if not project.exists():
        if not dry_run:
            project.mkdir(parents=True, exist_ok=True)
        fixes.append({"name": "config_dir", "path": str(project),
                      "action": "would_create" if dry_run else "created"})
    if not config.exists():
        if not dry_run:
            config.write_text(render_ledger_yaml(profile, project),
                              encoding="utf-8")
        fixes.append({"name": "create_config", "path": str(config),
                      "profile": profile,
                      "action": "would_create" if dry_run else "created"})
    else:
        # Repair missing declared directories (creates empty dirs only).
        try:
            parsed = parse_ledger_yaml(
                config.read_text(encoding="utf-8"))
        except OSError:
            parsed = {"declared_paths": []}
        root = project.resolve()
        for declared in parsed.get("declared_paths") or []:
            if declared in (".", ""):
                continue
            candidate = project / declared
            try:
                candidate.resolve().relative_to(root)
            except ValueError:
                fixes.append({"name": "declared_path", "path": declared,
                              "action": "skipped_escapes_project",
                              "hint": "edit .ledger.yaml to use a "
                                      "project-relative path"})
                continue
            if not candidate.exists():
                if not dry_run:
                    candidate.mkdir(parents=True, exist_ok=True)
                fixes.append({"name": "declared_dir", "path": str(candidate),
                              "action": "would_create" if dry_run
                              else "created"})
        check = check_config(config)
        if not check["ok"]:
            fixes.append({"name": "config_errors", "path": str(config),
                          "action": "not_auto_fixed",
                          "errors": check["errors"],
                          "hint": "fix the errors above in .ledger.yaml, "
                                  "then run `ledger check-config`; "
                                  "doctor --fix never rewrites your config"})
    if not fixes:
        fixes.append({"name": "none", "action": "nothing_to_fix"})
    return fixes


# -------------------------------------------------------- error guidance

_HINTS = (
    ("unknown claim", "run `ledger claim-list --json` and copy a real "
                      "claim_id; check --db / AGENT_WORK_LEDGER_DB"),
    ("unknown candidate", "copy the candidate_id exactly from ledger "
                          "output; only the user confirms corrections"),
    ("unknown task", "run `ledger task-list --json` and copy a real task_id"),
    ("ambiguous task", "run `ledger task-list --json`, then pass "
                       "--task TASK_ID or set LEDGER_TASK_ID"),
    ("config not found", "run `ledger setup` or `ledger doctor --fix` "
                         "to create .ledger.yaml"),
    ("cannot open ledger db", "check the --db path and directory "
                              "permissions; preserve the DB file and "
                              "report the error if it may be corrupt"),
    ("confirmation requires", "the user must run the confirm command in "
                              "an interactive terminal"),
    ("override issuance requires", "the user must run "
                                   "`ledger override-issue` in an "
                                   "interactive terminal"),
)


def error_hint(message: str) -> str | None:
    lowered = str(message).lower()
    if "(hint:" in lowered:
        return None  # message already carries its own hint
    for needle, hint in _HINTS:
        if needle in lowered:
            return hint
    return None


# ----------------------------------------------------- human renderers

def render_version(info: dict) -> str:
    return (f"agent-work-ledger {info['version']}\n"
            f"python {info['python']}  schema v{info['schema_version']}\n"
            f"Next: ledger doctor")


def render_status(status: dict) -> str:
    counts, metrics = status["counts"], status["metrics"]
    lines = [
        "Agent Work Ledger status",
        f"  Database:    {status['db_path']}",
        f"  Kill switch: {status['kill_switch']}"
        + ("  (guard blocking and resume injection are OFF)"
           if status["kill_switch"] == "on" else ""),
        f"  Observe-only: {'on (effective)' if status.get('observe_only_effective') else 'off' if not status['observe_only'] else 'armed (applies if kill switch on)'}",
        f"  Tasks: {counts['tasks']}  Events: {counts['events']}  "
        f"Claims: {counts['claims']}  Experiments: {counts['experiments']}",
        f"  Guard: {metrics['guard_block']} block(s), "
        f"{metrics['guard_warn']} warning(s), "
        f"{metrics['guard_override']} override(s), "
        f"{metrics['degraded_coverage']} degraded-coverage event(s)",
        f"  In flight/submitted: {metrics['in_flight']}  "
        f"Unknown remote state: {metrics['unknown_remote']}",
    ]
    if status.get("task_id"):
        lines.append(f"  Task: {status['task_id']}")
    if counts["tasks"] == 0:
        lines.append("Next: ledger setup   # create a task and agent wiring")
    elif metrics["unknown_remote"]:
        lines.append("Next: verify unknown remote runs in their own "
                     "system; unknown is not completed.")
    else:
        lines.append("Next: ledger resume")
    return "\n".join(lines)


def render_doctor(result: dict) -> str:
    lines = [f"Agent Work Ledger doctor: "
             f"{'OK' if result['ok'] else 'problems found'}",
             f"  Database: {result['db_path']}"]
    for check in result["checks"]:
        mark = "ok  " if check["ok"] else "FAIL"
        lines.append(f"  [{mark}] {check['name']}: {check['detail']}")
    for fix in result.get("fixes") or []:
        lines.append(f"  fix: {fix['name']} -> {fix['action']}"
                     + (f" ({fix['path']})" if fix.get("path") else "")
                     + (f"; {fix['hint']}" if fix.get("hint") else ""))
    if not result["ok"]:
        lines.append("Next: ledger doctor --fix   # safe fixes only; "
                     "never deletes data")
        lines.append("      db_integrity/fts5 failures are hard failures: "
                     "preserve the DB and report the full --json output.")
    else:
        lines.append("Next: ledger status")
    return "\n".join(lines)


def _render_actions(lines: list[str], actions: list[dict]) -> None:
    for action in actions:
        extra = ""
        if action.get("backup"):
            extra = f"  (backup: {action['backup']})"
        if action.get("detail"):
            extra += f"  ({action['detail']})"
        lines.append(f"  {action['action']:<22} {action['path']}{extra}")


def render_setup(result: dict) -> str:
    verb = "setup plan (dry-run, nothing written)" if result["dry_run"] \
        else "setup complete"
    lines = [f"Agent Work Ledger {verb}",
             f"  Agent: {result['agent']}  Profile: {result.get('profile')}"
             f"  Project: {result['project']}",
             f"  Task: {result.get('task_id') or '(resolved on real run)'}"]
    if result.get("profile_note"):
        lines.append(f"  Note: {result['profile_note']}")
    _render_actions(lines, result["actions"])
    doctor = result.get("doctor") or {}
    if doctor.get("checks"):
        lines.append(f"  Doctor: {'OK' if doctor['ok'] else 'see below'}")
        for check in doctor["checks"]:
            if not check["ok"]:
                lines.append(f"    [FAIL] {check['name']}: {check['detail']}")
    lines.append("Next:")
    lines += [f"  {step}" for step in result.get("next") or []]
    return "\n".join(lines)


def render_uninstall(result: dict) -> str:
    verb = "uninstall plan (dry-run, nothing changed)" if result["dry_run"] \
        else "uninstall complete"
    lines = [f"Agent Work Ledger {verb}",
             f"  Agent: {result['agent']}  Project: {result['project']}"]
    _render_actions(lines, result["actions"])
    lines.append("Kept: " + "; ".join(result["kept"]))
    lines.append("Next: " + "; ".join(result["next"]))
    return "\n".join(lines)


def render_why_blocked(result: dict) -> str:
    lines = [f"Command: {result['command']}",
             f"Decision: {result['decision']} "
             f"(confidence: {result['confidence']})",
             result["explanation"]]
    prior = result.get("prior_experiment")
    if prior:
        lines.append(
            f"Prior experiment: {prior['experiment_id']} "
            f"status={prior['status']} outcome={prior['outcome_class']} "
            f"exit_code={prior['exit_code']} "
            f"completed_at={prior['completed_at']}")
    if result.get("override"):
        lines.append(f"Override (user only): {result['override']}")
    lines.append(f"Kill switch: {result['kill_switch']}")
    return "\n".join(lines)


def render_pilot_report(report: dict) -> str:
    guard = report["guard"]
    lines = [
        f"Pilot report (nominal {report['window_days_nominal']} days"
        + (f", task {report['task_id']}" if report.get("task_id") else "")
        + ")",
        f"  Sessions: {report['sessions']}  "
        f"Experiments: {report['experiments']}  "
        f"Exact identity ratio: {report['identity_exact_ratio']}",
        f"  Guard: {guard['blocks']} block(s), {guard['warnings']} "
        f"warning(s), {guard['overrides_consumed']} override(s) "
        f"(false-block proxy: "
        f"{guard['false_block_proxy_override_rate']})",
        f"  Manual markers: {report['manual_markers']}  "
        f"Stale claims: {report['stale_claims']}  "
        f"Degraded coverage: {report['degraded_coverage_events']}",
        f"  Resume pack: {report['resume_pack_chars']} chars "
        f"(~{report['resume_pack_tokens_approx']} tokens); "
        f"captured history: {report['captured_history_chars']} chars",
        "  Criteria:",
    ]
    for name, value in report["pass_fail_criteria"].items():
        mark = "pass" if value else "FAIL" if value is False else "n/a"
        lines.append(f"    [{mark}] {name}")
    lines.append(f"  Verdict hint: {report['verdict_hint']}")
    lines.append("Next: see docs/pilot.md for keep/adjust/stop criteria.")
    return "\n".join(lines)


def render_import(result: dict) -> str:
    verb = "import plan (dry-run, nothing written)" if result["dry_run"] \
        else "import complete"
    count = result["would_import"] if result["dry_run"] \
        else result["imported"]
    lines = [f"Agent Work Ledger {verb}",
             f"  Source: {result['source']}  Path: {result['path']}",
             f"  Task: {result['task_id']}",
             f"  Found: {result['found']}  "
             f"{'Would import' if result['dry_run'] else 'Imported'}: "
             f"{count}  Duplicates skipped: {result['skipped_duplicates']}"]
    for item in result["items"][:20]:
        lines.append(f"  [{item['kind']}] {item['text']}"
                     f"  ({item['action']}, from {item['locator']})")
    if len(result["items"]) > 20:
        lines.append(f"  ... and {len(result['items']) - 20} more "
                     f"(use --json for the full list)")
    if result.get("next_action_set"):
        lines.append(f"  Primary next action set: "
                     f"{result['next_action_set']}")
    lines.append(f"Note: {result['note']}")
    lines.append("Next: " + "; ".join(result["next"]))
    return "\n".join(lines)


def render_export_summary(summary: dict) -> str:
    counts = summary["counts"]
    lines = [f"Exported ({summary['format']}, redacted): "
             f"{counts['tasks']} task(s), {counts['claims']} claim(s), "
             f"{counts['experiments']} experiment(s), "
             f"{counts['events']} event(s), {summary['bytes']} bytes"]
    if summary.get("output"):
        lines.append(f"  Written to: {summary['output']}")
    return "\n".join(lines)
