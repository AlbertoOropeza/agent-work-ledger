"""Optional experimental semantic layer: warning-only, graceful no-op."""
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agent_work_ledger.core import Ledger  # noqa: E402

SEMANTIC_PY = ROOT / "experimental" / "semantic" / "semantic.py"


def load_semantic():
    spec = importlib.util.spec_from_file_location("ledger_semantic_test",
                                                  SEMANTIC_PY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_tiny_weights(path):
    """Tiny deterministic artifact: identical text scores high, unrelated low."""
    import numpy as np

    rng = np.random.default_rng(0)
    vocab = ["pytest", "tests", "grep", "auth", "billing", "deploy"]
    tri, d, hid, out = 64, 8, 16, 8
    nfeat = len(vocab) + tri
    emb = (rng.standard_normal((nfeat, d)) * 0.5).astype(np.float32)
    scale = np.maximum(np.max(np.abs(emb), axis=1) / 127.0, 1e-8).astype(np.float32)
    config = {
        "format": "agent-work-ledger-semantic-v1", "tri_buckets": tri,
        "hybrid_alpha_jepa": 0.5, "jepa_z_mean": 0.0, "jepa_z_std": 0.5,
        "tfidf_z_mean": 0.0, "tfidf_z_std": 0.5,
        "recommended_threshold": 0.5,
    }
    np.savez_compressed(
        path, emb_q=np.round(emb / scale[:, None]).astype(np.int8),
        emb_scale=scale, q=(rng.standard_normal(d) * 0.1).astype(np.float32),
        W1=(rng.standard_normal((d, hid)) * 0.3).astype(np.float32),
        b1=np.zeros(hid, np.float32),
        W2=(rng.standard_normal((hid, out)) * 0.3).astype(np.float32),
        b2=np.zeros(out, np.float32), vocab=np.array(vocab),
        tfidf_vocab=np.array(vocab),
        idf=np.ones(len(vocab), np.float32),
        config=np.array(json.dumps(config)))


class TestSemanticLayer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.weights = str(Path(self.tmp.name) / "weights.npz")
        try:
            make_tiny_weights(self.weights)
        except ImportError:
            self.skipTest("numpy not available (optional extra)")
        self.semantic = load_semantic()

    def tearDown(self):
        self.tmp.cleanup()

    def test_inference_smoke_identical_scores_higher(self):
        model = self.semantic.SemanticModel(self.weights)
        same = model.score("pytest tests auth", "pytest tests auth")
        diff = model.score("pytest tests auth", "deploy billing")
        self.assertIsNotNone(same)
        self.assertGreater(same, diff)
        self.assertIsNotNone(model.embed("grep auth"))

    def test_missing_weights_is_noop(self):
        self.assertIsNone(self.semantic.load_model("/nonexistent/weights.npz"))
        self.assertIsNone(self.semantic.semantic_warning(
            "pytest tests", [("exp_1", "pytest tests")],
            "/nonexistent/weights.npz"))
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(self.semantic.load_model())

    def test_guard_warns_never_blocks(self):
        ledger = Ledger(Path(self.tmp.name) / "ledger.db")
        try:
            task = ledger.create_task("T", objective="o", next_action="n")
            ledger.record_experiment("pytest tests auth -q", task_id=task,
                                     exit_code=0)
            env = {"AGENT_WORK_LEDGER_SEMANTIC_WEIGHTS": self.weights,
                   "AGENT_WORK_LEDGER_SEMANTIC_THRESHOLD": "-100"}
            with mock.patch.dict(os.environ, env):
                decision = ledger.check_experiment("pytest tests auth -x")
            # Semantic layer may only warn; exact-duplicate block still works
            # through the deterministic path and is never produced by it.
            self.assertEqual(decision["decision"], "warn")
            self.assertIn("semantic", decision)
            with mock.patch.dict(os.environ, env):
                exact = ledger.check_experiment("pytest tests auth -q")
            self.assertEqual(exact["decision"], "block")
            self.assertNotIn("semantic", exact)
        finally:
            ledger.close()

    def test_guard_disabled_by_default(self):
        ledger = Ledger(Path(self.tmp.name) / "ledger2.db")
        try:
            task = ledger.create_task("T", objective="o", next_action="n")
            ledger.record_experiment("pytest tests auth -q", task_id=task,
                                     exit_code=0)
            with mock.patch.dict(os.environ, {}, clear=True):
                decision = ledger.check_experiment("pytest tests auth -x")
            self.assertEqual(decision["decision"], "allow")
            self.assertNotIn("semantic", decision)
        finally:
            ledger.close()


if __name__ == "__main__":
    unittest.main()
