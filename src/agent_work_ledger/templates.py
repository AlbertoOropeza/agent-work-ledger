"""Project profile templates for ``.ledger.yaml``.

A profile only changes the generated configuration template: which
directories are declared (experiment identity), which files are watched,
and which starter ``claim_tests`` are suggested.  Declared/watch paths are
emitted only when they already exist in the project, so a generated file
passes ``ledger check-config`` immediately instead of pointing at paths
the project does not have.  Starter claims are proposals to edit or
delete; nothing here confirms anything.
"""
from __future__ import annotations

from pathlib import Path

PROFILES = ("generic", "python", "databricks", "adf", "bigquery")

# Preferred declared directories per profile, in priority order.  Only
# directories that exist are emitted.
_PROFILE_DIRS: dict[str, tuple[str, ...]] = {
    "generic": ("src", "app", "lib", "tests", "test", "scripts", "docs"),
    "python": ("src", "tests", "test", "app", "scripts"),
    "databricks": ("src", "notebooks", "pipelines", "databricks", "jobs",
                   "tests", "sql", "scripts"),
    "adf": ("adf", "pipelines", "datafactory", "arm", "bicep", "src",
            "tests", "scripts"),
    "bigquery": ("sql", "queries", "models", "src", "tests", "scripts",
                 "dbt"),
}

_PROFILE_WATCH: dict[str, tuple[str, ...]] = {
    "generic": ("pyproject.toml", "package.json", "Makefile"),
    "python": ("pyproject.toml", "requirements.txt", "setup.cfg",
               "pytest.ini", "tox.ini"),
    "databricks": ("databricks.yml", "pyproject.toml", "requirements.txt"),
    "adf": ("azure-pipelines.yml", "pyproject.toml"),
    "bigquery": ("dbt_project.yml", "pyproject.toml", "requirements.txt"),
}

# Starter claim_tests: (id, statement, experiment_matcher, scope).
# Matchers use the documented ``tool:`` form so a plain token never
# substring-matches an unrelated command.
_PROFILE_CLAIMS: dict[str, tuple[tuple[str, str, str, str], ...]] = {
    "generic": (
        ("tests-pass", "The project test suite passes.", "tool:pytest",
         "unit"),
    ),
    "python": (
        ("unit-tests-pass", "The Python unit test suite passes.",
         "tool:pytest", "unit"),
    ),
    "databricks": (
        ("unit-tests-pass", "The Python unit test suite passes.",
         "tool:pytest", "unit"),
        ("databricks-job-succeeds",
         "The Databricks job run succeeds end to end "
         "(unvalidated profile; verify in the workspace).",
         "tool:databricks", "integration"),
    ),
    "adf": (
        ("unit-tests-pass", "The Python unit test suite passes.",
         "tool:pytest", "unit"),
        ("adf-pipeline-succeeds",
         "The ADF pipeline run succeeds end to end "
         "(unvalidated profile; verify in Azure).",
         "argv_contains:datafactory", "integration"),
    ),
    "bigquery": (
        ("unit-tests-pass", "The Python unit test suite passes.",
         "tool:pytest", "unit"),
        ("bigquery-query-succeeds",
         "The BigQuery query job completes successfully "
         "(unvalidated profile; verify in GCP).",
         "tool:bq", "integration"),
    ),
}

_PROFILE_NOTES = {
    "generic": "Generic profile: declared paths cover the usual source "
               "and test directories.",
    "python": "Python profile: pytest is the starter claim test.",
    "databricks": "Databricks profile (MiniLake-emulator-validated, "
                  "cloud-unvalidated). Remote submit is never completion; "
                  "only a terminal run state completes an experiment.",
    "adf": "ADF profile (simulated only; cloudemu validates factory CRUD, "
           "not pipeline runs). Remote submit is never completion.",
    "bigquery": "BigQuery profile (goccy-emulator-validated, "
                "real-GCP-unvalidated). A submitted job is not a "
                "completed experiment.",
}


def validate_profile(profile: str | None) -> str:
    name = (profile or "generic").strip().lower()
    if name not in PROFILES:
        raise ValueError(
            f"unknown profile {profile!r}; use one of {', '.join(PROFILES)} "
            f"(hint: ledger setup --profile python)")
    return name


def scan_profile_paths(profile: str, project: str | Path
                       ) -> tuple[list[str], list[str]]:
    """Existing declared/watch paths for *profile* under *project*."""
    profile = validate_profile(profile)
    root = Path(project)
    declared = [d for d in _PROFILE_DIRS[profile] if (root / d).is_dir()]
    if not declared and root.is_dir():
        declared = [p.name for p in sorted(root.iterdir())
                    if p.is_dir() and not p.name.startswith(".")
                    and p.name not in ("node_modules", "__pycache__",
                                       ".venv")][:5]
    watch = [f for f in _PROFILE_WATCH[profile] if (root / f).is_file()]
    return declared, watch


def profile_claim_tests(profile: str) -> list[dict]:
    profile = validate_profile(profile)
    return [{"id": cid, "statement": statement,
             "experiment_matcher": matcher, "confirmation_scope": scope,
             "relationship": "refutes_if_fails", "required_scope": scope}
            for cid, statement, matcher, scope in _PROFILE_CLAIMS[profile]]


def render_ledger_yaml(profile: str = "generic",
                       project: str | Path = ".") -> str:
    """Render a ``.ledger.yaml`` for *profile* tailored to *project*."""
    profile = validate_profile(profile)
    declared, watch = scan_profile_paths(profile, project)
    lines = [
        f"# Generated by `ledger setup --profile {profile}`. Edit freely.",
        "# declared_paths drive experiment identity: changing code under a",
        "# declared path makes a rerun a new experiment instead of a",
        "# blocked exact duplicate.",
        f"# {_PROFILE_NOTES[profile]}",
        f"profile: {profile}",
        "declared_paths:",
    ]
    lines += [f"  - {d}" for d in declared] or ["  - ."]
    if watch:
        lines.append("watch_paths:")
        lines += [f"  - {w}" for w in watch]
    lines += [
        "",
        "# Starter claim tests (proposals). Sync with `ledger sync-config`; "
        "delete or",
        "# edit any that do not describe this project. A claim is only as "
        "strong as",
        "# its confirmation_scope; scope none is never evidence.",
        "claim_tests:",
    ]
    for claim in profile_claim_tests(profile):
        lines += [
            f"  - id: {claim['id']}",
            f"    statement: \"{claim['statement']}\"",
            f"    confirmation_scope: {claim['confirmation_scope']}",
            "    staleness_policy: identity_tracked",
            f"    experiment_matcher: {claim['experiment_matcher']}",
            f"    relationship: {claim['relationship']}",
            f"    required_scope: {claim['required_scope']}",
        ]
    lines.append("")
    return "\n".join(lines)
