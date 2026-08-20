# Vendor Side Cross-Validation Implementation Plan

> **For Codex:** Execute task-by-task in the existing submodule. Do not create a worktree, commit, push, or modify the parent repository.

**Goal:** Carry Doris vendor `side` through an opt-in diagnostic path, compare it with formal lifecycle inference, audit side quality, and register the confirmed data coverage without changing `score_v1` inputs or the historical 27-column pipeline.

**Architecture:** Keep the existing event `side` semantics unchanged: order events continue to carry order direction, while trade/cancel vendor annotations use separate `vendor_aggressor_side_raw` and `vendor_cancel_side_raw` columns. `standardize_events` and table-to-event conversion expose an explicit opt-in; default calls remove/omit the new fields. Formal lifecycle consumes the opt-in fields only as nested diagnostics and quality flags. Data-quality code aggregates optional side telemetry and reports `字段不可用` for legacy samples.

**Tech Stack:** Python, pandas, pytest, PyYAML, existing snapshot/lowlat/AlgoBench modules.

---

### Task 1: Doris gateway allow-list

**Files:**
- Modify: `lv2_snapshot_workspace/src/snapshot/io.py`
- Test: `lv2_snapshot_workspace/tests/test_doris_io.py`

1. Add a failing assertion that trade and cancel include `side`, while `date` and `source_sha256` remain excluded.
2. Add `side` only to the two `TABLE_COLUMNS` tuples.
3. Run the Doris gateway tests and confirm generated SQL shape, sorting, and exact-date validation remain covered.

### Task 2: Opt-in event pass-through and lifecycle telemetry

**Files:**
- Modify: `因子/lowlat/src/lowlat/events.py`
- Modify: `因子/algobench/src/algobench/data.py`
- Modify: `因子/algobench/src/algobench/formal_lifecycle.py`
- Test: `因子/lowlat/tests/test_lowlat_runs.py`
- Test: `因子/algobench/tests/test_formal_lifecycle.py`

1. Add failing tests proving the default standardized/table event schema is unchanged and opt-in maps raw trade/cancel side into dedicated columns.
2. Add lifecycle cases for `agree`, `disagree`, `vendor_n`, `formal_undetermined`, and `vendor_missing`.
3. Add a cancel mismatch case proving `cross_side_mismatch` is retained as an anomaly and the order is not lifecycle-observable.
4. Implement minimal helpers; do not expose vendor side to scorer inputs beyond diagnostic fields already nested in lifecycle.

### Task 3: Side data-quality audit

**Files:**
- Modify: `因子/algobench/src/algobench/data_quality.py`
- Modify: `因子/algobench/scripts/data_quality_preflight.py`
- Test: `因子/algobench/tests/test_data_quality.py`

1. Add synthetic tests for trade B/S/N counts, minute-level N timestamp distribution, cancel-side agreement after order lookup, and daily vendor/formal agreement states.
2. Add an explicit legacy-input test requiring `字段不可用` when optional side fields are absent.
3. Extend the report with side-availability and daily summaries; keep the script read-only with respect to samples and free of Doris/RQData access.

### Task 4: Coverage registration and evidence

**Files:**
- Modify: `PLAN/factor_preregister.yaml`
- Modify: `PLAN/最初构建因子.md`
- Modify: `因子/algobench/RUN_NOTES.md`

1. Register coverage `2020-01-02` through `2026-07-10`, 1,579 trading days, both SZSE/SSE, zero ingest failures, and the two measured evidence sources.
2. Align the preregistered research/training start with `2020-01-02` where it governs factor data, without changing the earlier price-cache warm-up boundary.
3. Update PLAN §2.1 and §2.3.4 with exact evidence paths and distinguish local synthetic verification from server-confirmed measurements.
4. Append actual test counts and commands to RUN_NOTES only after verification.

### Task 5: Offline verification and red-line review

1. Run focused tests after each implementation group, then the full snapshot, lowlat, and AlgoBench offline suites with repository-relative environment resolution.
2. Run preregistration validation, compile checks, `git diff --check`, and scans for forbidden absolute paths.
3. Confirm no diff in `snapshot/query_plan.py`, `snapshot/scheduler.py`, `research/旧factors`, or historical attention outputs, and confirm no Git commit/push occurred.
