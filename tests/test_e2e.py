"""End-to-end lifecycle test: no network, no real credentials, <60s.

Simulates: bootstrap install path (PYTHONPATH), init, doctor, hooks
session 1, guard block, override via PTY, MCP claim + CLI confirm,
shims with fake databricks/az, poller completion, compaction,
session 2 resume, search, kill switch, retention, JSON status.
"""
import json
import os
try:
    import pty
    import select
except ImportError:  # Windows: no pty module
    pty = None
    select = None
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"


def parse_json(case, proc, label):
    cmd = getattr(proc, "ledger_command", label)
    case.assertTrue(
        proc.stdout.strip(),
        f"{label}: empty stdout command={cmd!r} rc={proc.returncode} "
        f"stderr={proc.stderr!r}")
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        case.fail(f"{label}: invalid JSON command={cmd!r} "
                  f"rc={proc.returncode} stdout={proc.stdout!r} "
                  f"stderr={proc.stderr!r}")


def run_cli(args, cwd, env, input_text=None):
    proc = subprocess.run(
        [sys.executable, "-m", "agent_work_ledger"] + args,
        cwd=cwd, env=env, input=input_text, capture_output=True, text=True,
        timeout=30)
    proc.ledger_command = "ledger " + " ".join(args)
    return proc


def run_pty(args, cwd, env, answer):
    """Run CLI in a PTY, answering the confirmation prompt (POSIX only)."""
    if pty is None:
        raise unittest.SkipTest("PTY not available on Windows")
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(cwd)
        os.execve(sys.executable,
                  [sys.executable, "-m", "agent_work_ledger"] + args, env)
    output = b""
    sent = False
    while True:
        ready, _, _ = select.select([fd], [], [], 10)
        if not ready:
            break
        try:
            chunk = os.read(fd, 4096)
        except OSError:
            break
        if not chunk:
            break
        output += chunk
        if not sent and b"> " in output:
            # Extract confirmation code / token prompt answer if needed.
            os.write(fd, (answer(output.decode(errors="ignore")) + "\n").encode())
            sent = True
    _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status), output.decode(errors="ignore")


