# Release checklist

For the maintainer cutting a release. Zero-spend by default: nothing here
creates billable cloud resources, and no step publishes anywhere without an
explicit decision recorded in the release notes.

## 1. Decide the version

- [ ] SemVer while `0.x`: minor = new CLI/config surface or any breaking
      change; patch = fixes only. Current cycle: **0.2.0** (lifecycle CLI +
      distribution overhaul).
- [ ] Unify every version string — they drift, check all of them:
  - [ ] `pyproject.toml` → `project.version`
  - [ ] `src/agent_work_ledger/__init__.py` → `__version__`
  - [ ] `agent-manifest.json` → `version`
  - [ ] Any version literal in docs/examples (`grep -RIn '0\.[0-9]\+\.[0-9]\+' README.md docs/ examples/`)
- [ ] `ledger --help` (and version reporting, once landed) shows the new
      version from a clean install.

## 2. Freeze the surface

- [ ] New/renamed commands and flags are final; generic "landing this
      cycle" wording in README / CHANGELOG / readiness is replaced with
      exact names, or the feature is explicitly deferred in the changelog.
- [ ] `agent-manifest.json` matches the CLI (`ledger --help` diff reviewed).
- [ ] `AGENTS.md`, README command mentions, and `docs/user-guide.md` match
      the manifest.
- [ ] Safe-profile default unchanged, or the change is headline release-note
      material with a migration note.

## 3. Verify (local gate)

```bash
bash scripts/verify.sh
bash scripts/e2e.sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

- [ ] All green; test count recorded in the release notes (never copied
      from an older scorecard).
- [ ] Fresh-clone smoke in a temp directory: bootstrap → `setup --dry-run`
      → `setup` → `doctor --json` → record an experiment → duplicate is
      blocked → `why-blocked` explains → `kill-switch on/off` → `resume`.
- [ ] Lifecycle drills from that same clean clone: uninstall leaves a clean
      tree (config restored from backups, no orphan hooks), backup →
      restore → integrity check round-trips, import/export round-trips.
- [ ] PowerShell checks run; result labeled real-Windows or
      pwsh-on-Linux/macOS, never just "Windows OK".
- [ ] No test, script, or example creates billable resources or needs
      credentials.

## 4. CI

- [ ] `.github/workflows/tests.yml` present upstream. (Known gap: the
      snapshot-push integration lacked workflow-file permission; the owner
      adds the file via GitHub web UI or a token with `workflow` scope.)
- [ ] Actions run observed green on Linux/macOS/Windows × Python 3.11–3.13
      for the release commit. Until then, release notes say "CI not yet
      observed green" and no CI badge is added anywhere.

## 5. Docs and honesty pass

- [ ] `CHANGELOG.md`: `[Unreleased]` becomes `[X.Y.Z] — YYYY-MM-DD`, compare
      links updated, breaking changes called out, validated-vs-simulated
      note refreshed.
- [ ] `docs/readiness.md`: every row re-graded against current evidence;
      scores moved only where evidence moved; blockers list pruned/added.
- [ ] README: 60-second start still works verbatim from a clean clone;
      comparison table still fair; FAQ still true; all relative links
      resolve (check with a link checker or by hand — no link to a file
      that does not exist in the tree).
- [ ] Issue/PR templates, `SECURITY.md`, `CONTRIBUTING.md` still point at
      the right URLs and channels.

## 6. Package

- [ ] `python3 -m pip install .` in a clean venv; `ledger doctor --json`
      from outside the repo.
- [ ] Build artifacts if distributing: `python3 -m build` (sdist + wheel);
      inspect contents — no `.agent-work-ledger/`, no local DBs, no secrets,
      no test fixtures with real data.
- [ ] `pyproject.toml` metadata current: description, keywords, classifiers,
      project URLs, license, Python floor.
- [ ] PyPI publication is a separate explicit decision (name availability,
      trusted publishing, 2FA) — not a default step of cutting a tag.

## 7. Tag and publish

- [ ] Commit release prep; working tree clean; no unrelated changes.
- [ ] Annotated tag `vX.Y.Z` on the verified commit.
- [ ] Push branch + tag only on explicit maintainer instruction.
- [ ] GitHub Release from the tag: changelog section as notes, evidence
      grade summary (what is validated / simulated / unvalidated), upgrade
      and uninstall instructions, known blockers linked to
      `docs/readiness.md`.
- [ ] Post-release: open the next `[Unreleased]` changelog section; file
      issues for every blocker that remains; update readiness "last
      assessed" date.

## Rollback

- [ ] Previous tag remains installable; release notes state how to downgrade
      (`pip install` the old tag / checkout) and whether the DB schema
      changed. If schema changed, the backup taken in step 3's drill is the
      documented restore path — say so in the notes before users upgrade.
