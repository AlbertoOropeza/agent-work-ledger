# Semantic layer (experimental, optional)

An optional learned layer that warns about *semantic* repeats — the same
experiment reworded — which the deterministic guard cannot see. It is
**disabled by default**, **warning-only** (it can upgrade `allow` to `warn`,
never block), and the deterministic guard remains the authority. If numpy or
the weights file is missing, it is a silent no-op and core behavior is
unchanged. The core stays standard-library only; numpy is needed only for
this extra.

## Configuration

1. Download the weights artifact from the GitHub release assets
   (`jepa-v4-weights.npz`, 10,624,688 bytes) and verify its SHA-256:
   `0bad0cc687051bd717d0a894623cb36075df0d56a34c2681d11f648d1e791667`.
   The artifact is deliberately not in git history. Quantized artifact
   test AUC: JEPA 0.9794, hybrid 0.9819 (seed 42).
2. Install numpy in the environment that runs the ledger/hooks
   (`pip install numpy`).
3. Enable it:

```bash
export AGENT_WORK_LEDGER_SEMANTIC_WEIGHTS=/path/to/jepa-v4-weights.npz
# optional: override the warning threshold (default ships in the artifact)
export AGENT_WORK_LEDGER_SEMANTIC_THRESHOLD=0.73
```

When enabled, `experiment-check` compares the command against the 200 most
recent prior experiments (different identity hash) and, on a match at or
above threshold, returns `decision: "warn"` with a `semantic` object
(`experiment_id`, `score`, `threshold`). Exact-duplicate blocking is
unchanged and never produced by this layer.

Inference code: `experimental/semantic/semantic.py` (numpy only, no network,
milliseconds per comparison). Artifact format
`agent-work-ledger-semantic-v1`: int8-quantized token+char-trigram embedding
table (per-row scales), encoder weights, JEPA vocabulary, TF-IDF
vocabulary + IDF, hybrid mixing weight, validation z-score statistics, and
the recommended threshold, in a single `.npz`.

## Model

Hybrid of two similarity signals, z-scored on validation and mixed
(alpha ≈ 0.4–0.45 JEPA):

- **JEPA encoder** (numpy, manual backprop): learned token embeddings
  (56,818-token vocabulary, identifiers preserved) + hashed char-trigram
  embeddings (30k buckets), d=96, attention+mean pooling, MLP 96→256→192.
  Trained with JEPA masked latent prediction (40% masking, EMA target
  encoder), supervised contrastive loss (same-issue positives, same-repo
  hard negatives ×3, online similarity-based hard-negative mining), and
  VICReg anti-collapse. Cosine LR with warmup, early stopping on validation
  AUC.
- **TF-IDF cosine** over a 60k vocabulary, IDF from the training split.

## Validation

Training data: **Nebius SWE-agent trajectories**
(`nebius/SWE-agent-trajectories`, all 12 shards, 80,036 trajectories,
1.11 GB), licensed **CC BY 4.0** — attribution: Nebius, dataset
"nebius/SWE-agent-trajectories" on Hugging Face. Per-repository licenses and
the Llama 3.1 license for model outputs also apply to the source data.
Records are agent actions only (issue text and observations excluded to
avoid same-issue leakage). Positives = attempts at the same issue;
hard negatives = same repository, different issue.

Split **by issue**: train 27,421 records / 3,052 issues, validation 3,802 /
416 issues (held out of training; used for early stopping, hybrid weight,
and threshold tuning), test 908 records / 123 issues, 4,450 pairs
(50% prevalence). The test split is **identical across prototype versions
v2, v3, and v4**, so numbers are directly comparable. Two seeds (42, 7).

### Results (held-out test, best-F1 threshold unless noted)

| Method | AUC | Precision | Recall | Precision@5 |
|---|---|---|---|---|
| Exact hash (deterministic guard identity) | 0.500 | — | — | — |
| TF-IDF | 0.952 | 0.904 | 0.904 | 0.837 |
| JEPA v4 (2 seeds) | 0.9795 / 0.9803 | 0.932–0.938 | 0.932–0.938 | 0.896–0.907 |
| Hybrid JEPA+TF-IDF (2 seeds) | 0.9807 / 0.9818 | 0.936–0.938 | 0.936–0.938 | — |

JEPA AUC mean 0.9799 ± 0.0004; hybrid 0.9812 ± 0.0005.

Prevalence matters: the test pairs are 50% positive, but real repeat
prevalence is far lower. With thresholds tuned on validation for a recall
target of ~0.5 (test recall 0.51–0.55), hybrid precision at **5%
prevalence is 0.913–0.952**; at **1% prevalence it falls to 0.668–0.794**
(below the 0.9 bar). The shipped threshold is the validation recall≈0.5
operating point.

Version history on the identical test split: v2 (hashed bag-of-tokens MLP)
JEPA AUC 0.902, *below* TF-IDF 0.934; v3 (learned embeddings + contrastive)
hybrid AUC 0.962; v4 (all shards, bigger encoder, hard-negative mining)
hybrid AUC 0.981. The encoder, not the JEPA objective alone, was the
decisive factor.

## Limitations (read before enabling)

- **Test split is easier than validation** (JEPA val AUC ≈ 0.955 vs test
  ≈ 0.980); deployment precision will likely be lower than test numbers.
- **Supervised labels**: contrastive training used same-issue labels that a
  deployed ledger does not have for its own sessions. Transfer to a personal
  project's command distribution is unproven; expect domain shift (e.g.
  SQL/data-pipeline work vs SWE tasks).
- **Low prevalence**: at 1% repeat prevalence, precision is below 0.9 at
  useful recall — warnings will include false positives. It warns; it never
  blocks, by design.
- TF-IDF alone is strong (AUC 0.952; 0.937 precision at 5% prevalence /
  recall 0.5). The learned layer's margin over TF-IDF is real but narrower
  than headline AUC suggests.
- No token order in the encoder (attention+mean pooling, not a transformer).
- Weights are int8-quantized for distribution; the artifact records its
  quantized test AUC in its embedded config.
- This is an experimental extra, not part of the safe profile or the pilot.
  Do not enable during the 7-day pilot (see [pilot.md](pilot.md)).

## License / attribution

Weights were trained on `nebius/SWE-agent-trajectories` (CC BY 4.0,
Nebius). Redistribute the artifact with that attribution. The inference
code in this repository is MIT, like the rest of the project.
