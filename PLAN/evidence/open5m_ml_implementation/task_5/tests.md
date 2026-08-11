# Task 5 verification

- Command: `python -m pytest 因子/algobench/tests/test_intraday_ml_linear.py -q`
- Result: `8 passed in 2.41s`
- Covered: normalized weighted Ridge normal equation and unpenalized intercept; fold-local lambda-max; Lasso null diagnostic; Elastic Net frozen paths and complexity ordering; convergence/dual-gap checks; label-inaccessible fit API; miniature 3x20 Inner selection to Outer refit/prediction flow.
