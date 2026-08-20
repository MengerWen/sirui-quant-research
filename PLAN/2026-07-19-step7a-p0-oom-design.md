# STEP7A P0 OOM Recovery Design

## Status and scope

Revision `1da6f17898ff07ad413f295698b9f90e5c24da93` is rejected after the
real STEP7A run reached the 100 GiB cgroup hard limit. The authoritative
status remains:

`STEP7A blocked by real 100 GiB OOM；7B 禁止启动。`

This change does not raise `MemoryMax=100G`, change the approved
`extract/compute/parser=4/8/8` settings, delete or overwrite failed-run
artifacts, run formal STEP7A/7B, or treat a local test as a server canary.

## Scheduler design

Keep the extraction executor configured with four workers, but separate that
pool size from admission to a materialized whole trading day. A fixed
`materialized_day_limit=1` lease is acquired before calling the whole-day
loader. A loaded day owns the lease until all of its compute futures have
drained. Releasing the loaded-day wrapper first clears its `RawDaySlice`
reference and then returns the permit.

Only one extraction future is admitted at a time. This is intentionally
stricter than merely letting four futures block on a semaphore: it avoids a
shutdown deadlock in which abandoned extraction futures sequentially acquire a
permit and retain unconsumed full-day results after a compute executor error.
The executor still has `max_workers=4`, so settings, CLI and manifest preserve
the approved pool configuration while full-day residency is deterministically
bounded at one.

Compute pending state maps each future to immutable lightweight metadata
(`date`, `code`, `input_rows`) rather than retaining another
`CodeDayInput` reference. The scheduler records the lease counter peak and the
compute-pending peak in `SchedulerRun` and the JSONL manifest header.

## Guard design

During every systemd wait poll, compare current scope `memory.events` to the
start snapshot before checking the no-progress watchdog. An `oom` or
`oom_kill` increment is classified as `cgroup_oom`; a `max`-only increment is
classified as `memory_max_guard_cleanup`. The first observed resource event
immediately freezes `memory.peak`, scope and parent events, and PSI evidence.

Cleanup addresses the whole systemd scope without process-group inspection:
`systemctl stop`, bounded `cgroup.procs` emptiness polling, then `cgroup.kill`
or `systemctl kill --kill-whom=all --signal=KILL` if necessary, followed by a
second bounded poll. `ManagedProcess.wait(timeout=...)` bounds both the child
wait and pump-thread joins, so descendants holding inherited stdout/stderr
pipes cannot prevent manifest publication. Kernel OOM remains
`killed_by_guard=false`, while the separate `scope_cleanup_by_guard` field
records cleanup of survivors.

## Operational gates

The formal-panel CLI exposes `--output-root`; the four-day canary uses a fresh
independent root and omits `--resume`. Versioned scripts implement preflight,
the intentional small-quota OOM integration test, the four-day canary, and
formal STEP7A recovery. Each script is fail-closed and prints PASS only after
all assertions succeed. The RUNBOOK calls scripts rather than line-number
`sed` extraction and first validates `RUNBOOK` when operators execute a
RUNBOOK-driven block.

The small-quota test is a Linux/systemd server gate. On this Windows checkout
it may be syntax/unit tested but cannot be reported as executed. Formal
STEP7A remains blocked and 7B forbidden until the exact repair revision passes
the specified real-server four-day canary.
