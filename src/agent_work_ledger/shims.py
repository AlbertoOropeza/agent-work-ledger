"""PATH shims (Phase 3.5, experimental).

A shim wraps a real binary: it records the experiment, runs the real
command preserving stdout/stderr/exit code, then records completion.
Kill switch = transparent passthrough. Recursion is guarded by
LEDGER_SHIM_ACTIVE. Snapshot pushes may drop the executable bit on
scripts; shim files themselves are generated locally at install time.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from .core import Ledger, default_db_path
from .normalization import normalize_command

DEFAULT_TOOLS = ["databricks", "az", "pytest"]
_MANIFEST = "shims.json"


def default_shim_dir() -> Path:
    return Path.home() / ".agent-work-ledger" / "shims"


def _real_path(tool: str, shim_dir: Path) -> str | None:
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if not entry or Path(entry).resolve() == shim_dir.resolve():
            continue
        candidate = Path(entry) / tool
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return shutil.which(tool)


def install_shims(tools=None, shim_dir=None, db_path=None) -> dict:
    shim_dir = Path(shim_dir or default_shim_dir())
    shim_dir.mkdir(parents=True, exist_ok=True)
    manifest = {}
    if (shim_dir / _MANIFEST).exists():
        try:
            manifest = json.loads((shim_dir / _MANIFEST).read_text())
        except json.JSONDecodeError:
            manifest = {}
    installed, missing = {}, []
    for tool in tools or DEFAULT_TOOLS:
        real = _real_path(tool, shim_dir)
        if not real:
            missing.append(tool)
            continue
        script = shim_dir / tool
        script.write_text(
            "#!/usr/bin/env python3\n"
            "import sys\n"
            "from agent_work_ledger.shims import shim_main\n"
            f"raise SystemExit(shim_main({tool!r}, {real!r}, sys.argv[1:]))\n")
        script.chmod(0o755)
        manifest[tool] = {"real_path": real,
                          "db_path": str(db_path or default_db_path())}
        installed[tool] = real
    (shim_dir / _MANIFEST).write_text(json.dumps(manifest, indent=2))
    return {"shim_dir": str(shim_dir), "installed": installed,
            "missing": missing,
            "path_hint": f'export PATH="{shim_dir}:$PATH"'}


def uninstall_shims(shim_dir=None) -> dict:
    shim_dir = Path(shim_dir or default_shim_dir())
    removed = []
    manifest_path = shim_dir / _MANIFEST
    tools = []
    if manifest_path.exists():
        try:
            tools = list(json.loads(manifest_path.read_text()))
        except json.JSONDecodeError:
            tools = []
    for tool in tools:
        target = shim_dir / tool
        if target.exists():
            target.unlink()
            removed.append(tool)
    manifest_path.unlink(missing_ok=True)
    return {"shim_dir": str(shim_dir), "removed": removed}


def shim_status(shim_dir=None) -> dict:
    shim_dir = Path(shim_dir or default_shim_dir())
    manifest = {}
    if (shim_dir / _MANIFEST).exists():
        try:
            manifest = json.loads((shim_dir / _MANIFEST).read_text())
        except json.JSONDecodeError:
            manifest = {}
    return {"shim_dir": str(shim_dir), "tools": manifest,
            "on_path": str(shim_dir) in os.environ.get("PATH", "").split(os.pathsep)}


def shim_main(tool: str, real_path: str, argv: list[str]) -> int:
    command = " ".join([tool] + argv)
    env = dict(os.environ)
    if env.get("LEDGER_SHIM_ACTIVE"):
        return _run(real_path, argv, env)  # recursion guard: passthrough
    env["LEDGER_SHIM_ACTIVE"] = "1"
    ledger = None
    experiment = None
    try:
        ledger = Ledger(os.environ.get("AGENT_WORK_LEDGER_DB")
                        or os.environ.get("LEDGER_DB"))
        if ledger.kill_switch_on:
            ledger.close()
            return _run(real_path, argv, env)
        task_id = ledger.resolve_task(cwd=os.getcwd())
        norm = normalize_command(command, os.getcwd())
        claimed = ledger.claim_pending(norm.identity_hash, f"shim:{tool}")
        if claimed:
            experiment = ledger.get_experiment(claimed["experiment_id"])
        if experiment is None:
            experiment = ledger.record_experiment(
                command, task_id=task_id, cwd=os.getcwd(), status="in_flight")
    except Exception:
        experiment = None  # fail open: never block the real command
    proc = subprocess.run([real_path] + argv, env=env,
                          capture_output=True, text=True)
    sys.stdout.write(proc.stdout)
    sys.stderr.write(proc.stderr)
    if ledger is not None:
        try:
            ledger.record_experiment(
                command, task_id=ledger.resolve_task(cwd=os.getcwd()),
                cwd=os.getcwd(), exit_code=proc.returncode,
                stdout=proc.stdout, stderr=proc.stderr)
        except Exception:
            pass
        ledger.close()
    if proc.returncode < 0:
        return 128 + abs(proc.returncode)
    return proc.returncode


def _run(real_path: str, argv: list[str], env: dict) -> int:
    proc = subprocess.run([real_path] + argv, env=env)
    return 128 + abs(proc.returncode) if proc.returncode < 0 else proc.returncode
