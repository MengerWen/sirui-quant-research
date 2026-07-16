# Data Quality Preflight and Evidence Window Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Add a read-only stock-day data-quality preflight and enforce the `[09:30,10:30)` evidence boundary before AlgoBench factor builders receive events.

**Architecture:** Reuse the existing `snapshot.io` → `QueryPlan` → `DailyScheduler` day-level extraction unchanged. Build one in-memory full-day event frame per stock-day, split it into three mutually exclusive views, and pass only the evidence view to the factor builder. Analyze the already-existing local lowlat `events_full.parquet` sample in place and write only an aggregate Markdown report, never another event cache.

**Tech Stack:** Python 3.10+, pandas, pytest, existing snapshot/lowlat/algobench packages.

---

### Task 1: Window boundary tests

**Files:**
- Create: `因子/algobench/tests/test_event_windows.py`
- Modify: `因子/algobench/tests/test_attention_panel.py`

**Step 1: Write the failing boundary test**

Create four events at `09:29:59.999`, `09:30:00.000`, `10:29:59.999`, and `10:30:00.000`. Assert row counts `1/2/1`, original ordering, mutual exclusivity, and exhaustive partitioning.

**Step 2: Write the failing consumer isolation test**

Call `AttentionPanelConsumer` with in-memory order rows spanning all three views and a spy builder. Assert the spy sees only the two evidence events and never receives either context or forbidden-future rows.

**Step 3: Run tests to verify they fail**

Run: `python -m pytest tests/test_event_windows.py tests/test_attention_panel.py -q`

Expected: collection/import or assertion failure because the window module and consumer integration do not exist.

### Task 2: Window module and consumer integration

**Files:**
- Create: `因子/algobench/src/algobench/event_windows.py`
- Modify: `因子/algobench/src/algobench/data.py`
- Modify: `因子/algobench/src/algobench/attention_panel.py`

**Step 1: Implement the minimal window API**

Add an immutable `EventWindows` container and `split_event_windows(events)` using timestamp time-of-day comparisons with exact left-closed/right-open boundaries. Validate required columns, invalid timestamps, and exhaustive/mutually exclusive masks.

**Step 2: Preserve the full in-memory event day**

Allow `events_from_tables` to override `continuous_only`; the consumer requests `False` so opening-auction context and the future-forbidden region are available to the splitter without another SQL query.

**Step 3: Isolate the factor call**

Split inside `AttentionPanelConsumer` and pass only `views.evidence_events` to `stock_day_builder`. Return per-view counts as telemetry payload only.

**Step 4: Run the target tests**

Run: `python -m pytest tests/test_event_windows.py tests/test_attention_panel.py -q`

Expected: PASS.

### Task 3: Data-quality diagnostics

**Files:**
- Create: `因子/algobench/src/algobench/data_quality.py`
- Create: `因子/algobench/scripts/data_quality_preflight.py`
- Create: `因子/algobench/tests/test_data_quality.py`

**Step 1: Write focused failing tests**

Cover channel constancy, duplicate/backward sequence detection in observed row order, millisecond/sub-millisecond precision, bid/ask/cancel reference accounting, over-consumption conservation failures, and Markdown rendering.

**Step 2: Implement stock-day analysis**

Analyze a standardized in-memory event frame without re-sorting it. Treat the first observed row order as the audit order; count sequence duplicates and negative deltas per channel. Derive reference hit counts from positive IDs, aggregate integer traded/cancelled quantities to unique submitted orders, define `live=max(Q0-traded-cancelled,0)`, and report violations rather than clipping them away.

**Step 3: Implement read-only sample discovery and reporting**

The script accepts `--sample-root` and `--output`. It recursively reads existing `code=*/date=*/events_full.parquet`, verifies keys from both path and data, concatenates only stock-day summary rows in memory, and writes one Markdown report. It must never write parquet/CSV/pickle/Arrow event data and must not import a Doris reader.

**Step 4: Run diagnostic tests**

Run: `python -m pytest tests/test_data_quality.py -q`

Expected: PASS.

### Task 4: Real local-sample report

**Files:**
- Create: `因子/algobench/reports/DATA_QUALITY_PREFLIGHT_LOCAL_2026-07-16.md`

**Step 1: Run the script over the existing local sample**

Run from `因子/algobench` with `PYTHONPATH=src` and `--sample-root` pointing to the existing sibling lowlat outputs.

Expected scope: 15 stock-days, 3 codes, 5 dates. The report states exact event/order/trade/cancel counts and all requested rates.

**Step 2: Inspect the report**

Confirm it records source limitations: `events_full.parquet` is a legacy pre-existing standardized event sample; `ts` is the timezone-normalized `data_time`; row order was already standardized by `(channel_no, seq)`.

### Task 5: Status and run notes

**Files:**
- Modify: `PLAN/最初构建因子.md`
- Modify: `因子/algobench/RUN_NOTES.md`

**Step 1: Update only attained status labels**

Set §§2.1, 2.2, 2.4, 8.1, 8.8, and 8.9 to the evidence-backed level reached by code, tests, and the local report. Preserve existing user edits and distinguish local evidence from server/Doris evidence.

**Step 2: Append a dated run note**

Record commands, report scope/numbers, test results, gateway reuse, and protected-path checks.

### Task 6: Verification and scope audit

**Files:**
- Verify only; no additional planned files.

**Step 1: Run focused tests**

Run: `python -m pytest tests/test_event_windows.py tests/test_data_quality.py tests/test_attention_panel.py -q`

Expected: PASS.

**Step 2: Run the full AlgoBench suite**

Run: `python -m pytest -q`

Expected: PASS, with live-Doris slow tests skipped unless explicitly enabled.

**Step 3: Audit repository constraints**

Use `git status`, `git diff --check`, and path-filtered diffs to prove no files under `因子/algobench/research/旧factors` changed, no `outputs/attention` artifact was touched, and no new Doris access path or hour-level SQL was added.
