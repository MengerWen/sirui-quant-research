# Algebra, sparse, and P-spline execution adapters

## Contract boundary

This feature adds family-local batch execution helpers for `pcr_ridge`,
`weighted_pls`, `adaptive_lasso`, `sparse_group_lasso`, and `pspline_gam`.
It does not register them with the predictive runner or change scheduler,
`TaskSpec`, progress, candidate, fold, seed, RankIC, or selection contracts.

The existing one-candidate fitters remain the numerical reference. Reuse is
accepted only where returned models and candidate failures retain that
reference behavior. P-spline keeps ordered row-blocked Gram/RHS accumulation,
the approved relative stabilization, and the frozen P-spline-only comparison
tolerances.

## Implementation steps

1. Add failing tests for candidate-order reduction, PCR/PCR-head/PLS reuse,
   sparse precomputes and failures, P-spline design reuse/tolerance/resources.
2. Add a small family-local outcome/reducer module. It reduces arbitrary
   completion order to immutable candidate inventory order and keeps failures
   as first-class outcomes.
3. Add `algebra_execution.py`: one PCA per `(context, H)`, one PCR score design
   and weighted Ridge sufficient-statistic pass per `(context, H, dimension)`,
   and one prefix-exact PLS path per `(context, H)`.
4. Add `sparse_execution.py`: one adaptive preliminary Ridge per `(context,H)`,
   one prepared design per `(context,H,gamma)`, and one sparse-group precompute
   per `(context,H,l1_mix)`. Any warm-path result must pass an exact result and
   failure comparison before adoption; otherwise the cold reference outcomes
   are retained.
5. Add `pspline_execution.py`: one resident design per `(context, knots)`,
   mandatory chunked Gram fitting, approved tolerance helpers, and immutable
   16-GiB / maximum-two-concurrent resource metadata.
6. Run focused tests, all related ML tests, `git diff --check`, and a contract
   audit before staging only feature files.

## Integration and server canary plan (not executed here)

After unified integration, run the structural, advanced-sparse, and P-spline
families on a real Development context. Run the P-spline slice once with its
family concurrency set to 1 and once at 2. Compare candidate inventory,
failures, selections, prediction hashes (P-spline with its approved numerical
tolerance only), reuse telemetry, peak RSS, and elapsed time. Write the joined
evidence artifact as `ALGEBRA_SPARSE_PSPLINE_COMPARISON.json` beneath the
integration canary output root. No server checkout or heavy task is touched by
this feature branch.
