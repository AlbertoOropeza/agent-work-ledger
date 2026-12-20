"""Tests for opencode capture-directory pinning and DB resolution."""
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_work_ledger.cli import main
from agent_work_ledger.pilot import setup_project


class TestPluginTemplates(unittest.TestCase):
    """Test 1: Plugin templates contain correct patterns."""

    def test_js_template_patterns(self):
        plugin_path = (Path(__file__).resolve().parents[1] / "examples"
                       / "opencode" / ".opencode" / "plugins"
                       / "agent-work-ledger.js")
        self.assertTrue(plugin_path.exists(), f"Plugin not found: {plugin_path}")
        content = plugin_path.read_text(encoding="utf-8")
        
        self.assertIn("cwd:", content, "JS template missing 'cwd:' pinning")
        self.assertIn("AGENT_WORK_LEDGER_DB", content,
                     "JS template missing 'AGENT_WORK_LEDGER_DB'")
        self.assertIn("join(", content, "JS template missing 'join('")
        self.assertIn(".agent-work-ledger", content,
                     "JS template missing '.agent-work-ledger'")
        self.assertNotIn('"/.agent-work-ledger', content,
                        "JS template has hardcoded '/.agent-work-ledger' concatenation")

    def test_ts_template_patterns(self):
        plugin_path = (Path(__file__).resolve().parents[1] / "examples"
                       / "opencode" / ".opencode" / "plugins"
                       / "agent-work-ledger.ts")
        self.assertTrue(plugin_path.exists(), f"Plugin not found: {plugin_path}")
        content = plugin_path.read_text(encoding="utf-8")
        
        self.assertIn("cwd:", content, "TS template missing 'cwd:' pinning")
        self.assertIn("AGENT_WORK_LEDGER_DB", content,
                     "TS template missing 'AGENT_WORK_LEDGER_DB'")
        self.assertIn("join(", content, "TS template missing 'join('")
        self.assertIn(".agent-work-ledger", content,
                     "TS template missing '.agent-work-ledger'")
        self.assertNotIn('"/.agent-work-ledger', content,
                        "TS template has hardcoded '/.agent-work-ledger' concatenation")


