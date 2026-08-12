# §2.2 AE monitor early stopping — server evidence

- Server: `dataserver-1`
- Shared environment: `/home/wenjie/hdd-store/.venvs/sirui`
- Tested revision: `199a8037e62ad5307608ec1b73bc56d7eb44a10e`
- Boundary: no study was created; no Development, Bridge, or Final research run was started.

## Exact-equivalence tests

Command:

```text
PYTHONPATH=因子/algobench/src $SIRUI_VENV/bin/python -m pytest -q \
  因子/algobench/tests/test_intraday_ml_ae_compute_reuse.py \
  因子/algobench/tests/test_intraday_ml_protocol_core.py
```

Result: `10 passed in 18.85s` (exit 0).

The dedicated test retains the prior 100-epoch monitor as a reference seam. With deterministic algorithms and frozen thread count, it asserts the same selected epoch, exact equality of the consumed monitor-loss prefix, exact model state hash, `torch.equal` for every parameter, and `np.array_equal` for final outputs.

## Independent early-stop measurement

The exact record is `PERFORMANCE.json`.

- Reference monitor epochs: 100
- Optimized monitor epochs: 11
- Selected epoch: 1 for both paths
- Required/compared loss prefix: 11 entries
- Monitor prefix exact: true
- Final model state hash for both paths: `b310cc230895444ef7cd6618c737372b5927b5d3d8615fc0abf6400a4c1657c1`
- Every final parameter bitwise equal: true
- Reference wall time: 0.290693833027035 s
- Optimized wall time: 0.010460698045790195 s
- Speedup for this deterministic plateau case: 27.78914291900643x

The optimization does not reuse the screening model. It still rebuilds from the frozen seed and performs the unchanged full-data refit for exactly the selected epoch count, so discarded monitor epochs cannot alter the final random stream or parameters.

## Server package identity

- Python 3.14.4
- numpy 2.4.6
- scipy 1.18.0
- scikit-learn 1.9.0
- lightgbm 4.7.0
- xgboost-cpu 3.4.0
- torch 2.13.0
