# Checkpoint failure-semantics decision

The frozen protocol requires checkpoint candidates to be snapshots of one maximum-iteration fit, not independent fits. Evidence is in `PLAN/2026-08-04-51个count因子机器学习与结构诊断实施计划.md:602`, `:940`, and `docs/plans/2026-08-13-boosting-tree-execution-adapters.md:9-19`. The latter also requires structured task-local failures and reusable checkpoint predictors at lines 33-38.

No frozen document states that a checkpoint group must fail atomically when sklearn terminates before a later checkpoint. Atomic group failure would discard a public staged prediction that was actually produced and would conflict with the independent candidate identities and selection inventory.

The implemented decision is therefore candidate-level isolation:

- fit each base-config/H/seed group once to the frozen maximum requested checkpoint;
- determine reached stages immediately after fit;
- publish predictors only for checkpoints at or below the reached stage count;
- publish stable `FrozenCheckpointUnavailable` failures for later checkpoints;
- never copy the last reachable prediction to an unreachable checkpoint;
- never refit checkpoints independently;
- isolate later prediction exceptions to their candidate;
- preserve inventory order for completed candidates, failed candidates, failure records, predictions, and deterministic reduction;
- let selection consume only candidates with successful predictions;
- emit `unavailable_all_candidates_failed` when a family has no successful candidate.

The strict compatibility wrapper remains available for callers that explicitly require all checkpoint candidates, but formal Development and resource-aware/canary execution use the candidate-aware result.
