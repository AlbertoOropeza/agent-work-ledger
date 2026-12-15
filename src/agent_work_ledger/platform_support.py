"""Cross-platform helpers (Windows + POSIX), stdlib only.

All platform branching that tests need to simulate lives here and takes an
explicit ``platform_name`` so Linux CI can exercise the Windows branches.
"""
from __future__ import annotations

import hashlib
import os
import shlex
import tempfile
import sys
from pathlib import Path

WINDOWS_EXECUTABLE_EXTS = (".exe", ".cmd", ".bat", ".ps1", ".com")


def current_platform(platform_name: str | None = None) -> str:
    return platform_name or sys.platform


def is_windows(platform_name: str | None = None) -> bool:
    return current_platform(platform_name).startswith("win")


def platform_label(platform_name: str | None = None) -> str:
    name = current_platform(platform_name)
    if name.startswith("win"):
        return "windows"
    if name == "darwin":
        return "macos"
    return "linux"


def writer_transport(platform_name: str | None = None,
                     requested: str | None = None,
                     environ: dict | None = None) -> str:
    """Return 'tcp' or 'unix'. Windows has no AF_UNIX in CPython builds
    commonly shipped, so Windows uses authenticated TCP loopback."""
    env = os.environ if environ is None else environ
    choice = (requested or env.get("AGENT_WORK_LEDGER_WRITER_TRANSPORT")
              or "auto").lower()
    if choice in ("tcp", "unix"):
        return choice
    if choice != "auto":
        raise ValueError(f"unknown writer transport: {choice}")
    return "tcp" if is_windows(platform_name) else "unix"


# sockaddr_un.sun_path is 104 bytes on macOS, 108 on Linux (incl. NUL).
UNIX_SOCKET_PATH_LIMIT = 100


def short_unix_socket_path(endpoint: str | Path) -> Path:
    """Deterministic short AF_UNIX path for an over-long endpoint.

    macOS temp/project paths under /var/folders/... routinely exceed the
    sun_path limit beside the DB. The hash keeps distinct DBs distinct;
    every resolver (server, client, status, stop) maps the same long
    endpoint to the same short socket, and the socket file itself is
    chmod 0600 by the server.
    """
    digest = hashlib.sha256(str(endpoint).encode()).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f"awl-{digest}.sock"


def unix_socket_path(endpoint: str | Path) -> Path:
    path = Path(endpoint)
    if len(str(path).encode()) > UNIX_SOCKET_PATH_LIMIT:
        return short_unix_socket_path(path)
    return path


def default_writer_endpoint(db_path: str | Path,
                            platform_name: str | None = None,
                            requested: str | None = None,
                            environ: dict | None = None) -> Path:
    parent = Path(db_path).parent
    if writer_transport(platform_name, requested, environ) == "tcp":
        return parent / "writer.endpoint.json"
    return unix_socket_path(parent / "writer.sock")


def venv_python(venv_dir: str | Path = ".venv",
                platform_name: str | None = None) -> Path:
    if is_windows(platform_name):
        return Path(venv_dir) / "Scripts" / "python.exe"
    return Path(venv_dir) / "bin" / "python"


def venv_script(name: str, venv_dir: str | Path = ".venv",
                platform_name: str | None = None) -> Path:
    if is_windows(platform_name):
        return Path(venv_dir) / "Scripts" / f"{name}.exe"
    return Path(venv_dir) / "bin" / name


def default_shim_dir(platform_name: str | None = None,
                     environ: dict | None = None,
                     home: str | Path | None = None) -> Path:
    env = os.environ if environ is None else environ
    if is_windows(platform_name):
        local = env.get("LOCALAPPDATA")
        if local:
            return Path(local) / "agent-work-ledger" / "shims"
        return Path(home or Path.home()) / "AppData" / "Local" / \
            "agent-work-ledger" / "shims"
    return Path(home or Path.home()) / ".agent-work-ledger" / "shims"