class TestEndToEnd(unittest.TestCase):
    def _override_pty(self, proj, env, cmd, task_id):
        rc, output = run_pty(
            ["override-issue", cmd, "--task", task_id], proj, env,
            lambda text: "yes")
        token = None
        for line in output.splitlines():
            if '"token"' in line:
                token = line.split('"')[3]
        self.assertIsNotNone(token, output)
        # Equals form: robust even for legacy tokens starting with '-',
        # which argparse would otherwise read as a missing argument.
        r = run_cli(["experiment-check", cmd, "--task", task_id,
                     f"--override-token={token}", "--json"], proj, env)
        self.assertEqual(parse_json(self, r, "cli")["decision"], "allow")
        r = run_cli(["experiment-check", cmd, "--task", task_id,
                     f"--override-token={token}", "--json"], proj, env)
        self.assertEqual(parse_json(self, r, "cli")["decision"], "block")

    def test_full_lifecycle(self):
        tmp = tempfile.mkdtemp()
        proj = Path(tmp) / "batch-planner"
        proj.mkdir()
        (proj / "test_planner.py").write_text("def test_x(): assert True\n")
        (proj / ".ledger.yaml").write_text(
            "declared_paths:\n  - test_planner.py\n"
            "claim_tests:\n  - id: watermark\n"
            "    statement: \"Late partitions do not advance the watermark.\"\n"
            "    confirmation_scope: unit\n"
            "    experiment_matcher: test_planner\n"
            "    relationship: refutes_if_fails\n")
        env = dict(os.environ)
        env["PYTHONPATH"] = str(SRC)
        env.pop("LEDGER_TASK_ID", None)

        # init + doctor + task
        r = run_cli(["init"], proj, env)
        self.assertEqual(r.returncode, 0, r.stderr)
        r = run_cli(["doctor", "--json"], proj, env)
        self.assertTrue(parse_json(self, r, "cli")["ok"], r.stdout)
        r = run_cli(["task-create", "Fix batch planner",
                     "--next", "Run late-partition test"], proj, env)
        task_id = parse_json(self, r, "cli")["task_id"]
        r = run_cli(["sync-config", "--task", task_id], proj, env)
        self.assertEqual(r.returncode, 0, r.stderr)

        def hook(payload):
            payload.setdefault("cwd", str(proj))
            payload.setdefault("task_id", task_id)
            r = run_cli(["hook"], proj, env, json.dumps(payload))
            self.assertEqual(r.returncode, 0, r.stderr)
            return parse_json(self, r, "hook")

        # session 1
        out = hook({"hook_event_name": "SessionStart", "session_id": "s1"})
        self.assertIn("Resume pack", json.dumps(out))
        hook({"hook_event_name": "UserPromptSubmit", "session_id": "s1",
              "prompt": "/decision Keep watermark logic\n"
                        "/reject Rewrite in streaming\n"
                        "/next Run late-partition test"})
        cmd = "pytest -q test_planner.py"
        hook({"hook_event_name": "PreToolUse", "session_id": "s1",
              "tool_name": "Bash", "tool_input": {"command": cmd}})
        hook({"hook_event_name": "PostToolUse", "session_id": "s1",
              "tool_name": "Bash", "tool_input": {"command": cmd},
              "tool_response": {"exit_code": 0, "stdout": "1 passed"}})
        # guard blocks exact duplicate (flags reordered)
        out = hook({"hook_event_name": "PreToolUse", "session_id": "s1",
                    "tool_name": "Bash",
                    "tool_input": {"command": "pytest test_planner.py -q"}})
        self.assertIn("deny", json.dumps(out))
        # override issued via PTY (user only), consumed once (POSIX e2e;
        # on Windows this is a manual interactive-terminal step)
        if pty is not None:
            self._override_pty(proj, env, cmd, task_id)

        # MCP claim proposal + no confirm tool + CLI TTY confirm
        mcp_in = "\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                        "params": {"name": "ledger_create_claim", "arguments": {
                            "statement": "Watermark holds under late data",
                            "task_id": task_id}}}),
        ]) + "\n"
        r = run_cli(["mcp"], proj, env, mcp_in)
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = []
        for line in r.stdout.splitlines():
            if not line.strip():
                continue
            try:
                lines.append(json.loads(line))
            except json.JSONDecodeError:
                self.fail(f"mcp: invalid JSON line command={r.ledger_command!r} "
                          f"rc={r.returncode} stdout={r.stdout!r} "
                          f"stderr={r.stderr!r}")
        self.assertEqual(len(lines), 2,
                         f"mcp: expected 2 responses rc={r.returncode} "
                         f"stdout={r.stdout!r} stderr={r.stderr!r}")
        tools = [t["name"] for t in lines[0]["result"]["tools"]]
        self.assertNotIn("ledger_confirm_claim", tools)
        claim_id = lines[1]["result"]["structuredContent"]["claim_id"]
        # non-TTY confirm fails
        r = run_cli(["confirm-claim", claim_id], proj, env)
        self.assertEqual(r.returncode, 2)
        # PTY confirm with shown code
        def answer(text):
            import re
            m = re.search(r"confirmation code ([0-9a-f]{6})", text)
            return m.group(1) if m else "wrong"
        if pty is not None:
            rc, output = run_pty(["confirm-claim", claim_id], proj, env, answer)
            self.assertEqual(rc, 0, output)
            r = run_cli(["claim-list", "--task", task_id, "--json"], proj, env)
            claims = parse_json(self, r, "cli")
            confirmed = [c for c in claims if c["claim_id"] == claim_id][0]
            self.assertEqual(confirmed["evidence_level"], "user_assertion")

        # fake databricks/az + shims + poller
        fakebin = Path(tmp) / "fakebin"; fakebin.mkdir()
        state = Path(tmp) / "remote_state.txt"; state.write_text("RUNNING")
        if sys.platform.startswith("win"):
            (fakebin / "databricks.cmd").write_text(
                "@echo off\r\n"
                'if "%2"=="submit" (echo {"run_id": 999}& exit /b 0)\r\n'
                f'set /p ST=<"{state}"\r\n'
                'if "%ST%"=="RUNNING" (echo {"state": {"life_cycle_state": "RUNNING"}}) '
                'else (echo {"state": {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"}})\r\n')
            (fakebin / "az.cmd").write_text(
                '@echo off\r\necho {"runId": "adf-1"}\r\n')
            shim_name = "databricks.cmd"
        else:
            (fakebin / "databricks").write_text(
                "#!/bin/sh\n"
                "if [ \"$2\" = \"submit\" ]; then echo '{\"run_id\": 999}'; exit 0; fi\n"
                f"if [ \"$(cat {state})\" = \"RUNNING\" ]; then "
                "echo '{\"state\": {\"life_cycle_state\": \"RUNNING\"}}'; "
                "else echo '{\"state\": {\"life_cycle_state\": \"TERMINATED\", "
                "\"result_state\": \"SUCCESS\"}}'; fi\n")
            (fakebin / "az").write_text(
                "#!/bin/sh\necho '{\"runId\": \"adf-1\"}'\n")
            for name in ("databricks", "az"):
                (fakebin / name).chmod(0o755)
            shim_name = "databricks"
        env["PATH"] = f"{fakebin}{os.pathsep}{env['PATH']}"
        shim_dir = Path(tmp) / "shims"
        r = run_cli(["shim", "install", "--tools", "databricks,az",
                     "--dir", str(shim_dir), "--json"], proj, env)
        self.assertEqual(r.returncode, 0, r.stderr)
        env["AGENT_WORK_LEDGER_DB"] = str(proj / ".agent-work-ledger" / "ledger.db")
        from agent_work_ledger.platform_support import command_for_real
        proc = subprocess.run(
            command_for_real(str(shim_dir / shim_name),
                             ["jobs", "submit", "--no-wait"]),
            cwd=proj, env=env, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("999", proc.stdout)
        r = run_cli(["poller", "run-once", "--json"], proj, env)
        self.assertEqual(parse_json(self, r, "cli")["still_running"], 1, r.stdout)
        state.write_text("SUCCESS")
        r = run_cli(["poller", "run-once", "--json"], proj, env)
        self.assertEqual(parse_json(self, r, "cli")["completed"], 1, r.stdout)

        # compaction + session 2 resume
        hook({"hook_event_name": "PreCompact", "session_id": "s1"})
        out = hook({"hook_event_name": "PostCompact", "session_id": "s1"})
        self.assertIn("Ledger index", json.dumps(out))
        out = hook({"hook_event_name": "SessionStart", "session_id": "s2",
                    "source": "resume"})
        pack = json.dumps(out)
        self.assertIn("Rewrite in streaming", pack)
        self.assertIn("Run late-partition test", pack)

        # search, kill switch, retention, status JSON, writer
        r = run_cli(["search", "watermark", "--json"], proj, env)
        self.assertTrue(parse_json(self, r, "cli"))
        r = run_cli(["writer", "start", "--json"], proj, env)
        started = parse_json(self, r, "writer start")
        self.assertTrue(started["running"], started)
        try:
            # Status is an idempotent read: bounded retry absorbs daemon
            # startup scheduling jitter without masking a dead writer.
            import time as _time
            deadline = _time.time() + 5
            while True:
                r = run_cli(["writer", "status", "--json"], proj, env)
                if parse_json(self, r, "writer status")["running"]:
                    break
                if _time.time() >= deadline:
                    self.fail(f"writer status never running: {r.stdout!r} "
                              f"stderr={r.stderr!r}")
                _time.sleep(0.1)
        finally:
            r = run_cli(["writer", "stop", "--json"], proj, env)
            self.assertTrue(parse_json(self, r, "writer stop")["stopped"])
        run_cli(["kill-switch", "on"], proj, env)
        out = hook({"hook_event_name": "SessionStart", "session_id": "s3"})
        self.assertEqual(out, {})
        run_cli(["kill-switch", "off"], proj, env)
        r = run_cli(["retention-run", "--days", "90"], proj, env)
        self.assertEqual(r.returncode, 0, r.stderr)
        r = run_cli(["resume", "--task", task_id, "--json"], proj, env)
        self.assertIn("resume_pack", parse_json(self, r, "cli"))
        r = run_cli(["status", "--json"], proj, env)
        status = parse_json(self, r, "cli")
        self.assertGreater(status["counts"]["experiments"], 0)
        self.assertGreaterEqual(status["metrics"]["guard_block"], 1)
        # consolidator disabled by default
        r = run_cli(["consolidate", "--task", task_id, "--json"], proj, env)
        self.assertFalse(parse_json(self, r, "cli")["enabled"])
        r = run_cli(["consolidate", "status", "--json"], proj, env)
        self.assertFalse(parse_json(self, r, "cli")["enabled"])
        self.assertIn("why_disabled_by_default", parse_json(self, r, "cli"))


if __name__ == "__main__":
    unittest.main()


class TestJsonErrorContract(unittest.TestCase):
    def test_internal_error_still_emits_json(self):
        # An unexpected exception must not leave --json stdout empty
        # (the flaky e2e JSONDecodeError symptom).
        import contextlib
        import io
        from unittest import mock
        sys.path.insert(0, str(SRC))
        from agent_work_ledger import cli
        tmp = tempfile.mkdtemp()
        out = io.StringIO()
        with mock.patch.object(cli, "_dispatch",
                               side_effect=RuntimeError("kaboom")):
            with contextlib.redirect_stdout(out):
                rc = cli.main(["--db", str(Path(tmp) / "l.db"),
                               "status", "--json"])
        self.assertEqual(rc, 2)
        payload = json.loads(out.getvalue())
        self.assertFalse(payload["ok"])
        self.assertIn("kaboom", payload["error"])
