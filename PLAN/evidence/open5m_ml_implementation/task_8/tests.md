# Task 8 verification

- Command: `python -m pytest 因子/algobench/tests/test_intraday_ml_advanced_sparse.py -q`
- Result: `6 passed in 2.44s`
- Covered: Adaptive Lasso fixed preliminary Ridge lambda=1.0/no-validation API/penalty ranges; five-group exhaustive Sparse Group Lasso with sqrt(group-size) proximal penalty, monotone restart and KKT gate; explicit Spike-and-Slab deferred record with no substitute estimator.
