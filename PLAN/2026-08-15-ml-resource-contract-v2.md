# Intraday ML Resource Contract V2 Implementation Plan

## Evidence boundary

- Producer revision: `4eeb0f12df07e7cfdfaccd8e99591e0966fe6c49`.
- Use only the frozen `WORKLOAD_MANIFEST.json` and its verified inputs for calibration and recheck.
- Preserve candidate, fold, H, seed, checkpoint, model parameters, selection, and numerical tolerances.
- Keep `run_guarded.py --memory-max 100G`, global dispatch slots 12, library threads 1, and swap 0.
- Treat the failed 200k-row AE CPU/GPU equivalence case as a correctness disqualification of the GPU route, not as a successful performance result.

## Contract changes

1. Add failing tests for the measured V2 policy: raw max concurrency 10, RandomForest outer concurrency 12 with `n_jobs=1`, P-spline max concurrency 1, and CPU-only AE cohorts with no GPU token.
2. Add failing validation tests for an empty GPU allowlist/workers 0/device `cpu`, while retaining a documented GPU identity and zero admission budget in the runtime record.
3. Update the immutable family policies and runtime contract with the minimum measured changes. Do not change any scientific task identity or numerical implementation.
4. Route the autoencoder development batch through the contract-selected CPU device and make CUDA preflight conditional on an admitted GPU family.
5. Update the resource-plan validator and V2 calibration artifact builder so emitted plans distinguish measured observations, mechanical extrapolations, rejected AE GPU evidence, uncertainty, and the separate resource/twelve-hour verdicts.
6. Run targeted tests first, then the complete intraday ML suite, compile checks, `git diff --check`, and numerical-equivalence tests.
7. Commit and push the calibration branch, fast-forward `origin/main` only if it still equals BASE_SHA, deploy the exact resource revision, and recheck selected/lower-adjacent configurations with the original workload manifest.

## Server recheck matrix

- raw: 8 and selected 10 workers;
- RandomForest: 10 and selected 12 outer workers, model `n_jobs=1`;
- P-spline: selected 1 and adjacent 2;
- boosting: mixed mode;
- AE: CPU exclusive only; GPU overlap is rejected/not approved;
- full mixed: explicit frozen CPU family inventory, no GPU admission;
- validate hashes/equivalence, guard status, memory/swap/throttling, tail utilization, orphan processes, and clean exact server revision.
