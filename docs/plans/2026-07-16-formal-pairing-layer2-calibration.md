# Formal Pairing, Layer-2 Scorers, and Kernel Calibration Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Build a reusable scale-free cancel/replacement candidate artifact, implement PLAN layer-2 factors 10–21 except 16 plus the pairing-based random-cancel control, and provide an order-flow-only training-period calibration entry point.

**Architecture:** `formal_pairing.py` owns candidate construction, component-table persistence, edge scoring, and the three matching solvers. `formal_engine.py` builds this table once beside lifecycle/pre-state and gives scorer outputs a cancellation-time observability anchor. `formal_scorers.py` applies frozen parameters at scoring time, including group conservation for split/merge/burst logic. A standalone server script reads only persisted candidate artifacts from the registered training period and writes a frozen overlay plus a Markdown/plot report; when that overlay does not exist, the preregistered factors remain `pending_calibration`.

**Tech Stack:** Python 3.10+, pandas, NumPy, SciPy, PyYAML, matplotlib, pytest, parquet/pyarrow.

---

### Task 1: Candidate component artifact and matching solvers

**Files:**
- Create: `因子/algobench/src/algobench/formal_pairing.py`
- Modify: `因子/algobench/src/algobench/formal_engine.py`
- Modify: `因子/algobench/src/algobench/paths.py`
- Test: `因子/algobench/tests/test_formal_pairing.py`

**Steps:**

1. Write failing synthetic tests for cancel-first, replace-first overlap validity, segment boundaries, deterministic local-best selection, mutual-best, global one-to-one, and parquet round-trip.
2. Run the focused tests and record the expected import/attribute failures.
3. Implement the scale-free schema, wide crop, legality checks, exact cancel-event/residual quantities, cancellation pre-spread, and deterministic solvers.
4. Attach the component table to `SharedArtifacts`, persist it under `SIRUI_OUTPUT_ROOT` during day runs, and rerun focused tests.

### Task 2: Layer-2 scorers and cancellation anchors

**Files:**
- Modify: `因子/algobench/src/algobench/formal_engine.py`
- Modify: `因子/algobench/src/algobench/formal_scorers.py`
- Test: `因子/algobench/tests/test_formal_pairing.py`
- Test: `因子/algobench/tests/test_formal_scorers.py`

**Steps:**

1. Write failing known-answer tests for factor 10 sequence variants, factor 13 single price penalty, factors 14/15 buy/sell directions, factor 17/18 total-quantity conservation, factor 19 cancel-first marketability/execution, factor 20 geometric mean, factor 21 cluster conservation, and pairing-based random cancellation.
2. Add scorer parameters for quantity/price kernels and weights without changing the stored candidate table.
3. Implement pair evidence assignment to both orders with per-order maximum capping and cancellation-time horizon anchors.
4. Implement split/merge/burst group scoring and register only preregistered local-best specifications.
5. Run focused scorer and engine tests.

### Task 3: Frozen calibration overlay and server entry point

**Files:**
- Create: `scripts/calibrate_kernel_scales.py`
- Modify: `因子/algobench/src/algobench/formal_engine.py`
- Modify: `因子/algobench/src/algobench/paths.py`
- Modify: `PLAN/factor_preregister.yaml`
- Test: `因子/algobench/tests/test_calibrate_kernel_scales.py`
- Test: `因子/algobench/tests/test_formal_engine.py`

**Steps:**

1. Write failing tests enforcing the fixed 2020-01-01–2022-12-31 training split, forbidden label/return columns, deterministic permutation, scale calculations, and frozen-overlay loading.
2. Implement conditional time quantiles, real-versus-permuted quantity separation, tick/spread scales, atomic YAML/report/plot output, and provenance hashes.
3. Keep the production catalog pending when `configs/params_set01_frozen.yaml` is absent; merge only pending parameter values when a valid frozen overlay exists.
4. Append a pairing-based `ctrl_random_cancel` preregistration version without deleting or rewriting the historical simple version.
5. Run calibration and preregistration validation tests with synthetic candidate data.

### Task 4: Verification and evidence bookkeeping

**Files:**
- Modify: `PLAN/最初构建因子.md`
- Modify: `因子/algobench/RUN_NOTES.md`

**Steps:**

1. Run focused tests for pairing, layer-2 scorers, calibration, formal engine, naming, aggregation, and preregistration.
2. Run the complete AlgoBench offline suite.
3. Record exact pass/skip counts and elapsed times in `RUN_NOTES.md`.
4. Update the corresponding PLAN status blocks with accurate local-versus-server evidence and keep real-data calibration explicitly pending until the server script is run.

No Git commit, push, branch change, upper-repository edit, Doris query change, legacy factor rewrite, or historical attention-output overwrite is part of this plan.
