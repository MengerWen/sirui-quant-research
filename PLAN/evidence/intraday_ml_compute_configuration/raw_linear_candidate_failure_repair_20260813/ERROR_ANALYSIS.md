# Raw-linear candidate-failure repair

## Observed failure

- Study: `open5m_total127_v1_20260813T002847Z_69397789`
- Run: `raw_linear_20260813T004043Z_77ead652`
- Frozen revision: `77ead652463e2fd3cad6da911059899806fea947`
- Terminal error: `ContractError: raw_elastic_net raw inner candidate RankIC is not aligned`
- Guard result: exit 2 after 19,868.128334 s wall and 19,822.340765 s CPU.
- Resource evidence: 4,201,492,480-byte peak; swap zero; `high/max/oom/oom_kill` deltas all zero; watchdog did not trigger.
- Failure review: `/home/wenjie/hdd-store/outputs/sirui/open5m-ml/open5m_total127_v1_20260813T002847Z_69397789/reviews/RAW_LINEAR_CONVERGENCE_FAILED_REVIEW.json` (`repair_and_recheck`).

The failure was therefore a model-selection implementation error, not OOM, resource throttling,
watchdog termination, data capability leakage, or a launcher failure.

## Root cause

`fit_coordinate_descent_path` raised as soon as any requested lambda candidate failed the frozen
convergence contract. `_raw_inner_selection` caught that path-level exception and marked every
candidate sharing the half-life as failed. A single weak-lambda nonconvergence consequently erased
already-converged strong-lambda fits. Once this happened for all four half-lives, the eligible
Elastic Net set was empty; the subsequent alignment assertion emitted the misleading error.

The rendered candidate cross-product was independently checked: 72 Elastic Net candidates, 18 per
half-life, all `(H, l1_ratio, lambda_max_fraction)` keys unique and complete. The failure was not a
candidate-ID collision or a missing grid row.

## Correction

- A warm-start path now returns converged fits and per-candidate convergence failures separately.
- Only the candidate that actually violates the convergence contract becomes ineligible.
- Failed candidates remain in the warm-start checkpoint sequence on later inner folds, but are not
  scored and are not recorded as failures again. Thus another candidate's lambda trajectory cannot
  change because of prior failure history.
- Outer refits and all ordinary single-candidate APIs remain fail-closed if their requested candidate
  does not converge.
- Failure evidence now records fraction, iteration count, and dual gap.

The strict model contract remains unchanged: cyclic selection, float64, `tol=1e-8`,
`max_iter=50000`, warm start, `n_iter < 50000`, and `dual_gap <= 1e-7`.

## Study disposition

The failed run was appended to its study manifest with `status=failed` and
`eligible_as_parent=false`; no incomplete output was registered. Because the correction changes the
code revision, that study cannot be resumed as if it had used the repaired code. A replacement study
must freeze the new deployed revision and may then restart Development. No Bridge or Final label
capability was opened.
