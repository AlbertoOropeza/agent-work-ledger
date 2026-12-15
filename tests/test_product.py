"""Product UX: version, setup profiles, uninstall, doctor --fix,
import/export, completions, human-readable defaults."""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_work_ledger.cli import build_parser, main
from agent_work_ledger.completions import completion_script
from agent_work_ledger.config import check_config, parse_ledger_yaml
from agent_work_ledger.core import Ledger
from agent_work_ledger.product import (doctor_fix, setup_with_profile,
                                       uninstall_agent)
from agent_work_ledger.templates import PROFILES, render_ledger_yaml
from agent_work_ledger.transfer import export_ledger, import_items


def run_cli(argv, cwd):
    out, err = io.StringIO(), io.StringIO()
    old = os.getcwd()
    os.chdir(cwd)
    try:
        with redirect_stdout(out), redirect_stderr(err):
            code = main(argv)
    finally:
        os.chdir(old)
    return code, out.getvalue(), err.getvalue()


class ProductTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.project = self.root / "proj"
        (self.project / "src").mkdir(parents=True)
        (self.project / "tests").mkdir()
        (self.project / "pyproject.toml").write_text("[project]\nname='p'\n")
        self.db = self.root / "ledger.db"
        self.ledger = Ledger(self.db)

    def tearDown(self):
        self.ledger.close()
        self.tmp.cleanup()

    # ---------------------------------------------------------- version
    def test_version_command_and_flag(self):
        code, out, _ = run_cli(["version"], self.project)
        self.assertEqual(code, 0)
        self.assertIn("agent-work-ledger", out)
        code, out, _ = run_cli(["version", "--json"], self.project)
        self.assertEqual(json.loads(out)["name"], "agent-work-ledger")
        with self.assertRaises(SystemExit) as ctx:
            with redirect_stdout(io.StringIO()) as buf:
                main(["--version"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn("agent-work-ledger", buf.getvalue())
        # version/completion/uninstall must not create a database
        self.assertFalse((self.project / ".agent-work-ledger").exists())

    # ------------------------------------------------------------ setup
    def test_all_profiles_render_valid_config(self):
        for profile in PROFILES:
            text = render_ledger_yaml(profile, self.project)
            config = parse_ledger_yaml(text)
            self.assertEqual(config["profile"], profile)
            self.assertTrue(config["claim_tests"], profile)
            for claim in config["claim_tests"]:
                self.assertTrue(claim["id"] and claim["statement"]
                                and claim["experiment_matcher"])
            path = self.project / ".ledger.yaml"
            path.write_text(text)
            self.assertTrue(check_config(path)["ok"], profile)
            path.unlink()

    def test_setup_profile_dry_run_writes_nothing(self):
        result = setup_with_profile(self.ledger, "claude", self.project,
                                    profile="python", dry_run=True)
        self.assertTrue(result["dry_run"])
        self.assertFalse((self.project / ".ledger.yaml").exists())
        self.assertFalse((self.project / ".claude").exists())
        self.assertEqual(self.ledger.list_tasks(), [])

    def test_setup_profile_idempotent_and_keeps_existing(self):
        result = setup_with_profile(self.ledger, "claude", self.project,
                                    profile="python")
        self.assertTrue(result["profile_applied"])
        yaml_text = (self.project / ".ledger.yaml").read_text()
        self.assertIn("profile: python", yaml_text)
        self.assertIn("tool:pytest", yaml_text)
        again = setup_with_profile(self.ledger, "claude", self.project,
                                   profile="databricks")
        self.assertEqual(result["task_id"], again["task_id"])
        self.assertFalse(again["profile_applied"])
        self.assertEqual((self.project / ".ledger.yaml").read_text(),
                         yaml_text)  # existing config never clobbered
        forced = setup_with_profile(self.ledger, "claude", self.project,
                                    profile="databricks",
                                    force_profile=True)
        self.assertTrue(forced["profile_applied"])
        self.assertIn("profile: databricks",
                      (self.project / ".ledger.yaml").read_text())
        self.assertTrue(forced["backups"])

    # -------------------------------------------------------- uninstall
    def test_uninstall_removes_only_ledger_entries_with_backup(self):
        settings = self.project / ".claude" / "settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({
            "model": "keep-me",
            "hooks": {"PreToolUse": [
                {"matcher": "Bash", "hooks": [
                    {"type": "command", "command": "ledger hook"},
                    {"type": "command", "command": "my-own-hook"}]}]}}))
        (self.project / ".mcp.json").write_text(json.dumps({"mcpServers": {
            "agent-work-ledger": {"command": "ledger", "args": ["mcp"]},
            "other": {"command": "other-server", "args": []}}}))
        dry = uninstall_agent("claude", self.project, dry_run=True)
        self.assertEqual(dry["changed"], 2)
        self.assertIn("ledger hook", settings.read_text())
        result = uninstall_agent("claude", self.project)
        self.assertEqual(result["changed"], 2)
        self.assertEqual(len(result["backups"]), 2)
        merged = json.loads(settings.read_text())
        self.assertEqual(merged["model"], "keep-me")
        commands = [h["command"] for e in merged["hooks"]["PreToolUse"]
                    for h in e["hooks"]]
        self.assertEqual(commands, ["my-own-hook"])
        mcp = json.loads((self.project / ".mcp.json").read_text())
        self.assertEqual(list(mcp["mcpServers"]), ["other"])
        # Idempotent: second run changes nothing, makes no new backup.
        again = uninstall_agent("claude", self.project)
        self.assertEqual(again["changed"], 0)
        self.assertEqual(again["backups"], [])

    def test_uninstall_cline_and_opencode(self):
        setup_with_profile(self.ledger, "cline", self.project)
        setup_with_profile(self.ledger, "opencode", self.project)
        result = uninstall_agent("cline", self.project)
        self.assertGreater(result["changed"], 0)
        self.assertFalse(
            (self.project / ".clinerules" / "hooks" / "PreToolUse").exists())
        self.assertNotIn("agent-work-ledger",
                         (self.project / "cline_mcp_settings.json").read_text())
        result = uninstall_agent("opencode", self.project)
        self.assertGreater(result["changed"], 0)
        self.assertFalse((self.project / ".opencode" / "plugins"
                          / "agent-work-ledger.js").exists())
        # Database and config survive uninstall.
        self.assertTrue((self.project / ".ledger.yaml").exists())

    # ------------------------------------------------------- doctor fix
    def test_doctor_fix_creates_config_and_declared_dirs(self):
        fixes = doctor_fix(self.ledger, self.project / ".ledger.yaml",
                           profile="python", dry_run=True,
                           db_existed=False, db_path=self.db)
        self.assertTrue(any(f["action"] == "would_create" for f in fixes))
        self.assertFalse((self.project / ".ledger.yaml").exists())
        fixes = doctor_fix(self.ledger, self.project / ".ledger.yaml",
                           profile="python", db_existed=False,
                           db_path=self.db)
        self.assertTrue((self.project / ".ledger.yaml").exists())
        # Missing declared dir is repaired; user config is not rewritten.
        (self.project / ".ledger.yaml").write_text(
            "declared_paths:\n  - src\n  - missing_pkg\n")
        before = (self.project / ".ledger.yaml").read_text()
        doctor_fix(self.ledger, self.project / ".ledger.yaml")
        self.assertTrue((self.project / "missing_pkg").is_dir())
        self.assertEqual((self.project / ".ledger.yaml").read_text(), before)

    # ------------------------------------------------------------ import
    def test_import_json_nested_dedupe_and_provenance(self):
        state = self.project / "state.json"
        state.write_text(json.dumps({
            "task": {"title": "Migrate pipelines",
                     "objective": "SSIS to Databricks",
                     "next_action": "Profile source tables"},
            "work": {
                "decisions": [{"statement": "Use Delta merge",
                               "reason": "idempotent"}],
                "rejected_approaches": ["Full reload nightly"],
                "next_steps": ["Backfill January"],
                "tasks": [{"title": "Reconciliation check"}]},
            "meta": {"session_id": "abc", "tokens": 123}}))
        task = self.ledger.create_task("main", repo_path=str(self.project))
        dry = import_items(self.ledger, "json", state, task_id=task,
                           dry_run=True)
        self.assertEqual(dry["found"], 6)
        self.assertEqual(self.ledger.list_claims(task_id=task), [])
        result = import_items(self.ledger, "json", state, task_id=task)
        self.assertEqual(result["imported"], 6)
        claims = self.ledger.list_claims(task_id=task)
        self.assertEqual(len(claims), 2)
        for claim in claims:
            self.assertEqual(claim["status"], "proposed")
            self.assertEqual(claim["confirmation_scope"], "none")
            self.assertEqual(claim["evidence_level"], "model_assertion")
            self.assertEqual(claim["origin_type"], "import")
            self.assertIn("import", claim["evidence_identity_json"])
        self.assertEqual(self.ledger.get_task(task)["next_action"],
                         "Profile source tables")
        titles = [t["title"] for t in self.ledger.list_tasks()]
        self.assertIn("Migrate pipelines", titles)
        again = import_items(self.ledger, "json", state, task_id=task)
        self.assertEqual(again["imported"], 0)
        self.assertEqual(again["skipped_duplicates"], 6)

    def test_import_markdown_and_memory_bank(self):
        (self.project / "CLAUDE.md").write_text(
            "# Project\n\n- Run tests before committing\n"
            "- Decision: use Delta merge\n\n## Rejected approaches\n"
            "- Full reload\n\n## Next steps\n- [ ] Backfill January\n"
            "- [x] Profile tables\n")
        task = self.ledger.create_task("main", repo_path=str(self.project))
        result = import_items(self.ledger, "markdown", self.project,
                              task_id=task)
        kinds = [i["kind"] for i in result["items"]]
        self.assertEqual(kinds.count("decision"), 1)
        self.assertEqual(kinds.count("rejected"), 1)
        self.assertIn("next", kinds)
        statements = [c["statement"]
                      for c in self.ledger.list_claims(task_id=task)]
        self.assertFalse(any("Run tests" in s for s in statements))

        bank = self.project / "memory-bank"
        bank.mkdir()
        (bank / "activeContext.md").write_text(
            "# Active\n\n## Next steps\n- Ship the loader\n")
        (bank / "progress.md").write_text(
            "# Progress\n\n## Decisions\n- Bronze stays raw\n")
        result = import_items(self.ledger, "memory-bank", self.project,
                              task_id=task)
        texts = [i["text"] for i in result["items"]]
        self.assertIn("Ship the loader", texts)
        self.assertIn("Bronze stays raw", texts)

    def test_import_git_bootstrap(self):
        repo = self.root / "repo"
        repo.mkdir()
        env = {**os.environ, "GIT_AUTHOR_NAME": "t",
               "GIT_AUTHOR_EMAIL": "t@example.com",
               "GIT_COMMITTER_NAME": "t",
               "GIT_COMMITTER_EMAIL": "t@example.com"}
        subprocess.run(["git", "init", "-q", str(repo)], check=True, env=env)
        (repo / "a.txt").write_text("x\n")
        subprocess.run(["git", "-C", str(repo), "add", "."], check=True,
                       env=env)
        subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m",
                        "Add loader", "-m",
                        "Decision: use Delta merge\nNext: backfill"],
                       check=True, env=env)
        task = self.ledger.create_task("main", repo_path=str(repo))
        result = import_items(self.ledger, "git", repo, task_id=task)
        kinds = [i["kind"] for i in result["items"]]
        self.assertIn("note", kinds)      # commit provenance event
        self.assertIn("decision", kinds)
        self.assertIn("next", kinds)
        again = import_items(self.ledger, "git", repo, task_id=task)
        self.assertEqual(again["imported"], 0)
        with self.assertRaises(ValueError):
            import_items(self.ledger, "git", self.project, task_id=task)

    def test_import_missing_path_is_actionable(self):
        with self.assertRaises(ValueError) as ctx:
            import_items(self.ledger, "json", self.root / "nope.json")
        self.assertIn("hint:", str(ctx.exception))

    # ------------------------------------------------------------ export
    def test_export_markdown_json_redacted_and_no_overwrite(self):
        task = self.ledger.create_task("main", repo_path=str(self.project))
        secret = "token=supersecretvalue123"
        self.ledger.create_claim(f"Use merge {secret}", task_id=task)
        self.ledger.add_event("note", f"ran with {secret}", task_id=task)
        text, summary = export_ledger(self.ledger, "markdown")
        self.assertIn("Use merge", text)
        self.assertNotIn("supersecretvalue123", text)
        self.assertEqual(summary["counts"]["claims"], 1)
        text, _ = export_ledger(self.ledger, "json")
        data = json.loads(text)
        self.assertEqual(data["format"], "agent-work-ledger-export")
        self.assertNotIn("supersecretvalue123", text)
        out = self.root / "export.md"
        export_ledger(self.ledger, "markdown", output=out)
        with self.assertRaises(ValueError):
            export_ledger(self.ledger, "markdown", output=out)
        export_ledger(self.ledger, "markdown", output=out, force=True)

    # ------------------------------------------------------- completions
    def test_completion_scripts_cover_commands(self):
        parser = build_parser()
        for shell in ("bash", "zsh", "powershell"):
            script = completion_script(shell, parser)
            for command in ("setup", "uninstall", "import", "export",
                            "doctor", "version", "completion"):
                self.assertIn(command, script, shell)
            self.assertIn("--profile", script, shell)
        with self.assertRaises(ValueError):
            completion_script("fish", parser)

    # --------------------------------------------------- human vs --json
    def test_human_default_and_json_preserved(self):
        code, out, _ = run_cli(
            ["--db", str(self.db), "setup", "--agent", "claude",
             "--profile", "python", "--project", str(self.project)],
            self.project)
        self.assertEqual(code, 0)
        self.assertIn("setup complete", out)
        for argv, needle in (
                (["status"], "Agent Work Ledger status"),
                (["doctor"], "Agent Work Ledger doctor"),
                (["why-blocked", "pytest -q"], "Decision:"),
                (["pilot-report"], "Pilot report")):
            code, out, _ = run_cli(["--db", str(self.db), *argv],
                                   self.project)
            self.assertEqual(code, 0, argv)
            self.assertIn(needle, out, argv)
            code, out, _ = run_cli(["--db", str(self.db), *argv, "--json"],
                                   self.project)
            self.assertEqual(code, 0, argv)
            json.loads(out)  # --json stays machine-readable
        # Global --json before the subcommand also works.
        code, out, _ = run_cli(["--db", str(self.db), "--json", "status"],
                               self.project)
        self.assertIn("counts", json.loads(out))

    def test_doctor_fix_cli_and_error_hints(self):
        fresh = self.root / "fresh"
        fresh.mkdir()
        code, out, _ = run_cli(
            ["doctor", "--fix", "--dry-run", "--json"], fresh)
        self.assertEqual(code, 0)
        self.assertFalse((fresh / ".ledger.yaml").exists())
        self.assertFalse((fresh / ".agent-work-ledger").exists())
        code, out, _ = run_cli(["doctor", "--fix"], fresh)
        self.assertEqual(code, 0)
        self.assertTrue((fresh / ".ledger.yaml").exists())
        self.assertIn("fix:", out)
        code, out, err = run_cli(
            ["--db", str(self.db), "request-confirmation", "claim_nope"],
            self.project)
        self.assertEqual(code, 1)
        self.assertIn("hint:", err)


if __name__ == "__main__":
    unittest.main()
