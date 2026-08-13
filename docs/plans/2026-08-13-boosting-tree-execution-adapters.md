# Boosting/tree family execution adapters implementation plan

## Scope and frozen invariants

This feature is family-local. It adds `ml/boosting_tasks.py`,
`ml/boosting_execution.py`, focused tests, and a server canary command plan.
It does not change the shared scheduler, `TaskSpec`, progress schema,
orchestration, runner, stage runtime, Development entrypoint, or any RF, raw,
P-spline, or AE implementation.

The scientific task identity is exactly `(context, inner_fold, family, H,
base_config, seed)`. A task contains every preregistered checkpoint for that
identity and performs one checkpoint-group fit. Candidate IDs, candidate
ordering, folds, half lives, checkpoints, broad seed, promoted seeds, RankIC,
paired one-SE selection, float64 inputs, deterministic random streams, and
restricted-label/capability boundaries are unchanged.

AdaBoost retains public `staged_predict` checkpoint semantics. HistGBRT
retains warm-start growth plus deep-copied checkpoint snapshots. LightGBM and
XGBoost retain maximum-round single fits with prediction iteration limits and
one model thread. Regression Tree remains a one-candidate, one-fit group.

## Steps

### Step 1: Freeze the family-local task inventory

- Output: deterministic checkpoint groups and immutable `TaskSpec`/`TaskGraph`
  builders for the five assigned families, with explicit context/fold/H/base/
  seed identity and family/base/max-checkpoint LPT cost metadata.
- Test: exact checkpoint membership, no cross-H/base/seed grouping, immutable
  candidate order, stable task hashes, and descending-cost ready order.

### Step 2: Add isolated single-task execution

- Output: a versioned boosting adapter, validated fit inputs, reconstruction of
  exact candidates from the TaskSpec, one `fit_checkpoint_group` call per task,
  structured task-local failures, and reusable checkpoint predictors.
- Test: fit count, checkpoint model reuse, AdaBoost/HistGBRT snapshot behavior,
  thread=1 booster rendering, and sibling survival after injected failure.

### Step 3: Add deterministic reduction and unchanged selection

- Output: completion-order-independent reduction, prediction hash/tolerance
  helpers, broad top-5 union two-SE promotion, three-seed arithmetic score
  ensemble for stochastic families, and final paired one-SE selection.
- Test: serial versus randomized completion, deterministic selection, failures,
  exact hashes, declared tolerance checks, and seed/fold alignment failures.

### Step 4: Verify and hand off

- Output: targeted and family-related test results, `git diff --check`, a
  numerical-contract audit, commits, pushed feature SHA, and integration-only
  server canary commands.
- Test: no shared wiring file changed and no server workload or deployment ran.

## Integration boundary and server canary plan

The unified integration revision must register the family-local builders and
adapter with the existing shared scheduler. That registration is intentionally
not part of this branch and is reported as `REQUIRED_CORE_CHANGE`.

After integration, render one real Development context per family and run the
same immutable task manifest at worker counts `1`, `4`, `8`, and `12`. Each
model remains single-threaded. Write the comparison artifact to:

`/home/wenjie/hdd-store/scratch/sirui/intraday_ml_compute_configuration/boosting_tree_canary_v1/BOOSTING_TREE_COMPARISON.json`

The comparison must record manifest/task hashes, per-family output hashes,
serial-versus-parallel tolerances, task failures, wall time, speedup, worker
count, peak RSS, and checkpoint fit counts. It must not create a study or write
under `formal-results`.
