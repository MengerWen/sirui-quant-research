# Task 11 verification

- Command: `python -m pytest 因子/algobench/tests/test_intraday_ml_portfolio_attribution.py -q`
- Result: `6 passed in 0.39s`
- Covered: four-combination allowlist; average-tie fractional decile exact mass and Q10-Q1/gross-1 exposure; ex-ante continuous net0/gross1 weights; missing-label no-renormalization; separate churn/round-trip; shared hash sample; complete native/permutation/SHAP/LOFO key coverage; signed 127-factor BY q=0.05 and BH sensitivity-only marker.