class TestHookPayloadDirectory(unittest.TestCase):
    """Test 2: CLI hook uses payload directory for DB path."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.proj = Path(self.tmp.name) / "proj"
        self.proj.mkdir()
        self.cwd = Path(self.tmp.name) / "cwd"
        self.cwd.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_hook_uses_payload_directory(self):
        payload = {
            "event": "chat.message",
            "directory": str(self.proj),
            "sessionID": "s1",
            "prompt": "hello capture"
        }
        
        original_cwd = os.getcwd()
        orig_env_db = os.environ.pop("AGENT_WORK_LEDGER_DB", None)
        orig_env_ledger_db = os.environ.pop("LEDGER_DB", None)
        
        try:
            os.chdir(self.cwd)
            
            with patch("sys.stdin") as mock_stdin:
                mock_stdin.read.return_value = json.dumps(payload)
                
                result = main(["hook", "--format", "opencode"])
                
                self.assertEqual(result, 0, f"Hook returned {result}")
            
            proj_db = self.proj / ".agent-work-ledger" / "ledger.db"
            self.assertTrue(proj_db.exists(),
                          f"DB not created at {proj_db}")
            
            conn = sqlite3.connect(str(proj_db))
            cursor = conn.execute(
                "SELECT text FROM events WHERE event_type='user_prompt'")
            events = cursor.fetchall()
            conn.close()
            
            found = any("hello capture" in event[0] for event in events)
            self.assertTrue(found, "Event 'hello capture' not found in proj DB")
            
            cwd_db = self.cwd / ".agent-work-ledger" / "ledger.db"
            if cwd_db.exists():
                conn = sqlite3.connect(str(cwd_db))
                cursor = conn.execute(
                    "SELECT text FROM events WHERE event_type='user_prompt'")
                events = cursor.fetchall()
                conn.close()
                
                found_in_cwd = any("hello capture" in event[0]
                                  for event in events)
                self.assertFalse(found_in_cwd,
                               "Event found in cwd DB (should be in proj DB)")
        finally:
            os.chdir(original_cwd)
            if orig_env_db is not None:
                os.environ["AGENT_WORK_LEDGER_DB"] = orig_env_db
            if orig_env_ledger_db is not None:
                os.environ["LEDGER_DB"] = orig_env_ledger_db


class TestPrecedenceEnvWins(unittest.TestCase):
    """Test 3: Environment variable takes precedence over payload directory."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.proj = Path(self.tmp.name) / "proj"
        self.proj.mkdir()
        self.explicit_db = Path(self.tmp.name) / "explicit.db"

    def tearDown(self):
        self.tmp.cleanup()

    def test_env_wins_over_payload(self):
        payload = {
            "event": "chat.message",
            "directory": str(self.proj),
            "sessionID": "s1",
            "prompt": "env wins test"
        }
        
        env_patch = {"AGENT_WORK_LEDGER_DB": str(self.explicit_db)}
        
        try:
            with patch.dict(os.environ, env_patch, clear=False):
                with patch("sys.stdin") as mock_stdin:
                    mock_stdin.read.return_value = json.dumps(payload)
                    
                    result = main(["hook", "--format", "opencode"])
                    
                    self.assertEqual(result, 0, f"Hook returned {result}")
            
            self.assertTrue(self.explicit_db.exists(),
                          f"Explicit DB not created at {self.explicit_db}")
            
            conn = sqlite3.connect(str(self.explicit_db))
            cursor = conn.execute(
                "SELECT text FROM events WHERE event_type='user_prompt'")
            events = cursor.fetchall()
            conn.close()
            
            found = any("env wins test" in event[0] for event in events)
            self.assertTrue(found, "Event not found in explicit DB")
            
            proj_db = self.proj / ".agent-work-ledger" / "ledger.db"
            if proj_db.exists():
                conn = sqlite3.connect(str(proj_db))
                cursor = conn.execute(
                    "SELECT text FROM events WHERE event_type='user_prompt'")
                events = cursor.fetchall()
                conn.close()
                
                found_in_proj = any("env wins test" in event[0]
                                   for event in events)
                self.assertFalse(found_in_proj,
                               "Event found in proj DB (should be in explicit DB)")
        finally:
            pass


class TestNonexistentPayloadDirectory(unittest.TestCase):
    """Test 4: Nonexistent payload directory falls back gracefully."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.nonexistent = Path(self.tmp.name) / "does_not_exist"

    def tearDown(self):
        self.tmp.cleanup()

    def test_nonexistent_dir_no_crash(self):
        payload = {
            "event": "chat.message",
            "directory": str(self.nonexistent),
            "sessionID": "s1",
            "prompt": "nonexistent dir"
        }
        
        orig_env_db = os.environ.pop("AGENT_WORK_LEDGER_DB", None)
        orig_env_ledger_db = os.environ.pop("LEDGER_DB", None)
        
        try:
            with patch("sys.stdin") as mock_stdin:
                mock_stdin.read.return_value = json.dumps(payload)
                
                result = main(["hook", "--format", "opencode"])
                
                self.assertEqual(result, 0,
                               f"Hook crashed or returned {result}")
            
            self.assertFalse(self.nonexistent.exists(),
                           "Nonexistent directory was created")
            
            nonexistent_db = self.nonexistent / ".agent-work-ledger" / "ledger.db"
            self.assertFalse(nonexistent_db.exists(),
                           "DB created at nonexistent path")
        finally:
            if orig_env_db is not None:
                os.environ["AGENT_WORK_LEDGER_DB"] = orig_env_db
            if orig_env_ledger_db is not None:
                os.environ["LEDGER_DB"] = orig_env_ledger_db


class TestSetupProjectOpencode(unittest.TestCase):
    """Test 5: Setup project for opencode creates correct config."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.proj = Path(self.tmp.name) / "proj"
        self.proj.mkdir()
        from agent_work_ledger.core import Ledger
        self.ledger = Ledger(str(self.proj / "ledger.db"))

    def tearDown(self):
        self.ledger.close()
        self.tmp.cleanup()

    def test_setup_creates_correct_opencode_config(self):
        setup_project(self.ledger, "opencode", project=str(self.proj))
        
        opencode_json = self.proj / "opencode.json"
        self.assertTrue(opencode_json.exists(),
                       "opencode.json not created")
        
        config = json.loads(opencode_json.read_text(encoding="utf-8"))
        
        self.assertIn("mcp", config)
        self.assertIn("agent-work-ledger", config["mcp"])
        
        mcp_config = config["mcp"]["agent-work-ledger"]
        self.assertIn("environment", mcp_config)
        self.assertIn("AGENT_WORK_LEDGER_DB", mcp_config["environment"])
        
        expected_db = str(self.proj.resolve() / ".agent-work-ledger" / "ledger.db")
        actual_db = mcp_config["environment"]["AGENT_WORK_LEDGER_DB"]
        self.assertEqual(actual_db, expected_db,
                        f"Expected DB path {expected_db}, got {actual_db}")
        
        plugin_path = self.proj / ".opencode" / "plugins" / "agent-work-ledger.js"
        self.assertTrue(plugin_path.exists(),
                       "Plugin file not created")
        
        plugin_content = plugin_path.read_text(encoding="utf-8")
        self.assertIn("AGENT_WORK_LEDGER_DB", plugin_content,
                     "Plugin missing 'AGENT_WORK_LEDGER_DB'")
        self.assertNotIn("__LEDGER_BIN__", plugin_content,
                        "Plugin still has __LEDGER_BIN__ placeholder")


