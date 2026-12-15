"""Minimal .ledger.yaml reading (no YAML dependency).

Supports the documented subset: scalar lists (declared_paths, watch_paths,
matchers), experiment_matchers, and claim_tests blocks with scalar fields.
"""
from __future__ import annotations

import re
from pathlib import Path


def _scalar(value: str) -> str:
    return value.strip().strip("'\"")


def parse_ledger_yaml(text: str) -> dict:
    config: dict = {"declared_paths": [], "watch_paths": [], "matchers": [],
                    "claim_tests": [], "project": None}
    current_list: str | None = None
    current_claim: dict | None = None
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip() or line.strip().startswith("#"):
            continue
        top = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", line)
        if top and not line.startswith((" ", "\t")):
            key, value = top.group(1), top.group(2)
            current_claim = None
            if key in ("declared_paths", "watch_paths", "matchers",
                       "experiment_matchers"):
                current_list = "matchers" if key == "experiment_matchers" else key
                inline = value.strip()
                if inline.startswith("[") and inline.endswith("]"):
                    for part in inline[1:-1].split(","):
                        if part.strip():
                            config[current_list].append(_scalar(part))
            elif key == "claim_tests":
                current_list = "claim_tests"
            else:
                current_list = None
                if value:
                    config[key] = _scalar(value)
            continue
        if current_list == "claim_tests":
            item = re.match(r"^\s*-\s+([A-Za-z_][\w-]*):\s*(.+?)\s*$", line)
            field = re.match(r"^\s+([A-Za-z_][\w-]*):\s*(.+?)\s*$", line)
            if item:
                current_claim = {item.group(1): _scalar(item.group(2))}
                config["claim_tests"].append(current_claim)
                continue
            if field and current_claim is not None:
                current_claim[field.group(1)] = _scalar(field.group(2))
                continue
        item = re.match(r"^\s*-\s+(.+?)\s*$", line)
        if item and current_list in ("declared_paths", "watch_paths", "matchers"):
            value = _scalar(item.group(1))
            name = re.match(r"name:\s*(.+)$", value)
            config[current_list].append(_scalar(name.group(1)) if name else value)
            continue
        name = re.match(r"^\s*-?\s*name:\s*(.+?)\s*$", line)
        if name and current_list == "matchers":
            config["matchers"].append(_scalar(name.group(1)))
    for claim in config["claim_tests"]:
        matcher = claim.get("experiment_matcher")
        if matcher and matcher not in config["matchers"]:
            config["matchers"].append(matcher)
    return config


def check_config(config_path: str | Path, root: str | Path | None = None,
                 known_matchers: set[str] | None = None,
                 changed_files: list[str] | None = None) -> dict:
    path = Path(config_path)
    root = Path(root) if root else path.parent
    if not path.exists():
        return {"ok": False, "errors": [f"config not found: {path}"],
                "warnings": [], "suggestions": []}
    config = parse_ledger_yaml(path.read_text(encoding="utf-8"))
    errors, warnings, suggestions = [], [], []
    root_resolved = root.resolve()
    for key in ("declared_paths", "watch_paths"):
        for declared in config[key]:
            candidate = (root / declared)
            try:
                candidate.resolve().relative_to(root_resolved)
            except ValueError:
                errors.append(f"{key} path escapes project root: {declared}")
                continue
            if not candidate.exists():
                errors.append(f"{key} path does not exist: {declared}")
    if known_matchers is not None:
        for matcher in config["matchers"]:
            if matcher not in known_matchers:
                warnings.append(f"matcher never matched a known experiment: {matcher}")
    for claim in config["claim_tests"]:
        for required in ("id", "statement", "experiment_matcher"):
            if not claim.get(required):
                errors.append(f"claim_tests entry missing {required}: {claim}")
        matcher_type = claim.get("matcher_type")
        if matcher_type and matcher_type not in (
                "argv_contains", "argv_regex", "tool", "structured", "legacy"):
            errors.append(f"claim_tests entry invalid matcher_type: {claim}")
    if changed_files:
        declared = config["declared_paths"] + config["watch_paths"]
        for changed in changed_files:
            norm_changed = changed.replace("\\", "/")
            if declared and not any(
                    norm_changed == d.replace("\\", "/")
                    or norm_changed.startswith(
                        d.replace("\\", "/").rstrip("/") + "/")
                    for d in declared):
                warnings.append(f"changed file outside declared/watch paths: {changed}")
                suggestions.append(f"consider declaring {changed} or its directory")
    if not config["declared_paths"]:
        suggestions.append("declare relevant paths under declared_paths "
                           "to improve identity confidence")
    return {"ok": not errors, "errors": errors, "warnings": warnings,
            "suggestions": suggestions, "config": config}
