"""Single-writer daemon (Phase 3.5, experimental), cross-platform.

POSIX: Unix socket beside the DB. Windows (or forced): TCP loopback on
127.0.0.1 with an ephemeral port; endpoint + random token are written to
``writer.endpoint.json`` beside the DB and every request must present
the token. Priority lanes: guard (0) > normal (1) > poller (2). Lanes reorder
queued work only; a running operation is not preempted (no chunking), so
callers keep client timeouts and fail open. If the
writer is absent or dead, callers fall back to direct SQLite access; the
daemon is an optimization for write contention, never a hard dependency.
"""
from __future__ import annotations

import hmac
import json
import os
import queue
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from .core import Ledger
from .platform_support import (default_writer_endpoint, detached_popen_kwargs,
                               is_windows, platform_label, unix_socket_path,
                               writer_transport)

PRIORITIES = {"guard": 0, "normal": 1, "poller": 2}
_ALLOWED_OPS = {"ping", "status", "add_event", "check_experiment",
                "record_experiment", "create_task", "create_claim",
                "heartbeat_experiment", "expire_reservations",
                "poller_update_experiment", "poller_complete_experiment",
                "metrics", "refresh_claim_staleness"}


def default_socket_path(db_path: str | Path) -> Path:
    """Back-compat name: default endpoint path for this platform."""
    return default_writer_endpoint(db_path)


def _resolve_endpoint(db_path, socket_path=None, transport=None,
                      platform_name=None):
    """Return (transport, endpoint_path). A .json path means TCP; a .sock
    path on a TCP platform maps to the sibling endpoint file."""
    chosen = writer_transport(platform_name, transport)
    if socket_path:
        path = Path(socket_path)
        if path.suffix == ".json":
            return "tcp", path
        if chosen == "tcp" and path.suffix == ".sock":
            return "tcp", path.with_name("writer.endpoint.json")
        return chosen, unix_socket_path(path) if chosen == "unix" else path
    return chosen, default_writer_endpoint(db_path, platform_name, transport)


def _execute(ledger: Ledger, op: str, args: dict):
    if op == "ping":
        return {"ok": True, "pid": os.getpid()}
    if op not in _ALLOWED_OPS:
        raise ValueError(f"op not allowed: {op}")
    return getattr(ledger, op)(**args)


class InvalidWriterEndpoint(ValueError):
    """Endpoint file could not have been written by a current writer."""


_LOOPBACK_HOSTS = {"127.0.0.1", "localhost"}
_TOKEN_RE = re.compile(r"[0-9a-fA-F]{32,}\Z")


def _validate_tcp_endpoint(data) -> dict:
    """Validate writer.endpoint.json before trusting or probing it.

    A stale/hand-written endpoint (for example port 1 with token "x")
    must be replaced, never probed: on Windows, connecting to a dead
    privileged port can time out instead of refusing, and a timeout
    alone is not evidence of a live writer.
    """
    if not isinstance(data, dict):
        raise InvalidWriterEndpoint("writer endpoint must be a JSON object")
    if data.get("transport", "tcp") != "tcp":
        raise InvalidWriterEndpoint("writer endpoint transport is not tcp")
    host = data.get("host", "127.0.0.1")
    if host not in _LOOPBACK_HOSTS:
        raise InvalidWriterEndpoint("writer endpoint host is not loopback")
    port = data.get("port")
    if isinstance(port, bool) or not isinstance(port, int) \
            or not 1024 <= port <= 65535:
        raise InvalidWriterEndpoint("writer endpoint port is invalid")
    token = data.get("token")
    if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token):
        raise InvalidWriterEndpoint("writer endpoint token is invalid")
    return {"host": host, "port": port, "token": token}


