# No-RF Research Contract Design

## Scope

Create a new versioned formal intraday-ML study contract that excludes the
`random_forest` and `adaboost` families by explicit user approval. Preserve
their historical code and artifacts for audit. Do not execute their real-data
training and do not silently change any remaining candidate, fold, seed,
numerical tolerance, or label boundary.

## Contract model

The no-RF contract is an overlay on the frozen v2 candidate and stage contracts.
It binds the exact base logical hashes, removes only `random_forest` from the
eligible family inventory, and records it in an immutable excluded-family
inventory. Derived candidate-table, design, protocol, manifest,
selection-universe, parent-eligibility, and study identities therefore differ
from both the exact-RF and Two-stage RF studies without duplicating or drifting
the non-RF configuration.

The contract declares:

- RF real-data fitting and task dispatch are forbidden.
- RF is not required for Development, freeze, Bridge, or Final.
- Missing RF is an approved exclusion, not a failure.
- Any RF task, ready-queue item, resume record, completed artifact, selection
  input, or parent artifact is an unexpected contract violation.
- Old exact-RF and Two-stage RF studies are incompatible parents.
- Final-label capability remains closed.

## Enforcement points

Candidate rendering uses the derived required-family inventory. Task-graph and
scheduler admission validate every task before any executor starts. Resume and
atomic family publication repeat the same check. Selection, combinations,
attribution, and PBO validate their family universes. Study/result validators
use the manifest-bound required inventory and reject unexpected RF artifacts or
parents. Formal result publication accepts only a validated no-RF study.

Default legacy APIs continue to load the historical Two-stage RF contract for
audit and regression tests. New formal entry points must explicitly load the
no-RF bundle, preventing an implicit runtime flag from changing study identity.

## Canary and evidence

The contract canary consumes frozen Development metadata, folds, hashes, and
candidate tables, but only constructs and validates metadata/task inventories.
It executes no model fitting. It must prove all RF counters are zero, at least
one non-RF task is renderable, old RF parents are rejected, and Final labels
remain unavailable. Any resource canary, if needed, is restricted to non-RF
families and remains a canary rather than a formal study.

Historical excluded-family outputs are audit-only and may be removed when they
are failed, redundant, and no longer bound by the active evidence set. Mixed
evidence roots remain usable only for measurements whose exact source hashes
are retained; excluded-family children never enter the cost model or parent set.

## Performance-contract revision

The active Development limit is three hours for all 17 stages and the 14
remaining model families. The final revision must pass a frozen-real-data cost
admission before launch; synthetic data cannot support throughput, concurrency,
memory-token, or formal-correctness claims.

Tree attribution freezes exact tree-path-dependent TreeSHAP with raw model
output and additivity checking. Its dependency distribution is defined by the
frozen fitted tree's node coverage, so it needs no sampled background matrix.
This is an explicit scientific-definition change from the earlier
512-background interventional calculation, not an approximation or row
reduction. On the largest real outer fold and the complete formal attribution
sample it measured 0.722 seconds versus 59.112 seconds. No attribution row,
factor, fitted tree, seed, or additivity check is removed, and no equality
between the two perturbation definitions is claimed.

Permutation attribution freezes one `PCG64DXSM` stream per canonical sorted
column set, derived from the broad attribution seed and that column identity.
The stream is independent of metadata label and inventory order. One maximum
100-repeat intervention is evaluated for each unique set; a single-factor
output uses the identical stream's first 30 repeats, while every registered
100-repeat metadata/layer alias reuses all 100. All output labels and repeat
counts remain present. This removes duplicate model predictions and also fixes
the earlier undesirable behavior where two labels for the same intervention
could differ only because they occupied different positions in a dictionary.
