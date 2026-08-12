# Intraday ML compute-configuration final acceptance

All decision-bearing commands ran on `dataserver-1` in `/home/wenjie/hdd-store/.venvs/sirui`; no study or formal Development/Bridge/Final run was created.

## Environment

- Python 3.14.4; numpy 2.4.6; scipy 1.18.0; scikit-learn 1.9.0; LightGBM 4.7.0; XGBoost 3.4.0; torch 2.13.0+cu130; shap 0.52.0.
- NVIDIA RTX A6000 46,068 MiB, driver 595.71.05, compiled CUDA 13.0.
- Environment manifest SHA256: `c396a645b04791c4386a2f383b4f3110e4e2d6b4f50ba53b51a0ac1d9475e43d`.

## Server tests

- Compute reuse/runtime/resource scheduler: `12 passed in 24.05s`.
- Complete intraday ML test selection: `126 passed in 58.89s`.
- Production granularity: nonlinear has 49 real tasks (7 family cohorts times 6 outer folds plus final selection), so a nonempty queue can consume all 12 CPU slots. Fold arrays and weight vectors are each materialized once through process-locked immutable mmap caches, then removed with scheduler shards after successful merge.
- Full algobench repository diagnostic: `1353 passed, 2 skipped, 4 failed`. The four failures are pre-existing and outside this ML task: two server-libm ULP mismatches in the separately frozen formal-response vector kernel, and two already documented historical label-resume blob mismatches (`31a46d...` frozen versus current `0bcb85...`). No task file participates in those failures.

## Server canaries

- XGBoost 728k: 1/4/8/12 worker walls 1160.690/330.845/214.418/126.978 s; 12-v-1 speedup 9.1408x; average effective CPU 9.7526 cores; all serial/parallel hashes exact; guard peak 24,741,523,456 bytes; memory-event deltas and swap zero.
- P-spline 336k: selected concurrency 2 under the fastest-within-5%-lowest-resource rule; all hashes exact. Full 800k row-block fit: 48.4721 s and 10,913,476 KiB peak RSS.
- AE 800k: CPU 649.899 s, GPU 22.2358 s, 29.2276x; repeated GPU state/prediction/epoch exact; mean GPU utilization 50.4896%; peak 1,243 MiB by nvidia-smi.
- CAE 32k CPU: two 200-epoch runs have exact beta/factors/reconstruction/objective-history hashes; role is `historical_structure_reconstruction`, prediction eligibility false; both guards exit zero with no memory events or swap.
- Mixed scheduler: serial/parallel P-spline, XGBoost and AE hashes equal; recovery test preserves completed tasks and immutable identity.

## Frozen outputs

- RESOURCE_CALIBRATION SHA256: `974764435f3ef6a29c6a103a39c26e0b9a9dffaa5d8d2d6886bbf4da7dbc6ad0`.
- RESOURCE_PLAN SHA256: `8e1d1cb63813e6b396b2500fc286387160453ffd7ef7b47a4cc8a5f7d82b3d9c`.
- COST_MODEL SHA256: `a6d485dbb1f70824af153dbcba4eca23c61e43ccc96960c3570abd6e20bba12d`.
- PROFILE_REPORT SHA256: `27219227bbcf2df9407f460ffedeacc592f36baa30fb63affb719da4f19de5d3`.
- A/B/C/D all pass; conservative full Development projection is 22.2815301 hours, below T*=24 hours.
