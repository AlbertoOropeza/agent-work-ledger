"""Claude Code hook handler.

Fail-open is the most important property: a broken guard must not break work.
Any internal error allows execution and records degraded coverage when possible.
"""
from __future__ import annotations

import os
import re
import time

from .core import DEFAULT_USER, FAST_ATOMIC_DEADLINE_SECONDS, Ledger
from .resume import build_reduced_index, build_resume_pack, build_task_index

_MARKER = re.compile(r"^/(decision|reject|correction|next)\s+(.+)$", re.M)
_CORRECTION_HINTS = re.compile(
    r"(?i)\b(no,|not that|that'?s wrong|incorrect|actually,|"
    r"no es|eso no|incorrecto|en realidad)\b")


def _add_event(ledger: Ledger, *args, **kwargs) -> str:
    """Hook event writes use the fast atomic budget: a locked DB must
    fail open quickly, never stall the agent for seconds."""
    kwargs.setdefault("deadline_seconds", FAST_ATOMIC_DEADLINE_SECONDS)
    return ledger.add_event(*args, **kwargs)


def _context(text: str, event_name: str = "SessionStart") -> dict:
    return {"hookSpecificOutput": {"hookEventName": event_name,
                                   "additionalContext": text}}


def handle_hook(payload: dict, ledger: Ledger) -> dict:
    try:
        return _handle(payload, ledger)
    except Exception as exc:  # fail open, always
        try:
            _add_event(ledger, "degraded_coverage",
                             f"Hook handler error, failing open: {exc!r}")
        except Exception:
            pass
        return {}


