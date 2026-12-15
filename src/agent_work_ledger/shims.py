"""PATH shims (Phase 3.5, experimental), cross-platform.

POSIX: executable Python script named after the tool.
Windows: ``<tool>.cmd`` batch shim invoking this module with the Python
interpreter recorded at install time; ``%*`` forwards arguments and
``exit /b %ERRORLEVEL%`` preserves the exit code.

A shim records the experiment, runs the real command preserving
stdout/stderr/exit code, then records completion. Kill switch =
transparent passthrough. Recursion is guarded by LEDGER_SHIM_ACTIVE.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

from .core import Ledger, default_db_path
from .normalization import normalize_command
from .platform_support import (command_for_real, default_shim_dir,
                               executable_candidates, is_windows, path_hint,
                               paths_equal, platform_label, shim_filename)

DEFAULT_TOOLS = ["databricks", "az", "pytest"]
_MANIFEST = "shims.json"


def _real_path(tool: str, shim_dir: Path, platform_name=None,
               environ=None) -> str | None:
    env = os.environ if environ is None else environ
    for entry in env.get("PATH", "").split(os.pathsep):
        if not entry or paths_equal(entry, shim_dir, platform_name):
            continue
        for candidate in executable_candidates(tool, entry, platform_name,
                                               env):
            if candidate.is_file() and (
                    is_windows(platform_name)
                    or os.access(candidate, os.X_OK)):
                return str(candidate)
    if environ is None:
        found = shutil.which(tool)
        if found and not paths_equal(Path(found).parent, shim_dir,
                                     platform_name):
            return found
    return None


def windows_shim_content(tool: str, real_path: str,
                         python_executable: str | None = None) -> str:
    python = python_executable or sys.executable
    # Fail open on import: if the recorded interpreter cannot import the
    # package, run the real tool directly instead of breaking it.
    return ("@echo off\r\n"
            "setlocal\r\n"
            f'"{python}" -c "import agent_work_ledger.shims" >nul 2>nul\r\n'
            "if errorlevel 1 goto :ledger_real\r\n"
            f'"{python}" -m agent_work_ledger.shims '
            f'--tool "{tool}" --real "{real_path}" -- %*\r\n'
            "exit /b %ERRORLEVEL%\r\n"
            ":ledger_real\r\n"
            f'call "{real_path}" %*\r\n'
            "exit /b %ERRORLEVEL%\r\n")


def posix_shim_content(tool: str, real_path: str,
                       python_executable: str | None = None) -> str:
    python = python_executable or sys.executable
    return (f"#!{python}\n"
            "import os, sys\n"
            "try:\n"
            "    from agent_work_ledger.shims import shim_main\n"
            "except Exception:\n"
            f"    os.execv({real_path!r}, [{real_path!r}, *sys.argv[1:]])\n"
            f"raise SystemExit(shim_main({tool!r}, {real_path!r}, sys.argv[1:]))\n")


def install_shims(tools=None, shim_dir=None, db_path=None,
                  platform_name=None, environ=None) -> dict:
    shim_dir = Path(shim_dir or default_shim_dir(platform_name, environ))
    shim_dir.mkdir(parents=True, exist_ok=True)
    manifest = {}
    if (shim_dir / _MANIFEST).exists():
        try:
            manifest = json.loads((shim_dir / _MANIFEST).read_text())
        except json.JSONDecodeError:
            manifest = {}
    installed, missing = {}, []
    for tool in tools or DEFAULT_TOOLS:
        real = _real_path(tool, shim_dir, platform_name, environ)
        if not real:
            missing.append(tool)
            continue
        filename = shim_filename(tool, platform_name)
        script = shim_dir / filename
        if is_windows(platform_name):
            script.write_text(windows_shim_content(tool, real),
                              encoding="utf-8", newline="")
        else:
            script.write_text(posix_shim_content(tool, real),
                              encoding="utf-8")
            script.chmod(0o755)
        manifest[tool] = {"real_path": real, "shim_file": filename,
                          "platform": platform_label(platform_name),
                          "db_path": str(db_path or default_db_path())}
        installed[tool] = real
    (shim_dir / _MANIFEST).write_text(json.dumps(manifest, indent=2))
    return {"shim_dir": str(shim_dir), "installed": installed,
            "missing": missing, "platform": platform_label(platform_name),
            "path_hint": path_hint(shim_dir, platform_name)}


def uninstall_shims(shim_dir=None, platform_name=None, environ=None) -> dict:
    shim_dir = Path(shim_dir or default_shim_dir(platform_name, environ))
    removed = []
    manifest_path = shim_dir / _MANIFEST
    manifest = {}
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text())
        except json.JSONDecodeError:
            manifest = {}
    for tool, info in manifest.items():
        names = {tool, shim_filename(tool, platform_name)}
        if isinstance(info, dict) and info.get("shim_file"):
            names.add(info["shim_file"])
        for name in names:
            target = shim_dir / name
            if target.exists():
                target.unlink()
                removed.append(tool)
                break
    manifest_path.unlink(missing_ok=True)
    return {"shim_dir": str(shim_dir), "removed": removed,
            "platform": platform_label(platform_name)}


def shim_status(shim_dir=None, platform_name=None, environ=None) -> dict:
    env = os.environ if environ is None else environ
    shim_dir = Path(shim_dir or default_shim_dir(platform_name, environ))
    manifest = {}
    if (shim_dir / _MANIFEST).exists():
        try:
            manifest = json.loads((shim_dir / _MANIFEST).read_text())
        except json.JSONDecodeError:
            manifest = {}
    on_path = any(paths_equal(entry, shim_dir, platform_name)
                  for entry in env.get("PATH", "").split(os.pathsep) if entry)
    return {"shim_dir": str(shim_dir), "tools": manifest,
            "on_path": on_path, "platform": platform_label(platform_name),
            "path_hint": path_hint(shim_dir, platform_name)}


_CAPTURE_LIMIT = 1_000_000


def _bounded_append(buf: bytearray, chunk: bytes) -> None:
    """Keep head+tail so run-id JSON survives huge output, bounded memory."""
    if len(buf) + len(chunk) <= _CAPTURE_LIMIT:
        buf.extend(chunk)
        return
    keep = _CAPTURE_LIMIT // 2
    combined = bytes(buf[:keep]) + b"\n...[truncated]...\n" + chunk[-keep:]
    buf[:] = combined[-_CAPTURE_LIMIT:]


def _run_streaming(real_path: str, argv: list[str], env: dict,
                   platform_name=None, capture: bool = False):
    """Run real tool preserving stdin/TTY/streaming.

    Non-async tools inherit stdout/stderr directly (true TTY, live output).
    Async submits tee stdout with bounded capture for run-id extraction;
    stderr and stdin are inherited. Returns (returncode, stdout, stderr).
    """
    cmd = command_for_real(real_path, argv, platform_name)
    if not capture:
        proc = subprocess.run(cmd, env=env)  # inherit stdin/stdout/stderr
        return proc.returncode, "", ""
    proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE)
    captured = bytearray()
    out = getattr(sys.stdout, "buffer", None)
    assert proc.stdout is not None
    while True:
        chunk = proc.stdout.read1(65536) if hasattr(proc.stdout, "read1") \
            else proc.stdout.read(65536)
        if not chunk:
            break
        _bounded_append(captured, chunk)
        if out is not None:
            out.write(chunk)
            out.flush()
        else:
            sys.stdout.write(chunk.decode(errors="replace"))
            sys.stdout.flush()
    proc.wait()
    return (proc.returncode,
            captured.decode(errors="replace"), "")


def shim_main(tool: str, real_path: str, argv: list[str],
              platform_name=None) -> int:
    command = " ".join([tool] + argv)
    env = dict(os.environ)
    if env.get("LEDGER_SHIM_ACTIVE"):
        return _run(real_path, argv, env, platform_name)
    env["LEDGER_SHIM_ACTIVE"] = "1"
    session_id = env.get("LEDGER_SESSION_ID") or None
    root_session_id = env.get("LEDGER_ROOT_SESSION_ID") or session_id
    ledger = None
    task_id = None
    try:
        ledger = Ledger(os.environ.get("AGENT_WORK_LEDGER_DB")
                        or os.environ.get("LEDGER_DB"))
        if ledger.kill_switch_on:
            ledger.close()
            return _run(real_path, argv, env, platform_name)
        task_id = ledger.resolve_task(env.get("LEDGER_TASK_ID"),
                                      cwd=os.getcwd())
        norm = normalize_command(command, os.getcwd())
        claimed = ledger.claim_pending(norm.identity_hash, f"shim:{tool}")
        experiment = (ledger.get_experiment(claimed["experiment_id"])
                      if claimed else None)
        if experiment is None:
            experiment = ledger.record_experiment(
                command, task_id=task_id, session_id=session_id,
                root_session_id=root_session_id, cwd=os.getcwd(),
                status="in_flight")
    except Exception:
        experiment = None  # fail open: never block the real command
    from .remote import detect_async_submit
    capture = detect_async_submit(command) is not None
    returncode, stdout, stderr = _run_streaming(
        real_path, argv, env, platform_name, capture=capture)
    if ledger is not None:
        try:
            ledger.record_experiment(
                command, task_id=task_id or ledger.resolve_task(cwd=os.getcwd()),
                session_id=session_id, root_session_id=root_session_id,
                cwd=os.getcwd(), exit_code=returncode,
                stdout=stdout, stderr=stderr)
        except Exception:
            pass
        ledger.close()
    return _exit_code(returncode, platform_name)


def _exit_code(returncode: int, platform_name=None) -> int:
    if returncode < 0 and not is_windows(platform_name):
        return 128 + abs(returncode)  # POSIX signal convention
    return returncode


def _run(real_path: str, argv: list[str], env: dict,
         platform_name=None) -> int:
    proc = subprocess.run(command_for_real(real_path, argv, platform_name),
                          env=env)
    return _exit_code(proc.returncode, platform_name)


def main(argv: list[str] | None = None) -> int:
    """Entry point used by Windows .cmd shims."""
    parser = argparse.ArgumentParser(prog="ledger-shim")
    parser.add_argument("--tool", required=True)
    parser.add_argument("--real", required=True)
    parser.add_argument("args", nargs=argparse.REMAINDER)
    parsed = parser.parse_args(argv)
    args = parsed.args[1:] if parsed.args[:1] == ["--"] else parsed.args
    return shim_main(parsed.tool, parsed.real, args)


if __name__ == "__main__":
    raise SystemExit(main())
