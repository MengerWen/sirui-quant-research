# Queue FIFO And Queue Scorers Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Add causal price-time FIFO `qty_ahead_pre`, factors 16 and 43, and a blocked factor-34 chain-artifact registration without adding a data-access path.

**Architecture:** Extend the existing `event_prestate_v1` replay with two incremental Fenwick layers: compressed price-level totals for price priority and append-only per-level FIFO totals for time priority. Scorers consume only `SharedArtifacts`; factor 34 is registered but skipped by its preregistered blocked status until Prompt 9 provides the chain artifact.

**Tech Stack:** Python, pandas, pytest, existing AlgoBench formal replay/pairing/aggregation APIs.

---

### Task 1: Specify FIFO behavior with synthetic tests

**Files:**
- Modify: `因子/algobench/tests/test_event_prestate.py`

1. Add one stock-day event tape with same-level orders, partial trade, front cancellation, full cancellation, and same-price repost.
2. Assert every relevant action's exact `qty_ahead_pre`, including the repost's tail position.
3. Run `pytest 因子/algobench/tests/test_event_prestate.py -q`; expect the new test to fail before implementation.

### Task 2: Implement incremental price-time FIFO

**Files:**
- Modify: `因子/algobench/src/algobench/event_prestate.py`

1. Add dynamic Fenwick-backed per-level FIFO state and compressed per-side price totals.
2. Query `qty_ahead_pre` before every emitted order/trade/cancel action.
3. Apply clipped trade/cancel reductions after materializing all legs of the event.
4. Keep terminal orders in append-only FIFO history so a same-price repost joins the tail.
5. Re-run the event-prestate tests; expect all to pass.

### Task 3: Add queue scorers and blocked chain registration

**Files:**
- Modify: `因子/algobench/src/algobench/formal_engine.py`
- Modify: `因子/algobench/src/algobench/formal_scorers.py`
- Modify: `PLAN/factor_preregister.yaml`
- Modify: `scripts/validate_preregister.py`
- Modify: `因子/algobench/tests/test_formal_layer2_scorers.py`
- Modify: `因子/algobench/tests/test_formal_engine.py`
- Modify: `因子/algobench/tests/test_validate_preregister.py`

1. Add `c_queue` parameter resolution.
2. Add factor 16 known-answer test for `L^(-p) * sat((A_old-A_new)+/A_old; c_queue)`.
3. Add factor 43 Response test using registered `queue_ahead_increase_fraction_v1` normalization.
4. Register factor 34 with a fail-closed scorer and `chain` dependency, while all factor-34 aggregation records remain blocked until Prompt 9.
5. Run focused scorer, engine, and preregister tests.

### Task 4: Verify and record evidence

**Files:**
- Modify: `PLAN/最初构建因子.md`
- Modify: `因子/algobench/RUN_NOTES.md`

1. Run the complete offline AlgoBench test suite.
2. Record exact pass counts and elapsed time in `RUN_NOTES.md`.
3. Update PLAN sections 2.5, 4.16, 4.34, and 4.43 with evidence paths and honest ready/blocked/calibration status.
4. Inspect `git diff --check` and `git status --short`; do not commit or push.
