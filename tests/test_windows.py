"""Windows-branch tests simulated on any platform + real TCP writer."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_work_ledger.consolidator import (consolidator_status,
                                           disable_consolidator,
                                           enable_consolidator,
                                           run_consolidator)
from agent_work_ledger.core import Ledger
from agent_work_ledger.normalization import normalize_command
from agent_work_ledger.platform_support import (
    command_for_real, default_shim_dir, default_writer_endpoint,
    executable_candidates, is_windows, path_hint, paths_equal,
    shim_filename, split_command, unix_socket_path, venv_python,
    venv_script, writer_transport)
from agent_work_ledger.shims import (install_shims, shim_status,
                                     uninstall_shims, windows_shim_content)
from agent_work_ledger import writer as writer_module
from agent_work_ledger.writer import (InvalidWriterEndpoint, WriterClient,
                                      _probe_endpoint,
                                      _validate_tcp_endpoint, start_writer,
                                      stop_writer, writer_status)

WIN = "win32"


class TestPlatformBranches(unittest.TestCase):
    def test_transport_selection(self):
        self.assertEqual(writer_transport(WIN), "tcp")
        self.assertEqual(writer_transport("linux"), "unix")
        self.assertEqual(writer_transport("darwin"), "unix")
        self.assertEqual(writer_transport(WIN, requested="unix"), "unix")
        self.assertEqual(
            writer_transport("linux", environ={
                "AGENT_WORK_LEDGER_WRITER_TRANSPORT": "tcp"}), "tcp")
        with self.assertRaises(ValueError):
            writer_transport(WIN, requested="named-pipe")

    def test_endpoints_and_venv_paths(self):
        db = Path("C:/proj/.agent-work-ledger/ledger.db")
        self.assertEqual(default_writer_endpoint(db, WIN).name,
                         "writer.endpoint.json")
        self.assertEqual(default_writer_endpoint(db, "linux").name,
                         "writer.sock")
        self.assertEqual(str(venv_python(".venv", WIN)),
                         str(Path(".venv/Scripts/python.exe")))
        self.assertEqual(str(venv_script("ledger", ".venv", WIN)),
                         str(Path(".venv/Scripts/ledger.exe")))
        self.assertEqual(str(venv_python(".venv", "linux")),
                         str(Path(".venv/bin/python")))

    def test_shim_dir_and_hint_windows(self):
        env = {"LOCALAPPDATA": r"C:\Users\a\AppData\Local"}
        shim_dir = default_shim_dir(WIN, env)
        self.assertTrue(str(shim_dir).endswith(
            str(Path("agent-work-ledger/shims"))))
        self.assertEqual(shim_filename("az", WIN), "az.cmd")
        self.assertEqual(shim_filename("az", "linux"), "az")
        self.assertIn("$env:Path", path_hint(shim_dir, WIN))
        self.assertIn("export PATH", path_hint(shim_dir, "linux"))

    def test_executable_candidates_pathext(self):
        env = {"PATHEXT": ".EXE;.CMD;.BAT"}
        names = [p.name for p in
                 executable_candidates("az", "C:/bin", WIN, env)]
        self.assertIn("az.exe", names)
        self.assertIn("az.cmd", names)
        self.assertEqual(
            [p.name for p in executable_candidates("az.cmd", "C:/bin", WIN)],
            ["az.cmd"])
        self.assertEqual(
            [p.name for p in executable_candidates("az", "/bin", "linux")],
            ["az"])

    def test_paths_equal_case_insensitive_windows(self):
        self.assertTrue(paths_equal(r"C:\Tools\Shims", r"c:\tools\shims\\",
                                    WIN))
        self.assertFalse(paths_equal(r"C:\Tools\Shims", r"C:\Tools\Other",
                                     WIN))

    def test_command_for_real_wrapping(self):
        self.assertEqual(
            command_for_real(r"C:\bin\az.cmd", ["--version"], WIN,
                             {"COMSPEC": r"C:\Windows\cmd.exe"}),
            [r"C:\Windows\cmd.exe", "/c", r"C:\bin\az.cmd", "--version"])
        ps = command_for_real(r"C:\bin\tool.ps1", ["x"], WIN)
        self.assertEqual(ps[0], "powershell.exe")
        self.assertIn("-File", ps)
        self.assertEqual(command_for_real(r"C:\bin\az.exe", ["x"], WIN),
                         [r"C:\bin\az.exe", "x"])
        self.assertEqual(command_for_real("/bin/az", ["x"], "linux"),
                         ["/bin/az", "x"])

    def test_split_command_windows_quotes(self):
        self.assertEqual(
            split_command(r'python "C:\my tools\cons.py" --fast', WIN),
            ["python", r"C:\my tools\cons.py", "--fast"])
        self.assertEqual(split_command("python '/tmp/a b.py'", "linux"),
                         ["python", "/tmp/a b.py"])

    def test_windows_shim_content(self):
        content = windows_shim_content(
            "az", r"C:\bin\az.cmd", r"C:\venv\Scripts\python.exe")
        self.assertIn("@echo off", content)
        self.assertIn("-m agent_work_ledger.shims", content)
        self.assertIn("-- %*", content)
        self.assertIn("exit /b %ERRORLEVEL%", content)
        self.assertIn("\r\n", content)

    def test_install_shims_simulated_windows(self):
        tmp = tempfile.mkdtemp()
        fakebin = Path(tmp) / "fakebin"; fakebin.mkdir()
        (fakebin / "az.cmd").write_text("@echo off\r\necho {}\r\n")
        (fakebin / "pytest.exe").write_bytes(b"MZ")
        shim_dir = Path(tmp) / "shims"
        env = {"PATH": str(fakebin), "PATHEXT": ".EXE;.CMD;.BAT",
               "LOCALAPPDATA": tmp}
        result = install_shims(["az", "pytest", "databricks"],
                               shim_dir=shim_dir, platform_name=WIN,
                               environ=env)
        self.assertEqual(sorted(result["installed"]), ["az", "pytest"])
        self.assertEqual(result["missing"], ["databricks"])
        self.assertTrue((shim_dir / "az.cmd").exists())
        self.assertTrue((shim_dir / "pytest.cmd").exists())
        self.assertIn("$env:Path", result["path_hint"])
        status = shim_status(shim_dir, WIN,
                             {"PATH": str(shim_dir), "LOCALAPPDATA": tmp})
        self.assertTrue(status["on_path"])
        removed = uninstall_shims(shim_dir, WIN, env)
        self.assertEqual(sorted(removed["removed"]), ["az", "pytest"])
        self.assertFalse((shim_dir / "az.cmd").exists())

    def test_normalization_windows_executables(self):
        tmp = tempfile.mkdtemp()
        Path(tmp, "test_a.py").write_text("def test_x(): assert True\n")
        a = normalize_command(r"python.exe -m pytest -q test_a.py", tmp)
        b = normalize_command("pytest.exe test_a.py -q", tmp)
        c = normalize_command("pytest test_a.py -q", tmp)
        self.assertEqual(a.identity_hash, b.identity_hash)
        self.assertEqual(b.identity_hash, c.identity_hash)
        d = normalize_command('cmd.exe /c "pytest -q test_a.py"', tmp)
        self.assertEqual(d.tool, "pytest")
        e = normalize_command(
            'powershell.exe -Command "pytest -q test_a.py"', tmp)
        self.assertEqual(e.tool, "pytest")


class TestTcpWriter(unittest.TestCase):
    """TCP loopback is the Windows transport; test it for real anywhere."""

    def test_tcp_writer_lifecycle_and_token(self):
        tmp = tempfile.mkdtemp()
        db = str(Path(tmp) / "l.db")
        # stale endpoint file is replaced
        (Path(tmp) / "writer.endpoint.json").write_text(
            json.dumps({"host": "127.0.0.1", "port": 1, "token": "x"}))
        status = start_writer(db, transport="tcp")
        try:
            self.assertTrue(status["running"], status)
            self.assertEqual(status["transport"], "tcp")
            endpoint = Path(tmp) / "writer.endpoint.json"
            data = json.loads(endpoint.read_text())
            self.assertEqual(data["host"], "127.0.0.1")
            self.assertGreater(len(data["token"]), 32)
            client = WriterClient(endpoint)
            self.assertTrue(client.call("ping")["ok"])
            # well-formed wrong token rejected by the server
            bad = dict(data, token="b" * 64)
            bad_path = Path(tmp) / "bad.endpoint.json"
            bad_path.write_text(json.dumps(bad))
            with self.assertRaises(RuntimeError):
                WriterClient(bad_path).call("ping")
            # second start reports already running
            again = start_writer(db, transport="tcp")
            self.assertTrue(again["running"])
            self.assertFalse(again["started"])
        finally:
            stopped = stop_writer(db, transport="tcp")
        self.assertTrue(stopped["stopped"])
        self.assertFalse(writer_status(db, transport="tcp")["running"])
        self.assertFalse((Path(tmp) / "writer.endpoint.json").exists())

    def test_invalid_tcp_endpoints_are_stale_without_probing(self):
        valid_token = "a" * 64
        invalid = [
            {"host": "127.0.0.1", "port": 1, "token": "x"},
            {"host": "127.0.0.1", "port": 1, "token": valid_token},
            {"host": "127.0.0.1", "port": 70000, "token": valid_token},
            {"host": "127.0.0.1", "port": "49152", "token": valid_token},
            {"host": "192.0.2.1", "port": 49152, "token": valid_token},
            {"host": "127.0.0.1", "port": 49152, "token": "short"},
            {"transport": "unix", "host": "127.0.0.1", "port": 49152,
             "token": valid_token},
            ["not", "an", "object"],
        ]
        with tempfile.TemporaryDirectory() as tmp:
            endpoint = Path(tmp) / "writer.endpoint.json"
            for payload in invalid:
                with self.subTest(payload=payload):
                    with self.assertRaises(InvalidWriterEndpoint):
                        _validate_tcp_endpoint(payload)
                    endpoint.write_text(json.dumps(payload))
                    with mock.patch.object(
                            writer_module.socket, "socket",
                            side_effect=AssertionError("must not probe")):
                        self.assertEqual(
                            _probe_endpoint(endpoint, "tcp"), "stale")
                    status = writer_status(
                        Path(tmp) / "l.db", endpoint, "tcp")
                    self.assertFalse(status["running"])
                    self.assertTrue(status["stale"])
            endpoint.write_text("{not json")
            self.assertEqual(_probe_endpoint(endpoint, "tcp"), "stale")

    def test_probe_outcomes_refused_timeout_busy_auth_and_running(self):
        class FakeSocket:
            outcome = "running"

            def __init__(self, *_args):
                self.sent = b""

            def settimeout(self, _timeout):
                pass

            def connect(self, _address):
                if self.outcome == "refused":
                    raise ConnectionRefusedError("refused")
                if self.outcome == "connect-timeout":
                    raise socket.timeout("connect timed out")

            def sendall(self, data):
                self.sent = data

            def recv(self, _size):
                if self.outcome == "response-timeout":
                    raise socket.timeout("response timed out")
                if self.outcome == "auth-error":
                    return b'{"ok": false, "error": "invalid writer token"}\n'
                return b'{"ok": true, "result": {"ok": true, "pid": 7}}\n'

            def close(self):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                self.close()

        expected = {
            "refused": "stale",
            "connect-timeout": "stale",
            "response-timeout": "busy",
            "auth-error": "stale",
            "running": "running",
        }
        with tempfile.TemporaryDirectory() as tmp:
            endpoint = Path(tmp) / "writer.endpoint.json"
            endpoint.write_text(json.dumps({
                "transport": "tcp", "host": "127.0.0.1", "port": 49152,
                "token": "a" * 64}))
            for outcome, state in expected.items():
                with self.subTest(outcome=outcome):
                    FakeSocket.outcome = outcome
                    with mock.patch.object(writer_module.socket, "socket",
                                           FakeSocket):
                        self.assertEqual(
                            _probe_endpoint(endpoint, "tcp"), state)
            FakeSocket.outcome = "response-timeout"
            with mock.patch.object(writer_module.socket, "socket",
                                   FakeSocket):
                status = writer_status(Path(tmp) / "l.db", endpoint, "tcp")
            self.assertFalse(status["running"])
            self.assertTrue(status["busy"])
            self.assertFalse(status["stale"])

    def test_busy_endpoint_is_not_replaced_or_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "l.db"
            endpoint = Path(tmp) / "writer.endpoint.json"
            endpoint.write_text(json.dumps({
                "transport": "tcp", "host": "127.0.0.1", "port": 49152,
                "token": "a" * 64}))
            with mock.patch.object(writer_module, "_probe_endpoint",
                                   return_value="busy"), \
                    mock.patch.object(writer_module.subprocess, "Popen",
                                      side_effect=AssertionError(
                                          "must not spawn")):
                started = start_writer(db, transport="tcp")
                stopped = stop_writer(db, transport="tcp")
            self.assertFalse(started["running"])
            self.assertTrue(started["busy"])
            self.assertFalse(started["started"])
            self.assertFalse(stopped["stopped"])
            self.assertTrue(stopped["busy"])
            self.assertTrue(endpoint.exists())


class TestConsolidatorEnableFlow(unittest.TestCase):
    def test_status_enable_disable(self):
        tmp = tempfile.mkdtemp()
        ledger = Ledger(Path(tmp) / "l.db")
        task = ledger.create_task("T", repo_path=tmp)
        status = consolidator_status(ledger)
        self.assertFalse(status["enabled"])
        self.assertIn("why_disabled_by_default", status)
        self.assertFalse(run_consolidator(ledger, task)["enabled"])
        with self.assertRaises(ValueError):
            enable_consolidator(ledger, None)
        fake = Path(tmp) / "cons.py"
        fake.write_text(
            "import json,sys; json.load(sys.stdin); "
            "print(json.dumps({'proposals':[{'statement':'Maybe X'}]}))\n")
        enabled = enable_consolidator(
            ledger, f'"{sys.executable}" "{fake}"')
        self.assertTrue(enabled["enabled"])
        result = run_consolidator(ledger, task)
        self.assertEqual(result["proposals_stored"], 1)
        claim = ledger.get_claim(result["claim_ids"][0])
        self.assertEqual(claim["evidence_level"], "model_assertion")
        self.assertFalse(disable_consolidator(ledger)["enabled"])
        self.assertFalse(run_consolidator(ledger, task)["enabled"])
        ledger.close()

    def test_cli_consolidate_status_json(self):
        tmp = tempfile.mkdtemp()
        env = dict(os.environ)
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
        proc = subprocess.run(
            [sys.executable, "-m", "agent_work_ledger", "consolidate",
             "status", "--json"],
            cwd=tmp, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(json.loads(proc.stdout)["enabled"])
        proc = subprocess.run(
            [sys.executable, "-m", "agent_work_ledger", "doctor", "--json"],
            cwd=tmp, env=env, capture_output=True, text=True, timeout=30)
        checks = {c["name"]: c for c in json.loads(proc.stdout)["checks"]}
        self.assertIn("platform", checks)
        self.assertTrue(checks["platform"]["ok"])



class TestLongUnixSocketPath(unittest.TestCase):
    """macOS /var/folders/... paths exceed AF_UNIX sun_path (real CI)."""

    def test_long_endpoint_maps_to_short_deterministic(self):
        long = Path("/var/folders/ab/cdefghijklmnopqrstuvwxyz0123456789/T/"
                    "tmp12345678/batch-planner/.agent-work-ledger/writer.sock")
        self.assertGreater(len(str(long).encode()), 100)
        short = unix_socket_path(long)
        self.assertLessEqual(len(str(short).encode()), 100)
        self.assertEqual(short, unix_socket_path(long))
        other = unix_socket_path(long.with_name("other.sock"))
        self.assertNotEqual(short, other)
        db = long.parent / "ledger.db"
        self.assertEqual(default_writer_endpoint(db, "darwin"), short)

    @unittest.skipIf(os.name == "nt", "POSIX socket")
    def test_writer_lifecycle_with_long_db_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            deep = Path(tmp) / ("d" * 60) / ("e" * 60) / ".agent-work-ledger"
            deep.mkdir(parents=True)
            db = deep / "ledger.db"
            Ledger(db).close()
            status = start_writer(db)
            try:
                self.assertTrue(status["running"], status)
                self.assertLessEqual(
                    len(status["endpoint"].encode()), 100)
                self.assertTrue(writer_status(db)["running"])
                client = WriterClient(status["endpoint"])
                self.assertTrue(client.call("ping")["ok"])
                # Client given the long logical path maps to same socket.
                long_client = WriterClient(deep / "writer.sock")
                self.assertTrue(long_client.call("ping")["ok"])
            finally:
                stop_writer(db)
            self.assertFalse(writer_status(db)["running"])
            self.assertFalse(Path(status["endpoint"]).exists())

    def test_start_writer_failure_returns_diagnostics(self):
        with tempfile.TemporaryDirectory() as tmp:
            blocker = Path(tmp) / "blocker"
            blocker.write_text("file, not a directory")
            result = start_writer(blocker / "ledger.db")
            self.assertFalse(result["running"])
            self.assertIn("error", result)


if __name__ == "__main__":
    unittest.main()


class TestStopWriterHonesty(unittest.TestCase):
    """stop must not report stopped while the daemon may still hold the DB."""

    def _endpoint(self, tmp):
        endpoint = Path(tmp) / "writer.sock"
        endpoint.write_text("x")
        return endpoint

    def test_shutdown_error_but_writer_alive_is_not_stopped(self):
        tmp = tempfile.mkdtemp()
        endpoint = self._endpoint(tmp)
        with mock.patch.object(writer_module, "_probe_endpoint",
                               return_value="running"), \
             mock.patch.object(writer_module.WriterClient, "call",
                               side_effect=RuntimeError("boom")), \
             mock.patch.object(writer_module.time, "sleep", lambda *_: None):
            result = stop_writer(str(Path(tmp) / "l.db"),
                                 socket_path=str(endpoint),
                                 transport="unix")
        self.assertFalse(result["stopped"], result)
        self.assertTrue(endpoint.exists())

    def test_stale_endpoint_removed_without_shutdown(self):
        tmp = tempfile.mkdtemp()
        endpoint = self._endpoint(tmp)
        with mock.patch.object(writer_module, "_probe_endpoint",
                               return_value="stale"):
            result = stop_writer(str(Path(tmp) / "l.db"),
                                 socket_path=str(endpoint),
                                 transport="unix")
        self.assertTrue(result["stopped"], result)
        self.assertFalse(endpoint.exists())
