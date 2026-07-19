# STEP7A Real 100 GiB OOM Incident — 2026-07-19

## Authoritative status

`STEP7A blocked by real 100 GiB OOM；7B 禁止启动。`

The failed formal run and its partial derived artifacts are immutable evidence.
Do not delete, overwrite, reuse, repair, or add success markers inside the
failed RUN_DIR. Do not modify CHAIN to convert this failure into success.

## Established facts

- Rejected revision:
  `1da6f17898ff07ad413f295698b9f90e5c24da93`
- Scope `MemoryPeak`: `100 GiB`
- Scope `MemoryMax`: `100G`
- `memory.events.oom`: `6`
- `memory.events.oom_kill`: `2`
- Business exit code: `137`
- `killed_by_guard`: `false`
- Primary termination: kernel cgroup OOM, not watchdog termination
- The later manual scope stop cleaned surviving workers and allowed the old
  guard to publish its failure manifest. It did not cause the OOM.
- The server `ps` build did not support `ps --pgroup`; `pgrep` confirmed that
  surviving processes were eventually removed. The repair does not depend on
  `ps --pgroup`.

The following gates passed before the formal run and are not the cause:

- VWAP audit: `passed=true`, `eligible_rows=4,186,515`,
  `valid_vwap_rows=4,186,515`, `coverage=1.0`, `out_of_range=0`
- data_time gate
- current revision smoke
- exact-revision STEP7A preflight
- accepted L1 cache validation
- 728 training trading days, 2020-01-02 through 2022-12-30
- no L2 queries and no RQData during preflight
- acceptance lock

## Root cause

`DailyScheduler` submitted up to four whole-day loader futures. Each completed
future retained a `RawDaySlice` containing complete order, trade and cancel
DataFrames while the current day also created up to eight serialized
`CodeDayInput` compute tasks and worker copies. Multiple complete days, main
process frames, process-pool queues and worker data therefore overlapped.

After the kernel killed a cgroup member, `OOMPolicy=continue` allowed
forkserver/resource-tracker/workers to survive. The systemd guard waited only
for the sentinel exit-code file or watchdog and did not poll live
`memory.events`. Descendants retained stdout/stderr pipes, while
`ManagedProcess.wait()` joined pump threads without a timeout. Automatic
failure-manifest publication could therefore stall.

## P0 repair

- Fixed `materialized_day_limit=1`, acquired before the whole-day loader and
  held until that day's compute futures drain and its `RawDaySlice` reference
  is cleared.
- Extraction executor setting remains 4; compute workers remain 8; Arrow
  parser threads remain 8.
- Compute pending state retains only lightweight date/code/row-count metadata.
- Scheduler manifest records `materialized_day_limit`,
  `max_materialized_days_observed`, and
  `max_compute_tasks_in_flight_observed`.
- `run_guarded` polls scope `memory.events` on every systemd wait iteration,
  snapshots peak/events/PSI, cleans the entire scope with bounded stop/KILL
  waits, bounds process and pump joins, and publishes a failure outcome even
  when the sentinel exit-code is absent.
- Termination reasons distinguish `cgroup_oom`,
  `memory_max_guard_cleanup`, `no_progress_watchdog`, and
  `command_nonzero_exit`.
- Formal-panel CLI supports an independent `--output-root`.
- Versioned fail-closed preflight, small-quota OOM integration, four-day
  canary, and formal recovery scripts replace RUNBOOK line-number extraction.

## P0 acceptance follow-up at revision 405b563

The real server guard at revision
`405b563e3efbd2f1927311b89f4c58fe58249c16` correctly detected and cleaned
the intentional cgroup OOM. Its manifest recorded business exit code `137`,
`killed_by_guard=false`, `termination_reason=cgroup_oom`, positive scope
`oom` and `oom_kill` deltas, guard scope cleanup, and an empty scope after
cleanup.

The complete OOM integration nevertheless did **not** pass. The workload
parent and three memory workers concurrently opened the same
`workload_pids.jsonl` with `O_APPEND`. On the real output filesystem this
produced a NUL hole and lost two worker rows, so the fail-closed integration
verifier rejected the PID inventory. This was reproduced in both immutable
evidence directories:

- `/home/wenjie/hdd-store/outputs/sirui/algobench/reports/acceptance/guard-oom/20260719T040937Z-405b563`
- `/home/wenjie/hdd-store/outputs/sirui/algobench/reports/acceptance/guard-oom/20260719T041246Z-405b563`

Both directories must be preserved without deletion, overwrite, reuse, or
repair. The successful fields in their old guard manifests are not equivalent
to an OOM integration PASS.

The repair must form a new revision. After the server updates to that exact
revision, it must rerun the complete test suites, the versioned preflight, and
the real 512M Linux/systemd OOM integration into new evidence directories.
The four-day canary is not yet authorized and has not been started. Formal
STEP7A and STEP7B have also not been started under this follow-up.

Local follow-up verification on Windows completed without any real OOM or
training workload: focused regression `55 passed, 6 skipped`; snapshot full
suite `65 passed`; AlgoBench full suite `382 passed, 7 skipped, 2 warnings`;
`compileall` and `git diff --check` passed. The Linux/systemd 512M OOM
integration and Bash syntax checks were not executed on this checkout because
the required runtime was unavailable.

## Immutable server evidence

The following values were not present in this checkout and must be copied from
the original server evidence without editing that evidence:

- Failed RUN_DIR: **pending server evidence**
- Original guard manifest path: **pending server evidence**
- Original guard manifest SHA-256: **pending server evidence**
- Partial shard/candidate inventories and hashes: **pending server evidence**

Do not infer or fabricate these values.

## Earlier repair and acceptance evidence

- Repair revision SHA: **not committed; working tree is based on rejected
  revision `1da6f17898ff07ad413f295698b9f90e5c24da93`**
- Local focused results: scheduler `7 passed`; guard `28 passed, 4 skipped`
  (POSIX/systemd-only cases skipped on Windows); formal-panel CLI `3 passed`
- Local full-suite results in each test tree's native collection mode:
  snapshot `65 passed`; AlgoBench `369 passed, 5 skipped, 2 warnings`
- `compileall`, preregister validator, `git diff --check`, three versioned
  scripts' `bash -n`, and all 17 executable RUNBOOK Bash fences' syntax checks:
  passed
- Linux/systemd 512M OOM integration result and manifest hash:
  **not executed on this Windows checkout**
- Four-day server canary revision: **canary 尚未执行**
- Four-day server canary RUN_DIR/output root/guard hash/scheduler hash:
  **canary 尚未执行**

The exact canary dates are 2020-01-02, 2020-01-03, 2020-01-06 and
2020-01-07, using the full SZSE training universe, phase=train, 4/8/8,
`MemoryMax=100G`, a fresh independent output root, guarded execution, and no
`--resume`.

If any canary condition fails, STEP7A remains blocked and 7B remains
forbidden. If it passes, deploy that exact revision to a clean formal checkout,
rerun the final tests and preflight, create a new formal RUN_DIR, and recover
canonical STEP7A with `--resume`. Old failed and partial artifacts remain
untouched. Only a new revision's valid STEP7A success marker in CHAIN can
unlock 7B.
