# Formal Lifecycle Schema Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Build the PLAN §2.3 formal `[09:30,10:30)` order lifecycle and trade-aggressor schema from the three in-memory event views without changing legacy lifecycle outputs.

**Architecture:** Add an AlgoBench-only formal lifecycle module that accepts `EventWindows`, replays only `context_events + evidence_events`, and emits rows only for orders submitted in `evidence_events`. Reuse lowlat event standardisation and snapshot `OrderBook` for causal BBO state, while maintaining a separate, unclipped integer ledger for quantities, quality flags, and terminal semantics. Keep persistence under a new `lifecycle/win_0930_1030` directory.

**Tech Stack:** Python 3.10+, pandas, snapshot `OrderBook`, lowlat standard events, pytest, PyArrow parquet.

---

### Task 1: Specify the formal schema with failing synthetic tests

**Files:**
- Create: `因子/algobench/tests/test_formal_lifecycle.py`

**Step 1: Write synthetic three-view events**

Cover partial fill then cancel, repeated partial cancels, live at 10:30, over-reduction, and a trade with a missing counterparty reference.

**Step 2: Assert every required identity, child-event, aggregate, terminal, end-state, quality, and aggressor field**

Expected: ordered child events carry raw `remaining_before/remaining_after`; invalid orders retain negative remaining and are excluded by `observable_for_lifecycle`.

**Step 3: Run the focused tests**

Run: `python -m pytest 因子/algobench/tests/test_formal_lifecycle.py -q`

Expected: FAIL because the formal lifecycle API does not exist.

### Task 2: Implement the causal, unclipped lifecycle replay

**Files:**
- Create: `因子/algobench/src/algobench/formal_lifecycle.py`

**Step 1: Validate the stock-day views and standardise context plus evidence**

Require one date, code, and channel. Do not read `future_forbidden` beyond input validation and never pass it into replay.

**Step 2: Reuse the shared replay components**

Use `lowlat.events.standardize_events` for schema/order and snapshot `OrderBook` for action-before BBO. Maintain a separate raw integer ledger so no snapshot/lowlat/ClusterLOB clipping changes formal quantities.

**Step 3: Emit target-order rows and quality flags**

Output only evidence-submitted orders. Preserve child event order, raw negative remaining, over-reduction, missing references, duplicate terminal events, strict conservation, and a generic lifecycle observability flag.

**Step 4: Implement the formal aggressor decision**

Choose the later submitted side as the candidate, then require consistent side, marketability/`ord_type`, and sequence-neighbourhood evidence. Missing references, unavailable required pre-state, or conflict must remain undetermined; never infer maker by fallback.

**Step 5: Run the focused tests**

Expected: PASS.

### Task 3: Add versioned lifecycle persistence

**Files:**
- Modify: `因子/algobench/src/algobench/paths.py`
- Test: `因子/algobench/tests/test_formal_lifecycle.py`

**Step 1: Add `formal_lifecycle_path`**

Use `lifecycle/win_0930_1030/code=<code>/date=<date>/lifecycle.parquet`, separate from the legacy lifecycle directory.

**Step 2: Add and test a formal lifecycle writer**

Write only the order-level derived table plus metadata. Assert the resulting path contains `win_0930_1030` and a parquet round trip preserves rows.

### Task 4: Update implementation evidence

**Files:**
- Modify: `PLAN/最初构建因子.md`
- Modify: `因子/algobench/RUN_NOTES.md`

**Step 1: Update §2.3.3, §2.3.4, and §8.6 statuses**

Mark only demonstrated behavior as implemented and link the formal module/tests. Keep §8.7 wording precise about the remaining Prompt 3 amount-reference work.

**Step 2: Append the run record**

Record design boundary, schemas, invalid-order behavior, output path, and exact test results.

### Task 5: Verify regression and repository boundaries

**Files:**
- Verify only

**Step 1: Run focused lifecycle/window tests**

**Step 2: Run the full AlgoBench test suite with isolated output environment**

**Step 3: Run snapshot storage-policy, query-plan, scheduler, and Doris I/O tests**

**Step 4: Run `compileall`, `git diff --check`, and protected-path diff checks**

Expected: no Doris gateway changes, no legacy lifecycle overwrite, and no changes under `research/旧factors` or historical output directories.
