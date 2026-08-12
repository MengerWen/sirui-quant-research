# Server fixed quick benchmark and cost baseline

## Boundary and environment

- Server: `sirui-server`; repository revision: `b22c80d46225dfd4cf67be39adfc8c67e03ef10f`.
- Interpreter: `/home/wenjie/hdd-store/.venvs/sirui/bin/python`, Python 3.14.4.
- Versions: numpy 2.4.6, scipy 1.18.0, scikit-learn 1.9.0, LightGBM 4.7.0,
  xgboost-cpu 3.4.0, torch 2.13.0+cu130.
- The subset reads only existing frozen Development source shards. It does not invoke the formal
  dataset builder, create a study, write a registry, or open Bridge/Final labels.
- Server output still contains exactly the one pre-existing failed study directory; this task
  created no new study.

## Immutable subset and successful baseline

- Server root: `/home/wenjie/hdd-store/scratch/sirui/intraday-ml-compute-benchmark/e901db3`.
- Fixed subset: `subset_v3`, two real inner contexts, 32 dates/context, 64 hash-selected rows/date,
  2,048 rows × 127 features/context.
- Subset logical hash: `3bd34b9e39e3014f6795caf1d3ff77c69666d18f9a5c0f23c52be81e364e6cd3`.
- Fixed tasks: 13 predictive families × 3 representatives × 2 contexts = 78 tasks; the rendered
  candidate table contains the independently checked 988 checkpoint-groups.
- Runtime: 285.1904470999725 seconds with four bounded benchmark subprocesses; requirement
  `<= 600 seconds` passes.
- Results: 75 complete tasks. AdaBoost has three complete and three recorded candidate-level
  `ContractError` outcomes; every other family is 6/6 complete. Each family therefore has at least
  three successful unit-cost observations.
- Max per-task `ru_maxrss`: 914,411,520 bytes; swap reported by `/usr/bin/time`: 0.
- Measured one-thread DGEMM: 107.36260511091999 GFLOP/s. Measured STREAM-like triad:
  22.369772950683334 GiB/s. These are server measurements, not theoretical values.
- Baseline predicted initial broad single-seed inner-search time: 35.66110323498181 hours. The
  artifact explicitly excludes seed promotion and Outer refits and requires full-row canaries before
  resource-plan freeze.
- `COST_MODEL.json` logical hash:
  `d8b60ff5efcdaebb4a629c660e3aba7b21b44a47a504e223530c772214623a39`.

## Server file hashes

- `BENCHMARK_SUBSET_MANIFEST.json`: `ec77381d22b935341a73bcba1b3ac8ee07150914993a96431ba34f1ed225124e`
- `BENCHMARK_TASKS.json`: `3ff32d8faa63b28cbb02c3c5a504cb78eaefc92b4f5c3f2d0caf95506238ce7e`
- `BENCHMARK_RESULTS.json`: `53a8ae66a728752c3dbc623e181ba71974fe45d3ab7339b642b22be749219a42`
- `COST_MODEL.json`: `4a7034b48e6361190c150f5764ecfb45ec8ef8d0e35e9247bae41368e0a93f43`
- `baseline_v1_attempt8.log`: `7177ea7f288178f5590ea41801081ec8a70a2605db7e6bbbbd710bbbc4933372`

## Error analysis and repairs

1. `build-subset` initially referenced a nonexistent registry path. Root cause: the benchmark
   hard-coded an invented config filename instead of consuming the main ML config's authority.
   Repair: use `PLAN/factor_preregister_intraday_open5m_count_proxy_v2.yaml` and test its existence.
2. The first baseline included raw linear families via single-candidate cold starts. Weak lasso and
   elastic-net candidates then failed convergence. Root cause: raw linear is already path-optimized
   by `_fit_family_path` and is outside the stated 988 predictive-group scope. Repair: benchmark only
   the 13 predictive families and record raw linear as already path-optimized/excluded.
3. A benchmark exception handler imported `ContractError` in the wrong function scope, causing a
   `NameError`. Repair: import it in `worker` and add a source-level regression test for the exact
   import/handler pair.
4. The 4,096-row serial attempt projected beyond ten minutes because worst-complexity forests and
   per-task interpreter imports dominated. Repair: keep independent per-task processes and metrics,
   use a fixed four-process benchmark pool, and choose ordered 20/40/60-percent representatives.
5. The 512-row attempt finished in 233.51 seconds but all LightGBM representatives and five of six
   AdaBoost representatives terminated at frozen model contracts. Root cause: the quick subset was
   below the LightGBM leaf-support threshold and selected Ada weak learners unstable on that small
   sample. Repair: use 2,048 rows/context, LightGBM `min_data_in_leaf=500` representatives, and
   depth-2 Ada representatives. The superseding run has LightGBM 6/6 and Ada 3/6 complete.
6. One version audit asked metadata for `xgboost`; the installed distribution is `xgboost-cpu`.
   Repair: record the imported module version and actual distribution identity separately.

All failed attempts remain in the server benchmark root as evidence. They are not accepted cost
models and are not referenced by any study or registry.
