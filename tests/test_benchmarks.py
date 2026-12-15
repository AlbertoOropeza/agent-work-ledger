import importlib.util
import inspect
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

_spec = importlib.util.spec_from_file_location(
    "benchmark",
    Path(__file__).resolve().parents[1] / "scripts" / "benchmark.py")
benchmark = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(benchmark)


class BenchmarkTest(unittest.TestCase):
    """Thresholds are deliberately loose: they catch regressions (resume
    pack ballooning, guard false positives, order-of-magnitude slowdowns),
    not machine noise. Exact numbers live in docs/benchmarks.md."""

    def test_approx_tokens_is_chars_over_four(self):
        self.assertEqual(benchmark.approx_tokens(0), 0)
        self.assertEqual(benchmark.approx_tokens(4), 1)
        self.assertEqual(benchmark.approx_tokens(5), 2)

    def test_resume_pack_small_and_complete(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = benchmark.run_resume_benchmark(Path(tmp))
        self.assertTrue(result["contains_required"], result["contains"])
        self.assertLessEqual(result["resume_chars"], 6000)  # pack cap
        self.assertGreaterEqual(result["compression_ratio"], 5)
        self.assertEqual(result["resume_approx_tokens"],
                         benchmark.approx_tokens(result["resume_chars"]))

    def test_guard_precision_and_recall(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = benchmark.run_guard_benchmark(Path(tmp))
        self.assertGreaterEqual(result["scored_cases"], 20)
        self.assertEqual(result["false_positives"], 0,
                         result["false_positive_names"])
        self.assertGreaterEqual(result["precision"], 0.9)
        # Two known normalizer misses are labelled as duplicates on
        # purpose; fixing them raises recall and still passes.
        self.assertGreaterEqual(result["recall"], 0.8)

    def test_guard_corpus_covers_required_categories(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = benchmark.run_guard_benchmark(Path(tmp))
        categories = {c["category"] for c in result["cases"]}
        for required in ("exact-duplicate", "flag-reorder", "code-changed",
                         "databricks", "adf", "bigquery", "unrelated"):
            self.assertIn(required, categories)

    def test_resume_and_guard_are_deterministic(self):
        with tempfile.TemporaryDirectory() as tmp:
            first_resume = benchmark.run_resume_benchmark(Path(tmp) / "a")
            second_resume = benchmark.run_resume_benchmark(Path(tmp) / "b")
            first_guard = benchmark.run_guard_benchmark(Path(tmp) / "c")
            second_guard = benchmark.run_guard_benchmark(Path(tmp) / "d")
        for key in ("resume_chars", "full_history_chars",
                    "compression_ratio", "contains"):
            self.assertEqual(first_resume[key], second_resume[key], key)
        self.assertEqual(
            [(c["name"], c["decision"], c["confidence"])
             for c in first_guard["cases"]],
            [(c["name"], c["decision"], c["confidence"])
             for c in second_guard["cases"]])
        self.assertEqual(first_guard["precision"], second_guard["precision"])
        self.assertEqual(first_guard["recall"], second_guard["recall"])

    def test_performance_defaults_to_10k_events(self):
        signature = inspect.signature(benchmark.run_performance_benchmark)
        self.assertEqual(signature.parameters["event_count"].default, 10_000)
        signature = inspect.signature(benchmark.run_all)
        self.assertEqual(signature.parameters["event_count"].default, 10_000)

    def test_performance_latency_thresholds(self):
        # Reduced fixture for suite speed; the 10k default is exercised
        # by running scripts/benchmark.py. Bounds are 10-30x the observed
        # medians so slow CI does not flake.
        with tempfile.TemporaryDirectory() as tmp:
            result = benchmark.run_performance_benchmark(
                Path(tmp), event_count=2_000, iterations=10)
        self.assertEqual(result["event_count"], 2_000)
        self.assertLess(result["guard_check_duplicate"]["median_ms"], 50)
        self.assertLess(result["guard_check_novel"]["median_ms"], 50)
        self.assertLess(result["resume_pack"]["median_ms"], 500)
        self.assertLess(result["search"]["median_ms"], 1000)

    def test_json_and_markdown_output(self):
        results = benchmark.run_all(event_count=200, iterations=3)
        parsed = json.loads(json.dumps(results))
        self.assertEqual(parsed["schema_version"], benchmark.SCHEMA_VERSION)
        markdown = benchmark.render_markdown(results)
        for section in ("## Resume quality", "## Guard precision/recall",
                        "## Performance"):
            self.assertIn(section, markdown)


if __name__ == "__main__":
    unittest.main()