def _read_tcp_endpoint(path: Path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InvalidWriterEndpoint(
            f"writer endpoint is unreadable: {exc}") from exc
    return _validate_tcp_endpoint(data)


def _probe_endpoint(endpoint: Path, transport: str) -> str:
    """running | busy | stale.

    ``running`` requires an authenticated ping response. ``busy`` means
    only that a valid endpoint accepted a connection but the ping
    response timed out; it is not proof of a healthy writer, so status
    must not report it as running, but start/stop must not unlink it
    either. Invalid endpoint files, refused connections, TCP connect
    timeouts, malformed responses, and token rejection are ``stale``.
    """
    if transport == "tcp":
        try:
            _read_tcp_endpoint(endpoint)
        except InvalidWriterEndpoint:
            return "stale"
    client = WriterClient(endpoint, timeout=2.0, transport=transport)
    try:
        sock, token = client._connect()
    except (TimeoutError, socket.timeout):
        # TCP: a valid loopback endpoint that cannot even connect is
        # dead/filtered, not busy. Unix: connect timeout implies a
        # live socket with a full backlog.
        return "stale" if transport == "tcp" else "busy"
    except (OSError, ConnectionError, RuntimeError, ValueError, KeyError):
        return "stale"
    with sock:
        request = {"op": "ping", "args": {}, "priority": "guard"}
        if token:
            request["token"] = token
        try:
            sock.sendall((json.dumps(request) + "\n").encode())
            data = b""
            while not data.endswith(b"\n"):
                chunk = sock.recv(65536)
                if not chunk:
                    break
                data += chunk
        except (TimeoutError, socket.timeout):
            return "busy"
        except (OSError, ConnectionError):
            return "stale"
    try:
        response = json.loads(data)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return "stale"
    if isinstance(response, dict) and response.get("ok") is True \
            and isinstance(response.get("result"), dict) \
            and response["result"].get("ok") is True:
        return "running"
    return "stale"


class WriterServer:
    def __init__(self, db_path, socket_path=None, transport=None,
                 platform_name=None):
        self.db_path = str(db_path)
        self.transport, self.socket_path = _resolve_endpoint(
            db_path, socket_path, transport, platform_name)
        self.endpoint_path = self.socket_path
        self.token = secrets.token_hex(32) if self.transport == "tcp" else None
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

    def _check_not_running(self):
        if not self.socket_path.exists():
            return
        state = _probe_endpoint(self.socket_path, self.transport)
        if state in ("running", "busy"):
            raise RuntimeError(
                f"writer already running on {self.socket_path}")
        self.socket_path.unlink(missing_ok=True)  # genuinely stale

    def serve_forever(self):
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        self._check_not_running()
        if self.transport == "tcp":
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind(("127.0.0.1", 0))
            port = srv.getsockname()[1]
            self._write_endpoint(port)
        else:
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(str(self.socket_path))
            try:
                os.chmod(self.socket_path, 0o600)
            except OSError:
                pass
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

    def _write_endpoint(self, port: int):
        payload = {"transport": "tcp", "host": "127.0.0.1", "port": port,
                   "token": self.token, "pid": os.getpid()}
        tmp = self.socket_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        if not is_windows():
            try:
                tmp.chmod(0o600)
            except OSError:
                pass
        os.replace(tmp, self.socket_path)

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
            if self.transport == "tcp":
                presented = str(req.get("token") or "")
                if not hmac.compare_digest(presented, self.token or ""):
                    conn.sendall((json.dumps(
                        {"ok": False, "error": "invalid writer token"}) + "\n").encode())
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
    def __init__(self, socket_path, timeout=5.0, transport=None,
                 platform_name=None):
        path = Path(socket_path)
        if transport is None:
            transport = "tcp" if path.suffix == ".json" else \
                writer_transport(platform_name)
            if transport == "tcp" and path.suffix == ".sock":
                path = path.with_name("writer.endpoint.json")
        self.transport = transport
        if transport == "unix":
            path = unix_socket_path(path)
        self.socket_path = str(path)
        self.endpoint_path = path
        self.timeout = timeout

    def _connect(self):
        if self.transport == "tcp":
            endpoint = _read_tcp_endpoint(Path(self.socket_path))
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(self.timeout)
            try:
                sock.connect((endpoint["host"], endpoint["port"]))
            except OSError:
                sock.close()
                raise
            return sock, endpoint["token"]
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        try:
            sock.connect(self.socket_path)
        except OSError:
            sock.close()
            raise
        return sock, None

    def call(self, op: str, args: dict | None = None,
             priority: str = "normal"):
        sock, token = self._connect()
        with sock:
            request = {"op": op, "args": args or {}, "priority": priority}
            if token:
                request["token"] = token
            sock.sendall((json.dumps(request) + "\n").encode())
            data = b""
            while not data.endswith(b"\n"):
                chunk = sock.recv(65536)
                if not chunk:
                    break
                data += chunk
        if not data.strip():
            raise RuntimeError("writer closed connection without a response")
        response = json.loads(data)
        if not response.get("ok"):
            raise RuntimeError(response.get("error", "writer error"))
        return response.get("result")


def writer_status(db_path, socket_path=None, transport=None,
                  platform_name=None) -> dict:
    chosen, endpoint = _resolve_endpoint(db_path, socket_path, transport,
                                         platform_name)
    base = {"transport": chosen, "platform": platform_label(platform_name),
            "socket": str(endpoint), "endpoint": str(endpoint)}
    if not endpoint.exists():
        return {"running": False, **base}
    state = _probe_endpoint(endpoint, chosen)
    if state == "running":
        try:
            result = WriterClient(endpoint, timeout=2.0,
                                  transport=chosen).call("ping")
        except Exception:
            result = {}
        return {"running": True, **base, **(result or {})}
    if state == "busy":
        return {"running": False, "busy": True, "stale": False, **base,
                "error": "endpoint accepted a connection but the "
                         "authenticated ping timed out"}
    return {"running": False, **base, "stale": True,
            "error": "endpoint present but not answering"}


def _writer_log_path(db_path) -> Path:
    return Path(db_path).parent / "writer.log"


def _log_tail(path: Path, limit: int = 2000) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[-limit:]
    except OSError:
        return ""


def start_writer(db_path, socket_path=None, transport=None,
                 platform_name=None) -> dict:
    """Start the writer, retrying once on a stale-endpoint race.

    Always returns a dict (never raises for spawn/bind failures): callers
    print it as JSON, so a failure must carry diagnostics, not empty
    stdout. Child stderr goes to writer.log beside the DB.
    """
    chosen, endpoint = _resolve_endpoint(db_path, socket_path, transport,
                                         platform_name)
    base = {"transport": chosen, "socket": str(endpoint),
            "endpoint": str(endpoint)}
    last_error = "writer failed to start"
    for attempt in range(2):
        status = writer_status(db_path, endpoint, chosen, platform_name)
        if status["running"]:
            return {**status, "started": False}
        if status.get("busy"):
            # Connectable but unauthenticated/unresponsive: replacing it
            # could orphan a live writer. Report busy, never spawn over it.
            return {**status, "started": False}
        try:
            endpoint.parent.mkdir(parents=True, exist_ok=True)
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
            if endpoint.exists():
                endpoint.unlink()  # probe said stale, not busy
        except OSError as exc:
            return {"running": False, **base, "started": False,
                    "error": f"cannot prepare writer endpoint: {exc}"}
        env = dict(os.environ)
        # Programmatic start_writer() is the explicit experimental opt-in;
        # the CLI gate checks the env var for direct user invocation.
        env["LEDGER_EXPERIMENTAL_WRITER"] = "1"
        package_parent = str(Path(__file__).resolve().parent.parent)
        env["PYTHONPATH"] = package_parent + (
            os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        log_path = _writer_log_path(db_path)
        try:
            log = open(log_path, "ab")
        except OSError:
            log = subprocess.DEVNULL
        try:
            proc = subprocess.Popen(
                [sys.executable, "-m", "agent_work_ledger", "--db",
                 str(db_path), "writer", "serve", "--socket", str(endpoint),
                 "--transport", chosen],
                stdout=subprocess.DEVNULL, stderr=log,
                env=env, **detached_popen_kwargs(platform_name))
        except OSError as exc:
            return {"running": False, **base, "started": False,
                    "error": f"cannot spawn writer: {exc}",
                    "log": str(log_path)}
        finally:
            if log is not subprocess.DEVNULL:
                log.close()
        deadline = time.time() + 10.0
        while time.time() < deadline:
            status = writer_status(db_path, endpoint, chosen, platform_name)
            if status["running"]:
                return {**status, "started": True, "pid": proc.pid}
            # busy while our child is alive is startup jitter (socket
            # bound, worker still opening the DB): keep polling until
            # the deadline rather than reporting started-but-not-running.
            if proc.poll() is not None:
                last_error = (f"writer exited with code {proc.returncode} "
                              f"on attempt {attempt + 1}")
                break
            time.sleep(0.1)
        else:
            last_error = "writer did not answer ping within 10s"
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
    return {"running": False, **base, "started": False,
            "error": last_error + "; direct SQLite fallback applies",
            "log": str(_writer_log_path(db_path)),
            "log_tail": _log_tail(_writer_log_path(db_path))}

def stop_writer(db_path, socket_path=None, transport=None,
                platform_name=None) -> dict:
    """Stop the writer and only report stopped once it is gone.

    Reporting stopped while the daemon still holds the DB lets the next
    CLI write race it against the 250ms busy timeout (observed as flaky
    empty-stdout JSON failures in e2e). A shutdown error is therefore
    not proof of death: re-probe, and only unlink an endpoint the probe
    calls stale.
    """
    chosen, endpoint = _resolve_endpoint(db_path, socket_path, transport,
                                         platform_name)
    if not endpoint.exists():
        return {"running": False, "stopped": False, "transport": chosen}
    state = _probe_endpoint(endpoint, chosen)
    if state == "busy":
        return {"running": False, "stopped": False, "busy": True,
                "transport": chosen,
                "error": "endpoint is busy; not removing it"}
    if state == "stale":
        endpoint.unlink(missing_ok=True)
        return {"running": False, "stopped": True, "stale_removed": True,
                "transport": chosen}
    try:
        WriterClient(endpoint, timeout=2.0,
                     transport=chosen).call("shutdown", priority="guard")
    except (OSError, ConnectionError, RuntimeError, ValueError, KeyError) as exc:
        # Shutdown may still be in flight; wait briefly, then re-probe.
        for _ in range(30):
            if not endpoint.exists():
                return {"running": False, "stopped": True,
                        "transport": chosen}
            time.sleep(0.1)
        if _probe_endpoint(endpoint, chosen) == "stale":
            endpoint.unlink(missing_ok=True)
            return {"running": False, "stopped": True,
                    "stale_removed": True, "transport": chosen}
        return {"running": True, "stopped": False, "transport": chosen,
                "error": f"shutdown failed and writer still answers: {exc}"}
    for _ in range(50):
        if not endpoint.exists():
            return {"running": False, "stopped": True, "transport": chosen}
        time.sleep(0.1)
    if _probe_endpoint(endpoint, chosen) == "stale":
        endpoint.unlink(missing_ok=True)
        return {"running": False, "stopped": True, "stale_removed": True,
                "transport": chosen}
    return {"running": True, "stopped": False, "transport": chosen,
            "error": "writer acknowledged shutdown but endpoint remains"}
