# Task 7 verification

- Initial P-spline fixture used a strong approved penalty and missed its synthetic correlation assertion; prediction centering was audited and fixed, then the fixture used the approved weak penalty to test nonlinear recovery.
- Final command: `python -m pytest 因子/algobench/tests/test_intraday_ml_nonlinear.py -q`
- Final result: `6 passed in 7.18s`
- Covered: Tree/RF weighted-leaf parameters and sample weights, Ada public staged predictions, HistGBRT count-leaf exception/warm checkpoints/no early stopping, proper second-difference P-spline/EDF, exact 16-row LightGBM/XGBoost tables, distinct deterministic seeds, CPU-only configs, fail-closed dependency/schema preflight.
