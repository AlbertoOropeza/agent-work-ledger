"""Optional experimental semantic-repeat warning layer (JEPA v4 + TF-IDF hybrid).

Disabled by default. Enable by pointing AGENT_WORK_LEDGER_SEMANTIC_WEIGHTS at
a weights artifact (see docs/semantic-layer.md). Requires numpy, which is NOT
a core dependency: if numpy or the weights file is missing, every entry point
here is a graceful no-op and the deterministic guard is unaffected.

This layer can only ever produce a *warning*. It never blocks. The
deterministic experiment guard remains the authority.
"""
from __future__ import annotations

import json
import math
import os
import re
import zlib

_TOKEN_RE = re.compile(r"[a-z0-9_=.\-]+")
_MODEL = None
_MODEL_PATH = None


def tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall((text or "").lower())


class SemanticModel:
    """Hybrid JEPA-embedding + TF-IDF similarity scorer (numpy inference)."""

    def __init__(self, path: str):
        import numpy as np

        self._np = np
        data = np.load(path, allow_pickle=False)
        self.config = json.loads(str(data["config"]))
        self.emb = (data["emb_q"].astype(np.float32)
                    * data["emb_scale"][:, None].astype(np.float32))
        self.q = data["q"]; self.W1 = data["W1"]; self.b1 = data["b1"]
        self.W2 = data["W2"]; self.b2 = data["b2"]
        self.vocab = {t: i for i, t in enumerate(data["vocab"].tolist())}
        self.tfidf_vocab = {t: i for i, t in enumerate(data["tfidf_vocab"].tolist())}
        self.idf = data["idf"]
        self.tri = int(self.config["tri_buckets"])
        self.threshold = float(os.environ.get(
            "AGENT_WORK_LEDGER_SEMANTIC_THRESHOLD",
            self.config.get("recommended_threshold", 0.73)))

    def _featurize(self, text: str):
        agg: dict[int, float] = {}
        v = len(self.vocab)
        for tok in tokenize(text)[:400]:
            if tok in self.vocab:
                agg[self.vocab[tok]] = agg.get(self.vocab[tok], 0.0) + 1.0
            for k in range(len(tok) - 2):
                idx = v + zlib.crc32(tok[k:k + 3].encode()) % self.tri
                agg[idx] = agg.get(idx, 0.0) + 0.3
        if not agg:
            return None
        items = sorted(agg.items(), key=lambda kv: -kv[1])[:550]
        np = self._np
        return (np.array([i for i, _ in items], np.int32),
                np.array([min(w, 3.0) for _, w in items], np.float32))

    def embed(self, text: str):
        """L2-normalized JEPA embedding, or None for empty/unseen text."""
        np = self._np
        feat = self._featurize(text)
        if feat is None:
            return None
        ids, ws = feat
        e = self.emb[ids]
        u = e @ self.q / math.sqrt(e.shape[1]) + np.log(ws)
        ex = np.exp(u - u.max())
        alpha = ex / ex.sum()
        pooled = 0.5 * (alpha @ e + (ws @ e) / ws.sum())
        z = np.tanh(pooled @ self.W1 + self.b1) @ self.W2 + self.b2
        norm = float(np.linalg.norm(z))
        return z / norm if norm else None

    def _tfidf(self, text: str) -> dict[int, float]:
        counts: dict[int, int] = {}
        for tok in tokenize(text)[:600]:
            if tok in self.tfidf_vocab:
                i = self.tfidf_vocab[tok]
                counts[i] = counts.get(i, 0) + 1
        vec = {i: c * float(self.idf[i]) for i, c in counts.items()}
        norm = math.sqrt(sum(v * v for v in vec.values()))
        return {i: v / norm for i, v in vec.items()} if norm else {}

    def score(self, text_a: str, text_b: str) -> float | None:
        """Hybrid similarity score; compare against self.threshold."""
        ea, eb = self.embed(text_a), self.embed(text_b)
        if ea is None or eb is None:
            return None
        jepa_cos = float(ea @ eb)
        ta, tb = self._tfidf(text_a), self._tfidf(text_b)
        tfidf_cos = sum(v * tb.get(i, 0.0) for i, v in ta.items())
        c = self.config
        alpha = float(c["hybrid_alpha_jepa"])
        return (alpha * (jepa_cos - c["jepa_z_mean"]) / c["jepa_z_std"]
                + (1 - alpha) * (tfidf_cos - c["tfidf_z_mean"]) / c["tfidf_z_std"])


def load_model(path: str | None = None) -> SemanticModel | None:
    """Load (and cache) the model; None if disabled/unavailable. Never raises."""
    global _MODEL, _MODEL_PATH
    path = path or os.environ.get("AGENT_WORK_LEDGER_SEMANTIC_WEIGHTS")
    if not path:
        return None
    if _MODEL is not None and _MODEL_PATH == path:
        return _MODEL
    try:
        _MODEL = SemanticModel(path)
        _MODEL_PATH = path
    except Exception:
        _MODEL, _MODEL_PATH = None, path
    return _MODEL


def semantic_warning(command: str, prior_commands: list[tuple[str, str]],
                     path: str | None = None) -> dict | None:
    """Best semantic match above threshold, or None. Warning only, never block.

    prior_commands: list of (experiment_id, command_text).
    """
    model = load_model(path)
    if model is None or not prior_commands:
        return None
    best = None
    try:
        for exp_id, prior in prior_commands:
            s = model.score(command, prior)
            if s is not None and (best is None or s > best["score"]):
                best = {"experiment_id": exp_id, "score": round(s, 4),
                        "threshold": model.threshold}
    except Exception:
        return None
    if best and best["score"] >= model.threshold:
        return best
    return None
