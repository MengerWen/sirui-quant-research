# Task 12 verification

- Command: `python -m pytest 因子/algobench/tests/test_intraday_ml_pbo.py -q`
- Result: `4 passed in 0.33s`
- Covered: chronological N=8 remainder allocation; N=8/K=4 70 CSCV splits and ascending average-rank logit/PBO; S<10, T<80, incomplete matrix not-estimable gates; N=8/K=2 28 splits/7 paths formula while model-level CPCV runner remains disabled/deferred.
