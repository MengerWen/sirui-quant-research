# Open5m no-RF Development Performance v2 Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Make the complete 17-stage, 14-family Open5m user-exclusion Development finish in at most 3 hours without reducing data, folds, or numerical precision. Random Forest and AdaBoost are explicitly excluded by the user-approved contract.

**Architecture:** Replace repeated full-matrix work with shared sufficient statistics, expose fine-grained DAG tasks to a cross-stage resource scheduler, and reserve the single GPU for frozen CUDA backends. Gate formal identity and launch on real-data equivalence, measured resources, and a complete unit-cost admission model.

**Tech Stack:** Python 3.14, NumPy/SciPy/scikit-learn, PyTorch CUDA, XGBoost CUDA, source-built LightGBM-CUDA, pytest, JSON/Parquet evidence, Linux cgroup/guard runtime.

---

### Task 1: Freeze PLAN and declarative v2 contracts

**Files:**
- Modify: `PLAN/2026-08-04-51个count因子机器学习与结构诊断实施计划.md`
- Create: `因子/algobench/configs/intraday_ml_numerical_algorithms_v2_no_rf.json`
- Create: `因子/algobench/configs/intraday_ml_candidate_tables_v4_no_rf.json`
- Create: `因子/algobench/configs/intraday_ml_stage_contracts_v5_no_rf.json`
- Create: `因子/algobench/configs/intraday_ml_performance_admission_v1.json`
- Create: `因子/algobench/configs/NO_RF_RESEARCH_CONTRACT_v2.json`
- Test: `因子/algobench/tests/test_intraday_ml_performance_contract_v2.py`

1. Write failing tests for all non-negotiable contract fields.
2. Add versioned configs and bind their file/logical hashes in one package manifest.
3. Update PLAN conflicts and declare old configs audit-only.
4. Run the focused contract test and existing contract tests.
5. Commit and push the reviewed contract unit; continue implementation unless a new authorization boundary is required. Do not launch formal Development.

### Task 2: Implement shared sufficient statistics and remove prematerialization

**Files:**
- Modify: `因子/algobench/src/algobench/ml/linear_models.py`
- Modify: `因子/algobench/src/algobench/ml/raw_linear_tasks.py`
- Modify: `因子/algobench/src/algobench/ml/raw_linear_execution.py`
- Modify: `因子/algobench/src/algobench/ml/sparse_execution.py`
- Test: linear/raw/sparse execution tests plus new real-data benchmark entrypoint tests.

1. Add failing Gram/objective/continuation tests.
2. Implement chunked float64 sufficient statistics keyed by fold/H.
3. Implement Gram-path Lasso/ElasticNet/Adaptive/SGL/PCR/PLS reuse.
4. Remove transformed-X scratch materialization and repeated validation scans.
5. Add streaming hash/write verification and coefficient-matrix validation prediction.
6. Run local tests and server largest-fold equivalence; commit and push the verified unit, then continue.

### Task 3: Implement fine-grained tasks, calibrated resources, costs, and global DAG scheduling

**Files:**
- Modify: `因子/algobench/src/algobench/ml/development.py`
- Modify: `因子/algobench/src/algobench/ml/family_execution.py`
- Modify: `因子/algobench/src/algobench/ml/execution_contracts.py`
- Modify: `因子/algobench/src/algobench/ml/resource_scheduler.py`
- Modify: controller and progress scripts/tests.

1. Write failing inventory tests for every new task key and AE shared-fit unit.
2. Externalize resource policy and reject missing calibration.
3. Add phase timings and measured cost features.
4. Replace stage barriers with the global parent-ready queue.
   Skip zero-demand token dimensions without file access, and attempt a failed
   resource-request shape at most once per scheduler pass so admission work
   scales with resource shapes rather than pending task count.
   Reserve each ready GPU task's calibrated host CPU tokens with fail-safe
   kernel locks before CPU LPT refill, and verify observed cross-stage CPU/GPU
   overlap instead of assuming it from the cost formula.
5. Benchmark worker counts 1/2/4/6/8/10/12 on real tasks and freeze SMT-adjusted resources.
6. At controller start, measure finite ancestor-cgroup headroom, apply the audited downward-only 8-GiB/25% reserve rule, and reject a capacity below the largest calibrated family token.
7. Verify inventory/progress/ETA cost consistency; commit and push the verified unit, then continue.

### Task 4: Activate frozen GPU backends

**Files:**
- Modify: `因子/algobench/src/algobench/ml/tree_models.py`
- Modify: `因子/algobench/src/algobench/ml/gpu_execution.py`
- Modify: AE execution/builders and environment deployment scripts.
- Create: backend/environment evidence schemas and tests.

1. Add failing CUDA dispatch and no-fallback tests.
2. Use reusable XGBoost QuantileDMatrix with `device=cuda`.
3. Move AE fit/predict tensors to the configured CUDA backend.
4. Build and install the exact hashed LightGBM-CUDA wheel under the sole exception.
5. Require same-backend bitwise repeatability on the real largest fold.
6. Measure GAM CPU/CUDA feasibility and prepare one backend freeze; commit and push the verified unit, then continue.

### Task 5: Rewrite P-spline GAM around small sufficient-statistic systems

**Files:**
- Modify: `因子/algobench/src/algobench/ml/gam.py`
- Modify: `因子/algobench/src/algobench/ml/pspline_execution.py`
- Test: `因子/algobench/tests/test_intraday_ml_pspline_execution.py`

1. Write failing basis-statistic and no-full-rescan tests.
2. Precompute weighted basis cross-products and response terms.
3. Solve the registered penalized normal equations directly from shared small matrices; retain legacy cyclic backfitting only as a real-data equivalence reference.
4. Add batched CPU/CUDA implementations behind the pre-identity backend choice.
5. Verify real-largest-fold predictions/EDF/selection and measure the heaviest unit; commit and push the verified unit, then continue.

### Task 6: Build the real-data cost table and admission decision

**Files:**
- Create: benchmark runner, unit-cost schema, frozen task inventory, and admission validator.
- Produce on server: `BACKEND_FREEZE.json`, `RESOURCE_CALIBRATION.json`, `RESOURCE_PLAN.json`, `PERFORMANCE_ADMISSION.json`.

1. Freeze the exact revision, environment, real data/fold identity, and full task inventory.
2. Benchmark every family’s heaviest configuration on the largest inner fold.
3. Measure CPU scaling, memory tokens, GPU exclusivity, and CPU/GPU overlap.
4. Include the live parent-cgroup headroom artifact and the measured throughput at its effective worker range; parent reclaim throttling is a failed gate, not useful concurrency.
5. Compute the per-family formula, report the deliberately non-overlapped lane sum, and gate on the measured-token overlapped DAG wall projection.
6. If over 3 hours, profile and optimize without changing precision/data/folds. AdaBoost is excluded by the user's 2026-08-18 contract amendment; any HistGBRT scientific-scope change still requires a user decision.
7. When all gates pass, prepare the one-shot identity inputs but do not launch Development without new user authorization.
