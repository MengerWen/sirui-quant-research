# Server batch verification

Shared venv: `/home/wenjie/hdd-store/.venvs/sirui`.

```text
$SIRUI_VENV/bin/python -m pytest -q \
  test_intraday_ml_compute_reuse.py test_intraday_ml_ae_compute_reuse.py \
  test_intraday_ml_autoencoders.py test_intraday_ml_advanced_sparse.py \
  test_intraday_ml_ae_representation_cache.py \
  test_intraday_ml_pca_representation_cache.py \
  test_intraday_ml_pspline_reuse.py test_intraday_ml_contract.py \
  test_intraday_ml_compute_benchmark.py
...................................                                      [100%]
35 passed in 15.14s
```

Optimized smoke command:

```text
$SIRUI_VENV/bin/python scripts/benchmark_intraday_ml_compute.py run-optimized \
  --subset-root .../subset_v3 --output-root .../optimized_reuse_v1 \
  --baseline-results .../baseline_v1_attempt8/BENCHMARK_RESULTS.json
{"all_inputs_equal": true, "all_non_pspline_results_equal": true,
 "benchmark_wall_seconds": 210.80672074155882, "task_count": 78}
```

Versions: Python 3.14.4; numpy 2.4.6; scipy 1.18.0; scikit-learn 1.9.0; lightgbm 4.7.0; xgboost 3.4.0; torch 2.13.0+cu130.

No study was created, no Final label capability was opened, and no formal research stage ran.
