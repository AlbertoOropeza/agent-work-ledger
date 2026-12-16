# Semantic layer (experimental)

Optional JEPA+TF-IDF semantic-repeat warning layer. Disabled by default,
warning-only, never blocks. Full documentation, validation numbers, and
configuration: [docs/semantic-layer.md](../../docs/semantic-layer.md).

- `semantic.py` — numpy inference (embed, score, warning). Graceful no-op
  if numpy or weights are missing.
- `jepa-v4-weights.npz` — weights artifact, distributed as a GitHub
  **release asset**, not in git history (see `.gitignore`). Verify SHA-256
  against the release notes before use.

Enable:

```bash
pip install numpy
export AGENT_WORK_LEDGER_SEMANTIC_WEIGHTS=/path/to/jepa-v4-weights.npz
```

Weights trained on `nebius/SWE-agent-trajectories` (CC BY 4.0, Nebius).
