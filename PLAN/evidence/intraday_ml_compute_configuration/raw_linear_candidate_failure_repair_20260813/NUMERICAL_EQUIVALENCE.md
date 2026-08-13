# Numerical-equivalence classification

This repair changes failure isolation, not estimator mathematics.

- Candidate IDs, candidate order, H/lambda/rho grids, folds, seeds and label roles are unchanged.
- Coordinate-descent dtype, array order, objective, selection order, tolerance, iteration ceiling,
  warm-start behavior and dual-gap criterion are unchanged.
- For paths where every candidate converges, the strict API and candidate-aware API produce
  `np.array_equal` coefficient arrays and exactly equal intercepts.
- For a path containing an ineligible candidate, already-converged candidates retain the exact fit
  computed before the failure. The only behavioral correction is that these valid candidates are no
  longer discarded with the failed candidate.
- A candidate that reaches 50,000 iterations, has nonfinite state, or exceeds the frozen dual-gap
  bound remains ineligible; no tolerance was relaxed.
- The full frozen lambda sequence is still executed on subsequent folds, including failed candidates
  as warm-start checkpoints, so surviving-candidate results do not depend on failure history.

Classification: model outputs for converged candidates are bitwise equivalent; candidate-failure
bookkeeping and family availability are corrected. No approved floating-point tolerance change is
used by this repair.
