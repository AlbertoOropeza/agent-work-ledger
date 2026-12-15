"""Agent adapters: translate Cline/OpenCode events to the canonical
(Claude Code-shaped) hook payload, and translate the canonical response
back. The core hook handler is unchanged; adapters are additive.

Payload shapes are defensive: Cline extension (nested camelCase) and
Cline CLI (tool_call.input) variants, OpenCode plugin events as emitted
by examples/opencode. Simulated fixtures, not live-validated.
"""
from __future__ import annotations

import os

_SHELL_TOOLS = {"execute_command", "run_commands", "shell", "bash", "Bash"}
_EDIT_TOOLS = {"editor", "write_to_file", "replace_in_file", "apply_patch",
               "edit", "write", "Edit", "Write"}


def _first(d, *keys):
    for k in keys:
        if isinstance(d, dict) and d.get(k) not in (None, ""):
            return d[k]
    return None


def _command(params) -> str:
    if not isinstance(params, dict):
        return ""
    cmd = _first(params, "command", "cmd", "script")
    if isinstance(cmd, str):
        return cmd
    cmds = params.get("commands")
    if isinstance(cmds, list):
        parts = [c if isinstance(c, str) else str(_first(c, "command") or "")
                 for c in cmds]
        return " && ".join(p for p in parts if p)
    return ""


def _tool(tool_name, params):
    params = params if isinstance(params, dict) else {}
    if tool_name in _SHELL_TOOLS:
        return "Bash", {"command": _command(params)}
    if tool_name in _EDIT_TOOLS:
        path = _first(params, "path", "file_path", "filePath", "target_file") or ""
        return ("Write" if tool_name in ("write_to_file", "write", "Write")
                else "Edit"), {"file_path": str(path)}
    return str(tool_name or "unknown"), dict(params)


def _base(agent, payload, event):
    roots = payload.get("workspaceRoots") or payload.get("workspace_roots")
    cwd = _first(payload, "cwd", "directory", "workspaceRoot", "worktree")
    if not cwd and isinstance(roots, list) and roots:
        cwd = roots[0]
    session = _first(payload, "session_id", "sessionId", "sessionID",
                     "taskId", "task_id", "conversationId", "id")
    session_id = f"{agent}:{session}" if session else f"{agent}:unknown"
    return {"hook_event_name": event, "session_id": session_id,
            "cwd": cwd if isinstance(cwd, str) else None,
            "task_id": _first(payload, "ledger_task_id", "ledgerTaskId")
                       or os.environ.get("LEDGER_TASK_ID"),
            "agent_actor_id": agent}


def cline_to_canonical(payload) -> dict:
    if not isinstance(payload, dict):
        return {}
    name = str(_first(payload, "hookName", "hook_name", "hook_event_name",
                      "event") or "")
    nested = {}
    for key in (name, name[:1].lower() + name[1:] if name else ""):
        if isinstance(payload.get(key), dict):
            nested = payload[key]
            break
    merged = {**payload, **nested}
    event_map = {"TaskStart": "SessionStart", "TaskResume": "SessionStart",
                 "UserPromptSubmit": "UserPromptSubmit",
                 "PreToolUse": "PreToolUse", "PostToolUse": "PostToolUse",
                 "TaskComplete": "SessionEnd", "TaskCancel": "SessionEnd",
                 "PreCompact": "PreCompact"}
    event = event_map.get(name, name)
    out = _base("cline", merged, event)
    if event == "SessionStart":
        out["source"] = "resume" if name == "TaskResume" else "startup"
    if event == "UserPromptSubmit":
        out["prompt"] = str(_first(merged, "prompt", "userInput", "text",
                                   "message") or "")
    if event in ("PreToolUse", "PostToolUse"):
        tool_call = merged.get("tool_call") or merged.get("toolCall") or {}
        tool_name = _first(merged, "toolName", "tool_name", "tool") \
            or _first(tool_call, "name", "toolName")
        params = _first(merged, "parameters", "params", "input", "args") \
            or _first(tool_call, "input", "parameters", "args") or {}
        out["tool_name"], out["tool_input"] = _tool(tool_name, params)
    if event == "PostToolUse":
        result = _first(merged, "result", "tool_result", "toolResult", "output")
        success = merged.get("success")
        if isinstance(result, dict):
            out["tool_response"] = {
                "stdout": str(_first(result, "stdout", "output", "text") or ""),
                "exit_code": _first(result, "exit_code", "exitCode")}
        else:
            out["tool_response"] = {"stdout": str(result or ""),
                                    "exit_code": 0 if success else
                                    (1 if success is False else None)}
        if success is False:
            out["hook_event_name"] = "PostToolUseFailure"
            out["error"] = str(_first(merged, "error", "errorMessage") or "")
    return out


def opencode_to_canonical(payload) -> dict:
    if not isinstance(payload, dict):
        return {}
    name = str(_first(payload, "hookName", "event", "type", "name") or "")
    event_map = {"session.created": "SessionStart",
                 "chat.message": "UserPromptSubmit",
                 "tool.execute.before": "PreToolUse",
                 "tool.execute.after": "PostToolUse",
                 "session.idle": "SessionEnd", "session.deleted": "SessionEnd",
                 "session.compacted": "PostCompact",
                 "experimental.session.compacting": "PreCompact"}
    event = event_map.get(name, name)
    out = _base("opencode", payload, event)
    if event == "UserPromptSubmit":
        out["prompt"] = str(_first(payload, "prompt", "text", "message") or "")
    if event in ("PreToolUse", "PostToolUse"):
        args = _first(payload, "args", "input", "parameters") or {}
        out["tool_name"], out["tool_input"] = _tool(
            _first(payload, "tool", "toolName", "tool_name"), args)
    if event == "PostToolUse":
        output = _first(payload, "output", "result") or {}
        if isinstance(output, dict):
            out["tool_response"] = {
                "stdout": str(_first(output, "output", "stdout", "text",
                                     "title") or ""),
                "exit_code": _first(output, "exit_code", "exitCode")}
            if output.get("error") or payload.get("error"):
                out["hook_event_name"] = "PostToolUseFailure"
                out["error"] = str(output.get("error") or payload.get("error"))
        else:
            out["tool_response"] = {"stdout": str(output), "exit_code": None}
    return out


def _extract(response):
    specific = (response or {}).get("hookSpecificOutput") or {}
    return (specific.get("permissionDecision") == "deny",
            specific.get("permissionDecisionReason") or "",
            specific.get("additionalContext") or "")


def canonical_to_cline(response) -> dict:
    blocked, reason, context = _extract(response)
    return {"cancel": bool(blocked),
            "contextModification": context or None,
            "errorMessage": reason or None}


def canonical_to_opencode(response) -> dict:
    blocked, reason, context = _extract(response)
    return {"decision": "block" if blocked else "allow",
            "reason": reason or None,
            "additionalContext": context or None}


def handle_adapter_hook(fmt: str, payload, ledger) -> dict:
    """Fail-open adapter entry point. Unknown format = canonical."""
    from .hooks import handle_hook
    try:
        if fmt == "cline":
            return canonical_to_cline(
                handle_hook(cline_to_canonical(payload), ledger))
        if fmt == "opencode":
            return canonical_to_opencode(
                handle_hook(opencode_to_canonical(payload), ledger))
        return handle_hook(payload if isinstance(payload, dict) else {}, ledger)
    except Exception:
        if fmt == "cline":
            return {"cancel": False, "contextModification": None,
                    "errorMessage": None}
        if fmt == "opencode":
            return {"decision": "allow", "reason": None,
                    "additionalContext": None}
        return {}
