# Fixed Production Concurrency and No-Progress Watchdog Design

## Scope

This design applies to the execution chain in
`PLAN/RUNBOOK_服务器执行顺序.md` from step 7 onward.

The approved operating policy is:

- panel, labels, and pilot use `extract=4`, `compute=8`, and
  `parser_threads_per_stream=8`;
- step 11 has no worker ladder or dynamic promotion/demotion;
- memory peaks and parent-slice `memory.high` events are evidence only;
- the systemd scope keeps `MemoryMax=100G`, `MemorySwapMax=0`, OOM checks,
  non-zero-exit checks, and immutable guard manifests;
- all disk-capacity checks are advisory; an actual `ENOSPC` remains a normal
  command failure;
- a failed command never reaches a STEP_SUCCESS or CHAIN append;
- a guarded monthly command is terminated after two hours with no observable
  business progress.

## Concurrency plumbing

The three production entry points expose and forward the Arrow parser setting:

- `scripts/run_formal_panel.py`
- `scripts/build_labels_d1_1030.py`
- `scripts/run_pilot.py`

Their defaults are 4 extraction workers, 8 compute workers, and 8 Arrow parser
threads. `SchedulerSettings.from_env` accepts an explicit
`parser_threads_per_stream` value and records the effective value in its
existing scheduler manifest.

The active `python -m algobench.cli attention-panel` path uses the same 4/8/8
defaults and forwards all three values through `attention_parallel.py` and
`attention_panel.py`. This keeps the active panel documentation and API from
advertising the superseded 16/16 settings.

The RUNBOOK also passes all three values explicitly. This makes the production
evidence independent of future CLI-default changes.

## Guard acceptance

`check_guard` accepts any recorded peak. It still requires:

- command exit code zero;
- `killed_by_guard=false`;
- systemd cgroup event sources;
- no scope OOM, OOM kill, or memory-max event;
- no parent-slice OOM kill.

Parent-slice `memory.high` and all peak fields remain in the manifest but do not
fail acceptance.

## No-progress watchdog

`run_guarded` gains:

- `--watchdog-timeout` in seconds;
- repeatable `--watchdog-path` paths.

The guard default is 7200 seconds and the RUNBOOK supplies it explicitly. The guard
checks progress on its normal poll loop. Progress is the union of:

- captured stdout/stderr growth in the guard log;
- size, modification time, or file-count changes below watched paths.

The RUNBOOK watches the global query telemetry file and the relevant
panel/label/scheduler output roots. It also keeps one log per guarded command.

If no progress is observed for 7200 seconds, the guard stops the entire systemd
scope (or fallback process group), reports a watchdog termination in the guard
manifest, sets `killed_by_guard=true`, and returns non-zero. The monthly shell
loop therefore stops under `set -Eeuo pipefail` before any success marker.

The watchdog does not use CPU activity as progress because a busy loop is not
evidence of completed business work.

## Disk advisory

Each guarded block records `df` and relevant `du` output in its RUN_DIR.
No remaining-capacity threshold is asserted. A real write failure still
propagates as a non-zero exit and fails the guard.

## Evidence and compatibility

Guard manifests retain all existing memory, cgroup, PSI, command, revision, and
host evidence. They add a watchdog section containing its configuration,
observed progress source, trigger status, and last-progress timestamp.

No swap-policy or BLAS/OpenMP environment-variable changes are part of this
design.
