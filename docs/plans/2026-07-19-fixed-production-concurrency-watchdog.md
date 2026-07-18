# Fixed Production Concurrency and Watchdog Implementation Plan

**Goal:** Run panel, labels, and pilot at fixed 4/8/8 concurrency, remove
soft peak and disk-capacity gates, and fail safely after two hours without
observable progress.

**Architecture:** Thread the parser setting through the three production entry
points into `SchedulerSettings`. Extend `run_guarded` with a progress tracker
used by both systemd and fallback loops. Update the RUNBOOK so every applicable
command explicitly supplies 4/8/8, every capacity check is advisory, and step
11 contains no ladder state.

**Tech stack:** Python 3, pytest, Bash RUNBOOK, systemd cgroup v2.

---

### Task 1: Lock the scheduler and entry-point contract

**Files:**

- Modify: `lv2_snapshot_workspace/src/snapshot/scheduler.py`
- Modify: `scripts/run_formal_panel.py`
- Modify: `scripts/build_labels_d1_1030.py`
- Modify: `scripts/run_pilot.py`
- Modify: `因子/algobench/src/algobench/formal_panel.py`
- Modify: `因子/algobench/src/algobench/formal_label_pipeline.py`
- Modify: `因子/algobench/src/algobench/attention_panel.py`
- Modify: `因子/algobench/src/algobench/attention_parallel.py`
- Modify: `因子/algobench/src/algobench/cli.py`
- Test: `lv2_snapshot_workspace/tests/test_scheduler.py`
- Test: `因子/algobench/tests/test_run_formal_panel.py`
- Test: `因子/algobench/tests/test_run_pilot.py`
- Add: `因子/algobench/tests/test_build_labels_d1_1030.py`
- Test: `因子/algobench/tests/test_attention_parallel.py`

1. Add failing tests for 4/8/8 defaults and parser forwarding.
2. Extend `SchedulerSettings.from_env` with explicit parser threads.
3. Forward parser threads through formal panel, attention panel, labels, and
   pilot.
4. Run the focused scheduler and CLI tests.

### Task 2: Implement the no-progress watchdog

**Files:**

- Modify: `scripts/run_guarded.py`
- Modify: `因子/algobench/tests/test_run_guarded.py`

1. Add failing tests for argument validation, path snapshots, progress resets,
   watchdog termination, and manifest fields.
2. Add a thread-safe log progress tracker to captured output.
3. Add watched-file/directory snapshots without reading file contents.
4. Apply the same two-hour timeout logic to systemd and fallback loops.
5. Record watchdog configuration and outcome in the guard manifest.
6. Return non-zero and set `killed_by_guard=true` when it triggers.
7. Run the focused guard tests.

### Task 3: Rewrite the production RUNBOOK

**Files:**

- Modify: `PLAN/RUNBOOK_服务器执行顺序.md`

1. Replace all step-7-and-later `check_guard` soft peak and parent-high gates
   with OOM/non-zero-only acceptance.
2. Replace every 300 GiB `disk_gate` with a non-blocking storage advisory.
3. Change panel, labels, and pilot invocations to explicit 4/8/8.
4. Add 7200-second watchdog options and workload-specific progress paths to
   long-running guarded commands.
5. Remove step-11 ladder state, calls, log requirements, hashes, and prose.
6. Preserve marker ordering, `set -Eeuo pipefail`, completeness validation,
   guard manifests, and CHAIN append semantics.

### Task 4: Verify and audit

1. Run the focused tests from tasks 1 and 2.
2. Run related formal panel, label, pilot, scheduler, and guard regression
   tests.
3. Search the RUNBOOK for remaining `45 GiB`, `60 GiB`, `80 GiB`, `90 GiB`,
   `300 GiB`, ladder calls, and old 1/2 worker invocations from step 7 onward.
4. Review `git diff --check`, `git status`, and the final diff.
