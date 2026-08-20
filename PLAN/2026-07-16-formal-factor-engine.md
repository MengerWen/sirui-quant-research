# Formal Factor Engine Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use `Code` workflow to implement this plan task-by-task. Do not commit or create a worktree; the user explicitly requires review of submodule working-tree changes.

**Goal:** Build the shared first-hour formal factor engine, implement 13 order-level scorers, and verify every formula and the daily wide-panel contract entirely offline.

**Architecture:** Split orchestration from formulas. `formal_engine.py` builds `EventWindows`, `event_prestate_v1`, and `lifecycle_v1` once per stock-day, exposes immutable shared artifacts to a scorer registry, applies factor-specific right-censoring and `formal_aggregation`, and writes one all-stock daily shard plus telemetry. `formal_scorers.py` contains pure scorers that read shared lifecycle/prestate artifacts only; no scorer receives or scans raw events.

**Tech Stack:** Python 3.10+, pandas, PyArrow/Parquet, PyYAML, pytest, existing AlgoBench formal modules.

---

### Task 1: Freeze engine and registry contracts

**Files:**

- Create: `因子/algobench/src/algobench/formal_engine.py`
- Modify: `因子/algobench/src/algobench/formal_lifecycle.py`
- Modify: `因子/algobench/src/algobench/paths.py`
- Test: `因子/algobench/tests/test_formal_engine.py`

1. Write failing tests for one-time shared artifact construction, YAML aggregation-family loading, pending/blocked skip telemetry, hashes, daily all-stock sort/write, and path resolution.
2. Add an optional prebuilt `event_prestate` input to `build_formal_lifecycle` so the engine does not construct it twice; preserve the existing default API and tests.
3. Implement immutable scorer registration, preregistration catalog, shared artifacts, engine configuration/result/telemetry types, factor observability, formal aggregation, diagnostic fields, and atomic daily shard/telemetry writes.
4. Run the focused engine/lifecycle/path tests.

### Task 2: Implement the 13 scorers

**Files:**

- Create: `因子/algobench/src/algobench/formal_scorers.py`
- Test: `因子/algobench/tests/test_formal_scorers.py`
- Modify: `PLAN/factor_preregister.yaml`

1. Build small causal synthetic event sequences and write known-answer tests for each scorer's order vector.
2. Assert literal count/qty/amount weighted results for every scorer, including explicit NaN for structurally indeterminable orders.
3. Implement lifecycle scorers 1–7, execution scorers 22–25, and both controls using only `SharedArtifacts`.
4. Register each scorer's submit-time H_k anchor and required parameters.
5. Append an auditable YAML implementation-version record for the simplified `ctrl_random_cancel` criterion; do not rewrite the frozen formal records or pretend pending calibration is complete.
6. Run scorer and preregistration tests.

### Task 3: End-to-end synthetic stock-day and documentation evidence

**Files:**

- Test: `因子/algobench/tests/test_formal_engine.py`
- Modify: `PLAN/最初构建因子.md`
- Modify: `因子/algobench/RUN_NOTES.md`

1. Derive an in-memory synthetic calibration document from the real YAML and run all 13 scorer registrations on one synthetic stock-day.
2. Assert exactly the YAML formal share columns, factor-specific exclusion of indeterminable/right-censored orders, diagnostic coverage/activity fields, hashes, and daily Parquet/telemetry round-trip.
3. Run focused tests, full AlgoBench offline regression, compileall, `git diff --check`, absolute-path scan, and red-line module diff checks.
4. Update the relevant PLAN status blocks with evidence paths and append exact measured test counts/timings to RUN_NOTES.

