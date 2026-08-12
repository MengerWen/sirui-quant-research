# §2.4 weighted PCA reuse — server evidence

- Server: `dataserver-1`
- Shared environment: `/home/wenjie/hdd-store/.venvs/sirui`
- Tested revision: `9db61f7e4a2de8b728c7153fc4c05c95792743bb`
- Boundary: no study was created; no Development, Bridge, or Final research run was started.

## Exact-equivalence and integration tests

Command:

```text
PYTHONPATH=因子/algobench/src $SIRUI_VENV/bin/python -m pytest -q \
  因子/algobench/tests/test_intraday_ml_pca_representation_cache.py \
  因子/algobench/tests/test_intraday_ml_structural.py \
  因子/algobench/tests/test_intraday_ml_ae_representation_cache.py \
  因子/algobench/tests/test_intraday_ml_development_runner.py \
  因子/algobench/tests/test_intraday_ml_final_pipeline.py
```

Result: `13 passed in 15.10s` (exit 0).

The dedicated test compares independent decompositions against one shared decomposition across multiple K and ridge lambdas. It asserts exact PCA mean/eigenvalue/component arrays, exact ridge coefficients/intercept, unchanged candidate logical identity, and exact prediction arrays/hashes.

## Full frozen PCR candidate-table measurement

The exact record is `PERFORMANCE.json`. All 180 frozen PCR checkpoint-groups were evaluated with and without reuse. Each H received its own exact date-decay weights.

- Candidate count: 180
- Candidate identity logical hash: `eb7700e105441df17471dfcfedc9dfda635fa59fda7f03191fb9afee0c8f6724`
- Reference full PCA calls: 180
- Cached full PCA calls / entries: 4
- Decomposition-call reduction: exactly 45x
- Reference and cached prediction-map logical hash: `514c790bfd57c1ea5f8eb9e2f12e2e54e21ad97ebaf7831c04a250d2a0066562`
- Every candidate prediction hash equal: true
- Measurement wall time: 0.2271668561734259 s → 0.02482018107548356 s (9.152505998347158x on this small fixed context)

Across the 21 frozen inner contexts, broad-search full decompositions change from `180 × 21 = 3,780` to `4 × 21 = 84`. Cached `PCAResult` values are small 127-dimensional decompositions; K-specific scores and all ridge fits remain candidate-local.

## Server package identity

- Python 3.14.4
- numpy 2.4.6
- scipy 1.18.0
- scikit-learn 1.9.0
- lightgbm 4.7.0
- xgboost-cpu 3.4.0
- torch 2.13.0
