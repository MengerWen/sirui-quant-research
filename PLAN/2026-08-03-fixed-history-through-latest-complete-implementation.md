# Fixed-History Through Latest Complete Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Extend the fixed-parameter historical factor study through `2026-07-31` while retaining proven no-event stock-days as null rows.

**Architecture:** A new read-only audit converts daily-bar mismatches into exact, hash-bound stock-day absence evidence only when order, trade, and cancel are all empty. Panel readiness and the interval contract bind that evidence; the formal panel annotates, but does not remove, those universe rows so quote validation accepts the explicit absence and existing factor/label pipelines emit null rows.

**Tech Stack:** Python 3.14, pandas, structured Doris gateway, pytest, Bash guard launcher, JSON/SHA-256 contracts.

---

### Task 1: Audit proven no-event stock-days

**Files:**
- Create: `scripts/audit_intraday_stock_day_absences.py`
- Test: `因子/algobench/tests/test_intraday_interval_extension.py`

**Step 1:** Add a failing test whose quote-audit input declares one unresolved daily-bar identity and whose injected raw-row counter returns zero for `order`, `trade`, and `cancel`.

**Step 2:** Run:
`python -m pytest -q "因子/algobench/tests/test_intraday_interval_extension.py" -k stock_day_absence`
and confirm the missing module/function failure.

**Step 3:** Implement an audit that validates the quote-audit hash and requested bounds, queries only exact date/code/table combinations through `snapshot.io.make_query_spec`, records SQL SHA-256 and row counts, and fails if any table is nonzero.

**Step 4:** Add negative tests for a nonzero table, an undeclared identity, and an out-of-range identity. Run the targeted tests and commit.

### Task 2: Promote proven absences without rejecting dates

**Files:**
- Modify: `scripts/audit_intraday_interval_panel_readiness.py`
- Modify: `scripts/build_intraday_interval_contract.py`
- Modify: `scripts/intraday_interval_contract.py`
- Test: `因子/algobench/tests/test_intraday_interval_extension.py`

**Step 1:** Add failing tests showing a matching absence evidence record removes the daily-bar mismatch from date-level failures while a mismatched or missing record still rejects the date.

**Step 2:** Add `--stock-day-absence-evidence`. Bind its path, SHA-256, business/execution revisions, requested dates, upstream quote-audit SHA, and identity hash. Record promoted identities separately from excluded dates.

**Step 3:** Require fixed-history contracts to carry this evidence and require `actual_end == requested_end` for the latest-complete coverage mode. Run targeted tests and commit.

### Task 3: Preserve universe rows and accept explicit quote absence

**Files:**
- Modify: `scripts/run_formal_panel.py`
- Modify: `因子/algobench/src/algobench/formal_quote_tick_evidence.py`
- Modify: `因子/algobench/src/algobench/formal_quote_tick_daily_validation.py`
- Test: `因子/algobench/tests/test_formal_quote_tick_evidence.py`
- Test: `因子/algobench/tests/test_run_formal_panel.py`

**Step 1:** Add failing tests for a universe row annotated with `suspended_no_l1_events`: missing daily_bar is accepted, expected stock count is unchanged, and the emitted validation payload contains the exact absence reason.

**Step 2:** Extend the absence-reason allow-list by exactly `suspended_no_l1_events`. Reject unrecognized reasons and evidence for a stock that has a target daily bar.

**Step 3:** Have the CLI read only the evidence named by the interval contract and annotate matching universe rows via an injected universe loader. Do not filter rows or alter factor/label code.

**Step 4:** Run quote-validation, panel, and interval tests; commit.

### Task 4: Bind the new stage in final evidence

**Files:**
- Modify: `scripts/run_intraday_interval_extension_server_task.sh`
- Modify: `scripts/build_intraday_interval_stage_evidence.py`
- Modify: `scripts/formal_study_control.py`
- Modify: `scripts/build_intraday_interval_result.py`
- Test: `因子/algobench/tests/test_intraday_interval_extension.py`

**Step 1:** Add failing inventory tests requiring a distinct guarded `stock_day_absence_audit` command and output.

**Step 2:** Run the audit after quote audit, feed it to readiness/contract/panel, include it in stage evidence, and require exact argv/output hashes in final control.

**Step 3:** Require final result fields to show requested, complete, panel, and evaluation end all equal `2026-07-31`, while preserving declared exclusions.

**Step 4:** Run `py_compile`, `bash -n` on the server, and the full interval/panel/control regression set. Commit and push.

### Task 5: Execute and accept the 7/31 candidate

**Files:**
- Runtime outputs only under `/home/wenjie/hdd-store/outputs/sirui/open3m-fixed-history`

**Step 1:** Pull the clean server checkout, launch a new run id, and verify the absence audit lists exactly 11 identities for `002898`, each with three zero row counts.

**Step 2:** Verify the interval contract has `actual_end=2026-07-31`; seed the completed 7/16 panel and compute only accepted dates through 7/31.

**Step 3:** Run 165 factor evaluations, eight reports, and 165 executed notebooks under guards.

**Step 4:** Validate all guard exits, no OOM/watchdog kill, no tuning/filtering, exact exclusions, clean repository, no live processes, and `sha256sum -c FINAL_SHA256SUMS`.
