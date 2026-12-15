import json, os, subprocess, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from agent_work_ledger.adapters import (cline_to_canonical, handle_adapter_hook,
    opencode_to_canonical)
from agent_work_ledger.core import Ledger
from agent_work_ledger.hooks import handle_hook
from agent_work_ledger.resume import build_resume_pack

CMD = "pytest tests/test_adapters.py -q"

class Adapters(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = Ledger(str(Path(self.tmp.name) / "l.db"))
        self.task = self.ledger.create_task("Shared task")
    def tearDown(self):
        self.ledger.close(); self.tmp.cleanup()

    def test_cline_mapping_variants(self):
        p = cline_to_canonical({"hookName": "PreToolUse", "taskId": "t1",
            "workspaceRoots": ["/repo"],
            "preToolUse": {"toolName": "execute_command",
                           "parameters": {"command": CMD}}})
        self.assertEqual(p["tool_name"], "Bash")
        self.assertEqual(p["tool_input"]["command"], CMD)
        self.assertEqual(p["session_id"], "cline:t1"); self.assertEqual(p["cwd"], "/repo")
        p2 = cline_to_canonical({"hookName": "PreToolUse", "taskId": "t2",
            "tool_call": {"name": "run_commands",
                          "input": {"commands": ["pytest -q"]}}})
        self.assertEqual(p2["tool_input"]["command"], "pytest -q")
        p3 = cline_to_canonical({"hookName": "PostToolUse", "taskId": "t3",
            "postToolUse": {"toolName": "editor",
                            "parameters": {"path": "a.py"}, "success": True}})
        self.assertEqual(p3["tool_name"], "Edit")

    def test_opencode_mapping_and_unknown(self):
        p = opencode_to_canonical({"event": "tool.execute.before",
            "sessionID": "s1", "tool": "bash", "args": {"command": CMD},
            "directory": "/repo"})
        self.assertEqual((p["tool_name"], p["session_id"]), ("Bash", "opencode:s1"))
        u = opencode_to_canonical({"event": "tool.execute.before",
            "sessionID": "s1", "tool": "mystery_tool", "args": {"x": 1}})
        self.assertEqual(u["tool_name"], "mystery_tool")
        r = handle_adapter_hook("opencode", {"event": "tool.execute.before",
            "sessionID": "s1", "tool": "mystery_tool", "args": {}}, self.ledger)
        self.assertEqual(r["decision"], "allow")

    def test_shared_db_cross_agent_duplicate_blocked(self):
        os.environ["LEDGER_TASK_ID"] = self.task
        try:
            # Claude Code runs it successfully (canonical path unchanged).
            handle_hook({"hook_event_name": "PostToolUse", "session_id": "claude1",
                "task_id": self.task, "tool_name": "Bash",
                "tool_input": {"command": CMD},
                "tool_response": {"stdout": "1 passed", "exit_code": 0}}, self.ledger)
            # Cline tries same exact experiment -> cancel.
            r = handle_adapter_hook("cline", {"hookName": "PreToolUse",
                "taskId": "cline-task", "preToolUse": {
                    "toolName": "execute_command",
                    "parameters": {"command": CMD}}}, self.ledger)
            self.assertTrue(r["cancel"]); self.assertIn("Ledger", r["errorMessage"])
            # OpenCode tries it -> block decision (plugin throws).
            r2 = handle_adapter_hook("opencode", {"event": "tool.execute.before",
                "sessionID": "oc1", "tool": "bash", "args": {"command": CMD}},
                self.ledger)
            self.assertEqual(r2["decision"], "block")
            # Markers from Cline + resume contains shared history.
            handle_adapter_hook("cline", {"hookName": "UserPromptSubmit",
                "taskId": "cline-task",
                "userPromptSubmit": {"prompt": "/decision Use batch planner v2"}},
                self.ledger)
            pack = build_resume_pack(self.ledger, self.task)
            self.assertIn("batch planner v2", pack)
            self.assertIn("test_adapters", pack)
            sessions = {row[0] for row in self.ledger.conn.execute(
                "SELECT session_id FROM sessions")}
            self.assertTrue({"claude1", "cline:cline-task", "opencode:oc1"} <= sessions)
        finally:
            os.environ.pop("LEDGER_TASK_ID", None)

    def test_malformed_fail_open_cli(self):
        env = {**os.environ, "PYTHONPATH": "src"}
        for fmt, key in (("cline", "cancel"), ("opencode", "decision"),
                         ("claude", None)):
            r = subprocess.run([sys.executable, "-m", "agent_work_ledger",
                "--db", str(Path(self.tmp.name) / "cli.db"),
                "hook", "--format", fmt], input="not json{",
                capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
            out = json.loads(r.stdout)
            if key == "cancel": self.assertFalse(out["cancel"])
            elif key == "decision": self.assertEqual(out["decision"], "allow")
            else: self.assertEqual(out, {})

    def test_taskstart_context_and_taskcomplete(self):
        os.environ["LEDGER_TASK_ID"] = self.task
        try:
            r = handle_adapter_hook("cline", {"hookName": "TaskStart",
                "taskId": "x", "workspaceRoots": ["/repo"]}, self.ledger)
            self.assertFalse(r["cancel"])
            self.assertIn("Shared task", r["contextModification"] or "")
            r2 = handle_adapter_hook("cline", {"hookName": "TaskComplete",
                "taskId": "x", "taskComplete": {"taskMetadata": {"result": "done"}}},
                self.ledger)
            self.assertFalse(r2["cancel"])
        finally:
            os.environ.pop("LEDGER_TASK_ID", None)

if __name__ == "__main__":
    unittest.main()
