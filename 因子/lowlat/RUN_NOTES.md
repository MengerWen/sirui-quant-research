# lowlat Run Notes

> 数据访问说明（2026-07-16）：下文保留的是历史研究范围、耗时和结论。当前生产读取统一为
> 共享 `QueryPlan` 的整日抽取、内存按 code 分发；不再按股票发 SQL，不使用固定 code
> batch，也不保存 raw-like events。历史命令不代表已批准重新连接 Doris。

## 2026-07-01 Migration And Fix Pass

- Migrated `factor_lab.lowlat` into standalone package `lowlat`.
- Scope for rerun is limited to four samples: `000001` on `2024-01-02`, `2024-01-03`, `2024-01-04`; and `000002` on `2024-01-02`.
- The batch toolchain is retained, but this pass does not execute the 20-50 stock cross-section.
- Evaluation remains detection / attribution only; no IC, RankIC, grouped returns, alpha backtest, IV, or causal claim.

Detailed before/after metrics will be refreshed after rerunning the four-sample evidence set.

## Rerun Results

Samples rerun:

- `000001` x `2024-01-02`
- `000001` x `2024-01-03`
- `000001` x `2024-01-04`
- `000002` x `2024-01-02`

Key post-fix checks:

- Lifecycle reference hit rates: all four samples have `cancel_ref_hit_rate = 1.0`, `trade_ref_hit_rate = 1.0`, and `conservation_failures = 0`.
- HS2 first-bin risk set: all four samples have `first_bin_at_risk == eligible_improvements`; observed first-bin eligible counts are `27166`, `23978`, `23527`, and `31697`.
- HS3 sensitivity: all four samples generated `runs_sensitivity.parquet` with 9 rows for `qty_tol in {0, 0.1, 0.2}` x `link_window_ms in {50, 100, 300}`.
- Synthetic recovery for `000001` x `2024-01-02`: `recovery_rate = 1.0`.
- ClusterLOB cross-method check for `000001` x `2024-01-02`: real `mean_dominant_share = 0.8496`, shuffled baseline `0.8615`, lift `-0.0120`; this means the previous raw concentration number is not positive cross-method evidence after the shuffle baseline.
- Aggregate evidence matrix now covers 4 observations, 2 codes, and 3 dates under `lowlat\outputs`.

Interpretation updates:

- HS1 is reported as a significant deviation from a uniform sub-second distribution, with permutation p-values and event-type KL comparison. It is not described as a single-point spike.
- HS2 is explicitly exploratory at 10ms timestamp granularity and is not used as a strong low-latency conclusion.
- HS4 puts the `message_count >= 10` long-run口径 first; all-runs intensity is retained only as a background activity measure.

## 2026-07-03 Sample Expansion Pass

Scope follows `CODEX_PLAN_H&S_LOWLAT_EXPAND_SAMPLES_2026-07-03.md`.

Engineering prep:

- P0 list-slice refactor completed in `runs.py::_first_link_candidate` and `hazard.py::_first_outcome`.
- Regression check: reran `000001` x `2024-01-02` into a temporary output root and compared 14 parquet artifacts against the existing saved output; all matched row-for-row.
- Added `--tier {A,B}` and `--slim` to `lowlat.cli evidence`.
- Tier B skips HS2 hazard and HS3 sensitivity sweep; cross-clusterlob remains disabled for all tiers.
- Batch manifests now persist `tier / stratum / board / elapsed_seconds / status / error` and are flushed after each sample.
- Raw `events.parquet` / `events_full.parquet` caches are prohibited and no longer produced. Slim mode additionally stores `trade_count` instead of bulky derived lifecycle `trades` lists.

Sampling:

- Universe config: `configs/expand_universe.yaml`.
- Anchor date: `2024-01-02`.
- Dates: `2024-01-02`, `2024-01-03`, `2024-01-04`, `2024-06-03`, `2025-01-02`.
- High stratum includes `000001` and `000002` explicitly to preserve already-run samples. Ranks 79 and 80 are historical metadata from the original local study；当前服务器流程只消费调用方给出的 universe，并通过共享单日计划一次读取后在内存中完成统计。
- Each stratum includes at least one `30`-prefix stock.

Benchmark before batch:

| sample | tier | stratum | wall_seconds | heavy modules |
|---|---:|---|---:|---|
| `002962` x `2024-01-02` | A | high | 270.6 | `sweep_runs=138.5s`, `response_hazard=61.7s`, `build_lifecycle=21.7s`, `case_event_tables=17.8s` |
| `002867` x `2024-01-02` | B | low | 10.7 | `load_day_events=4.6s`, `build_lifecycle=1.4s`, `case_event_tables=1.0s`; hazard/sweep skipped |

Time estimate:

- Naive plan formula: `15 * 270.6s + 60 * 10.7s = 4702.5s = 1.31h`.
- Event-scaled estimate using anchor-day order counts: Tier A about `0.61h`, Tier B about `0.51h`, total about `1.12h`.
- Decision: no clipping plan is needed before the first full batch because both estimates are below the 8h hard limit and both benchmark samples are below the 30 minute single-sample stop line.

Clipping plan used: none.

Batch result:

- Manifest: `outputs/batch/batch_manifest_last_run.parquet`.
- Final statuses: `done=75`, `failed=0`, `skipped_no_data=0`.
- Batch elapsed recorded in manifest, excluding already-complete samples: `1874.3s`.
- Including the two benchmark samples run before the batch (`281.3s`), actual expansion compute time was about `2155.6s = 35.9min`.
- Slowest new sample: `002962` x `2024-01-03`, `155.9s`; no sample crossed the 30 minute stop line.

Aggregate result:

- Matrix: `outputs/aggregate/cross_section_evidence_matrix.parquet`, shape `75 x 92`.
- Figures: `cross_peak_ms_hist.png`, `cross_long_share_by_stratum.png`, `cross_rip_vs_activity.png`, `cross_stability_heatmap.png`.
- Report: `outputs/aggregate/AGGREGATE_EVIDENCE_REPORT.md`.
- Countable conclusions: HS1 `peak_ms=150` appears in `9/75` samples; `long_message_share` median is `0.0385`; RunsInProcess medians are `high=0.3747`, `medium=0.0459`, `low=0.0939`.
- `limit_hit_flag=True` appears in `2/75` samples; neither has `peak_ms=150`.
- Lifecycle quality remains clean across the expanded matrix: `core_complete_observations=75`, mean/max `conservation_failures=0`, mean `cancel_ref_hit_rate=1.0`, mean `trade_ref_hit_rate=1.0`.

Notebook:

- Added S11b 横截面扩展 to `notebooks/00_lowlat_walkthrough.ipynb`.
- Restart & Run All check passed with `jupyter nbconvert --execute` on 2026-07-03.
