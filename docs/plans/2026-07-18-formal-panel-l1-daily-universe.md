# Formal Panel L1 Daily Universe Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Make the formal panel derive dates and daily eligible stocks from the accepted company Doris L1 cache, then emit L2 availability only as an audited by-product of the one existing daily L2 read.

**Architecture:** Add formal-only, manifest-backed L1 calendar and point-in-time universe loaders while leaving the legacy attention/pilot availability loaders unchanged. Keep `QueryPlan` and `DailyScheduler` as the only formal L2 orchestration path; collect their three successful per-table query telemetry records in memory, derive actual available codes from completed stock-day tasks, and atomically write a small formal availability artifact plus its manifest before the daily success telemetry marker.

**Tech Stack:** Python 3.10+, pandas, pyarrow/parquet, pytest, existing snapshot `QueryPlan`/`DailyScheduler`, Markdown/bash RUNBOOK.

---

### Task 1: Formal L1 cache loaders

**Files:**
- Create: `因子/algobench/src/algobench/formal_reference.py`
- Test: `因子/algobench/tests/test_formal_reference.py`

**Step 1:** Add failing offline tests for a calendar with no availability directory and for point-in-time filtering by listing date, delisting date, XSHE, `CS`, strict six-digit 0/3 codes, and daily ST status.

**Step 2:** Run the new test module and confirm the loaders do not exist.

**Step 3:** Implement latest-manifest selection for accepted `DorisL1`/`l1-v1` shards, hash/schema checks, the date-range loader, and the daily universe expansion/filter.

**Step 4:** Run the new tests and confirm they pass without Doris or RQData access.

### Task 2: Formal daily L2 by-product and fail-closed resume

**Files:**
- Modify: `因子/algobench/src/algobench/formal_panel.py`
- Modify: `因子/algobench/src/algobench/paths.py`
- Modify: `因子/algobench/tests/test_formal_panel_runner.py`

**Step 1:** Add failing tests for the new default loaders, schema-complete no-evidence rows, query/parse failure, atomic formal availability, query telemetry fields, zero replay, no second query, and strict resume matching.

**Step 2:** Run the focused runner tests and confirm failures.

**Step 3:** Switch only formal defaults to the L1 loaders. Capture successful scheduler query telemetry in memory, require exactly one successful order/trade/cancel query per day, distinguish `skipped_no_data` from failed date/task records, and derive available codes from successful non-empty stock tasks.

**Step 4:** Atomically write the formal-only availability parquet and manifest, then the daily telemetry success marker. Extend resume checks to require matching fingerprint, panel schema/keys, candidate code set, L2 query telemetry, and availability hash/schema/code set.

**Step 5:** Run focused runner, scheduler, query-plan, storage-policy, attention, and legacy 2×2 availability tests.

### Task 3: Provider boundary and operator documentation

**Files:**
- Modify: `因子/algobench/src/algobench/anchors/l1_fetch.py`
- Modify: `因子/algobench/src/algobench/anchors/rqdata_fetch.py`
- Modify: `因子/algobench/configs/default.yaml`
- Modify: `scripts/run_l1_fetch.py`
- Modify: `PLAN/RUNBOOK_服务器执行顺序.md`
- Modify: `因子/algobench/tests/test_reference_cache_contract.py`

**Step 1:** Clarify that the old explicit 2×2/pilot availability scan is a derived pilot artifact and never formal full-period coverage.

**Step 2:** Remove RQData fallback instructions from the formal server path and document that formal 7A needs only validated Doris L1 cache before daily L2 reads.

**Step 3:** Add a read-only Step 7A preflight for revision, clean gate, L1 validation and date coverage, first-day eligible universe, writable roots, acceptance lock, and no availability/RQData/full-period L2 prerequisite.

**Step 4:** Keep the month-serial 2020-01-02 through 2022-12-31 driver at extract workers 1, compute workers 2, `--resume`, guarded at 100G, with per-month guard validation and success marker/CHAIN written only after all months pass.

### Task 4: Verification and handoff

**Files:**
- Verify all modified source, tests, scripts, and docs.

**Step 1:** Run the directly related focused pytest set.

**Step 2:** Run the complete offline AlgoBench pytest suite.

**Step 3:** Run `python -m compileall`, `git diff --check`, and `git status --short`.

**Step 4:** Report exact results, separate pre-existing from new changes, and provide the complete non-executing server preflight, driver creation, tmux `7a_test`, GNU time, monitoring, and PASS/FAIL commands.
