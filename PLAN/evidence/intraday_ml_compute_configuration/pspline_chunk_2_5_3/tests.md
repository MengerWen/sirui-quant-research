# Server verification

Revision: `eb2cd1d7799b23baea745b67a50b8d21d1e9bc34`

Shared environment versions: Python 3.14.4; numpy 2.4.6; scipy 1.18.0; scikit-learn 1.9.0; lightgbm 4.7.0; xgboost 3.4.0; torch 2.13.0+cu130.

Targeted server suite:

```text
$SIRUI_VENV/bin/python -m pytest -q test_intraday_ml_contract.py test_intraday_ml_pspline_reuse.py
...........                                                              [100%]
11 passed in 52.49s
```

Final numerical probe used 100,000 distinct existing Development rows, 127 features, knots=8, lambda=0.1, and a 50,000-row block. Its input logical hash is `8b6bd31bd4ee4006c4f1626ad7bee797e432a872c65325e5490b1f305c07316d`.

Final full-scale resource probe used 800,000 distinct existing Development rows. `/usr/bin/time -v` independently confirmed maximum RSS `10,913,476 KiB`, swaps `0`, and exit status `0`.

Server implementation SHA-256 values:

```text
f3c166ddd6f9a4182c6bad841933712fd7bda618640a4c879434ee1e29551170  因子/algobench/src/algobench/ml/gam.py
9b93452819eecaaf956922bceec19fd8a0115aeb624daf24b88434bcee3c9587  因子/algobench/src/algobench/ml/development.py
900039a582abb812b56569aef9598b8a30fa56e068b89f48deece6df565d281a  因子/algobench/src/algobench/ml/contracts.py
8ba0fc40a4a8eca91eda7769258b2240dd466d7c46e6fb18bec1a2182ec8639a  因子/algobench/configs/intraday_ml_numerical_algorithms_v1.yaml
d08aa253e584bdc49ebce3c2f894861d68c47371638ebe3c0e2d505c5be3fb2e  scripts/benchmark_intraday_ml_pspline_chunk.py
```

Research boundary: `study_id=null`; no study was created, no Final capability was opened, and no formal research run was started.
