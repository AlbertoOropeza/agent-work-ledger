"""Command normalization and statement normalization.

Identity is computed from canonical argv segments, never from a raw shell
string alone. Unknown identity means unknown: it never implies new or old.
"""
from __future__ import annotations

import hashlib
import ntpath
import json
import os
import re
import shlex
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

NORMALIZER_VERSION = 3

LEDGER_CONTROL_VARS = {
    "LEDGER_OVERRIDE",
    "LEDGER_OVERRIDE_REASON",
    "LEDGER_EXPERIMENT_TOKEN",
    "LEDGER_TASK_ID",
}

_ENV_ASSIGN = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.S)
_UNKNOWN_MARKERS = ("$(", "`", "${")
_SHELL_KEYWORDS = {"for", "while", "until", "if", "case", "select", "function"}

# Tools whose flag order may be canonicalized. Unknown tools preserve order.
_KNOWN_TOOLS = {"pytest", "py.test", "python", "python3", "databricks", "az", "git", "bq"}
# Flags that take a separate value token, per tool (subset for Phase 1).
_VALUE_FLAGS = {
    "pytest": {"-k", "-m", "-p", "--tb", "--maxfail", "-o", "--override-ini", "-c", "--rootdir"},
    "python": {"-m", "-c", "-W", "-X"},
    "python3": {"-m", "-c", "-W", "-X"},
    "databricks": {"--json", "--profile", "-p", "--output", "-o"},
    "az": {"--factory-name", "--name", "--pipeline-name", "--resource-group", "-g",
           "--run-id", "--output", "-o", "--parameters"},
    "git": {"-C", "-c", "--git-dir", "--work-tree"},
    "bq": {"--project_id", "--location", "--format", "--job_id",
           "--destination_table", "--parameter", "--label", "--dataset_id",
           "--table_id", "--source_format", "--schema", "--time_partitioning_field"},
}
_ALIASES = {"py.test": "pytest"}


@dataclass
class NormalizedCommand:
    canonical_argv: list[str]
    identity_hash: str
    confidence: str  # exact | probable | unknown
    tool: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    segments: list[list[str]] = field(default_factory=list)
    reason: str | None = None
    file_hashes: dict[str, str] = field(default_factory=dict)

    def to_json(self) -> str:
        return json.dumps({
            "canonical_argv": self.canonical_argv,
            "segments": self.segments,
            "tool": self.tool,
            "confidence": self.confidence,
            "normalizer_version": NORMALIZER_VERSION,
            "reason": self.reason,
            "env": self.env,
            "files": self.file_hashes,
            "identity_hash": self.identity_hash,
        }, sort_keys=True)


def normalize_statement(statement: str) -> str:
    """Cosmetic reformatting must not create a new claim version."""
    text = unicodedata.normalize("NFC", statement or "")
    text = (text.replace("\u2018", "'").replace("\u2019", "'")
            .replace("\u201c", '"').replace("\u201d", '"'))
    text = re.sub(r"\s+", " ", text).strip()
    return text.casefold()


def statements_equivalent(a: str, b: str) -> bool:
    return normalize_statement(a) == normalize_statement(b)


def _split_compound(command: str) -> list[str]:
    parts, buf, quote = [], [], None
    i = 0
    while i < len(command):
        ch = command[i]
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in "'\"":
            quote = ch
            buf.append(ch)
            i += 1
            continue
        two = command[i:i + 2]
        if two in ("&&", "||"):
            parts.append("".join(buf)); buf = []; i += 2; continue
        if ch in ";|":
            parts.append("".join(buf)); buf = []; i += 1; continue
        buf.append(ch); i += 1
    parts.append("".join(buf))
    return [p.strip() for p in parts if p.strip()]


