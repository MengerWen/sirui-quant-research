# Numerical equivalence classification

Bitwise-equivalent (`np.array_equal`/exact hash on server):

- Date-balanced decay vectorization, process-shared `(date-set hash, H)` cache, and process-shared read-only fold-array mmap. Two independent dataset instances load arrays/weights with `np.array_equal`, while their assembly counters remain one.
- AE monitor early stop and `(fold, H, K, seed)` representation reuse across both ridge heads and lambda values.
- PCA `(fold, H)` decomposition reuse; fold-array LRU; P-spline raw design reuse; adaptive/sparse shared precomputations.
- Serial versus process-parallel XGBoost/P-spline/mixed task outputs; scheduler retry, downward throttling, ordered result merge and task identity.
- Repeated CUDA AE on the frozen CUDA backend and repeated CPU CAE.

Approved numerical change:

- P-spline only: ordered 50,000-row Gram/RHS accumulation and `1e-6 * mean(diag(system))` stabilization. On distinct 100k Development rows the observed maxima were prediction `8.18e-11`, coefficient `2.28e-9`, EDF `3.29e-10`, within the approved frozen tolerances. Six P-spline smoke hashes change; all 72 non-P-spline hashes and all 78 input hashes remain exact.
- CPU and CUDA AE are intentionally different frozen backends and are not asserted bitwise-equal across backend. Each backend is deterministic within itself; the study backend is frozen to CUDA for `ae_ridge` and `raw_plus_ae_ridge`, with CPU fallback retained.

No other seed, H/lambda grid, checkpoint, selection rule, ddof, quantile method, random stream or model-output numerical contract changed.
