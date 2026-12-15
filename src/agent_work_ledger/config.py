"""Minimal .ledger.yaml reading for Phase 1 (no YAML dependency).

Supports the subset used in examples/.ledger.yaml: top-level lists of scalars
(declared_paths, watch_paths) and experiment matcher names.
"""
from __future__ import annotations

import re
from pathlib import Path


def parse_ledger_yaml(text: str) -> dict:
    config: dict = {"declared_paths": [], "watch_paths": [], "matchers": []}
    current_list: str | None = None
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip() or line.strip().startswith("#"):
            continue
        top = re.match(r"^([A-Za-z_][\w-]*):\s*$", line)
        if top:
            key = top.group(1)
            current_list = key if key in ("declared_paths", "watch_paths") else None
            continue
        item = re.match(r"^\s*-\s+(.+?)\s*$", line)
        if item and current_list:
            config[current_list].append(item.group(1).strip("'\""))
            continue
        name = re.match(r"^\s*-?\s*name:\s*(.+?)\s*$", line)
        if name:
            config["matchers"].append(name.group(1).strip("'\""))
    return config


def check_config(config_path: str | Path, root: str | Path | None = None,
                 known_matchers: set[str] | None = None) -> dict:
    path = Path(config_path)
    root = Path(root) if root else path.parent
    if not path.exists():
        return {"ok": False, "errors": [f"config not found: {path}"],
                "warnings": [], "suggestions": []}
    config = parse_ledger_yaml(path.read_text(encoding="utf-8"))
    errors, warnings, suggestions = [], [], []
    for key in ("declared_paths", "watch_paths"):
        for declared in config[key]:
            if not (root / declared).exists():
                errors.append(f"{key} path does not exist: {declared}")
    if known_matchers is not None:
        for matcher in config["matchers"]:
            if matcher not in known_matchers:
                warnings.append(f"matcher never matched a known experiment: {matcher}")
    if not config["declared_paths"]:
        suggestions.append("declare relevant paths under declared_paths "
                           "to improve identity confidence")
    return {"ok": not errors, "errors": errors, "warnings": warnings,
            "suggestions": suggestions, "config": config}