def _canonical_path(token: str, cwd: str,
                    platform_name: str | None = None) -> tuple[str, bool]:
    """Return (canonical, exists). Only path-looking tokens are rewritten."""
    if token.startswith("-") or "://" in token or "=" in token.split("/")[0]:
        return token, True
    looks_like_path = ("/" in token or "\\" in token or token in (".", "..")
                       or token.endswith((".py", ".yaml", ".yml", ".json", ".md", ".sql", ".txt")))
    if not looks_like_path:
        return token, True
    selector = ""
    base = token
    prefix = ""
    if base.startswith("@") and len(base) > 1:
        prefix, base = "@", base[1:]
    if "::" in token:
        base, _, sel = token.partition("::")
        selector = "::" + sel
    from .platform_support import is_windows
    if is_windows(platform_name):
        # Windows paths are case-insensitive and accept both separators;
        # canonicalize so C:\\Proj\\Test.py == c:/proj/test.py.
        joined = base if ntpath.isabs(base) else ntpath.join(cwd, base)
        path = ntpath.normpath(joined).replace("\\", "/").casefold()
        exists = os.path.exists(joined) if os.name == "nt" else True
        return prefix + path + selector, exists
    path = base if os.path.isabs(base) else os.path.join(cwd, base)
    path = os.path.normpath(path)
    exists = os.path.exists(path)
    if exists:
        path = os.path.realpath(path)
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    return prefix + path + selector, exists


def _canonical_json_token(token: str) -> str:
    """Canonicalize JSON object/array tokens (and flag=JSON) by key order.

    Only values that parse as a JSON object or array are rewritten; plain
    strings, numbers, and @file references are left untouched, so distinct
    payloads stay distinct.
    """
    prefix, value = "", token
    if "=" in token and not token.startswith(("{", "[", "'", '"')):
        head, _, tail = token.partition("=")
        # Windows/PowerShell quoting can leave the JSON wrapped in single
        # quotes (--parameters='{...}'); cmd.exe does not strip them.
        if tail[:1] in ("'", '"') and tail[-1:] == tail[:1]:
            tail = tail[1:-1]
        if tail.startswith(("{", "[")):
            prefix, value = head + "=", tail
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1]
    if value.startswith(("{", "[")):
        try:
            parsed = json.loads(value)
        except ValueError:
            return token
        if isinstance(parsed, (dict, list)):
            return prefix + json.dumps(parsed, sort_keys=True,
                                       separators=(",", ":"))
    return token


def _canonicalize_segment(tokens: list[str], cwd: str,
                          platform_name: str | None = None) -> tuple[list[str], str, str | None]:
    """Return (canonical argv, confidence, tool)."""
    if not tokens:
        return [], "unknown", None
    from .platform_support import executable_basename
    tool = executable_basename(tokens[0]).lower()
    tool = _ALIASES.get(tool, tool)
    rest = tokens[1:]
    # `python -m pytest ...` and `pytest ...` are the same experiment.
    module = (rest[1].replace("\\", "/").split("/")[-1].lower()
              .removesuffix(".exe")) if len(rest) >= 2 else ""
    if tool in ("python", "python3") and len(rest) >= 2 and rest[0] == "-m" \
            and module in ("pytest", "py.test"):
        tool, rest = "pytest", rest[2:]
    confidence = "exact"
    canonical_rest: list[str] = []
    for tok in rest:
        tok = _canonical_json_token(tok)
        canon, exists = _canonical_path(tok, cwd, platform_name)
        if not exists:
            confidence = "probable"
        canonical_rest.append(canon)
    if tool in _KNOWN_TOOLS:
        value_flags = _VALUE_FLAGS.get(tool, set())
        options: list[str] = []
        positionals: list[str] = []
        i = 0
        while i < len(canonical_rest):
            tok = canonical_rest[i]
            if tok.startswith("-") and tok != "-":
                if "=" in tok:
                    # --flag=value and --flag value are the same experiment.
                    head, _, tail = tok.partition("=")
                    if head in value_flags:
                        options.append(head + "\x00" + tail)
                    else:
                        options.append(tok)
                elif tok in value_flags and i + 1 < len(canonical_rest):
                    options.append(tok + "\x00" + canonical_rest[i + 1])
                    i += 1
                else:
                    options.append(tok)
            else:
                positionals.append(tok)
            i += 1
        options.sort()
        flat: list[str] = []
        for opt in options:
            flat.extend(opt.split("\x00"))
        return [tool] + flat + positionals, confidence, tool
    # Unknown tool: preserve order, at most probable.
    return [tool] + canonical_rest, "probable", tool