class TestNestedPayloadDirectory(unittest.TestCase):
    """Test 6: Nested payload directory walks up to find ancestor DB."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.proj = Path(self.tmp.name) / "proj"
        self.proj.mkdir()
        self.proj_ledger = self.proj / ".agent-work-ledger"
        self.proj_ledger.mkdir()
        self.cwd = Path(self.tmp.name) / "cwd"
        self.cwd.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_nested_dir_uses_ancestor_db(self):
        deep = self.proj / "sub" / "deep"
        deep.mkdir(parents=True)
        
        payload = {
            "event": "chat.message",
            "directory": str(deep),
            "sessionID": "s1",
            "prompt": "nested directory test"
        }
        
        original_cwd = os.getcwd()
        orig_env_db = os.environ.pop("AGENT_WORK_LEDGER_DB", None)
        orig_env_ledger_db = os.environ.pop("LEDGER_DB", None)
        
        try:
            os.chdir(self.cwd)
            
            with patch("sys.stdin") as mock_stdin:
                mock_stdin.read.return_value = json.dumps(payload)
                
                result = main(["hook", "--format", "opencode"])
                
                self.assertEqual(result, 0, f"Hook returned {result}")
            
            proj_db = self.proj / ".agent-work-ledger" / "ledger.db"
            self.assertTrue(proj_db.exists(),
                          f"DB not created at ancestor {proj_db}")
            
            conn = sqlite3.connect(str(proj_db))
            cursor = conn.execute(
                "SELECT text FROM events WHERE event_type='user_prompt'")
            events = cursor.fetchall()
            conn.close()
            
            found = any("nested directory test" in event[0] for event in events)
            self.assertTrue(found, "Event not found in ancestor proj DB")
            
            deep_db = deep / ".agent-work-ledger" / "ledger.db"
            self.assertFalse(deep_db.exists(),
                           "DB created at deep subdirectory (should use ancestor)")
            
            sub_db = self.proj / "sub" / ".agent-work-ledger" / "ledger.db"
            if sub_db.exists():
                conn = sqlite3.connect(str(sub_db))
                cursor = conn.execute(
                    "SELECT text FROM events WHERE event_type='user_prompt'")
                events = cursor.fetchall()
                conn.close()
                
                found_in_sub = any("nested directory test" in event[0]
                                  for event in events)
                self.assertFalse(found_in_sub,
                               "Event found in sub DB (should be in ancestor)")
        finally:
            os.chdir(original_cwd)
            if orig_env_db is not None:
                os.environ["AGENT_WORK_LEDGER_DB"] = orig_env_db
            if orig_env_ledger_db is not None:
                os.environ["LEDGER_DB"] = orig_env_ledger_db


if __name__ == "__main__":
    unittest.main()