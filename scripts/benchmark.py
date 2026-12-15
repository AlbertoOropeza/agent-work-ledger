#!/usr/bin/env python3
"""Deterministic, zero-spend benchmarks for agent-work-ledger.

Three measurements, all against throwaway SQLite DBs in a temp dir:

1. Resume quality: a fixed simulated 5-day task. Reports resume-pack size
   (chars and approx tokens at chars/4), the size of naively re-reading the
   full recorded history, the compression ratio, and whether the pack still
   contains the objective, primary next action, a rejected approach, and a
   blocker.
2. Guard precision/recall: a fixed corpus of (prior experiment, candidate
   command) pairs with ground-truth labels. "Flagged" means the guard
   decision is block or warn. Covers exact duplicates, flag reordering,
   code-changed reruns, Databricks/ADF/BigQuery variants, and unrelated
   commands. Known normalizer limitations are labelled as duplicates on
   purpose, so they show up as false negatives instead of being hidden.
3. Performance: median/p95 latency of guard check, resume pack build, and
   FTS search on a ledger holding --events events (default 10,000).

No network, no cloud, no LLM. Scenario content is fixed; only latencies
(and internal random IDs, which are fixed-length and never printed) vary
between runs.

Usage:
    python3 scripts/benchmark.py              # markdown report
    python3 scripts/benchmark.py --json       # JSON report
    python3 scripts/benchmark.py --events 1000 --iterations 20
    python3 scripts/benchmark.py --output-json out.json --output-markdown out.md
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_work_ledger.core import Ledger
from agent_work_ledger.resume import build_resume_pack

SCHEMA_VERSION = 1


def approx_tokens(chars: int) -> int:
    """Rough token estimate: ceil(chars / 4). Not a real tokenizer."""
    return math.ceil(chars / 4)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


# --------------------------------------------------------------------------
# 1. Resume quality: simulated multi-day task
# --------------------------------------------------------------------------

OBJECTIVE = ("Migrate the orders SSIS package to a Databricks job with "
             "row-count parity against the legacy load")
NEXT_ACTION = ("Compare row counts for partition 2026-12-10, then ask the "
               "user to confirm the parity claim")
REJECTED = "Rejected: full-table reload every night (blows the 2h window)"
BLOCKER = "Blocked: source Oracle view lacks change timestamps for CDC"
DECISION = "Decision: keep ADF as orchestrator, Databricks does transforms"
HYPOTHESIS = "Hypothesis: duplicate rows come from the late-arriving dimension join"

_DAY_NOTES = [
    "Profiled the SSIS data flow: {n} components, two lookup transforms dominate runtime; "
    "source query against the Oracle view takes 41 minutes for a full scan and the "
    "incremental predicate is not sargable, so each attempt re-reads the whole partition.",
    "Compared intermediate row counts stage by stage; divergence starts after the "
    "dimension join, where late-arriving keys produce duplicates. Attempt {n} added a "
    "dedupe window function, which fixed counts but doubled shuffle volume on the cluster.",
    "Checked ADF pipeline parameters and the Databricks job JSON side by side; the "
    "partition date is passed as a string in one place and a timestamp in another, "
    "which silently shifts the window by the timezone offset on attempt {n}.",
    "Re-ran the parity query for three partitions and pasted the diff summary; two "
    "partitions match exactly, one is off by 1,204 rows concentrated in cancelled "
    "orders. Attempt {n} traced this to a status-code mapping difference, not data loss.",
    "Reviewed cluster sizing: the job spills on the join at the current worker count. "
    "Attempt {n} raised shuffle partitions and enabled adaptive query execution; "
    "runtime dropped but the spill remains on the largest partition.",
]


def run_resume_benchmark(root: Path) -> dict:
    project = root / "resume-project"
    _write(project / "tests" / "test_orders.py", "def test_parity():\n    assert True\n")
    _write(project / "src" / "orders.py", "def transform(df):\n    return df\n")
    ledger = Ledger(root / "resume.db")
    history: list[str] = []  # naive full-history baseline, in record order
    try:
        task_id = ledger.create_task(
            "Orders SSIS-to-Databricks migration", objective=OBJECTIVE,
            next_action="Profile the SSIS package", repo_path=str(project))
        history.append(f"Objective: {OBJECTIVE}")

        # Five simulated days of verbose work notes and experiments.
        for day in range(1, 6):
            for i in range(24):
                note = (f"Day {day} note {i}: "
                        + _DAY_NOTES[(day + i) % len(_DAY_NOTES)].format(n=i))
                ledger.add_event("note", note, task_id=task_id)
                history.append(note)
            for i in range(3):
                command = (f"pytest -q tests/test_orders.py "
                           f"-k day{day}_attempt{i}")
                stdout = (f"{'FAILED' if i == 0 else 'PASSED'} "
                          f"tests/test_orders.py::test_parity "
                          f"day={day} attempt={i} rows_checked={1000 * day + i}")
                ledger.record_experiment(
                    command, task_id=task_id, cwd=str(project),
                    exit_code=1 if i == 0 else 0, stdout=stdout)
                history.append(f"$ {command}\n{stdout}")

        for statement, kwargs in [
            (REJECTED, dict(origin_type="marker", status="rejected",
                            evidence_level="user_assertion")),
            ("Rejected: polling the Oracle view every 5 minutes (source throttling)",
             dict(origin_type="marker", status="rejected",
                  evidence_level="user_assertion")),
            (BLOCKER, dict(status="blocked")),
            (DECISION, dict(origin_type="marker", status="proposed",
                            evidence_level="user_assertion")),
            (HYPOTHESIS, dict(status="proposed", confirmation_scope="unit",
                              evidence_level="model_assertion")),
            ("Parity holds for partitions 2026-12-08 and 2026-12-09",
             dict(status="supported", confirmation_scope="integration",
                  evidence_level="test_result")),
        ]:
            ledger.create_claim(statement, task_id=task_id, **kwargs)
            history.append(statement)

        submit = "databricks jobs run-now --job-id 123 --profile dev"
        ledger.record_experiment(submit, task_id=task_id, cwd=str(project),
                                 exit_code=0, stdout='{"run_id": 456}')
        history.append(f"$ {submit}\n{{\"run_id\": 456}}")
        ledger.set_next_action(task_id, NEXT_ACTION)
        history.append(f"Next: {NEXT_ACTION}")

        pack = build_resume_pack(ledger, task_id)
    finally:
        ledger.close()

    full_history = "\n".join(history)
    contains = {
        "objective": OBJECTIVE in pack,
        "next_action": NEXT_ACTION in pack,
        "rejected": REJECTED in pack,
        "blocker": BLOCKER in pack,
        "decision": DECISION in pack,
        "hypothesis": HYPOTHESIS in pack,
    }
    return {
        "simulated_days": 5,
        "history_items": len(history),
        "resume_chars": len(pack),
        "resume_approx_tokens": approx_tokens(len(pack)),
        "full_history_chars": len(full_history),
        "full_history_approx_tokens": approx_tokens(len(full_history)),
        "compression_ratio": round(len(full_history) / len(pack), 2),
        "contains": contains,
        "contains_required": all(contains[k] for k in
                                 ("objective", "next_action", "rejected", "blocker")),
        "resume_pack": pack,
    }


# --------------------------------------------------------------------------
# 2. Guard precision / recall corpus
# --------------------------------------------------------------------------

# Each case: (name, category, prior command or None if already recorded,
#             candidate command, should_flag, prior exit code, prior stdout)
# should_flag=True means a correct guard blocks or warns on the candidate.
_PYTEST = "pytest -q tests/test_orders.py --maxfail=2"
_DATABRICKS = "databricks jobs run-now --job-id 123 --profile dev"
_ADF = ("az datafactory pipeline create-run --factory-name factory1 "
        "--resource-group rg1 --name pipe_orders")
_BIGQUERY = ('bq query --nosync --use_legacy_sql=false '
             '"SELECT count(*) FROM orders"')
_DATABRICKS_JSON = "databricks jobs submit --json '{\"name\":\"orders\",\"tasks\":[]}'"

GUARD_CASES = [
    # Exact duplicates: must flag.
    ("pytest exact duplicate", "exact-duplicate", _PYTEST, _PYTEST, True, 0, "3 passed"),
    ("pytest flag reorder", "flag-reorder", None,
     "pytest --maxfail=2 -q tests/test_orders.py", True, 0, ""),
    ("python -m pytest equivalence", "exact-duplicate", None,
     "python3 -m pytest -q tests/test_orders.py --maxfail=2", True, 0, ""),
    ("bash -c wrapper", "exact-duplicate", None,
     f'bash -c "{_PYTEST}"', True, 0, ""),
    ("databricks exact duplicate", "databricks", _DATABRICKS, _DATABRICKS,
     True, 0, '{"run_id": 456}'),
    ("databricks flag reorder", "databricks", None,
     "databricks jobs run-now --profile dev --job-id 123", True, 0, ""),
    ("adf exact duplicate", "adf", _ADF, _ADF, True, 0, '{"runId": "run-1"}'),
    ("adf flag reorder", "adf", None,
     "az datafactory pipeline create-run --name pipe_orders "
     "--resource-group rg1 --factory-name factory1", True, 0, ""),
    ("bigquery exact duplicate", "bigquery", _BIGQUERY, _BIGQUERY,
     True, 0, "job_123"),
    ("probable duplicate (missing path)", "probable",
     "pytest -q tests/test_missing.py", "pytest -q tests/test_missing.py",
     True, 1, "file not found"),
    # Known limitations, labelled as duplicates on purpose: these currently
    # miss and must show up as false negatives, not be relabelled away.
    ("bigquery flag reorder (known miss)", "bigquery", None,
     'bq query --use_legacy_sql=false --nosync "SELECT count(*) FROM orders"',
     True, 0, ""),
    ("databricks --json key reorder (known miss)", "databricks",
     _DATABRICKS_JSON,
     "databricks jobs submit --json '{\"tasks\":[],\"name\":\"orders\"}'",
     True, 0, '{"run_id": 789}'),
    # Materially changed: must allow.
    ("pytest different selector", "material-change", None,
     "pytest -q tests/test_orders.py --maxfail=2 -k cancelled", False, 0, ""),
    ("pytest different file", "material-change", None,
     "pytest -q tests/test_billing.py --maxfail=2", False, 0, ""),
    ("databricks different job", "databricks", None,
     "databricks jobs run-now --job-id 999 --profile dev", False, 0, ""),
    ("databricks different profile", "databricks", None,
     "databricks jobs run-now --job-id 123 --profile prod", False, 0, ""),
    ("adf different pipeline", "adf", None,
     "az datafactory pipeline create-run --factory-name factory1 "
     "--resource-group rg1 --name pipe_billing", False, 0, ""),
    ("adf different factory", "adf", None,
     "az datafactory pipeline create-run --factory-name factory2 "
     "--resource-group rg1 --name pipe_orders", False, 0, ""),
    ("bigquery different query", "bigquery", None,
     'bq query --nosync --use_legacy_sql=false "SELECT count(*) FROM billing"',
     False, 0, ""),
    # Unrelated: must allow.
    ("unrelated python script", "unrelated", None,
     "python3 scripts/report.py", False, 0, ""),
    ("unrelated databricks list", "unrelated", None,
     "databricks jobs list --profile dev", False, 0, ""),
    ("unrelated adf list", "unrelated", None,
     "az datafactory pipeline list --factory-name factory1 "
     "--resource-group rg1", False, 0, ""),
    ("unrelated git status", "unrelated", None, "git status", False, 0, ""),
]


def run_guard_benchmark(root: Path) -> dict:
    project = root / "guard-project"
    _write(project / "tests" / "test_orders.py", "def test_parity():\n    assert True\n")
    _write(project / "tests" / "test_billing.py", "def test_billing():\n    assert True\n")
    _write(project / "scripts" / "report.py", "print('report')\n")
    ledger = Ledger(root / "guard.db")
    cases: list[dict] = []
    try:
        task_id = ledger.create_task("Guard corpus", repo_path=str(project))

        def check(name, category, candidate, should_flag, scored=True):
            decision = ledger.check_experiment(
                candidate, task_id=task_id, cwd=str(project))
            flagged = decision["decision"] in ("block", "warn")
            cases.append({
                "name": name, "category": category, "candidate": candidate,
                "should_flag": should_flag, "decision": decision["decision"],
                "confidence": decision["confidence"], "flagged": flagged,
                "correct": flagged == should_flag, "scored": scored,
            })

        for name, category, prior, candidate, should_flag, exit_code, stdout \
                in GUARD_CASES:
            if prior is not None:
                ledger.record_experiment(prior, task_id=task_id,
                                         cwd=str(project),
                                         exit_code=exit_code, stdout=stdout)
            check(name, category, candidate, should_flag)

        # Unknown identity: allowed, but proves nothing. Reported, not scored.
        check("unknown identity (command substitution)", "unknown",
              "pytest -q $(cat tests/list.txt)", False, scored=False)

        # Code-changed rerun, isolated project so the edit cannot change
        # the identity of corpus cases above. declared_paths makes the
        # source file part of experiment identity.
        changed = root / "code-change-project"
        _write(changed / "tests" / "test_orders.py",
               "def test_parity():\n    assert True\n")
        _write(changed / "src" / "orders.py", "def transform(df):\n    return df\n")
        _write(changed / ".ledger.yaml", "declared_paths:\n  - src/orders.py\n")
        ledger.record_experiment(_PYTEST, task_id=task_id, cwd=str(changed),
                                 exit_code=0, stdout="3 passed")
        decision = ledger.check_experiment(_PYTEST, task_id=task_id,
                                           cwd=str(changed))
        cases.append({
            "name": "code-change control (unchanged code)",
            "category": "code-changed", "candidate": _PYTEST,
            "should_flag": True, "decision": decision["decision"],
            "confidence": decision["confidence"],
            "flagged": decision["decision"] in ("block", "warn"),
            "correct": decision["decision"] in ("block", "warn"),
            "scored": True,
        })
        _write(changed / "src" / "orders.py",
               "def transform(df):\n    return df.drop_duplicates()\n")
        decision = ledger.check_experiment(_PYTEST, task_id=task_id,
                                           cwd=str(changed))
        cases.append({
            "name": "same command after code change",
            "category": "code-changed", "candidate": _PYTEST,
            "should_flag": False, "decision": decision["decision"],
            "confidence": decision["confidence"],
            "flagged": decision["decision"] in ("block", "warn"),
            "correct": decision["decision"] not in ("block", "warn"),
            "scored": True,
        })
    finally:
        ledger.close()

    scored = [c for c in cases if c["scored"]]
    tp = sum(1 for c in scored if c["flagged"] and c["should_flag"])
    fp = sum(1 for c in scored if c["flagged"] and not c["should_flag"])
    fn = sum(1 for c in scored if not c["flagged"] and c["should_flag"])
    tn = sum(1 for c in scored if not c["flagged"] and not c["should_flag"])
    return {
        "cases": cases,
        "scored_cases": len(scored),
        "true_positives": tp, "false_positives": fp,
        "false_negatives": fn, "true_negatives": tn,
        "precision": round(tp / (tp + fp), 4) if tp + fp else 1.0,
        "recall": round(tp / (tp + fn), 4) if tp + fn else 1.0,
        "false_negative_names": [c["name"] for c in scored
                                 if not c["flagged"] and c["should_flag"]],
        "false_positive_names": [c["name"] for c in scored
                                 if c["flagged"] and not c["should_flag"]],
    }


# --------------------------------------------------------------------------
# 3. Performance at N events
# --------------------------------------------------------------------------

def _latency(fn, iterations: int) -> dict:
    fn()  # warmup: page cache, FTS, bytecode
    samples = []
    for _ in range(iterations):
        started = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - started) * 1000)
    samples.sort()
    return {
        "iterations": iterations,
        "median_ms": round(statistics.median(samples), 3),
        "p95_ms": round(samples[min(len(samples) - 1,
                                     math.ceil(0.95 * len(samples)) - 1)], 3),
        "max_ms": round(samples[-1], 3),
    }


def run_performance_benchmark(root: Path, event_count: int = 10_000,
                              iterations: int = 50) -> dict:
    project = root / "perf-project"
    _write(project / "tests" / "test_orders.py", "def test_parity():\n    assert True\n")
    ledger = Ledger(root / "perf.db")
    try:
        task_id = ledger.create_task(
            "Performance fixture", objective=OBJECTIVE,
            next_action=NEXT_ACTION, repo_path=str(project))
        ledger.create_claim(REJECTED, task_id=task_id, origin_type="marker",
                            status="rejected", evidence_level="user_assertion")
        ledger.record_experiment(_PYTEST, task_id=task_id, cwd=str(project),
                                 exit_code=0, stdout="3 passed")
        setup_started = time.perf_counter()
        for i in range(event_count):
            ledger.add_event(
                "note",
                f"event {i}: orders pipeline partition parity check "
                f"batch {i % 97} status {'failed' if i % 11 == 0 else 'ok'} "
                f"rows {1000 + i} duration {i % 60}s",
                task_id=task_id)
        setup_seconds = time.perf_counter() - setup_started

        return {
            "event_count": event_count,
            "fixture_setup_seconds": round(setup_seconds, 3),
            "guard_check_duplicate": _latency(
                lambda: ledger.check_experiment(
                    _PYTEST, task_id=task_id, cwd=str(project)), iterations),
            "guard_check_novel": _latency(
                lambda: ledger.check_experiment(
                    "pytest -q tests/test_orders.py -k never_run_before",
                    task_id=task_id, cwd=str(project)), iterations),
            "resume_pack": _latency(
                lambda: build_resume_pack(ledger, task_id), iterations),
            "search": _latency(
                lambda: ledger.search("orders pipeline parity"), iterations),
        }
    finally:
        ledger.close()


def run_all(event_count: int = 10_000, iterations: int = 50) -> dict:
    with tempfile.TemporaryDirectory(prefix="ledger-benchmark-") as tmp:
        root = Path(tmp)
        return {
            "schema_version": SCHEMA_VERSION,
            "resume": run_resume_benchmark(root),
            "guard": run_guard_benchmark(root),
            "performance": run_performance_benchmark(
                root, event_count=event_count, iterations=iterations),
        }


def render_markdown(results: dict) -> str:
    r, g, p = results["resume"], results["guard"], results["performance"]
    contains = ", ".join(f"{k}={'yes' if v else 'NO'}"
                         for k, v in r["contains"].items())
    lines = [
        "# Benchmark results",
        "",
        "Deterministic scenario, throwaway DBs, no network/cloud/LLM. "
        "Approx tokens = ceil(chars/4). Latencies vary by machine; "
        "everything else is fixed.",
        "",
        "## Resume quality (simulated 5-day task)",
        "",
        f"- History items recorded: {r['history_items']}",
        f"- Resume pack: {r['resume_chars']} chars "
        f"(~{r['resume_approx_tokens']} tokens)",
        f"- Full-history re-read: {r['full_history_chars']} chars "
        f"(~{r['full_history_approx_tokens']} tokens)",
        f"- Compression ratio: {r['compression_ratio']}x",
        f"- Pack contains: {contains}",
        "",
        "## Guard precision/recall",
        "",
        f"- Scored cases: {g['scored_cases']} "
        f"(TP {g['true_positives']}, FP {g['false_positives']}, "
        f"FN {g['false_negatives']}, TN {g['true_negatives']})",
        f"- Precision: {g['precision']:.4f}  Recall: {g['recall']:.4f}",
        f"- False negatives: {g['false_negative_names'] or 'none'}",
        f"- False positives: {g['false_positive_names'] or 'none'}",
        "",
        "| Case | Category | Should flag | Decision | Confidence | OK |",
        "|---|---|---|---|---|---|",
    ]
    for c in g["cases"]:
        lines.append(
            f"| {c['name']} | {c['category']} | "
            f"{'yes' if c['should_flag'] else 'no'} | {c['decision']} | "
            f"{c['confidence']} | {'yes' if c['correct'] else 'NO'} |")
    lines += [
        "",
        f"## Performance ({p['event_count']} events, "
        f"fixture setup {p['fixture_setup_seconds']}s)",
        "",
        "| Operation | Iterations | Median ms | p95 ms | Max ms |",
        "|---|---|---|---|---|",
    ]
    for name in ("guard_check_duplicate", "guard_check_novel",
                 "resume_pack", "search"):
        s = p[name]
        lines.append(f"| {name} | {s['iterations']} | {s['median_ms']} | "
                     f"{s['p95_ms']} | {s['max_ms']} |")
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--events", type=int, default=10_000,
                        help="events in the performance fixture (default 10000)")
    parser.add_argument("--iterations", type=int, default=50,
                        help="timed iterations per operation (default 50)")
    parser.add_argument("--json", action="store_true",
                        help="print JSON instead of markdown")
    parser.add_argument("--output-json", type=Path, default=None)
    parser.add_argument("--output-markdown", type=Path, default=None)
    args = parser.parse_args(argv)

    results = run_all(event_count=args.events, iterations=args.iterations)
    markdown = render_markdown(results)
    if args.output_json:
        args.output_json.write_text(json.dumps(results, indent=2) + "\n",
                                    encoding="utf-8")
    if args.output_markdown:
        args.output_markdown.write_text(markdown, encoding="utf-8")
    print(json.dumps(results, indent=2) if args.json else markdown)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
