# Compute reuse equivalence classification

Server revision measured: `8b4fc3f649d8f80ed7451f6fbd3837a6c872e05e` for the optimized smoke; cost summary was generated on server after deployment of `9cb6e10242486534d860612e7a502573d42ff4c8`.

Bitwise-equivalent changes:

- Date-balanced decay weight vectorization and the `(date-set hash, H)` cache.
- Autoencoder monitor-loop early termination; selected epoch and final parameters remain identical.
- AE representation reuse keyed by `(fit_context_id, H, K, seed)` across family and lambda heads.
- PCA decomposition reuse keyed by `(fit_context_id, H)` across K and lambda heads.
- P-spline raw design construction/reuse and bounded cache residency, before row-block activation.
- `fit_data` fold-array LRU reuse with H-dependent weights kept separate.
- Adaptive-lasso and sparse-group-lasso shared precompute reuse.

Approved numerical change:

- P-spline only: Gram/RHS use 50,000-row ordered blocks, and both full/chunk comparison paths use `1e-6 * mean(diag(system))` diagonal stabilization. On 100,000 distinct Development rows at knots=8/lambda=0.1, full/chunk differences pass prediction `atol=1e-10,rtol=1e-8`, coefficient `atol=1e-8,rtol=1e-7`, and EDF `atol=1e-8,rtol=1e-8`.
- Consequently, six P-spline representative result hashes differ from the pre-revision baseline. All 72 non-P-spline task result hashes and all 78 input logical hashes are identical.

Computation count interpretation:

- Distinct candidate checkpoint-group dispatches remain `988 * 21 = 20,748`; these candidates have different frozen hyperparameters and must not be falsely reported as deduplicated away.
- The six reusable upstream kernels fall from 55,356 repeated executions to 1,176 input-hash-unique executions: weights 20,748→84, fold arrays 20,748→21, AE trainings 6,048→336, PCA decompositions 3,780→84, P-spline designs 1,008→63, and sparse shared precomputations 3,024→588.
- Thus the reusable-kernel redundancy ratio is 1.00 and those executions fall 97.88%; cheap/distinct estimator heads remain required.

Fixed smoke wall time fell from 285.1904471 s to 210.8067207 s (26.08%). Context-process peaks were 999,415,808 and 983,703,552 bytes. The separate full P-spline measurement is 10,913,476 KiB at 800,000 rows.
