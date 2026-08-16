# No-RF Research Contract Design

## Scope

Create a new versioned formal intraday-ML study contract that excludes the
`random_forest` family by explicit user approval. Preserve all historical RF
code and artifacts for audit. Do not execute real-data RF training and do not
change any non-RF candidate, fold, seed, numerical tolerance, or label boundary.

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

Historical RF-only outputs and scratch are retained as audit-only redundant
artifacts. Mixed evidence roots remain intact because their non-RF measurements
may still be usable; only their RF children are excluded from the new cost
model and parent set.

