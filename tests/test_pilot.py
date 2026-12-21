import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_work_ledger.core import Ledger
from agent_work_ledger.pilot import pilot_report, setup_project, why_blocked
from agent_work_ledger.resume import build_resume_pack


class PilotTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.project = self.root / "proj"
        (self.project / "src").mkdir(parents=True)
        (self.project / "tests").mkdir()
        (self.project / "src" / "a.py").write_text("x=1\n")
        (self.project / "pyproject.toml").write_text("[project]\nname='p'\n")
        self.ledger = Ledger(self.root / "ledger.db")

    def tearDown(self):
        self.ledger.close()
        self.tmp.cleanup()

    def test_setup_claude_dry_run_and_real_idempotent(self):
        dry = setup_project(self.ledger, "claude", self.project, dry_run=True)
        self.assertTrue(dry["dry_run"])
        self.assertFalse((self.project / ".ledger.yaml").exists())
        result = setup_project(self.ledger, "claude", self.project)
        self.assertTrue((self.project / ".ledger.yaml").exists())
        self.assertIn("declared_paths", (self.project / ".ledger.yaml").read_text())
        settings = json.loads((self.project / ".claude" / "settings.json").read_text())
        self.assertIn("PreToolUse", settings["hooks"])
        self.assertIn("SessionEnd", settings["hooks"])
        self.assertTrue((self.project / ".mcp.json").exists())
        again = setup_project(self.ledger, "claude", self.project)
        self.assertEqual(result["task_id"], again["task_id"])

    def test_setup_cline_and_opencode(self):
        setup_project(self.ledger, "cline", self.project)
        self.assertTrue((self.project / "cline_mcp_settings.json").exists())
        self.assertTrue((self.project / ".clinerules" / "hooks" / "PreToolUse.ps1").exists())
        setup_project(self.ledger, "opencode", self.project)
        self.assertTrue((self.project / "opencode.json").exists())
        self.assertTrue((self.project / ".opencode" / "plugins" / "agent-work-ledger.js").exists())

    def test_setup_preserves_existing_settings_with_backup(self):
        path = self.project / ".claude" / "settings.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"model": "keep-me"}))
        setup_project(self.ledger, "claude", self.project)
        merged = json.loads(path.read_text())
        self.assertEqual(merged["model"], "keep-me")
        self.assertTrue(list(path.parent.glob("settings.json.bak-*")))

    def test_why_blocked_and_pilot_report(self):
        task = self.ledger.create_task("t", repo_path=str(self.project))
        self.ledger.record_experiment("pytest -q tests", task_id=task,
                                      cwd=str(self.project), exit_code=0)
        why = why_blocked(self.ledger, "pytest tests -q", task_id=task,
                          cwd=str(self.project))
        self.assertEqual(why["decision"], "block")
        self.assertIn("override-issue", why["override"])
        report = pilot_report(self.ledger, task_id=task)
        self.assertEqual(report["experiments"], 1)
        self.assertLessEqual(report["resume_pack_chars"], 6000)
        self.assertIn("pass_fail_criteria", report)

    def test_auto_next_action_and_resume_cap(self):
        task = self.ledger.create_task("t", repo_path=str(self.project))
        self.ledger.record_experiment("pytest -q tests", task_id=task,
                                      cwd=str(self.project), exit_code=1,
                                      stdout="FAILED x")
        pack = build_resume_pack(self.ledger, task)
        self.assertIn("auto-derived", pack)
        for i in range(30):
            self.ledger.create_claim("x" * 500 + str(i), task_id=task)
        self.assertLessEqual(len(build_resume_pack(self.ledger, task)), 6000)

    def test_opencode_setup_absolute_path_and_no_parts_push(self):
        import unittest.mock as mock
        fake_bin = self.root / "bin" / "ledger"
        fake_bin.parent.mkdir(parents=True)
        fake_bin.write_text("#!/bin/sh\n")
        with mock.patch.object(sys, "argv", [str(fake_bin)]):
            setup_project(self.ledger, "opencode", self.project)
        config = json.loads((self.project / "opencode.json").read_text())
        cmd = config["mcp"]["agent-work-ledger"]["command"]
        self.assertTrue(Path(cmd[0]).is_absolute(),
                        f"MCP command[0] should be absolute: {cmd[0]}")
        self.assertEqual(cmd[1], "mcp")
        plugin_path = self.project / ".opencode" / "plugins" / "agent-work-ledger.js"
        plugin_text = plugin_path.read_text()
        self.assertIn(cmd[0], plugin_text,
                      "plugin should contain the absolute ledger path")
        self.assertNotIn("parts.push", plugin_text,
                         "plugin should not contain parts.push")

    def test_guard_variants_remote_tools(self):
        task = self.ledger.create_task("t", repo_path=str(self.project))
        cases = [
            "databricks jobs submit --no-wait --json '{\"name\":\"a\"}'",
            "az datafactory pipeline create-run --factory-name f --resource-group rg --name p",
            "bq query --nosync --use_legacy_sql=false 'SELECT 1'",
        ]
        for cmd in cases:
            self.ledger.record_experiment(cmd, task_id=task,
                                          cwd=str(self.project), exit_code=0,
                                          stdout='{"run_id": 1, "runId": "x", '
                                                 '"jobReference": {"jobId": "j"}}')
            decision = self.ledger.check_experiment(
                cmd, task_id=task, cwd=str(self.project))
            self.assertIn(decision["decision"], ("block", "warn"), cmd)
            changed = cmd + " --different" if "bq " not in cmd else \
                cmd.replace("SELECT 1", "SELECT 2")
            decision2 = self.ledger.check_experiment(
                changed, task_id=task, cwd=str(self.project))
            self.assertNotEqual(decision2["decision"], "block", changed)


if __name__ == "__main__":
    unittest.main()
