# Task 2 verification

- Command: `python -m pytest 因子/algobench/tests/test_intraday_ml_contract.py 因子/algobench/tests/test_intraday_ml_data.py -q`
- Result: `12 passed in 10.03s`
- `git diff --check`: exit 0
- Formal source read-only preflight parent: `../task_1/PREFLIGHT_PROPOSAL.json`

The miniature fixture covers duplicate keys, unmatched joins, inventory and role/projection drift, cross-date schema drift, label identity drift, restricted-label capability denial, projected 127-column shards, and atomic manifests. The formal dataset is intentionally not materialized before exact-revision deployment; Task 15 invokes this builder under the approved source/environment capability.
