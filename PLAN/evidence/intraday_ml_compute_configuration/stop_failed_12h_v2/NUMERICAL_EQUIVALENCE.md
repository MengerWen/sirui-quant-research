# Numerical-equivalence and contract-change inventory

- Broad-seed promotion reuse: same cached score map is kept in seed order; ensemble outputs pass `np.array_equal`.
- RF OOB deferral: same seed trees and predictions pass bitwise equality; OOB is retained only for selected Outer refit diagnostics.
- RF tree-level parallelism: every tree structure is bitwise identical; prediction reduction order differs by at most 2.220446049250313e-16, within the approved tolerance.
- P-spline row blocking remains the previously approved tolerance-bounded numerical revision.
- No candidate, H/lambda grid, seed, fold, epoch limit, or precision was reduced.
- The only PLAN revisions are the 12-hour performance gate, promotion reuse, and deferred RF OOB diagnostic timing.
