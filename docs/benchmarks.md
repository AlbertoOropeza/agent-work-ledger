# Benchmarks

Deterministic, zero-spend measurements of the three claims the ledger
makes: a resume pack is far smaller than re-reading history, the guard
flags duplicates without flagging changed work, and both stay fast on a
large ledger. Everything runs against throwaway SQLite DBs in a temp
directory. No network, no cloud, no LLM.

```bash
python3 scripts/benchmark.py                 # markdown report
python3 scripts/benchmark.py --json          # JSON report
python3 scripts/benchmark.py --events 1000 --iterations 20
python3 scripts/benchmark.py --output-json out.json --output-markdown out.md
```

Scenario content is fixed, so resume sizes, guard decisions, precision,
and recall are identical on every run. Only latencies vary by machine.
Approx tokens are `ceil(chars / 4)` throughout — a rough estimate, not a
real tokenizer.

## 1. Resume quality (simulated multi-day task)

A fixed 5-day SSIS-to-Databricks migration task: 144 recorded history
items (120 verbose work notes, 15 pytest experiments with output, claims,
a submitted Databricks run, objective/next-action updates). The baseline
is naively re-reading that full recorded history — every note, command,
output, and claim statement joined in record order. It is a defined
synthetic baseline, not a measured real transcript.

| Measure | Value |
|---|---|
| Resume pack | 2,080 chars (~520 tokens) |
| Full-history re-read | 32,428 chars (~8,107 tokens) |
| Compression ratio | 15.59x |
| Pack contains objective | yes |
| Pack contains primary next action | yes |
| Pack contains rejected approach | yes |
| Pack contains blocker | yes |
| Pack also contains decision + hypothesis | yes |

The pack is also under the 6,000-char cap and the pilot criterion
(`docs/pilot.md`). Contains-checks are exact substring matches against
the recorded objective, next action, rejected approach, and blocker.

## 2. Guard precision / recall

A fixed corpus of 26 (prior experiment, candidate command) pairs with
hand-labelled ground truth; 25 are scored. "Flagged" means the guard
decision is `block` or `warn`. Categories: exact duplicates, flag
reordering, `python -m pytest` and `bash -c` equivalence, code-changed
reruns (same command after editing a `declared_paths` source file),
Databricks / ADF / BigQuery submit variants (different job, profile,
pipeline, factory, query), probable duplicates, and unrelated commands.
The unknown-identity case (command substitution) is reported but not
scored: unknown means unknown, not new and not done.

| Measure | Value |
|---|---|
| Scored cases | 25 (TP 11, FP 0, FN 2, TN 12) |
| Precision | 1.0000 |
| Recall | 0.8462 |

The two false negatives are known normalizer limitations, labelled as
duplicates on purpose so they stay visible instead of being relabelled
away:

- **BigQuery flag reorder** — `bq` is not a known tool, so flag order is
  preserved and a reordered resubmit gets a different identity.
- **Databricks `--json` key reorder** — the JSON payload is one opaque
  token; semantically identical JSON with swapped keys is a different
  identity.

There are no false positives: code-changed reruns, materially changed
commands, and unrelated commands are all allowed. Fixing either known
miss raises recall; the tests assert recall stays at or above 0.8 rather
than pinning the exact value.

## 3. Performance at 10,000 events

Median/p95/max over 50 iterations after one warmup call, on a ledger
holding 10,000 events (fixture setup 1.799s via the normal `add_event`
path). Snapshot from one run on Linux x86_64, Python 3.12.3 — treat as
order-of-magnitude, not a guarantee.

| Operation | Median ms | p95 ms | Max ms |
|---|---|---|---|
| Guard check (exact duplicate) | 0.218 | 0.278 | 0.441 |
| Guard check (novel command) | 0.199 | 0.274 | 0.442 |
| Resume pack build | 0.809 | 0.884 | 0.969 |
| Search (`orders pipeline parity`) | 32.605 | 33.286 | 34.109 |

Guard checks are far under the 150ms guard budget. Search is the slowest
operation by a wide margin — the query terms appear in nearly every one
of the 10,000 events — but stays in the tens of milliseconds.

## Tests

`tests/test_benchmarks.py` runs the harness with loose, non-flaky
thresholds: pack contains the required items, pack at or under 6,000
chars, compression at least 5x, zero guard false positives, precision at
least 0.9, recall at least 0.8, corpus category coverage, determinism of
resume/guard results across runs, and latency bounds 10-30x the observed
medians on a reduced 2,000-event fixture (the 10,000-event default is
exercised by running the script directly).
