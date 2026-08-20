# Unified Event Pre-State Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Implement PLAN §2.5's causal, unified event pre-state schema for every evidence-window order, trade leg, and cancel action.

**Architecture:** Add an AlgoBench event-prestate adapter over one shared snapshot `OrderBook`. Replay context only to initialise the 09:30 book, then for every evidence action capture all `_pre` fields before applying that action; expand a trade into bid/ask action legs so same/opponent depth is well-defined. Feed order-submit pre-state into the formal lifecycle amount-reference and aggressor logic without changing legacy lowlat or grid snapshot paths.

**Tech Stack:** Python 3.10+, pandas, snapshot `OrderBook`, lowlat standard events, pytest.

---

### Task 1: Freeze the causal schema in failing tests

**Files:**
- Create: `因子/algobench/tests/test_event_prestate.py`
- Modify: `因子/algobench/tests/test_formal_lifecycle.py`

**Step 1: Build context plus evidence synthetic events**

Include context orders/trade, evidence order, cancel, trade, later order, M order, and U order.

**Step 2: Assert every current action is absent from its own pre-state**

Check order depth before add, cancel depth before reduction, trade depth/recent-trade stats before execution, and the next action seeing the prior trade.

**Step 3: Assert schema discipline**

All derived fields end in `_pre`; there are no `_post`, FIFO, or `qty_ahead` fields. Context rows are not emitted and `future_forbidden` is not consumed.

**Step 4: Run tests and confirm missing-module failure**

Run from `因子/algobench`: `python -m pytest tests/test_event_prestate.py -q`.

### Task 2: Implement one-book event pre-state replay

**Files:**
- Create: `因子/algobench/src/algobench/event_prestate.py`

**Step 1: Standardise context and evidence events**

Reuse `lowlat.events.standardize_events`; validate one date/code/channel and exact view boundaries.

**Step 2: Restore context without emitting behavior rows**

Apply context events to the same `OrderBook`, retain order references, and reset recent-trade behavior at 09:30.

**Step 3: Capture evidence action state before apply**

Emit BBO, top-N lists/sums, full-depth sums, spread, side-relative depth, imbalance, microprice, action price-level quantity, and recent trade direction/quantity/intensity, all with `_pre` suffixes.

**Step 4: Apply the current action and then update recent-trade state**

Never import or call `snapshot.build_snapshots`; do not emit `_post` diagnostics in the formal table.

### Task 3: Implement formal amount eligibility and lifecycle integration

**Files:**
- Modify: `因子/algobench/src/algobench/formal_lifecycle.py`
- Modify: `因子/algobench/tests/test_formal_lifecycle.py`

**Step 1: Resolve formal order amount reference from submit pre-state**

Use submitted price for L, opponent BBO for M, and same-side BBO for U. Missing or invalid references set `amount_eligible_pre=False` while valid count/qty remain eligible.

**Step 2: Use unified submit pre-state in formal aggressor checks**

Remove the separate BBO sampler from formal lifecycle; retain the independent unclipped quantity ledger.

**Step 3: Run focused causal and lifecycle tests**

### Task 4: Verify and update evidence

**Files:**
- Modify: `PLAN/最初构建因子.md`
- Modify: `因子/algobench/RUN_NOTES.md`

**Step 1: Run AlgoBench full regression and snapshot storage/query tests**

**Step 2: Run lowlat and ClusterLOB causal baseline tests**

**Step 3: Run compileall, diff checks, and protected-path checks**

**Step 4: Update §2.5 and §8.7 evidence accurately**

Keep FIFO/`qty_ahead` explicitly pending and record exact test results.