def shim_filename(tool: str, platform_name: str | None = None) -> str:
    return f"{tool}.cmd" if is_windows(platform_name) else tool


def path_hint(shim_dir: str | Path,
              platform_name: str | None = None) -> str:
    if is_windows(platform_name):
        return f'$env:Path = "{shim_dir};$env:Path"'
    return f'export PATH="{shim_dir}:$PATH"'


def paths_equal(a: str | Path, b: str | Path,
                platform_name: str | None = None) -> bool:
    left, right = str(a), str(b)
    if is_windows(platform_name):
        def norm(value: str) -> str:
            return value.replace("/", "\\").casefold().rstrip("\\")
        return norm(left) == norm(right)
    try:
        return Path(left).resolve() == Path(right).resolve()
    except OSError:
        return left == right


def executable_candidates(tool: str, directory: str | Path,
                          platform_name: str | None = None,
                          environ: dict | None = None) -> list[Path]:
    env = os.environ if environ is None else environ
    directory = Path(directory)
    if not is_windows(platform_name):
        return [directory / tool]
    if Path(tool).suffix.lower() in WINDOWS_EXECUTABLE_EXTS:
        return [directory / tool]
    pathext = env.get("PATHEXT", ".COM;.EXE;.BAT;.CMD;.PS1")
    exts = [e.lower() for e in pathext.split(";") if e]
    for ext in WINDOWS_EXECUTABLE_EXTS:
        if ext not in exts:
            exts.append(ext)
    return [directory / f"{tool}{ext}" for ext in exts]


def strip_executable_ext(name: str) -> str:
    lower = name.lower()
    for ext in WINDOWS_EXECUTABLE_EXTS:
        if lower.endswith(ext):
            return name[:-len(ext)]
    return name


def executable_basename(token: str) -> str:
    """Basename for both separators, without Windows executable suffix."""
    name = token.replace("\\", "/").rstrip("/").split("/")[-1]
    return strip_executable_ext(name)


def split_command(command: str,
                  platform_name: str | None = None) -> list[str]:
    """Split an external command string for subprocess (no shell)."""
    if is_windows(platform_name):
        parts = shlex.split(command, posix=False)
        cleaned = []
        for part in parts:
            if len(part) >= 2 and part[0] == part[-1] and part[0] in ("'", '"'):
                # PowerShell single-quoted strings reach us verbatim;
                # cmd.exe double-quoted strings likewise. Strip one layer.
                part = part[1:-1]
            cleaned.append(part)
        return cleaned
    return shlex.split(command)


def command_for_real(real_path: str, argv: list[str],
                     platform_name: str | None = None,
                     environ: dict | None = None) -> list[str]:
    """argv that actually launches real_path on this platform.

    Windows cannot CreateProcess a .cmd/.bat/.ps1 directly from a list
    argv reliably, so wrap batch files in cmd.exe and scripts in
    PowerShell. POSIX executes directly.
    """
    env = os.environ if environ is None else environ
    if is_windows(platform_name):
        suffix = Path(real_path).suffix.lower()
        if suffix in (".cmd", ".bat"):
            comspec = env.get("COMSPEC", "cmd.exe")
            return [comspec, "/c", real_path, *argv]
        if suffix == ".ps1":
            return ["powershell.exe", "-NoProfile", "-ExecutionPolicy",
                    "Bypass", "-File", real_path, *argv]
    return [real_path, *argv]


def detached_popen_kwargs(platform_name: str | None = None) -> dict:
    if is_windows(platform_name):
        import subprocess
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
        flags |= getattr(subprocess, "DETACHED_PROCESS", 0x8)
        return {"creationflags": flags, "close_fds": True}
    return {"start_new_session": True}


def confirm_hint(platform_name: str | None = None) -> str:
    if is_windows(platform_name):
        return ("run it in an interactive PowerShell or Windows Terminal "
                "window (not piped, not from an agent shell)")
    return "run it in an interactive terminal (not piped)"