def normalize_command(command: str, cwd: str | None = None,
                      platform_name: str | None = None) -> NormalizedCommand:
    cwd = cwd or os.getcwd()
    raw = (command or "").strip() if isinstance(command, str) else ""
    if len(raw) > 20000:
        return NormalizedCommand([], _hash([raw[:20000]]), "unknown",
                                 reason="command too large to normalize deterministically")
    if not raw:
        return NormalizedCommand([], _hash([]), "unknown", reason="empty command")
    if any(marker in raw for marker in _UNKNOWN_MARKERS):
        return NormalizedCommand([], _hash([raw]), "unknown",
                                 reason="command substitution cannot be expanded deterministically")

    segments: list[list[str]] = []
    env: dict[str, str] = {}
    confidences: list[str] = []
    tool: str | None = None
    effective_cwd = cwd

    for part in _split_compound(raw):
        try:
            from .platform_support import is_windows, split_command
            tokens = (split_command(part, platform_name)
                      if is_windows(platform_name) else shlex.split(part))
        except ValueError:
            return NormalizedCommand([], _hash([raw]), "unknown", reason="shell parse failure")
        if not tokens:
            continue
        if tokens[0] in _SHELL_KEYWORDS:
            return NormalizedCommand([], _hash([raw]), "unknown",
                                     reason=f"shell construct '{tokens[0]}' cannot be expanded deterministically")
        # Unwrap bash -c / sh -c recursively (one level is enough for Phase 1,
        # loop guards depth).
        depth = 0
        while (len(tokens) >= 3 and tokens[0].replace("\\", "/")
               .split("/")[-1].lower().removesuffix(".exe")
               in ("bash", "sh", "zsh", "cmd", "powershell", "pwsh")
               and tokens[1].lower() in ("-c", "/c", "-command")
               and depth < 3):
            inner = normalize_command(tokens[2], effective_cwd, platform_name)
            if inner.confidence == "unknown":
                return inner
            segments.extend(inner.segments)
            confidences.append(inner.confidence)
            env.update(inner.env)
            tool = tool or inner.tool
            tokens = []
            depth += 1
            break
        if not tokens:
            continue
        # Leading env assignments.
        idx = 0
        while idx < len(tokens):
            m = _ENV_ASSIGN.match(tokens[idx])
            if not m:
                break
            name, value = m.group(1), m.group(2)
            if name not in LEDGER_CONTROL_VARS:
                # Secret values are hashed, never stored plaintext.
                env[name] = hashlib.sha256(value.encode()).hexdigest()[:16]
            idx += 1
        tokens = tokens[idx:]
        if not tokens:
            continue
        if tokens[0] == "cd" and len(tokens) == 2:
            target = tokens[1]
            effective_cwd = os.path.normpath(
                target if os.path.isabs(target) else os.path.join(effective_cwd, target))
            continue
        canon, conf, seg_tool = _canonicalize_segment(
            tokens, effective_cwd, platform_name)
        segments.append(canon)
        confidences.append(conf)
        tool = tool or seg_tool

    if not segments:
        return NormalizedCommand([], _hash([raw]), "unknown", env=env,
                                 reason="no executable segment")
    confidence = "probable" if "probable" in confidences else "exact"
    canonical = [tok for seg in segments for tok in seg]
    # Code identity: hash existing files named in argv plus declared_paths
    # from .ledger.yaml, so editing code makes a rerun a new experiment
    # instead of a false exact duplicate.
    file_hashes: dict[str, str] = {}
    candidates = []
    for tok in canonical:
        base = tok[1:] if tok.startswith("@") else tok
        base = base.split("::")[0]
        if os.path.isfile(base):
            candidates.append(base)
    config_path = os.path.join(cwd, ".ledger.yaml")
    if os.path.isfile(config_path):
        try:
            in_declared = False
            for line in Path(config_path).read_text(encoding="utf-8").splitlines():
                if line.startswith("declared_paths:"):
                    in_declared = True
                    continue
                if in_declared:
                    stripped = line.strip()
                    if stripped.startswith("- "):
                        candidates.append(os.path.join(cwd, stripped[2:].strip("'\"")))
                    elif stripped and not line.startswith((" ", "\t")):
                        in_declared = False
        except OSError:
            pass
    for path in sorted(set(candidates)):
        try:
            if os.path.isfile(path) and os.path.getsize(path) <= 1_000_000:
                file_hashes[os.path.realpath(path)] = hashlib.sha256(
                    Path(path).read_bytes()).hexdigest()[:16]
        except OSError:
            confidence = "probable"
    identity = {"segments": segments, "env": env, "files": file_hashes,
                "v": NORMALIZER_VERSION}
    return NormalizedCommand(
        canonical_argv=canonical,
        identity_hash=_hash(identity),
        confidence=confidence,
        tool=tool,
        env=env,
        segments=segments,
        file_hashes=file_hashes,
    )


def _hash(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()
