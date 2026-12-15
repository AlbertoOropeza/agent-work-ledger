"""Single-writer daemon over a Unix socket (Phase 3.5, experimental).

Priority lanes: guard (0) > normal (1) > poller (2). If the socket is
absent or dead, callers fall back to direct SQLite access; the daemon is
an optimization for write contention, never a hard dependency.
"""
from __future__ import annotations

import json
import os
import queue
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from .core import Ledger

PRIORITIES = {"guard": 0, "normal": 1, "poller": 2}
_ALLOWED_OPS = {"ping", "status", "add_event", "check_experiment",
                "record_experiment", "create_task", "create_claim",
                "heartbeat_experiment", "expire_reservations"}


def default_socket_path(db_path: str | Path) -> Path:
    return Path(db_path).parent / "writer.sock"


def _execute(ledger: Ledger, op: str, args: dict):
    if op == "ping":
        return {"ok": True, "pid": os.getpid()}
    if op not in _ALLOWED_OPS:
        raise ValueError(f"op not allowed: {op}")
    return getattr(ledger, op)(**args)


class WriterServer:
    def __init__(self, db_path, socket_path=None):
        self.db_path = str(db_path)
        self.socket_path = Path(socket_path or default_socket_path(db_path))
        self.queue: queue.PriorityQueue = queue.PriorityQueue()
        self._seq = 0
        self._lock = threading.Lock()
        self.running = True
        self.processed = 0

    def _worker(self):
        ledger = Ledger(self.db_path)
        while self.running:
            try:
                _prio, _seq, req, reply = self.queue.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                if req.get("op") == "shutdown":
                    reply.put({"ok": True, "shutdown": True})
                    self.running = False
                    break
                result = _execute(ledger, req.get("op", ""), req.get("args") or {})
                self.processed += 1
                reply.put({"ok": True, "result": result})
            except Exception as exc:  # never kill the writer on one bad op
                reply.put({"ok": False, "error": str(exc)})
        ledger.close()

    def serve_forever(self):
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        if self.socket_path.exists():
            # Stale socket handling: if nobody answers, unlink and rebind.
            try:
                WriterClient(self.socket_path, timeout=0.3).call("ping")
                raise RuntimeError(f"writer already running on {self.socket_path}")
            except (OSError, ConnectionError):
                self.socket_path.unlink(missing_ok=True)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(self.socket_path))
        srv.listen(64)
        srv.settimeout(0.5)
        worker = threading.Thread(target=self._worker, daemon=True)
        worker.start()
        try:
            while self.running:
                try:
                    conn, _ = srv.accept()
                except socket.timeout:
                    continue
                threading.Thread(target=self._handle, args=(conn,),
                                 daemon=True).start()
        finally:
            srv.close()
            self.socket_path.unlink(missing_ok=True)

    def _handle(self, conn):
        with conn:
            data = b""
            while not data.endswith(b"\n") and len(data) < 1_000_000:
                chunk = conn.recv(65536)
                if not chunk:
                    break
                data += chunk
            try:
                req = json.loads(data or b"{}")
                if not isinstance(req, dict):
                    raise ValueError("request must be an object")
            except (json.JSONDecodeError, ValueError) as exc:
                conn.sendall((json.dumps({"ok": False, "error": str(exc)}) + "\n").encode())
                return
            reply: queue.Queue = queue.Queue()
            with self._lock:
                self._seq += 1
                seq = self._seq
            prio = PRIORITIES.get(req.get("priority", "normal"), 1)
            self.queue.put((prio, seq, req, reply))
            try:
                response = reply.get(timeout=30)
            except queue.Empty:
                response = {"ok": False, "error": "writer timeout"}
            conn.sendall((json.dumps(response, default=str) + "\n").encode())


class WriterClient:
    def __init__(self, socket_path, timeout=5.0):
        self.socket_path = str(socket_path)
        self.timeout = timeout

    def call(self, op: str, args: dict | None = None,
             priority: str = "normal"):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(self.timeout)
            sock.connect(self.socket_path)
            sock.sendall((json.dumps(
                {"op": op, "args": args or {}, "priority": priority}) + "\n").encode())
            data = b""
            while not data.endswith(b"\n"):
                chunk = sock.recv(65536)
                if not chunk:
                    break
                data += chunk
        response = json.loads(data or b"{}")
        if not response.get("ok"):
            raise RuntimeError(response.get("error", "writer error"))
        return response.get("result")


def writer_status(db_path, socket_path=None) -> dict:
    sock = Path(socket_path or default_socket_path(db_path))
    if not sock.exists():
        return {"running": False, "socket": str(sock)}
    try:
        result = WriterClient(sock, timeout=1.0).call("ping")
        return {"running": True, "socket": str(sock), **(result or {})}
    except (OSError, ConnectionError, RuntimeError) as exc:
        return {"running": False, "socket": str(sock),
                "stale": True, "error": str(exc)}


def start_writer(db_path, socket_path=None) -> dict:
    status = writer_status(db_path, socket_path)
    if status["running"]:
        return {**status, "started": False}
    sock = Path(socket_path or default_socket_path(db_path))
    sock.parent.mkdir(parents=True, exist_ok=True)
    if sock.exists():
        sock.unlink()  # stale
    env = dict(os.environ)
    package_parent = str(Path(__file__).resolve().parent.parent)
    env["PYTHONPATH"] = package_parent + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    proc = subprocess.Popen(
        [sys.executable, "-m", "agent_work_ledger", "--db", str(db_path),
         "writer", "serve", "--socket", str(sock)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True, env=env)
    for _ in range(50):
        time.sleep(0.1)
        status = writer_status(db_path, sock)
        if status["running"]:
            return {**status, "started": True, "pid": proc.pid}
        if proc.poll() is not None:
            break
    return {"running": False, "socket": str(sock), "started": False,
            "error": "writer failed to start; direct SQLite fallback applies"}


def stop_writer(db_path, socket_path=None) -> dict:
    sock = Path(socket_path or default_socket_path(db_path))
    if not sock.exists():
        return {"running": False, "stopped": False}
    try:
        WriterClient(sock, timeout=2.0).call("shutdown", priority="guard")
    except (OSError, ConnectionError, RuntimeError):
        sock.unlink(missing_ok=True)
        return {"running": False, "stopped": True, "stale_removed": True}
    for _ in range(30):
        if not sock.exists():
            break
        time.sleep(0.1)
    return {"running": False, "stopped": True}
