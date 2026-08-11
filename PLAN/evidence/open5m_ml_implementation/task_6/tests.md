# Task 6 verification

- First run: 6 pass / 1 fail because an isotropic synthetic fixture did not guarantee signal loading in top-5 PCs; fixture repaired to a known descending covariance spectrum.
- Final command: `python -m pytest 因子/algobench/tests/test_intraday_ml_structural.py -q`
- Final result: `7 passed in 2.41s`
- Covered: exact weighted covariance eigendecomposition/full spectrum/effective dimension, equal-date structural weighting, Hungarian sign alignment, fold-local PCR→weighted Ridge, weighted PLS integer-replication equivalence and validation-y inaccessible API, diagnosis-only artifact gate.
