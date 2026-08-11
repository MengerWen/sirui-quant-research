# Task 3 verification

- Command: `python -m pytest 因子/algobench/tests/test_intraday_ml_preprocessing.py -q`
- Result: `9 passed in 0.50s`
- Covered: MAD/IQR/std fallback, numeric constants, finite/missing/zero semantics, clip10 and Development-only no-clipping, target invalidation, 127-factor whole-day invalidation, no cross-date state, fractional boundary ties, tail shares and concentration.