def _handle(payload: dict, ledger: Ledger) -> dict:
    if not isinstance(payload, dict):
        return {}
    event = payload.get("hook_event_name") or payload.get("hookEventName") or ""
    if not isinstance(event, str):
        event = str(event)
    session_id = payload.get("session_id") or "session_unknown"
    session_id = str(session_id)[:200]
    cwd = payload.get("cwd")
    if not isinstance(cwd, str):
        cwd = None
    task_info = ledger.resolve_task_info(payload.get("task_id"), cwd=cwd)
    task_id = task_info["task_id"]
    parent_session_id = payload.get("parent_session_id") or payload.get("parentSessionId")
    root_session_id = payload.get("root_session_id") or payload.get("rootSessionId")
    actor_type = payload.get("actor_type") or ("subagent" if parent_session_id else "main")
    ledger.ensure_session(session_id, task_id=task_id,
                          parent_session_id=parent_session_id,
                          root_session_id=root_session_id,
                          actor_type=actor_type,
                          agent_actor_id=payload.get("agent_actor_id", "system"))
    # Resolve effective family root for guard decisions.
    row = ledger.conn.execute(
        "SELECT root_session_id FROM sessions WHERE session_id=?",
        (session_id,)).fetchone()
    family_root = row[0] if row and row[0] else session_id
    kill = ledger.kill_switch_on
    # Idempotency key only when the harness supplies a stable delivery id;
    # identical repeated prompts without one are legitimate new events.
    _src = (payload.get("source_event_id") or payload.get("event_id")
            or payload.get("tool_use_id") or payload.get("uuid"))
    source_event_id = f"{event}:{session_id}:{_src}" if _src else None
    if task_info.get("ambiguous") and event not in ("SessionStart", "PostCompact"):
        # Never attach work to a guessed task.
        if event == "PreToolUse":
            return {"hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow",
                "additionalContext": "Agent Work Ledger: ambiguous task "
                    f"resolution, candidates={task_info['candidates']}. "
                    "Set LEDGER_TASK_ID; experiment not recorded."}}
        if event == "UserPromptSubmit":
            return _context(build_task_index(ledger, task_info["candidates"]),
                            "UserPromptSubmit")
        task_id = None

    if event == "SessionStart":
        _add_event(ledger, "session_start", f"Session {session_id} started "
                         f"({payload.get('source', 'startup')})",
                         task_id=task_id, session_id=session_id)
        if kill:
            return {}
        if task_info.get("ambiguous"):
            return _context(build_task_index(ledger, task_info["candidates"]))
        if payload.get("source") == "compact":
            return _context(build_reduced_index(ledger, task_id))
        return _context(build_resume_pack(ledger, task_id))

    if event == "UserPromptSubmit":
        prompt = payload.get("prompt") or payload.get("user_input") or ""
        if not isinstance(prompt, str):
            prompt = str(prompt)
        prompt = prompt[:50000]
        event_id = _add_event(ledger, "user_prompt", prompt, task_id=task_id,
                                    session_id=session_id,
                                    agent_actor_id="human")
        for marker, text in _MARKER.findall(prompt):
            text = text.strip()
            if marker == "decision":
                ledger.create_claim(text, task_id=task_id, origin_type="marker",
                                    status="proposed",
                                    evidence_level="user_assertion",
                                    staleness_policy="manual",
                                    agent_actor_id="human")
            elif marker == "reject":
                ledger.create_claim(text, task_id=task_id, origin_type="marker",
                                    status="rejected",
                                    evidence_level="user_assertion",
                                    staleness_policy="manual",
                                    agent_actor_id="human")
            elif marker == "next":
                ledger.set_next_action(task_id, text)
            elif marker == "correction":
                _add_event(ledger, "correction_confirmed", text, task_id=task_id,
                                 session_id=session_id, agent_actor_id="human")
        if not _MARKER.search(prompt) and _CORRECTION_HINTS.search(prompt):
            ledger.add_correction_candidate(prompt[:500], task_id=task_id,
                                            session_id=session_id,
                                            source_event_id=event_id)
        return {}

    if event == "PreToolUse":
        tool_name = payload.get("tool_name") or ""
        tool_input = payload.get("tool_input") or {}
        if not isinstance(tool_input, dict):
            tool_input = {}
        command = tool_input.get("command") or ""
        if not isinstance(command, str):
            command = ""
        if kill or tool_name != "Bash" or not command:
            if ledger.observe_only and command:
                _add_event(ledger, "tool_call_observed", command,
                                 task_id=task_id, session_id=session_id)
            return {}
        # Fail-open timeout simulation/budget: a slow guard must not break work.
        try:
            # Test-only backdoor, gated: production payloads cannot trigger it.
            delay_ms = float(payload.get("_simulate_guard_delay_ms") or 0) \
                if os.environ.get("LEDGER_TEST_HOOKS") == "1" else 0
        except (TypeError, ValueError):
            delay_ms = 0
        if delay_ms:
            time.sleep(min(delay_ms, 1000) / 1000)
        budget_ms = float(ledger.get_setting("guard_budget_ms", "150") or 150)
        started = time.perf_counter()
        decision = ledger.check_experiment(
            command, task_id=task_id, root_session_id=family_root, cwd=cwd,
            guard_deadline_seconds=FAST_ATOMIC_DEADLINE_SECONDS)
        elapsed_ms = (time.perf_counter() - started) * 1000 + delay_ms
        if elapsed_ms > budget_ms:
            _add_event(ledger,
                "degraded_coverage",
                f"Guard exceeded {budget_ms:.0f}ms budget "
                f"({elapsed_ms:.0f}ms); failing open for: {command}",
                task_id=task_id, session_id=session_id)
            return {}
        if decision["decision"] == "block":
            _add_event(ledger, "guard_block",
                             f"Blocked duplicate: {command} ({decision['reason']})",
                             task_id=task_id, session_id=session_id,
                             source_event_id=source_event_id)
            return {"hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": (
                    f"Agent Work Ledger: {decision['reason']}. "
                    f"Prior experiment: {decision.get('prior_experiment_id')}. "
                    "Change the experiment or ask the user for an override."),
            }}
        # Allowed: create reservation + pending coordination record.
        experiment = ledger.record_experiment(
            command, task_id=task_id, session_id=session_id,
            root_session_id=family_root, cwd=cwd, status="in_flight")
        ledger.create_pending(experiment["experiment_id"],
                              experiment["identity_hash"], task_id=task_id,
                              session_id=session_id, root_session_id=family_root)
        _transition_linked_claims(ledger, command, experiment)
        if decision["decision"] == "warn":
            _add_event(ledger, "guard_warn",
                             f"Probable duplicate: {command} ({decision['reason']})",
                             task_id=task_id, session_id=session_id)
            return {"hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow",
                "additionalContext": f"Agent Work Ledger warning: {decision['reason']}",
            }}
        return {}

    if event in ("PostToolUse", "PostToolUseFailure"):
        tool_name = payload.get("tool_name") or ""
        tool_input = payload.get("tool_input") or {}
        if not isinstance(tool_input, dict):
            tool_input = {}
        if not isinstance(tool_input.get("command"), str):
            tool_input = {**tool_input, "command": ""}
        tool_response = payload.get("tool_response") or payload.get("tool_output") or {}
        if isinstance(tool_response, str):
            stdout, exit_code = tool_response, None
        else:
            stdout = str(tool_response.get("stdout") or tool_response.get("output") or "")[:50000]
            exit_code = tool_response.get("exit_code", tool_response.get("exitCode"))
            if not isinstance(exit_code, int):
                try:
                    exit_code = int(exit_code)
                except (TypeError, ValueError):
                    exit_code = None
        if event == "PostToolUseFailure" and exit_code is None:
            exit_code = 1
        if event == "PostToolUse" and exit_code is None and \
                isinstance(tool_response, dict) and \
                "interrupted" in tool_response and \
                payload.get("agent_actor_id") not in ("cline", "opencode"):
            # Claude Code Bash success responses carry stdout/stderr/
            # interrupted, no exit_code. PostToolUse (vs Failure) is the
            # success signal; without this the PreToolUse reservation
            # never closes and a duplicate in_flight is created. Scoped
            # to the Claude shape so OpenCode/Cline adapter events with
            # unknown exit codes stay completed_unclassified.
            exit_code = 1 if tool_response.get("interrupted") else 0
        if tool_name == "Bash" and tool_input.get("command"):
            if kill and not ledger.observe_only:
                return {}
            experiment = ledger.record_experiment(
                tool_input["command"], task_id=task_id, session_id=session_id,
                root_session_id=family_root, cwd=cwd,
                exit_code=exit_code, stdout=stdout,
                # OpenCode tool.execute.after carries no exit code; the
                # tool did finish, so complete the PreToolUse reservation
                # as unclassified instead of leaving a duplicate
                # in_flight experiment that never closes.
                status="completed_unclassified" if exit_code is None else None,
                stderr=str(payload.get("error") or ""))
            _add_event(ledger,
                "tool_result",
                f"{tool_input['command']} -> {experiment['status']} "
                f"({experiment['outcome_class'] or experiment['remote_state'] or ''})",
                task_id=task_id, session_id=session_id)
        elif tool_name in ("Edit", "Write"):
            ledger.refresh_claim_staleness(task_id=task_id)
            _add_event(ledger, "file_edit",
                             f"{tool_name} {tool_input.get('file_path', '')}",
                             task_id=task_id, session_id=session_id)
        return {}

    if event == "PreCompact":
        task = ledger.get_task(task_id) or {}
        _add_event(ledger,
            "compaction_checkpoint",
            f"PreCompact ({payload.get('trigger', 'auto')}); "
            f"next_action={task.get('next_action') or '(none)'}; "
            "reduced index will be reinjected",
            task_id=task_id, session_id=session_id)
        return {}

    if event == "PostCompact":
        _add_event(ledger, "compaction_completed",
                   "PostCompact completed; Claude Code reinjects via "
                   "SessionStart source=compact",
                   task_id=task_id, session_id=session_id)
        if kill:
            return {}
        # Claude Code PostCompact is side-effect only: additionalContext
        # is not a documented decision field there. SessionStart with
        # source=compact performs reinjection. Cline/OpenCode adapters
        # translate their compacted event into this canonical event and
        # do consume additionalContext, so preserve it for them.
        if payload.get("agent_actor_id") in ("cline", "opencode"):
            return _context(build_reduced_index(ledger, task_id),
                            "PostCompact")
        return {}

    if event == "SessionEnd":
        ledger.end_session(session_id)
        _add_event(ledger, "session_end", f"Session {session_id} ended",
                         task_id=task_id, session_id=session_id)
        return {}

    _add_event(ledger, "hook_event", f"{event}: {str(payload)[:500]}",
                     task_id=task_id, session_id=session_id)
    return {}


def _transition_linked_claims(ledger: Ledger, command: str, experiment: dict) -> None:
    """Linked proposed claims move to testing when the experiment starts."""
    ledger.transition_linked_claims(command, experiment)
