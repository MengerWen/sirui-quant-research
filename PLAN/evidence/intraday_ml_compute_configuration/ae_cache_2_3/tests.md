# §2.3 AE representation reuse — server evidence

- Server: `dataserver-1`
- Shared environment: `/home/wenjie/hdd-store/.venvs/sirui`
- Tested revision: `1a68b7275629c7ce804dbb85db82ec91377d59e2`
- Boundary: no study was created; no Development, Bridge, or Final research run was started.

## Exact-equivalence and integration tests

Command:

```text
PYTHONPATH=因子/algobench/src $SIRUI_VENV/bin/python -m pytest -q \
  因子/algobench/tests/test_intraday_ml_ae_representation_cache.py \
  因子/algobench/tests/test_intraday_ml_ae_compute_reuse.py \
  因子/algobench/tests/test_intraday_ml_development_runner.py \
  因子/algobench/tests/test_intraday_ml_final_pipeline.py \
  因子/algobench/tests/test_intraday_ml_protocol_core.py
```

Result: `14 passed in 14.70s` (exit 0).

The dedicated cache test compares independent pre-cache fits with shared-cache fits for both `ae_ridge` and `raw_plus_ae_ridge`, across multiple ridge lambdas. It asserts unchanged candidate logical hashes, exact autoencoder tensors, exact prediction arrays/hashes, one training call for a shared `(context,H,K,seed)`, and distinct entries when any key component changes.

## Full frozen AE candidate-table measurement

The exact record is `PERFORMANCE.json`. All 288 frozen AE checkpoint-groups were rendered and evaluated on the same deterministic server context with and without the cache.

- Candidate count: 288
- Candidate identity logical hash: `50aee65e7f16810f84deb56b1f66fc63f41dea142fbb3c361548145760cbe4cb`
- Reference AE training calls: 288
- Cached AE training calls / entries: 16
- Training-call reduction: exactly 18x
- Reference and cached prediction-map logical hash: `6cb0eef410bb2dabd5e3d4d920606a95dd380b0d7e566061be9d9f54800786a5`
- Every candidate prediction hash equal: true
- Measurement wall time: 3.47773511800915 s → 0.23707082495093346 s (14.669603983235545x on this small fixed context)

Across the 21 frozen inner contexts, the broad-search training count therefore changes from `288 × 21 = 6,048` to `16 × 21 = 336`. The cache stores only the trained model, not the row-sized latent matrix, preventing persistent multi-context latent memory growth.

## Server package identity

- Python 3.14.4
- numpy 2.4.6
- scipy 1.18.0
- scikit-learn 1.9.0
- lightgbm 4.7.0
- xgboost-cpu 3.4.0
- torch 2.13.0
