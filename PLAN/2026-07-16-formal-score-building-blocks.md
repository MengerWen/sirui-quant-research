# Formal Score Building Blocks Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Implement PLAN §1, §3.1–§3.8, and §8.5 as tested pure functions without changing legacy score-v0 outputs.

**Architecture:** Put scalar formulas and hard-boundary logic in `formal_primitives.py`, evidence/right-censoring/aggregation in `formal_aggregation.py`, and twelve-dimensional names in `formal_naming.py`. All inputs are in-memory values or DataFrames; no storage or query path is added.

**Tech Stack:** Python 3.10+, dataclasses, math, pandas, pytest.

---

### Task 1: PLAN §3 scalar primitives

**Files:**
- Create: `因子/algobench/src/algobench/formal_primitives.py`
- Create: `因子/algobench/tests/test_formal_primitives.py`

1. Write equation-level tests for `sat`, wall/event/hybrid time kernels and hard boundaries.
2. Run the test file and confirm import failure.
3. Implement validated pure functions, including an explicit not-implemented activity-rate interface.
4. Add known-answer tests for C/E/U, event cancel quantity, Kq, price distance/Kp/G, Kbbo, marketability, execution speed, and both link scores.
5. Run the file and require all tests to pass.

### Task 2: Evidence assignment and unified aggregation

**Files:**
- Create: `因子/algobench/src/algobench/formal_aggregation.py`
- Create: `因子/algobench/tests/test_formal_aggregation.py`

1. Write failing tests that assign direct, pair, and chain evidence and expect a capped per-order maximum.
2. Write a four-order known-answer test for count/qty/amount shares, all three coverages, activities, determinable totals, and window totals.
3. Add a threshold test proving low coverage yields NaN rather than zero independently by aggregation.
4. Implement immutable evidence records, coverage thresholds, result records, and the pure DataFrame aggregator.
5. Run the aggregation tests and require exact/approximate expected values.

### Task 3: Factor horizon and right censoring

**Files:**
- Modify: `因子/algobench/src/algobench/formal_aggregation.py`
- Modify: `因子/algobench/tests/test_formal_aggregation.py`

1. Test the closed-form `K_t=0.01` horizon and exact `anchor + H <= 10:30` boundary.
2. Test registry duplicate rejection and the generated `observable_for_<logic>` column.
3. Implement `HorizonSpec`, immutable registry construction, and vector observability generation without reading future events.
4. Run the aggregation tests.

### Task 4: Twelve-dimensional formal names

**Files:**
- Create: `因子/algobench/src/algobench/formal_naming.py`
- Create: `因子/algobench/tests/test_formal_naming.py`

1. Test the exact PLAN example and token count/order.
2. Test explicit `_na` dimensions, `decomp_raw`, mandatory `score_v1`, and rejection of empty/legacy tokens.
3. Implement a frozen spec and generator with prefix/token validation.
4. Run the naming tests.

### Task 5: Regression and documentation

**Files:**
- Modify: `PLAN/最初构建因子.md`
- Modify: `因子/algobench/RUN_NOTES.md`

1. Run the three new test files together, then the complete AlgoBench suite.
2. Run snapshot, lowlat, and clusterlob regressions relevant to shared lifecycle/pre-state behavior.
3. Run `compileall` and `git diff --check`; verify Doris gateway, legacy factor files, and historical attention outputs are untouched.
4. Update §3 mapping statuses and §8.5 with exact evidence paths and test counts; append RUN_NOTES.

