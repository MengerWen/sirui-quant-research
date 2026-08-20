# RandomForest fine-grained DAG and benchmark implementation plan

## Scope and invariants

This feature is family-local. It adds `ml/random_forest_tasks.py`,
`ml/random_forest_execution.py`, `ml/random_forest_benchmark.py`, and focused
tests. It does not change the shared scheduler, `TaskSpec`, progress schema,
runner, orchestration, stage runtime, or development CLI.

The frozen research contract remains unchanged: 18 base configurations, four
half lives `(120, 60, 40, 20)`, 500 trees, seeds `(20260804, 20260817,
20260831)`, the existing folds and candidate ordering, RankIC paired one-SE
selection, float64 input validation, and existing restricted-label/capability
boundaries. Candidate processes fit sklearn RandomForest with production
`n_jobs=1`; no estimator backend or candidate/tree/fold/seed reduction is
allowed.

OOB is an explicit task-stage property. Broad and promotion fits set
`compute_oob_diagnostic=false`; only selected outer OOF refits set it to true.
This is the already documented deferred-diagnostic behavior and is checked by
tree/prediction equivalence evidence. OOB never enters selection.

## Steps

### Step 1: Freeze the RF task inventory

- Output: family-specific candidate/context records and a six-stage immutable
  DAG builder with candidate fit identity `(context, inner_fold, H,
  base_config, seed)`, promotion and outer dependencies, explicit OOB policy,
  and LPT cost metadata.
- Test: exact stage counts, 18 x 4 candidate coverage, fixed seeds, dependency
  closure, and LPT ordering.

### Step 2: Add deterministic execution and selection

- Output: an RF family adapter, isolated per-candidate outcomes, deterministic
  completion-order-independent reduction, broad top-5 union two-SE promotion,
  three-seed arithmetic ensemble, and final paired one-SE selection.
- Test: injected candidate failure does not invalidate siblings, randomized
  completion order reduces identically, and serial/parallel completion yields
  the same promotion and final selection.

### Step 3: Add real/representative equivalence and scaling harness

- Output: a family-local harness that writes immutable
  `RF_EXACT_EQUIVALENCE.json`, `RF_PARALLEL_SCALING.json`,
  `RF_COMPARISON.json`, and `RF_COST_FLOOR.json` artifacts. Production scaling
  covers all 72 candidates at 500 trees and the candidate-worker ladder
  `1/2/4/8/12`. Research-only tree parallelism covers `n_jobs=1/2/4/8` and is
  never selected automatically.
- Test: tree-structure hashing/equality, serial prediction exactness reporting,
  bounded parallel prediction error reporting, OOB deferral equivalence, and a
  fail-closed depth-reuse verdict (any mismatch means `prohibited`).

### Step 4: Verify and hand off

- Output: targeted and RF-related test results, `git diff --check`, numerical
  contract audit, commits, pushed feature SHA, and server canary commands for
  the integration revision.
- Test: no shared wiring files changed; production benchmark manifests retain
  18 configs, four H, 500 trees, three seeds, and `n_jobs=1`.

## Integration boundary

The feature intentionally does not register the adapter in the shared CLI or
scheduler. Integration must translate the family-local `TaskGraph` to the
existing scheduler and provide fit/selection inputs without changing task
identity. That registration is a `REQUIRED_CORE_CHANGE` for the unified
integration task, not part of this branch.
