# Task 0 verification

Command: `PYTHONPATH=因子/algobench/src python -m pytest 因子/algobench/tests/test_intraday_ml_contract.py -q`

Result: `7 passed in 1.08s`, exit code 0.

Independent double load produced identical logical hashes:

- main: `11db316bb77807cd79e01fcba5ac09d37db45acacbb61ded145b2c28f2393969`
- candidates: `8d1bdd9ff4340c9042e8ec7dad3a381f05ed8d8a6a0af5043a246b912e25bdf6`
- numerical: `51a3b4a212b2b1d299a4030634fe71f8f6b7fbd214c50b3a62f94a66fadb8f3b`
- stages: `338d4885ffdf319601a77c8136c65990a6237b6e33a06648d6219bfe6202585c`

The first test run failed on unquoted YAML dates and IPCA error precedence; both were repaired in-scope and the successful rerun is the advancing review.
