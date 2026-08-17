# Open5m no-RF Development Performance v2 Design

## Contract boundary

The next Open5m no-RF study keeps all 292 Development dates, 837,908 rows, 127 features, six outer folds, nested inner folds, four half-lives, and the 15 required model families. Random Forest remains excluded and Spike-and-Slab remains deferred. The only registered selection-scope change is a coarse screen for AdaBoost, HistGBRT, LightGBM, and XGBoost: all preregistered base-config/checkpoint pairs run on the full rows of the largest frozen inner block at H=120, and the existing paired one-SE acceptance set is promoted to the full grid. Screen results are audit-only and cannot become OOF metrics or champions.

The numerical precision contract is not relaxed. Coordinate descent keeps `tol=1e-8` and the exposed per-sample dual-gap threshold `1e-7`; iteration count is diagnostic, with deterministic continuation up to 20 million iterations. Failure to converge stops the study instead of silently removing a candidate. Weighted sufficient statistics replace transformed-design prematerialization, with real-largest-fold equivalence required for coefficients, support, predictions, daily RankIC, and selected candidate.

The currently frozen real input resolves the largest inner training fold to 777,192 rows by 127 features. The earlier 745,645 figure belonged to the terminated input revision and is not used for v2 admission. P-spline production solves the registered penalized objective directly from shared basis Gram/RHS systems for each lambda; legacy cyclic backfitting remains an equivalence reference only. This removes repeated row scans without changing the coefficient, EDF, prediction, or selection definition.

## Execution and backend design

Predictive work is decomposed into `(family, context_fold, inner_fold, H, configuration_group)` units. Autoencoder work uses `(fold, H, latent_dim, seed)` and shares one encoder fit between the two ridge heads. A cross-stage DAG ready queue schedules all ready work with global CPU, memory, and one exclusive GPU token; reducers remain barriers. Costs and phase timings use one unit across task inventory, progress, scheduling, and ETA.

XGBoost, LightGBM-CUDA, AE-Ridge, and raw+AE-Ridge require CUDA. P-spline chooses CPU or CUDA small-matrix execution once from a real-data feasibility artifact before identity generation. Every family has one frozen backend per study. GPU reproducibility means bitwise identity on the same GPU UUID, driver/CUDA, library build, seed, and thread contract; CPU/GPU equality is neither required nor claimed. LightGBM is the sole source-build exception, built from an exact official commit with `-DUSE_CUDA=ON` and a hashed wheel/build log.

All hot scratch, scheduler locks, task shards, reusable matrices, and caches must live on a local filesystem. The durable study/output root may remain on s3fs, but workers publish only completed artifacts there; s3fs/FUSE/network mounts are rejected for hot scratch before study creation. The authoritative wheel environment may remain durable on s3fs, but execution uses an immutable, hash-verified local staging copy under `/tmp/sirui-ml-runtime`; direct imports from the s3fs venv are forbidden because lazy module/page reads otherwise enter the measured critical path.

## Admission and identity

Formal Development remains forbidden until a real-data admission artifact passes. Each family’s heaviest unit runs on the largest inner fold, using one CPU worker or one exclusive GPU. CPU SMT scaling and CPU/GPU overlap are measured rather than assumed. The frozen task inventory and measured effective concurrency feed the required formula `unit_seconds * task_count / effective_concurrency`; both conservative total work and overlapped DAG simulation must be at most 36,000 seconds.

The checked-in v2 contract package freezes methodology but deliberately does not create a study identity. The one formal numerical/protocol/study identity is generated only after implementation, real-data equivalence, backend freeze, resource calibration, environment freeze, and performance admission all pass. This prevents intermediate code revisions from creating misleading or immediately obsolete study identities. The terminated `fd17b0a` study remains audit-only and parent-ineligible.
