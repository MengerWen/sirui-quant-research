# Historical Baselines and Factors 8/9 Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use `Code` to implement this plan task-by-task. Do not commit; the user requires workspace-only changes.

**Goal:** Build leakage-safe date-versioned historical baselines, add the activity-rate clock primitive, and enable formal scorers 8 and 9 with fail-closed baseline validation.

**Architecture:** A pure AlgoBench baseline module owns schemas, causal estimation, persistence, and lookup. `scripts/build_hist_baselines.py` is a server entry point over normalized offline artifacts. The formal engine injects only the current stock-day baseline bundle into registered scorers and rejects non-prior versions.

**Tech Stack:** Python 3.11+, pandas, NumPy, PyArrow parquet, pytest, existing AlgoBench formal engine/aggregation/naming.

---

### Task 1: Baseline schemas and causal builder

**Files:**
- Create: `因子/algobench/src/algobench/historical_baselines.py`
- Create: `scripts/build_hist_baselines.py`
- Modify: `因子/algobench/src/algobench/paths.py`
- Test: `因子/algobench/tests/test_build_hist_baselines.py`

1. Write synthetic activity/cancel/lifetime observations with known prior-day medians.
2. Assert target-day values are excluded and fallback rows carry `calib_histmed_liqfallback`.
3. Implement strict training-only `d' < d` estimation and dated parquet/manifest writers.
4. Run `pytest -q 因/algobench/tests/test_build_hist_baselines.py` and require all tests to pass.

### Task 2: Activity-rate time primitive and naming registration

**Files:**
- Modify: `因子/algobench/src/algobench/formal_primitives.py`
- Modify: `因子/algobench/src/algobench/formal_naming.py`
- Modify: `因子/algobench/tests/test_formal_primitives.py`
- Modify: `因子/algobench/tests/test_formal_naming.py`

1. Replace the reserved `NotImplementedError` test with scalar and bucket-schedule `Delta tau` known answers.
2. Add activity distance/kernel fields while preserving wall/event/hybrid semantics.
3. Register `clock_activity` without altering existing formal columns.
4. Run the focused primitive/naming tests.

### Task 3: Engine baseline contract and scorers 8/9

**Files:**
- Modify: `因子/algobench/src/algobench/formal_engine.py`
- Modify: `因子/algobench/src/algobench/formal_scorers.py`
- Modify: `PLAN/factor_preregister.yaml`
- Modify: `因子/algobench/tests/test_formal_scorers.py`
- Modify: `因子/algobench/tests/test_formal_engine.py`

1. Add failing tests for missing-baseline blocking, same/future-date rejection, factor 8 positive excess, and factor 9 score shape.
2. Extend scorer registration and parameter/calibration plumbing.
3. Implement scorer 8 over minute-side cancel intensity and scorer 9 over the conditional lifetime CDF.
4. Append fallback calibration specifications; do not mutate existing registered column names.
5. Run focused scorer/engine/preregister tests.

### Task 4: Evidence and regression

**Files:**
- Modify: `PLAN/最初构建因子.md`
- Modify: `因子/algobench/RUN_NOTES.md`

1. Run the focused suite and then the full offline AlgoBench suite.
2. Record exact pass/skip counts and honest server-pending boundaries.
3. Update the relevant PLAN status labels with code/test evidence paths.
4. Confirm `git diff` is restricted to the submodule workspace and contains no absolute Windows/server business paths.
