# §2.1 date-balanced decay weight reuse — server evidence

- Server: `dataserver-1`
- Shared environment: `/home/wenjie/hdd-store/.venvs/sirui`
- Tested revision: `ecb1c04e51f5952551b75a7949be364575780667`
- Boundary: no study was created; no Development, Bridge, or Final research run was started.

## Exact-equivalence and regression tests

Command:

```text
PYTHONPATH=因子/algobench/src $SIRUI_VENV/bin/python -m pytest -q \
  因子/algobench/tests/test_intraday_ml_compute_reuse.py \
  因子/algobench/tests/test_intraday_ml_protocol_core.py
```

Result: `11 passed in 5.38s` (exit 0).

The dedicated test embeds the pre-change implementation and, for every frozen half-life, asserts exact equality of ages, raw weights, normalization mean, normalized weights, their logical hash, fitted weighted-ridge parameters, and predictions. It also verifies that the cache is scoped by fold-date hash and half-life, returns the identical read-only array on a hit, and does not alias a different fold or half-life.

## 800,000-row server performance measurement

The pre-change and post-change implementations were run on the same 800,000 rows and 272 dates at H=120 in the shared environment. The exact record is `PERFORMANCE.json`.

- Old wall time: 7.11939166393131 s
- New wall time: 0.042173488065600395 s
- Speedup: 168.81201888867184x
- Contract target: under 0.100 s — pass
- Old/new output hash: `06fa08e3937b6af5cb45eea0fec3ec4a2d345ee926a0f2a40a1f8bdb65a8bf0`
- Exact array/scalar equality: true

An intermediate object-dtype implementation was exact but took 0.2470267121680081 s and therefore failed the performance target. Profiling isolated object comparison inside `np.unique`; encoding each frozen Python `date` as its monotonic ordinal reduced unique to its integer path while preserving date order and every output bit.

## Server package identity

- Python 3.14.4
- numpy 2.4.6
- scipy 1.18.0
- scikit-learn 1.9.0
- lightgbm 4.7.0
- xgboost-cpu 3.4.0
- torch 2.13.0
