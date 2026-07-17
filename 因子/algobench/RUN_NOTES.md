# RUN_NOTES

This file records real algobench runs. The CLI appends date, config hash,
elapsed seconds and failed stock-days here.

> Data-access note (2026-07-16): historical worker, memory and wall-clock
> observations below are preserved as research evidence, not current scheduler
> defaults. The current attention path shares one date-level Doris extraction,
> drains each table fully, distributes by code in memory, and never persists raw
> or raw-like rows. Re-running live scopes requires separate approval.

## PLAN 08 Remediation Run 2026-07-09
- config: `configs/wide.yaml`
- wide_manifest: `2921` stocks x `232` dates; calendar extended with business-day fallback to cover enabled event windows because cached market dates were July-only.
- anchors-build wide mode: `698743` stock-day rows; active `27`, passive `6863`, noise `76`.
- passive anchor share after buyback口径修正: about `0.98%`; `buyback_intensity` remains mostly NA because cached `market_daily` only covers a small code sample.
- existing litepanel output remains old smoke panel: `9` rows, `3` stocks x `3` dates. Full `litepanel --config configs/wide.yaml` was not executed in this run because the manifest expands to about `677672` stock-days and needs an explicit compute budget/split run.
- panel-positive-anchor intersection with current smoke panel: `0` rows.
- evalv2 rerun completed; `event_sign_total > 0` for `16` factors, `class_verdict=None with no reason` is `0`.
- pytest: `49 passed, 1 skipped`.

## PLAN 09 Remediation Run 2026-07-09
- F1 event out-of-range regression fixed. Current smoke panel rerun gives `event_sign_table.sign_hit non-NA = 0` and `event_sign_total > 0 factors = 0`.
- F2 market fetcher added. Practical cache fetch for `000001/000002/002962` produced `1167` market_daily rows; market-cap snapshot failed via proxy and remains explicit `_log_market_cap` degradation.
- Anchor market coverage after rebuild: `market_amount=1828`, `market_turnover=1767`, `market_close=1200`, `market_intraday_vol=1200`, `market_cap=0` non-NA rows.
- F3 diagnostics written to `outputs/anchors/anchor_diagnostics.md`; active `27`, passive `6863`, noise `76`.
- F4 full wide litepanel still not executed; existing panel remains `9` rows and panel-positive-anchor intersection remains `0`.

## Run 2026-07-06T16:05:31
- config: `$SIRUI_REPO_ROOT/因子/algobench/configs/default.yaml`
- config_hash: e2c7497623f76b60
- 000001 2024-01-02: error 11.86s KeyError('flag_ee')

## Run 2026-07-06T16:14:44
- config: `$SIRUI_REPO_ROOT/因子/algobench/configs/default.yaml`
- config_hash: e2c7497623f76b60
- 002141 2024-01-02: ok 38.11s 

## Run 2026-07-06T16:34:45
- config: `$SIRUI_REPO_ROOT/因子/algobench/configs/default.yaml`
- config_hash: e2c7497623f76b60
- 000001 2024-01-02: ok 151.72s 

## Run 2026-07-06T17:11:02
- config: `$SIRUI_REPO_ROOT/因子/algobench/configs/default.yaml`
- config_hash: bb680caa57be0376
- 002141 2024-01-02: error 151.14s MergeError("incompatible merge keys [0] dtype('<M8[ms]') and dtype('<M8[ns]'), must be the same type")

## Run 2026-07-06T17:13:47
- config: `$SIRUI_REPO_ROOT/因子/algobench/configs/default.yaml`
- config_hash: bb680caa57be0376
- 002141 2024-01-02: slow 131.83s 

## Run 2026-07-06T17:17:50
- config: `$SIRUI_REPO_ROOT/因子/algobench/configs/default.yaml`
- config_hash: bb680caa57be0376
- 002141 2024-01-02: ok 37.88s 

## Run 2026-07-06T17:27:14
- config: `$SIRUI_REPO_ROOT/因子/algobench/configs/default.yaml`
- config_hash: bb680caa57be0376
- 000001 2024-01-02: ok 0.00s 

## Run 2026-07-06T17:29:26
- config: `$SIRUI_REPO_ROOT/因子/algobench/configs/default.yaml`
- config_hash: bb680caa57be0376
- 000001 2024-01-02: ok 111.53s 

## Run 2026-07-06T17:35:48
- config: `$SIRUI_REPO_ROOT/因子/algobench/configs/default.yaml`
- config_hash: bb680caa57be0376
- 002141 2024-01-03: ok 19.82s 

## Run 2026-07-06T21:35:26
- config: `$SIRUI_REPO_ROOT/因子/algobench/configs/default.yaml`
- config_hash: bb680caa57be0376
- 000001 2024-01-02: slow 256.90s 

## Run 2026-07-06T21:39:21
- config: `$SIRUI_REPO_ROOT/因子/algobench/configs/default.yaml`
- config_hash: bb680caa57be0376
- 000001 2024-01-02: slow 126.76s 

## Run 2026-07-06T21:41:46
- config: `$SIRUI_REPO_ROOT/因子/algobench/configs/default.yaml`
- config_hash: bb680caa57be0376
- 000001 2024-01-02: ok 106.15s 

## Run 2026-07-06T21:44:57
- config: `$SIRUI_REPO_ROOT/因子/algobench/configs/default.yaml`
- config_hash: bb680caa57be0376
- 000001 2024-01-02: ok 99.18s 

## Run 2026-07-07T01:30:32
- config: `$SIRUI_REPO_ROOT/因子/algobench/configs/default.yaml`
- config_hash: bb680caa57be0376
- 000001 2024-01-02: ok 101.91s 
- 000001 2024-01-03: ok 74.36s 
- 000001 2024-01-04: ok 77.01s 
- 000001 2024-01-05: slow 132.83s 
- 000001 2024-01-08: ok 80.00s 
- 000001 2025-01-02: slow 171.66s 
- 000001 2025-01-03: slow 132.94s 
- 000001 2025-01-06: slow 161.75s 
- 000001 2025-01-07: ok 109.51s 
- 000001 2025-01-08: slow 144.57s 
- 000002 2024-01-02: ok 100.68s 
- 000002 2024-01-03: ok 113.66s 
- 000002 2024-01-04: slow 122.53s 
- 000002 2024-01-05: ok 90.06s 
- 000002 2024-01-08: ok 103.93s 
- 000002 2025-01-02: slow 134.37s 
- 000002 2025-01-03: slow 124.08s 
- 000002 2025-01-06: ok 94.28s 
- 000002 2025-01-07: ok 75.26s 
- 000002 2025-01-08: ok 99.64s 
- 002962 2024-01-02: slow 748.45s 
- 002962 2024-01-03: slow 348.96s 
- 002962 2024-01-04: slow 253.23s 
- 002962 2024-01-05: slow 177.27s 
- 002962 2024-01-08: slow 138.82s 
- 002962 2025-01-02: ok 57.37s 
- 002962 2025-01-03: ok 96.99s 
- 002962 2025-01-06: ok 66.21s 
- 002962 2025-01-07: ok 70.21s 
- 002962 2025-01-08: ok 80.61s 
- 002241 2024-01-02: slow 792.95s 
- 002241 2024-01-03: slow 513.24s 
- 002241 2024-01-04: slow 339.23s 
- 002241 2024-01-05: slow 464.63s 
- 002241 2024-01-08: slow 311.49s 
- 002241 2025-01-02: slow 429.49s 
- 002241 2025-01-03: slow 438.26s 
- 002241 2025-01-06: slow 259.11s 
- 002241 2025-01-07: slow 351.35s 
- 002241 2025-01-08: slow 361.83s 
- 300364 2024-01-02: slow 460.26s 
- 300364 2024-01-03: slow 359.50s 
- 300364 2024-01-04: slow 353.94s 
- 300364 2024-01-05: slow 284.02s 
- 300364 2024-01-08: slow 123.11s 
- 300364 2025-01-02: ok 87.83s 
- 300364 2025-01-03: ok 111.65s 
- 300364 2025-01-06: slow 132.32s 
- 300364 2025-01-07: ok 77.14s 
- 300364 2025-01-08: ok 109.65s 
- 002884 2024-01-02: ok 23.59s 
- 002884 2024-01-03: ok 22.87s 
- 002884 2024-01-04: ok 22.71s 
- 002884 2024-01-05: ok 22.46s 
- 002884 2024-01-08: ok 18.04s 
- 002884 2025-01-02: ok 35.53s 
- 002884 2025-01-03: ok 30.00s 
- 002884 2025-01-06: ok 29.65s 
- 002884 2025-01-07: ok 32.58s 
- 002884 2025-01-08: ok 25.10s 
- 301421 2024-01-02: ok 24.79s 
- 301421 2024-01-03: ok 33.32s 
- 301421 2024-01-04: ok 22.36s 
- 301421 2024-01-05: ok 21.83s 
- 301421 2024-01-08: ok 19.48s 
- 301421 2025-01-02: ok 42.48s 
- 301421 2025-01-03: ok 58.41s 
- 301421 2025-01-06: ok 57.96s 
- 301421 2025-01-07: ok 42.17s 
- 301421 2025-01-08: ok 50.52s 
- 002141 2024-01-02: ok 21.80s 
- 002141 2024-01-03: ok 14.70s 
- 002141 2024-01-04: ok 14.91s 
- 002141 2024-01-05: ok 16.81s 
- 002141 2024-01-08: ok 18.01s 
- 002141 2025-01-02: ok 11.98s 
- 002141 2025-01-03: ok 11.32s 
- 002141 2025-01-06: ok 10.52s 
- 002141 2025-01-07: ok 10.04s 
- 002141 2025-01-08: ok 10.89s 
- 002344 2024-01-02: ok 20.52s 
- 002344 2024-01-03: ok 22.12s 
- 002344 2024-01-04: ok 18.29s 
- 002344 2024-01-05: ok 22.26s 
- 002344 2024-01-08: ok 20.55s 
- 002344 2025-01-02: ok 39.23s 
- 002344 2025-01-03: ok 39.39s 
- 002344 2025-01-06: ok 30.59s 
- 002344 2025-01-07: ok 24.22s 
- 002344 2025-01-08: ok 27.40s 
- 002899 2024-01-02: ok 20.58s 
- 002899 2024-01-03: ok 16.72s 
- 002899 2024-01-04: ok 16.06s 
- 002899 2024-01-05: ok 17.07s 
- 002899 2024-01-08: ok 14.88s 
- 002899 2025-01-02: ok 51.39s 
- 002899 2025-01-03: ok 68.99s 
- 002899 2025-01-06: ok 53.44s 
- 002899 2025-01-07: ok 48.93s 
- 002899 2025-01-08: ok 50.16s 
- 002867 2024-01-02: ok 23.73s 
- 002867 2024-01-03: ok 21.18s 
- 002867 2024-01-04: ok 22.98s 
- 002867 2024-01-05: ok 24.94s 
- 002867 2024-01-08: ok 23.20s 
- 002867 2025-01-02: ok 39.98s 
- 002867 2025-01-03: ok 55.80s 
- 002867 2025-01-06: ok 40.82s 
- 002867 2025-01-07: ok 28.77s 
- 002867 2025-01-08: ok 25.93s 
- 300637 2024-01-02: ok 23.05s 
- 300637 2024-01-03: ok 25.08s 
- 300637 2024-01-04: ok 22.84s 
- 300637 2024-01-05: ok 25.76s 
- 300637 2024-01-08: ok 24.31s 
- 300637 2025-01-02: ok 21.54s 
- 300637 2025-01-03: ok 22.86s 
- 300637 2025-01-06: ok 18.18s 
- 300637 2025-01-07: ok 18.90s 
- 300637 2025-01-08: ok 20.49s 
- 002311 2024-01-02: ok 25.59s 
- 002311 2024-01-03: ok 34.57s 
- 002311 2024-01-04: ok 25.58s 
- 002311 2024-01-05: ok 31.92s 
- 002311 2024-01-08: ok 29.67s 
- 002311 2025-01-02: ok 45.99s 
- 002311 2025-01-03: ok 56.36s 
- 002311 2025-01-06: ok 57.94s 
- 002311 2025-01-07: ok 39.71s 
- 002311 2025-01-08: ok 46.04s 
- 300078 2024-01-02: ok 22.24s 
- 300078 2024-01-03: ok 24.16s 
- 300078 2024-01-04: ok 23.06s 
- 300078 2024-01-05: ok 23.87s 
- 300078 2024-01-08: ok 23.49s 
- 300078 2025-01-02: ok 24.72s 
- 300078 2025-01-03: ok 24.95s 
- 300078 2025-01-06: ok 23.18s 
- 300078 2025-01-07: ok 19.83s 
- 300078 2025-01-08: ok 23.00s 
- 300111 2024-01-02: ok 22.33s 
- 300111 2024-01-03: ok 19.66s 
- 300111 2024-01-04: ok 16.46s 
- 300111 2024-01-05: ok 21.36s 
- 300111 2024-01-08: ok 19.44s 
- 300111 2025-01-02: ok 32.65s 
- 300111 2025-01-03: ok 31.34s 
- 300111 2025-01-06: ok 37.71s 
- 300111 2025-01-07: ok 28.85s 
- 300111 2025-01-08: ok 27.18s 

## Litepanel Run 2026-07-09T17:18:48
- config: `$SIRUI_REPO_ROOT/因子/algobench/configs/wide.yaml`
- config_hash: 326a9c58d5787136
- output: `$SIRUI_OUTPUT_ROOT/algobench/panel/panel_stock_day_wide.parquet`
- stock_days: 1
- avg_elapsed_seconds: 25.7228
- 000001 2024-01-02: ok 25.72s 
- deferred_na_columns: kx__burst_count: requires reliable L1 quote-change reconstruction; deferred from PLAN 03 lite run.; kx__burst_seconds: requires reliable L1 quote-change reconstruction; deferred from PLAN 03 lite run.; ccp__flick: requires stable sub-bucket quote flicker bars; deferred from PLAN 03 lite run.

## Litepanel Run 2026-07-09T17:24:13
- config: `$SIRUI_REPO_ROOT/因子/algobench/configs/wide.yaml`
- config_hash: 326a9c58d5787136
- output: `$SIRUI_OUTPUT_ROOT/algobench/panel/panel_stock_day_wide.parquet`
- stock_days: 9
- avg_elapsed_seconds: 33.1465
- 000001 2024-01-02: ok 20.11s 
- 000001 2024-01-03: ok 17.77s 
- 000001 2024-01-04: ok 18.82s 
- 000002 2024-01-02: ok 20.64s 
- 000002 2024-01-03: ok 20.50s 
- 000002 2024-01-04: ok 22.30s 
- 002962 2024-01-02: ok 76.22s 
- 002962 2024-01-03: ok 58.82s 
- 002962 2024-01-04: ok 43.13s 
- deferred_na_columns: kx__burst_count: requires reliable L1 quote-change reconstruction; deferred from PLAN 03 lite run.; kx__burst_seconds: requires reliable L1 quote-change reconstruction; deferred from PLAN 03 lite run.; ccp__flick: requires stable sub-bucket quote flicker bars; deferred from PLAN 03 lite run.

## Litepanel Run 2026-07-09T17:24:33
- config: `$SIRUI_REPO_ROOT/因子/algobench/configs/wide.yaml`
- config_hash: 326a9c58d5787136
- output: `$SIRUI_OUTPUT_ROOT/algobench/panel/panel_stock_day_wide.parquet`
- stock_days: 0
- avg_elapsed_seconds: 0.0000
- 000001 2024-01-02: skipped 0.00s 
- deferred_na_columns: kx__burst_count: requires reliable L1 quote-change reconstruction; deferred from PLAN 03 lite run.; kx__burst_seconds: requires reliable L1 quote-change reconstruction; deferred from PLAN 03 lite run.; ccp__flick: requires stable sub-bucket quote flicker bars; deferred from PLAN 03 lite run.

## PLAN 12 Task 6 Smoke 2026-07-11 (hard checkpoint failed)

- Scope was strictly limited to codes `000001`, `000002`, `002962` and dates `2024-01-02`, `2024-01-03`, `2024-01-04` (9 stock-days). No broader run was started.
- Config hash: `aab3799764db9ce5`; factor registry hash: `c5e4a3765c351ea4`; attention code hash: `d297d7d219d949d8`.
- Old per-stock path: 9 measured stock-days totalled `226.484s`; observed sampled peak RSS was approximately `3420.6 MiB`.
- New daily-batch path: total wall time `240.414s`; observed sampled peak RSS was approximately `3662.4 MiB`.
- New-path daily elapsed times: `82.356s`, `62.028s`, `54.378s` for 2024-01-02/03/04. The remaining approximately `41.65s` of total wall time was period universe/cache loading and orchestration outside the per-day manifests.
- New-path timing totals from the three manifests: scan plus event build `29.630s`, attention factor build `168.834s`, shard write `0.188s`. The main bottleneck was factor/lifecycle/EE/SRuns construction (about 70.2% of total wall time and 85.0% of manifest-timed work); shard output was negligible.
- Projected raw rows for the three-code batches were respectively: 2024-01-02 order/trade/cancel `476734/322020/123803`; 2024-01-03 `364266/232679/101747`; 2024-01-04 `338681/223147/82404`. Each shard emitted exactly 3 rows, all `factor_status=ok`.
- The new path was about 6.2% slower than the sum of the nine old per-stock measurements in this under-filled three-code smoke, and used about 241.8 MiB more sampled peak RSS. This smoke does not demonstrate a speedup from batching.
- Full-market linear extrapolation uses the measured new-path wall time: `240.414 / 9 = 26.7127s` per stock-day. The cached PIT universe contains 2782 eligible codes on each smoke date, giving `74314.6s = 20.643h` per full-market trading day. Multiplying by 242 trading days gives `4995.6h = 208.15` serial calendar days. This is a simple linear development-time estimate, not a production SLA; the three-code smoke under-fills the configured batch size 16 and includes fixed universe-loading overhead.
- Hard checkpoint failure: side-only B/S exchange was not invariant on real data. `000001@2024-01-03` changed all three `attn__sruns_*` shares with maximum absolute difference `5.975483094802607e-05`; `000002@2024-01-03` changed all three `attn__sruns_*` shares with maximum absolute difference `9.74848898420747e-05`. The tolerance remained `1e-12` and was not relaxed.
- Exact failing values for `000001@2024-01-03`: count `0.004376804472019166 -> 0.004361447263345414`; qty `0.015068574902933556 -> 0.01500882007198553`; amount `0.015028991449301747 -> 0.014969303829545129`.
- Exact failing values for `000002@2024-01-03`: count `0.002169038798986157 -> 0.0022665236888282318`; qty `0.001464181182615714 -> 0.0014679891960945584`; amount `0.0014618475219275548 -> 0.0014656387484106106`.
- Source diagnosis: `lowlat/runs.py` chooses the active-execution reference as `bid_id` for side B and `ask_id` for side S. Swapping only the order `side` column therefore changes SRuns active-execution candidates. No fix was attempted in this session because Task 6 is a hard stop.
- The smoke process was terminated after the first hard-check failure. Five of nine real stock-days had completed the auxiliary checks at termination; three passed and two failed side invariance. The final accepted 12-factor x 9-row reconciliation table was therefore not produced, and Task 7 or any full-market run remains forbidden.

## PLAN 12 Task 6 Rerun + Performance Optimization 2026-07-11 (checkpoint PASSED)

Context: PLAN v1.5 removed the B/S / direction-swap invariance test from all Task 4/6/13 acceptance. This rerun applies performance optimizations to the shared compute path and re-runs the remaining six Task 6 reconciliation checks. Same smoke scope: codes `000001`, `000002`, `002962`, dates `2024-01-02/03/04` (9 stock-days).

### Optimizations (output-preserving; verified bit-identical)
Three hot spots were confirmed by cProfile on the smoke stock-days (per 3 stock-days, profiled): `build_lifecycle` ~86s, SRuns `build_runs` ~76s (of which `_first_link_candidate` ~26s self-time), effective-price row-wise `apply` ~12s. All were the classic "Python loop + scalar `.loc`/`.itertuples` + per-row object construction" pattern.

- `lowlat/lifecycle.py::build_lifecycle`: replaced `orders.iterrows()` + per-order `cancel_first.loc[oid, col]` scalar lookups with `itertuples()` + pre-materialized dicts (`cancel_qty_map`, `cancel_first_ts/seq/pos`).
- `lowlat/runs.py::build_runs` / `_first_link_candidate`: precompute int64-nanosecond timestamps once (Python-int list) and compare integers in the forward scan instead of rebuilding `pd.Timestamp(row.ts)` per scanned record; replaced per-cancel `origin = life.loc[oid]` with the already-built `order_side` / `order_price_tick` dicts; hoisted the constant `link_window` timedelta out of the per-cancel loop.
- `algobench/attention.py::build_attention_stock_day`: vectorized the common limit-order `effective_price = submit_price_tick / price_scale`; the row-wise fallback now runs only on the rare market orders that need the first-trade price.

### Correctness gate
- Baseline (pre-optimization) vs candidate (post-optimization) 12 attention factors + 8 aux columns captured on all 9 smoke stock-days: **180/180 numeric values exactly equal, max |Δ| = 0.000e+00** (not merely within 1e-12).
- Unit suites all green: `lowlat` 21 passed, `clusterlob` 26 passed, `algobench` 86 passed / 1 skipped. (The 5 `tests/test_attention_panel.py` items error at fixture setup on a Windows pytest-temp-dir permission issue; confirmed pre-existing by reproducing them on the clean baseline with the optimizations stashed — not a regression from this work.)

### Task 6 reconciliation (v1.5 acceptance, six checks) — PASS
Old per-stock path vs new daily-batch panel, 9 stock-days:
- 12 factors old==new: all `max|Δ| = 0.00e+00` (<= 1e-12). PASS
- `order_count` old==new: PASS
- all shares in `[0,1]` or NaN: PASS
- `core_union >= ee`, `core_union >= sruns`, `ee >= fast_cancel_1s` per weight family: PASS
- (B/S swap check intentionally absent per v1.5.)

### Timing (within a single back-to-back session; absolute times carry run-to-run and data-driven variance, so treat the ratio as the reliable figure)
- Factor-build time for the 9 smoke stock-days: baseline `331.5s` -> optimized `127.6s` = **~2.6x** faster, output bit-identical.
- New-path Task 6 manifests (optimized): 2024-01-02 scan `19.9s` / factor `54.3s` / write `0.36s`; 01-03 scan `14.7s` / factor `39.1s`; 01-04 scan `15.2s` / factor `31.6s`. Factor build ~125s / 9 = ~13.9s per stock-day.
- These three codes are among the market's heaviest (002962 had 557,144 standardized events on 01-02); the market's median stock is far lighter, so a full-market day will average well below this.

### Extrapolation and Task 7 gate (still requires parallelism)
- Naive linear × 2782 eligible codes on the optimized factor-build rate (~13.9s/stock-day, heavy-stock biased): ~10.7h per full trading day, ~108 serial days for 2024. Down roughly 2x from the pre-optimization estimate, but still infeasible serially.
- Conclusion: the compute path is materially faster with identical numbers, but **by-day multiprocessing remains required** before Task 7. Days are independent; the daily raw scan is shared across all codes, so per-day parallelism plus the lighter median stock should bring a full year into an over-weekend window. A proper go/no-go estimate should be re-benchmarked on a stratified sample (heavy/medium/light activity), not on these three heavy codes.
- The 3-code smoke shards written under `outputs/attention/panel/shards/` are partial (3 rows each); a full Task 7 run will recompute them automatically because the `expected_codes` fingerprint differs. No commit or push was performed.

## PLAN 13 Task 2 — 27-Factor Lifecycle-Mask Smoke 2026-07-12 (PASS)

- Scope was strictly limited to the fixed reconciliation sample: codes `000001`, `000002`, `002962` and dates `2024-01-02`, `2024-01-03`, `2024-01-04` (3 stocks x 3 dates = 9 stock-days). These dates are an implementation smoke only; no IC/evaluation was run and no Task 3+ computation was started.
- Config: `configs/attention13_recent1y.yaml`; config hash: `b8013a62a8ea7532`; factor registry hash: `15975bebdc1c2e22`.
- Old path: `data.load_events(code,date,cfg)` followed by `build_attention_stock_day`; new path: `run_attention_panel(..., dates=3, codes=3, force=True)` followed by the three daily shards. Both paths emitted the same 9 `(code,date)` keys and all rows had `factor_status=ok`.

### Old-new factor reconciliation (`atol <= 1e-12`)

| trace set | count max abs delta | qty max abs delta | amount max abs delta | rows per factor | result |
|---|---:|---:|---:|---:|---|
| `ee` | 0.000e+00 | 0.000e+00 | 0.000e+00 | 9 | PASS |
| `fast_cancel_500ms` | 0.000e+00 | 0.000e+00 | 0.000e+00 | 9 | PASS |
| `fast_cancel_1s` | 0.000e+00 | 0.000e+00 | 0.000e+00 | 9 | PASS |
| `fast_cancel_2s` | 0.000e+00 | 0.000e+00 | 0.000e+00 | 9 | PASS |
| `fast_cancel_10s` | 0.000e+00 | 0.000e+00 | 0.000e+00 | 9 | PASS |
| `cancel_any` | 0.000e+00 | 0.000e+00 | 0.000e+00 | 9 | PASS |
| `taker` | 0.000e+00 | 0.000e+00 | 0.000e+00 | 9 | PASS |
| `sruns` | 0.000e+00 | 0.000e+00 | 0.000e+00 | 9 | PASS |
| `core_union` | 0.000e+00 | 0.000e+00 | 0.000e+00 | 9 | PASS |

This table covers all 9 trace sets x count/qty/amount = 27 registered factors. Additional gates:

| gate | result |
|---|---|
| old-new `order_count` identical on all 9 rows | PASS |
| all 27 new-path shares in `[0,1]` or NA | PASS |
| `FC_500MS <= FC_1S <= FC_2S <= FC_10S <= CANCEL_ANY` for count/qty/amount | PASS |
| `FC_1S <= EE_ALL` for count/qty/amount | PASS |
| `CORE_UNION >= EE_ALL` and `CORE_UNION >= SRUNS_MAIN` for count/qty/amount | PASS |

### Union inclusion-exclusion check (order counts)

`CORE_UNION` remained exactly `flag_ee OR flag_ccp_sruns`; the overlap was subtracted once in every stock-day.

| code | date | EE | SRuns | overlap | observed union | EE + SRuns - overlap | result |
|---|---|---:|---:|---:|---:|---:|---|
| 000001 | 2024-01-02 | 4007 | 779 | 633 | 4153 | 4153 | PASS |
| 000002 | 2024-01-02 | 1912 | 75 | 20 | 1967 | 1967 | PASS |
| 002962 | 2024-01-02 | 15138 | 654 | 142 | 15650 | 15650 | PASS |
| 000001 | 2024-01-03 | 2242 | 285 | 15 | 2512 | 2512 | PASS |
| 000002 | 2024-01-03 | 2502 | 178 | 93 | 2587 | 2587 | PASS |
| 002962 | 2024-01-03 | 11467 | 303 | 40 | 11730 | 11730 | PASS |
| 000001 | 2024-01-04 | 2247 | 150 | 7 | 2390 | 2390 | PASS |
| 000002 | 2024-01-04 | 2839 | 224 | 123 | 2940 | 2940 | PASS |
| 002962 | 2024-01-04 | 6530 | 130 | 78 | 6582 | 6582 | PASS |

- New-path daily shard results: 2024-01-02 `3 ok / 0 error` in `39.875s`; 2024-01-03 `3 ok / 0 error` in `30.342s`; 2024-01-04 `3 ok / 0 error` in `26.676s`.

## PLAN 13 Task 3 — By-Day Parallel Runner and 2025-07-01 Full-Market Benchmark (2026-07-12)

Task 3 only was executed. No full-market date other than `2025-07-01` was run, no Task 4 work was started, and nothing was pushed.

### Preconditions and parallel-runner acceptance

- The worktree was clean before starting. The session-A commits were present at `0204cab` (`plan13: single-window config and expanded registry`) and `f64ee8c` (`plan13: five lifecycle-derived attention masks`).
- Baseline test run: `90 passed, 1 skipped, 5 errors`; all five errors were the known Windows pytest temporary-directory `PermissionError` failures in `tests/test_attention_panel.py`, with no code-test failure.
- Implemented a by-day `ProcessPoolExecutor` runner, CLI `attention-panel --workers N`, and `runtime.attention_workers` with default `1`. Each date is collected independently, so an exception records only that date as failed and does not cancel other dates.
- Unit acceptance used the same two synthetic dates and the same output root: forced one-worker and two-worker reruns produced byte-identical Parquet shard files. Removing one date's raw order table caused only that date to fail while the other date completed and wrote its shard.
- Post-implementation full suite with a repository-local pytest basetemp: `99 passed, 1 skipped`.

### Serial full-market baseline — 2025-07-01, one worker, no SRESP

Command scope: `attention-panel --config configs/attention13_recent1y.yaml --date 2025-07-01 --workers 1 --force`.

- External wall time: `8054.765s = 134.246min = 2.237h`.
- Day-manifest elapsed time: `8009.588s`; the `45.177s` difference from external wall time is universe loading/process and CLI orchestration outside the per-day timer.
- Manifest segments: scan plus event build `2375.818s`; attention factor build `5621.969s`; shard write `0.031805s`.
- Stock-day factor-build timing distribution across `2852` stocks: P50 `1.184715s`, P90 `3.883171s`, P99 `14.764463s`, max `40.312464s`.
- Output: `2852` rows, `2852 ok`, `0 empty`, `0 error`.
- Sampled one-worker peak RSS: `6.639774 GiB`.
- Evidence is retained under `outputs/attention/benchmarks/` as the baseline stdout/stderr, monitor JSON, manifest JSON, and Parquet backup. Baseline Parquet SHA-256: `F12A0E816FFF306964D51AC21361868B56E614239C762484150BE14D5CDCA602`.

### SRESP gate (§4.4) — early termination after the result became mathematically fixed

- The comparable run used the same date, worker count, config, batch sizes, raw data, and forced recomputation; the only extra work was the existing SResp L1 reconstruction/response detection (`--benchmark-sresp`).
- Baseline wall time was `8054.765s = 134.246min`; the `+30%` gate was therefore `10471.195s = 174.520min`.
- Per explicit user instruction, PID `52708` was terminated after `18617.467s = 310.291min` without finishing. The observed runtime increase is therefore a lower bound, not a complete SRESP runtime: `>= (18617.467 / 8054.765 - 1) = +131.136%`. This also exceeds the earlier `306min / +128%` lower-bound observation.
- The lower bound alone is sufficient: even an instantaneous completion at termination would exceed the preregistered `+30%` threshold. **Decision: SRESP is not included in this round and is deferred.** No `attn__sresp_*` factors were registered.
- SRESP sampled peak RSS before termination was `7.737473 GiB`. Its stdout and stderr remained empty because the daily result is logged only after atomic shard completion; the monitor JSON records `success=false`, the termination wall time, and the sampled peak.
- The forced SRESP run was stopped before the end-of-day atomic write. Before restoration, the official shard and manifest already matched the baseline backups byte-for-byte; they were nevertheless restored from the baseline backups and verified again. No partial `.tmp` file was present in the official shard directory.

### Worker recommendation and 236-day extrapolation

- Machine: `16` physical cores (`32` logical), `31.688 GiB` physical memory.
- CPU recommendation ceiling from the preregistered rule: `min(8, 16 - 2) = 8` workers.
- Memory ceiling for the no-SRESP production path: `31.688 * 70% = 22.182 GiB`. With the measured `6.639774 GiB` one-worker peak, `3` workers require approximately `19.919 GiB` and pass; `4` workers require approximately `26.559 GiB` and fail. Memory is the binding constraint, so the recommended worker count is `3`.
- Full-window serial projection: `134.246min * 236 = 528.035h`.
- CPU-only eight-worker projection: `528.035 / 8 = 66.004h`.
- Memory-feasible three-worker projection: `528.035 / 3 = 176.012h`.

### Go/no-go

**NO-GO.** Both the hypothetical CPU-ceiling projection (`66.004h`) and the memory-feasible projection (`176.012h`) exceed the `60h` wall-clock budget. Task 4 must not start without a new user decision.

Options for user decision:

1. Optimize the per-stock-day hot path inside the factor segment. Any computation-logic change beyond batch-size tuning requires explicit user approval and output-equivalence verification.
2. Reduce one-worker peak memory enough to permit more concurrent dates while retaining the `<70%` total-memory rule.
3. Reduce the date range or stock universe.

## PLAN 13 Task 4A — Shrink to 2025-07 Single-Month Window (2026-07-12, PASS)

- Renamed `configs/attention13_recent1y.yaml` to `configs/attention13_m202507.yaml` with `git mv`.
- The only parsed config-value change is `evaluation.periods`: `recent1y: [2025-07-01, 2026-06-22]` became `m202507: [2025-07-01, 2025-07-31]`. A direct old-vs-new YAML comparison after removing `evaluation.periods` was exact; `methods`, `labels`, `attention`, `runtime`, and every other config value are unchanged.
- `paths.py` now accepts only `m202507`; all related config/path/panel/parallel tests were synchronized, and legacy period values still fail loudly.
- New config hash reported by `load_config`: `c245428fba5e915a`. Factor registry hash remains `15975bebdc1c2e22`.
- Full suite: `99 passed, 1 skipped in 20.78s` using a repository-local pytest basetemp. The preceding default-temp attempt produced only the known Windows system-temp `PermissionError` setup errors (`90 passed, 1 skipped, 9 errors`) and no code-test failure.
- The user-provided PLAN rename and single-month specification update were included in the same change set. No Task 5+ command was run and nothing was pushed.

## PLAN 13 Task 4 Step 1 — Two-Day Four-Worker Memory Gate (2026-07-12)

- Command: `attention-panel --config configs/attention13_m202507.yaml --start-date 2025-07-01 --end-date 2025-07-02 --workers 4`; background execution, no `--force`, with 30-second file sampling of process-tree RSS, available physical memory, and page-file usage.
- Result: both dates completed with `2852 ok / 0 error`; 2025-07-01 manifest elapsed `10892.893s = 181.548min`, 2025-07-02 elapsed `10463.424s = 174.390min`. Both are below the preregistered `201min` per-day ceiling, and no `MemoryError` occurred.
- Across 359 samples, peak process-tree RSS was `12.618 GiB`. Available physical memory fell to `0.671 GiB`; 9 samples were at or below `1.5 GiB`, so the memory gate did not pass.
- Page-file current usage was `1.538 GiB` at the first sample, reached `3.134 GiB`, and was `2.521 GiB` at the final sample; the OS-reported page-file peak reached `3.143 GiB`.
- Required decision: continue the full `m202507` resume run with `3` workers. The two completed shards remain valid and will be skipped by fingerprint; no failed date is automatically retried.
- Evidence: `outputs/attention/benchmarks/task4_202507/gate_w4.*`.

## PLAN 13 中期 IC 查看披露 2026-07-13

- 09:25，因用户周一午后需向 mentor 汇报进度，用户决定在窗口完成前对已落盘的 11 个交易日（2025-07-01~07-15，31378 股票日）做一次中期 RankIC 查看。计算由会话临时脚本完成（标签口径按 PLAN §3.1，逐日 Spearman、min 30 名），未触碰管线代码与 config，产物仅存于会话 scratchpad，不入库。
- 预先承诺：剩余交易日照常补算（07-16~07-18 补跑执行中，07-21~07-31 待续）；正式评价仍以 Task 5/6 的全月产物为准；因子定义与检测参数不因预览结果作任何变更。
- 本条即红线 7 意义下"首次查看 IC"的时点披露；此后任何实现修改仅限 bug 修复并记修复日志。

## PLAN §2/§8 数据质量预核查与早盘证据窗口（2026-07-16）

### 只读本地样本预核查

- 脚本：`scripts/data_quality_preflight.py`；纯内存核查：`src/algobench/data_quality.py`；报告：`reports/DATA_QUALITY_PREFLIGHT_LOCAL_2026-07-16.md`。
- 输入是本次任务前已经存在的 lowlat legacy `code=*/date=*/events_full.parquet`，范围为 000001、000002、002962 × 2024-01-02、2024-01-03、2024-01-04、2024-06-03、2025-01-02，共 15 股票日。脚本只读这些文件，只写一个 Markdown 报告；未连接 Doris，未写新的 Parquet/CSV/Arrow/pickle 逐笔缓存。
- 样本共 3,545,547 条事件：order 1,849,646、trade 1,241,125、cancel 454,776。15/15 股票日 `channel_no` 单票恒定；重复 seq 键 0，观察顺序倒退 0；重复/无效 order_id 均为 0。
- `data_time` 对应的标准化 `ts` 在全部 15 股票日均为 10ms 实测网格，sub-ms 非零事件 0。相同时间戳的额外事件为 1,869,819 / 3,545,547（52.737109%）；低于 10ms 的 `subhuman_latency` 不可可靠区分，同时间戳内继续以 seq 定因果顺序。
- trade 的 bid_id/ask_id 共 2,482,250 / 2,482,250 回填，cancel 的 order_id 共 454,776 / 454,776 回填，15/15 股票日引用全部完整。
- 对 1,849,646 张唯一订单按 `live=max(Q0-traded-cancelled,0)` 独立核查，整数股守恒违反 0，违反率 0.000000%；没有使用 lifecycle 的 clip 结果掩盖超减。
- 证据限制：legacy 样本写盘前已按 `(channel_no, seq)` 排序，因此倒退为 0 只验证保存后的观察顺序与查询排序契约；本结果不是新增服务器实测，也不替代全市场/全研究期运行时校验。

### `[09:30,10:30)` 消费者硬边界

- 新增 `src/algobench/event_windows.py`，在同一股票—日内存事件切片上生成互斥且穷尽的 `context_events`（`<09:30`）、`evidence_events`（`[09:30,10:30)`）和 `future_forbidden`（`>=10:30`）。
- `AttentionPanelConsumer(window_version="open1h_v1")` 仍接收 `DailyScheduler` 分发的同一日三表内存切片，只构建一次完整事件流并切分；factor builder 的唯一事件实参是 `evidence_events`。`context_events` 不参与行为评分，`future_forbidden` 不跨过 factor-builder 调用边界。
- 为保持历史 27 列可复现，现有 `run_attention_panel` 显式固定 `legacy_continuous_v0`；正式 `score_v1` 调度必须显式选择 `open1h_v1` 并使用独立输出路径/列名，不能复用或覆盖旧 shard。
- 精确边界测试覆盖 09:29:59.999、09:30:00.000、10:29:59.999、10:30:00.000；spy builder 另验证只收到中间两条 evidence 事件。
- `lv2_snapshot_workspace/src/snapshot/io.py`、`query_plan.py`、`scheduler.py` 均无改动；没有新增 Doris 访问路径、小时 SQL 或同日重复抽取。本次未运行生产 attention panel，也未覆盖 `outputs/attention` 历史产物。

### 验证

- 焦点回归：`11 passed`（`test_event_windows.py`、`test_data_quality.py`、`test_attention_panel.py`）。
- AlgoBench 全量回归：按 README 契约设置隔离的仓库内 `SIRUI_REPO_ROOT` / `SIRUI_OUTPUT_ROOT` 后，`109 passed, 1 skipped in 22.15s`。未设置 `SIRUI_OUTPUT_ROOT` 的第一次全量尝试仅在 7 个配置加载项报 unresolved environment variable；其余 102 项通过，该环境错误不经过本次代码路径。
- snapshot 网关/调度/存储策略回归：`43 passed in 2.47s`（`test_query_plan.py`、`test_scheduler.py`、`test_storage_policy.py`、`test_doris_io.py`）。
- `python -m compileall` 与 `git diff --check` 均通过；网关/QueryPlan/DailyScheduler 无 diff。任务开始时已存在且未跟踪的 `research/旧factors/` 状态保持不变，本次未修改其中任何文件。

## PLAN §2.3 正式 lifecycle 与主动方判定（2026-07-16）

### 正式 schema 与窗口边界

- 新增 `src/algobench/formal_lifecycle.py`，输入 Prompt 1 的 `EventWindows`；只拼接并回放 `context_events + evidence_events`，只输出 `evidence_events` 内申报的目标订单，`future_forbidden` 不进入正式回放。
- 复用 `lowlat.events.standardize_events` 的标准事件与 seq 排序，以及共享 `snapshot.OrderBook` 的动作前 BBO。正式数量另用未裁剪的整数账本；订单簿的 `strict=False` 只用于异常后继续恢复 BBO，任何 clip 后数量都不进入正式 lifecycle。
- `lifecycle_v1` 输出身份/提交字段、有序 `trade_events/cancel_events`、first/last ts/seq、逐子事件 `remaining_before/remaining_after`、成交/撤单/存量与 ratio、严格终点、四种纯物理 `end_state`、`conservation_ok/ref_complete/anomaly_reasons/observable_for_lifecycle`。
- live 订单的 `terminal_ts` 固定为 10:30、`terminal_seq` 为空、reason 为 `observation_end_1030`；窗口内已终结订单使用最后相关 trade/cancel 的真实 ts/seq，不再沿用 lowlat“首撤否则首成交否则提交”的历史语义。
- 超减、负 remaining、引用缺失和重复终结全部保留原值与稳定异常原因，不 clip；`observable_for_lifecycle=False`，从依赖 lifecycle 的分母剔除。`end_state` 仍只表达物理状态，不混入质量异常。

### 正式主动方

- 同一 trade 先按两侧 `submit_seq` 选择后提交候选，再用候选进入前的对手方 BBO、`ord_type` 和 seq 邻接一致性交叉验证；每个成交子事件写 `formal_aggressor_determined/order_id/side/reason`。
- 默认 pre-state 来自 context+evidence 的因果订单簿，并预留 `pre_state_by_submit_seq`（`best_bid_tick/best_ask_tick`）覆盖接口供 Prompt 3 接入。
- 引用缺失、BBO 不可得、非 marketable 限价单、side/时序冲突、非邻接和未完成正式规则的 U/其他特殊类型都保持不可判定，不回退为 maker。M 市价单在对手方 BBO 可得且其余证据一致时可判定；价格 0 不作为真实价格。
- lowlat 3-event `is_taker` 及 `role` 完全未修改，仍为历史 binary baseline；正式字段只存在于新 lifecycle 子事件。

### 落盘与验证

- 新路径：`lifecycle/win_0930_1030/code=<code>/date=<date>/lifecycle.parquet`，与旧 `lifecycle/code=...` 隔离；仅写订单级派生 lifecycle 和 metadata，符合 `docs/storage-boundary.md`。
- 新增 `tests/test_formal_lifecycle.py`：7 passed，覆盖部分成交后撤、多次部分撤单、10:30 仍挂、守恒违反、引用缺失、重复终结、主动方一致/冲突/M 市价单及新目录 parquet 往返。
- 焦点回归：29 passed（formal lifecycle、event windows、attention panel、legacy AlgoBench methods、server paths）。第一次从仓库根目录组合执行时，attention 的 6 个相对 config 加载项因工作目录错误报错；按项目约定从 `因子/algobench` 重跑后全部通过，非代码失败。
- AlgoBench 全量回归：`116 passed, 1 skipped in 22.34s`；snapshot Doris 网关/日级调度/存储策略回归：`43 passed in 2.53s`。
- lowlat 历史 lifecycle/run 回归：`22 passed in 2.72s`，原 `is_taker`、terminal 与 legacy 输出未改；`compileall`、`git diff --check` 通过。
- 未新增 Doris 访问路径，未修改 `snapshot.io/query_plan/scheduler`，未覆盖旧 lifecycle 或 `outputs/attention`，未修改 `research/旧factors`。

## PLAN §2.5 统一 event pre-state（2026-07-16）

### 正式 schema 与因果边界

- 新增 `src/algobench/event_prestate.py`，输入同一股票—日 `EventWindows`；只拼接 `context_events + evidence_events`，以一个共享 `snapshot.OrderBook(strict=False)` 按 seq 回放。context 只恢复 09:30 初始订单簿且不输出行、不注入最近成交活动度；`future_forbidden` 从未进入回放输入。
- 每个 evidence order/cancel 输出一个动作行，每个 trade 输出 `trade_bid/trade_ask` 两个引用动作行；所有动作都先一次性取 pre-state，再 apply 当前事件，因而当前订单新增量、当前撤单/成交减量和当前成交本身都不会倒灌到其 `_pre` 字段。
- `event_prestate_v1` 包含动作身份、BBO 价量、默认 top-5 价量数组和深度汇总、全深度总量、价差、本方/对手方 BBO 与 top-N 深度、top-N 盘口不平衡、microprice、动作订单价所在档位量，以及动作前最近成交方向/量/强度。最近成交强度默认定义为 evidence 内动作前最近 1000ms 成交股数/秒；窗口前成交只影响订单簿，不进入该活动度。
- 状态、参考价和资格字段全部使用 `_pre` 后缀；正式 schema 不产生 `_post`，也不包含 FIFO/`qty_ahead`。后两项及 queue improving/optimizing 仍保持 PLAN 的独立待实现状态。

### M/U amount 口径与 lifecycle 接入

- L 使用有效申报价，M 使用动作前对手方最优价，U 使用动作前本方最优价作为 `amount_reference_price_tick_pre`；原因写入 `amount_reference_reason_pre`。可信参考价缺失时 `amount_eligible_pre=False`，而合法订单的 `count_eligible_pre/qty_eligible_pre=True`，没有首笔成交价回退。
- `formal_lifecycle.py` 已直接消费统一 pre-state 的下单行：amount 参考价和三种资格进入正式 lifecycle；主动方所需 submit 前 BBO 也来自该 schema。M 可继续按提交顺序、对手方 BBO、ord_type 和邻接证据交叉验证；U 的同侧 amount 参考价不被误当成主动方证据，仍保持主动方不可判定。
- 本步只增加内存派生表和既有正式 lifecycle 的字段，没有新增 Doris 查询、小时 SQL 或逐笔缓存写盘路径；没有运行或覆盖 `outputs/attention`，没有修改 `research/旧factors`。

### 验证

- 新增 `tests/test_event_prestate.py`：6 项因果测试覆盖 context 恢复、order/cancel/trade apply 前取值、当前成交不进入自身 recent-trade 字段、10:30 future 隔离、M/U 正常与缺失 BBO 的三种口径资格。
- 焦点回归：`35 passed in 14.73s`（event pre-state、formal lifecycle、event windows、attention panel、legacy AlgoBench methods、server paths）。
- AlgoBench 全量回归：`122 passed, 1 skipped in 21.96s`。
- snapshot 全量回归：`61 passed in 8.51s`；lowlat 全量回归：`23 passed in 2.75s`；clusterlob 因果/合成回放：`5 passed in 0.77s`。
- `python -m compileall`、`git diff --check` 均通过；`snapshot.io/query_plan/scheduler` 无 diff。

## PLAN §1/§3/§8.5 正式 soft-score 公共积木（2026-07-16）

### 纯函数积木

- 新增 `src/algobench/formal_primitives.py`：实现 `sat`，wall/event/hybrid 时间核，C/E/U 与当次真实撤量，Kq、按 tick/撤单前 spread 归一化的 Kp、带方向 G、Kbbo、动作前 marketability、成交速度 X，以及 `L_full/L_minus_p`。所有尺度、物理量和 $[0,1]$ 核均显式校验，不用 clip 掩盖异常。
- wall 距离为绝对秒数；event 距离为 `max(abs(seq2-seq1)-1, 0)` 个严格中间事件；hybrid 为 `sqrt(K_event*K_wall)`。09:30 左侧、10:30 及以后、跨日、不同调用方 segment ID（用于停牌/异常阶段）全部返回零核。
- 第一批没有实现跨日历史活动率 $\lambda$；`historical_activity_rate` 参数只作接口预留，非空时明确抛出 `NotImplementedError`，避免静默回退成当日局部活动率。

### 聚合、证据回落与右删失

- 新增 `src/algobench/formal_aggregation.py`。`EvidenceAssignment` 将直接证据、pair 边或 chain 质量回落到每个参与订单，同订单多条证据一律取 max；输入越过 $[0,1]$ 直接报错。
- `aggregate_order_scores` 直接消费 formal lifecycle 字段与 `observable_for_<factor>`。count/qty/amount 各用自己的可判定集合；amount 权重为 `submit_qty × amount_reference_price_tick_pre / price_tick_scale`，默认按仓库约定 `price_tick_scale=10000` 还原真实价格单位，无参考价订单只退出 amount。输出三种 share、三种 coverage、三种绝对活动量、三种可判定分母和三种窗口总量。
- 四订单已知答案：score 为 0.2/0.8/0.5/1.0，第 3 单因子不可观察、第 4 单 amount 不可判定；实测 count/qty/amount share 分别为 `2/3`、`580/700`、`3400/5000`，coverage 为 `3/4`、`700/1000`、`5000/14000`。门槛设为 0.8/0.6/0.4 后，count 和 amount 为 NaN、qty 正常发布，活动量仍保留供审计。
- `HorizonSpec` 默认以 $K_t=0.01$ 解得 $H_k=\theta[-\log(0.01)]^{1/p}$，显式注册 factor logic/anchor；`factor_observability` 按 `anchor+H_k<=10:30` 生成布尔列，不读取 10:30 后事件。registry 拒绝重复 logic。

### 正式命名与边界

- 新增 `src/algobench/formal_naming.py`，`FormalColumnSpec` 固定十二维顺序：logic/market/window/clock/scale/sequence/matching/calibration/decomposition/params/score_version/aggregation。所有不适用维度必须显式 `*_na`，decomposition 使用 `decomp_raw`；新名只接受 `score_v1`。
- 历史 27 个 `score_v0_binary` attention 列没有改名、回填或重跑。本次没有写任何正式因子产物，没有新增 Doris/小时 SQL/逐笔缓存路径，没有修改 `research/旧factors` 或覆盖 `outputs/attention`。

### 验证

- 新增公式测试 11 项、聚合/右删失测试 7 项、命名测试 3 项；与 event pre-state、formal lifecycle、window 边界组合回归为 `36 passed in 1.37s`。新增单位测试确认默认 `price_tick_scale=10000` 后 amount 活动量使用实际价格单位。
- AlgoBench 全量：`143 passed, 1 skipped in 22.25s`。
- snapshot 全量：`61 passed in 9.20s`；lowlat 全量：`23 passed in 2.96s`；clusterlob 因果/合成回放：`5 passed in 0.76s`。
- `python -m compileall`、`git diff --check` 均通过；`snapshot.io/query_plan/scheduler` 无 diff。

## PLAN §1.2/§4/§5/§6.6.2 正式因子预注册（2026-07-16）

### 冻结清单与 notebook 映射

- 新增 `PLAN/factor_preregister.yaml`；头部规则固定为任何修改只能追加新版本记录，不回写、不删除、不覆盖。参数集 $\theta$ 字段当前均为 `pending_calibration`，后续定标只能追加新 registry/record 版本。
- 基础库存为 53 个主因子 + 5 个 ctrl；展开因子 3 三 clock、因子 4 两个审计尺度、因子 10 三 sequence、因子 42/45 双方向和因子 53 raw/idio 后，共 66 个规格、198 条正式列，其中 `195 preregistered + 3 rejected`。
- 因子 4 的 `scale_20ms` count/qty/amount 依据本地 3,545,547 条事件、10ms 网格和 0 条 sub-ms 非零事件统一拒绝；拒绝理由冻结为“data_time 10ms 网格无法分辨 20ms 尺度”。只有 `clock_wall + scale_50ms` 三口径进入 preregistered。
- notebook 仅在清单中固化映射，本步未生成或运行 notebook：layer1..layer6/ctrl 的列数分别为 `36/42/21/39/24/21/15`，每条正式列都有唯一短别名和仓库相对 `.ipynb` 路径。

### 校验与 aggregation 收紧

- `src/algobench/formal_naming.py` 把 aggregation 严格限制为 `count/qty/amount`。测试先行实测：实现前 `4 failed, 6 passed`；实现后 `test_formal_naming.py` 为 `10 passed in 0.07s`，覆盖 3 个合法值和 `coverage_amount/activity_qty/share/Count` 4 个非法值。
- 新增 `scripts/validate_preregister.py`，只从 `SIRUI_REPO_ROOT` 或 `Path(__file__)` 解析仓库；无 Doris/RQData 访问。它校验 12 维重建、别名/列名/notebook 唯一、合法目录和依赖、每规格三口径、参数/切分、特殊变体及 raw/idio 互反配对。
- 校验器测试先行实测：脚本不存在时为 1 个 collection error；实现后 `test_validate_preregister.py` 为 `7 passed in 3.15s`。CLI 对冻结清单实测通过：主/ctrl 为 `53/5`，规格 `66`，正式列 `198`，逐层基础因子数为 `9/12/7/13/6/6/5`。

### 最终离线回归与边界复核

- AlgoBench 全量离线回归最终实测 `157 passed, 1 skipped in 27.12s`。第一次全量命令把 `因子/algobench` 误设为 `SIRUI_REPO_ROOT` 且系统 temp 无权限，结果为 `26 failed, 109 passed, 1 skipped, 22 errors`；修正仓库根后的第二次为 `146 passed, 1 skipped, 1 failed, 10 errors`，剩余项全部是 Windows 长路径限制；改用唯一短 pytest 临时根后全量通过，均未据此修改业务代码。
- 不预设 `PYTHONPATH/SIRUI_REPO_ROOT` 的独立 `python scripts/validate_preregister.py --json` 通过，证明脚本可按 `Path(__file__)` 自解析；`compileall`、`git diff --check` 和新增文件绝对路径扫描通过。
- 本步未修改 `snapshot.io/query_plan/scheduler`、未新增 Doris/RQData 访问、未运行或覆盖 `outputs/attention`、未修改 `research/旧factors`。任务开始前已有的 `research/factors` 27 个删除状态原样保留，不属于本步改动。

## PLAN §7 D1 10:30 基准与 formal9 收益标签（2026-07-16）

### 正式价格、标签与复权批次

- 新增 `src/algobench/formal_labels.py`：冻结十个价格字段和九个 `ret_d{2,3,4}_{open,close,vwap}_from_d1_1030_close`；简单收益统一为 `target/base - 1`。D2/D3/D4 只按缓存的深市市场日历推进，停牌不跳日、不前向填充，某一目标缺失不阻断后续目标。
- D1 消费者使用 raw Doris trade 的既有 UTC→Asia/Shanghai 时间语义，严格选 `data_time < 10:30:00` 的最后一笔正价正量成交；`channel_no+seq` 重复成交先去重。10:30 前无有效成交时 D1 基准和九个收益全部 NaN。
- `prepare_rqdata_price_frame` 用当日 `close_adj/close_raw` 同批调整 D1 raw close 与 raw VWAP；open/close 直接用同批 pre-adjusted 缓存。缓存装载一次性读取 adjusted/raw/calendar，并以逐文件 SHA-256 形成批次指纹；pre-adjusted shard 混合多个生成日期时拒绝运行，批次指纹变化会使旧标签 shard 自动失效。
- 现有 RQData 缓存入口的共享 pre-adjusted 范围扩展为 `2020-01-01~2026-07-09`，`configs/default.yaml` 的 raw 日线缓存范围同步；2026-07-01 后只为 D2—D4 尾部目标准备，因子 D1 研究窗口没有扩展。

### VWAP 审计、唯一日级调度与断点

- 新增 `configs/labels_d1_1030.yaml`，默认显式选择 `vwap.source=rqdata` 且 `silent_fallback=false`。`scripts/audit_rqdata_vwap_units.py` 按股票和日期分散抽样，检查 `total_turnover/volume` 的覆盖率及是否落在 raw low/high 内；报告写入 `labels_d1_1030/audits/rqdata_vwap_units.json`，并绑定 config hash、价格批次指纹和锚定日。审计未通过或指纹过期时 RQData VWAP 构建直接拒绝。
- `src/algobench/formal_label_pipeline.py` 只注册一个 `FormalLabelPriceConsumer` 到既有 `snapshot.scheduler.DailyScheduler`；没有修改 snapshot io/query_plan/scheduler。RQData 模式每个缺失 D1 只有一个整日计划；显式 Doris VWAP 模式将所需 D1—D4 合并成日期集合，每日最多一个 `QueryPlan`，同一内存 trade 切片同时产出 D1 close 和全日 VWAP。没有小时 SQL、第二网关或 raw trade 落盘。
- `scripts/build_labels_d1_1030.py` 默认 `--start 2020-01-01 --end 2026-07-01`，按 `labels_d1_1030/shards/date=YYYY-MM-DD.parquet` 写十价格+九标签及 config/batch metadata；相同 fingerprint 的完整 shard 断点跳过。目标日超出日历或缓存时保持 NaN。

### factor_lab 与合成数据实测

- `research/factor_lab.py` 使用 `algobench.paths.DEFAULT_OUTPUT_ROOT`，新增 `load_formal9_labels`；`evaluate(..., labels="formal9")` 为默认路径，summary/daily/weekly/groups/bins/diagnostics/availability 全部展开九标签。`labels="legacy"` 仍调用原 ret_cc/co/oc 构造，旧对照未删除。
- 手工对照测试为 3 股票 × 3 D1，共 9 行、每行 9 个字面量预期收益；覆盖一只股票目标日停牌但 D3/D4 继续、一只股票 D1 无 10:30 前成交、目标日缺 volume、跨除权 adjustment factor，以及 10:30 严格边界、重复/零价/零量 trade。
- 焦点回归最终实测 `13 passed in 3.45s`（`test_formal_labels.py` 5 项、`test_formal_label_pipeline.py` 5 项、`test_factor_lab_formal9.py` 3 项）。全量离线回归按 `scripts/server-env.sh` 同类环境变量设置并使用仓库内 basetemp，实测 `170 passed, 1 skipped in 30.88s`。
- 本地未连接 Doris/RQData，因而没有伪造单位审计数字、全深市 shard 数或正式标签有效率；服务器必须先整批刷新/确认 raw 与 pre-adjusted 缓存，再运行审计脚本，审计通过后才运行 builder。此次未写或覆盖 `outputs/attention`，未修改 `research/旧factors`，未执行 git commit/push。

## PLAN 正式因子引擎 Task 1 骨架（2026-07-16）

- 新增 `src/algobench/formal_engine.py`，每股票—日只构建一次 `event_prestate_v1` 和一次 `lifecycle_v1`；`formal_lifecycle.build_formal_lifecycle` 新增可选预建 prestate 输入，旧默认调用保持兼容。13 个 scorer 的函数签名只暴露共享 artifacts，不接收原始事件。
- 引擎从 `PLAN/factor_preregister.yaml` 分组三口径规格；正式 share 列原样来自 YAML，coverage/activity/分母/窗口总量进入独立 `diag__<specification_id>__*` 审计列。每个规格统一应用 submit-time H_k、`formal_aggregation`、config hash、preregister hash 与 scorer-registry hash。
- `blocked` 与参数集中任意 `pending_calibration` 默认不调用 scorer，正式列保留为 NaN，并在 telemetry 记录原因；本地测试只在内存副本中把待定参数替换为合成常数，不回写正式定标。
- 新路径为 `$SIRUI_OUTPUT_ROOT/algobench/panel_win0930_1030/shards/date=<date>.parquet` 及同名 `.telemetry.json`；测试使用仓库内临时输出，没有覆盖 `outputs/attention`。
- 焦点测试实测 `19 passed in 8.22s`（`test_formal_engine.py`、`test_formal_lifecycle.py`、`test_validate_preregister.py`）。其中双股票同日 shard 为 2 行，13 个规格共 39 个 YAML share 列、26 条 computed telemetry；右删失与结构性 NaN 均有断言。
- 未访问 Doris/RQData，未修改 `snapshot.io/query_plan/scheduler`，未执行 git commit/push。任务二 13 个 scorer 的逐公式手算测试尚未完成，本记录不宣称整体因子已验收。

## PLAN 正式因子引擎 Task 2：13 个 scorer（2026-07-16）

- 新增 `src/algobench/formal_scorers.py`：第一层 1—7、第三层 22—25、`ctrl_one_shot_taker` 与 `ctrl_random_cancel` 共 13 个 order-vector scorer。所有函数只接收 `SharedArtifacts + ScoreParameters`，不接收、不排序、不扫描原始事件。
- hybrid 核统一复用 `formal_primitives.time_kernels`；subhuman 只走 wall time 且正式 scale 由 YAML `scale_50ms` 解析；near-touch 使用下单动作前本方 BBO；depth 使用 `opponent_depth_topn_pre`；multi-level 层数来自该订单成交价去重集合；partial-fill exit 使用最后成交后的首个撤单。
- `ctrl_one_shot_taker` 简版要求 marketable、快速全成、零撤单和宽窗口同方向唯一目标订单。`ctrl_random_cancel` 简版为撤单比例乘“撤后至 10:30 无同方向新单”；YAML 追加 `params_set58_simple + ctrl05_wide_no_same_side_v2` 三口径，原 pairing v1 记录保留。清单现为 53 主因子、5 ctrl 基础因子、67 规格、201 列（198 preregistered + 3 rejected）。
- `test_formal_scorers.py` 使用真实 causal replay 的两订单合成序列：订单 1 为两价位 60% 成交后撤余量，订单 2 为 near-touch 未成交快撤；显式手算每个 $S_i$、count/qty/amount、coverage 与 activity。one-shot 另用单订单快速全成序列。
- scorer 已知答案实测 `14 passed in 1.32s`；与 engine/lifecycle/preregister 合并焦点回归实测 `34 passed in 8.05s`。
- 本地没有真实校准能力，因此全部正式 theta 继续为 `pending_calibration`；engine 默认 skip 并记录 telemetry。未访问 Doris/RQData，未触碰旧 27 列或 `research/旧factors`，未执行 git commit/push。

## PLAN 正式因子引擎 Task 3：端到端与最终离线回归（2026-07-16）

- `test_formal_engine.py` 从正式 YAML 派生仅存在内存的合成定标副本，让一个合成股票—日运行全部 13 个规格；断言 39 个 share 列与 YAML 逐字一致、marketability 不可判定订单为 score NaN、尾部订单右删失、对应 count coverage 为 `0.5`。正式 YAML 文件本身仍全部保持 `pending_calibration`。
- 双股票同日端到端产生排序后的 2 行 shard，26 条 computed telemetry；正式 pending 清单另实测 13/13 skipped，JSON 中 horizon 为 null 而非非标准 NaN。无 `[09:30,10:30)` 目标订单的股票仍保留全 NaN 日行和 13 条 `no_evidence_orders` telemetry，避免全深市日 shard 丢行。
- 最终焦点回归实测 `35 passed in 9.62s`（engine/scorers/lifecycle/preregister）；AlgoBench 全量离线回归实测 `191 passed, 1 skipped in 34.91s`。
- `python scripts/validate_preregister.py --json` 通过：主/ctrl 基础因子 `53/5`，规格 `67`，正式列 `201`，状态 `198 preregistered + 3 rejected`；ctrl 层为 6 规格、18 列。`python -m compileall -q src tests` 通过。
- snapshot 唯一 Doris 网关、QueryPlan、DailyScheduler 与存储策略焦点回归实测 `43 passed in 3.09s`；这些红线模块 diff 为空。最终未访问 Doris/RQData、未覆盖 `outputs/attention`、未修改 `research/旧factors`、未执行 git commit/push。

## PLAN §3.8/§3.9、第二层 10—21（排除 16）与核尺度定标入口（2026-07-16）

### 共享候选 artifact 与 matching

- 新增 `src/algobench/formal_pairing.py` 的 `pair_candidates_v1`。每个 evidence 撤单事件在宽计算裁剪内收集同方向新单，分别审计 cancel-first / replace-first；replace-first 只有“旧单撤时替代单仍有剩余量”或“重叠期已有成交”才合法。候选只保存 $Delta t/\Delta n$、撤单事件量与撤前 remaining 两类 log 数量差、价格档差/方向、sequence、撤单 `_pre` spread 与 segment，不保存 $L_{ij}$ 或任何 frozen theta。
- `formal_engine.SharedArtifacts` 现每股票—日一次性附带候选表；日级运行把 component 写到 `pair_candidates/win_0930_1030/code=<code>/date=<date>/components.parquet`。09:30/10:30 由三视图硬截断；显式 trading segment 不同或 suspension marker 为真时禁止成边；整日停牌/无 evidence 股票写空 component，不新增抽取。
- `match_candidate_edges` 已实现 deterministic local-best、mutual-best 和最大权 global1to1；合成反例的 global 选择 $0.80+0.85$，优于局部组合 $0.90+0.10$。本批 registry 只接受 `match_local_best`；mutual/global 未注册、未伪称正式产物。

### 第二层 scorer 与对照版本

- `src/algobench/formal_scorers.py` 新增 10、11、12、13、14、15、17、18、19、20、21 共 11 个实际列举逻辑。10 支持三 sequence；12 使用撤单事件的 `remaining_before`；13 从 $L^{(-p)}$ 出发只乘一次价格指数；14/15 的买卖方向相反且均有断言；17/18/21 使用组/簇总量核；19 只允许 cancel-first 并乘 $M_jX_j$；20 对 partial fill、fill→cancel 时间核、单张或拆分部署 link 取三步几何平均。
- 配对证据复用 `EvidenceAssignment` 同赋旧单和替代单，同订单只取 max；scorer 额外返回对应证据的撤单时刻，使替代单的 H_k 也锚定旧单撤单，而不是替代单申报或自己的撤单时刻。没有候选的撤单订单在观察窗充分时为可判定 0；没有任何撤单/配对锚点的无关订单不冒充可判定 0。
- `ctrl_random_cancel` 正式配对版为 $C_i(1-\max_jL_{ij}^{full})$，只给撤单单记对照分。`PLAN/factor_preregister.yaml` 以 append-only 方式新增 `params_set58_pairing + ctrl05_pairing_v3` 三口径并保留 v1/v2；清单实测 `68` 个规格、`204` 列、状态 `201 preregistered + 3 rejected`，ctrl 层为 `7` 规格 / `21` 列。

### 训练期无收益定标入口

- 新增仓库根 `scripts/calibrate_kernel_scales.py`。默认只读 `$SIRUI_OUTPUT_ROOT/algobench/pair_candidates`，硬筛 2020-01-01—2022-12-31，并拒绝任何列名含 return/label/target/forward/future/IC 的输入；没有 Doris/RQData 调用。
- 时间用结构性 local pair 的 $|\Delta t|/|\Delta n|$ 25%/50%/75% 分位形成 short/mid/long，本批只把 mid 写入 overlay；数量用同 `date/code/side` 时点置换与真实 log 数量差的最大 CDF 分离点定 $\theta_q$；价格/BBO 用 tick 与撤单 `_pre` spread 结构定 $\theta_p/\theta_{bbo}$。脚本将原子写 `configs/params_set01_frozen.yaml`、Markdown 报告和三联分布图。
- `PreregisterCatalog.from_path` 只在 frozen YAML 存在、训练期恰为预注册区间且声明 `return_labels_read=false` 时覆盖原参数集中的 pending 字段；不能覆盖已有非 pending 值。当前本地没有真实候选全期数据，故仓库中没有生成 `params_set01_frozen.yaml`，相关因子默认仍 skip 为 `pending_calibration`。服务器运行方式为先 `source scripts/server-env.sh`，完成日级共享 artifact 后执行 `python scripts/calibrate_kernel_scales.py`。

### 离线实测与红线复核

- 最终焦点回归：`43 passed in 11.83s`，覆盖候选时序合法性、local/mutual/global、segment/停牌边界、component parquet 往返、第二层方向/总量/三步/簇级已知答案、frozen overlay 与 preregister。
- 最终 AlgoBench 全量离线回归：按 `scripts/server-env.sh` 同类环境变量显式设置 `SIRUI_REPO_ROOT/SIRUI_OUTPUT_ROOT`，实测 `206 passed, 1 skipped in 35.50s`。第一次未设置环境变量的命令结果为 `199 passed, 1 skipped, 2 failed, 5 errors`，7 项均为旧 attention 配置中的 `${SIRUI_OUTPUT_ROOT}` 未展开；设置仓库约定环境后未修改业务代码即全量通过，因此只采用第二次为有效验收结果。
- `python scripts/validate_preregister.py` 通过；`git diff --check` 通过。新增业务代码和脚本未出现 Windows/server 绝对路径；未修改 `snapshot.io/query_plan/scheduler`，未新增 Doris 网关、小时 SQL 或同日重复抽取，未修改 `research/旧factors`，未写/覆盖 `outputs/attention`，未执行 git commit/push。

## PLAN §2.1/§2.3.4 vendor side 交叉验证与数据覆盖入档（2026-07-16）

### 网关与兼容边界

- `lv2_snapshot_workspace/src/snapshot/io.py` 只在 `TABLE_COLUMNS` 中给 trade/cancel 各追加 `side`；order 仍为 10 列，trade/cancel 分别为 10/8 列。`date` 与 `source_sha256` 未进入白名单，查询形状、`ORDER BY code, channel_no, seq`、精确日谓词和调度器均未修改。
- `因子/lowlat/src/lowlat/events.py` 新增默认关闭的 `passthrough_vendor_side`。开启时，trade/cancel 原始方向分别进入 `vendor_aggressor_side_raw/vendor_cancel_side_raw`，统一事件 `side` 仍只表示订单方向；默认路径会移除诊断列。历史 attention runner 继续使用 legacy 默认路径，27 个 `score_v0_binary` 列未增加、改名或覆盖。
- 测试先行的第一轮焦点命令实测 `4 failed`，失败分别对应白名单尚未扩展、透传参数不存在、五态不存在和撤单跨方向字段不存在；完成实现后的 lifecycle 焦点组实测 `9 passed`，表到事件透传与历史日 shard 组合实测 `2 passed`。

### lifecycle 诊断、side 审计与评分纪律

- 正式主动方算法仍只使用订单引用、双方 `submit_seq`、动作前 BBO、`ord_type` 与事件邻接。trade 子事件新增 vendor raw 与 `agree/disagree/vendor_n/formal_undetermined/vendor_missing` 五态；cancel 子事件保存 vendor raw，和回填订单方向冲突时追加 `cross_side_mismatch` 并使 `observable_for_lifecycle=False`，数量事实不裁剪。
- `因子/algobench/src/algobench/data_quality.py` 与 `scripts/data_quality_preflight.py` 新增 trade B/S/N、N 的 `data_time` 分钟分布、cancel 回填方向一致率、vendor/formal 逐日一致率。逐笔 trade 在 lifecycle 两侧订单中重复出现时按 `seq` 去重；一致率分母只含 `agree+disagree`，其他三态单独保留。本地 legacy parquet 缺少诊断列时三个审计状态均精确输出 `字段不可用`。
- side 审计合成与 legacy parquet 入口测试实测 `6 passed in 3.44s`。另有 engine 回归把全部 trade vendor 标记从 B 翻为 S，正式 panel 与 factor telemetry 逐项相同，实测 `1 passed in 1.89s`；`formal_scorers.py` 源码扫描无任何 vendor side 引用。vendor side 未成为 `score_v1` 输入。

### 覆盖与预注册

- `PLAN/factor_preregister.yaml:data_coverage` 入档用户在服务器确认的实测：2020-01-02—2026-07-10 共 1,579 个交易日，沪深两市、order/trade/cancel 共 `1,579 × 2 × 3 = 9,474` 个 ingest 单元全部 loaded，失败 0；证据来源登记为 `ingest_manifest` 与 `SHOW PARTITIONS`。研究使用仍明确为 `mkt_szse`，全市场运行必须显式过滤深市，研究窗口为 2020-01-02—2026-07-01。
- 冻结研究/训练有效起点统一为 2020-01-02；价格标签缓存为预热保留的 2020-01-01 边界未改。validator 新增 coverage 防漂移检查；焦点校验/定标/overlay 组合实测 `12 passed in 7.78s`。CLI 校验继续为主因子 53、ctrl 5、规格 68、正式列 204、状态 201 preregistered + 3 rejected。
- `PLAN/最初构建因子.md` 的 §2.1、§2.3.1、§2.3.4 已更新，并明确区分“服务器已确认覆盖”与“side 全期统计待服务器运行”，未把本地合成用例冒充真实一致率。

### 最终离线验证与红线复核

- snapshot 全量：`62 passed in 8.96s`；lowlat 全量：`24 passed in 2.84s`；AlgoBench 最终全量：`214 passed, 1 skipped in 36.57s`。
- `python -m compileall -q`、`python scripts/validate_preregister.py --json`、`git diff --check` 均通过。业务模块绝对路径扫描通过；`snapshot/query_plan.py`、`snapshot/scheduler.py`、`research/旧factors` 与 `outputs/attention` diff 为空。
- 本地未连接 Doris 或 RQData，未生成新的逐笔缓存，因而没有伪造全期 B/S/N、集合竞价 N 分布、cancel 一致率或 vendor/formal 一致率。未执行 git commit/push，所有改动留在子模块工作区供用户审核。

## PLAN §2.5 FIFO `qty_ahead_pre`（2026-07-16，本步）

- `event_prestate_v1` 在原有单遍 OrderBook 顺序回放内并行维护 `fifo_queue_v1`：价格坐标压缩 Fenwick 统计本方更优价位余量，价位内 append-only Fenwick 统计同价更早订单余量；order/trade/cancel 的动作行均先查询 `qty_ahead_pre`，再作 O(log n) 单点增减。同价旧单终结后其历史位置不删除，新订单只能追加到尾部。
- TDD 首轮实测为 `2 failed, 5 passed`，失败均因 schema 尚无 `qty_ahead_pre`；实现后 `python -m pytest 因子/algobench/tests/test_event_prestate.py -q` 实测 `7 passed in 1.00s`。新增手工序列逐项断言 10 个动作值 `[60, 160, 0, 40, 0, 25, 25, 65, 25, 75]`，另断言两条 trade ask leg 均为 0，覆盖同价重挂排队尾、前方部分成交推进、前方撤单缩短及更优价位优先级。
- 本步只改 AlgoBench pre-state、对应合成测试和 PLAN/RUN_NOTES；没有访问真实数据，没有改 Doris 网关、query_plan、scheduler、旧 factors 或 attention 27 列，也没有执行 git commit/push。

## PLAN §4 因子 16/34/43 scorer（2026-07-16，本步）

- 因子 16 `score_queue_improving_repost` 使用 $L^{(-p)}\times sat((A_{old}-A_{new})_+/A_{old};c_A)$，$A_{old}$ 只取旧单匹配 cancel 的动作前 `qty_ahead_pre`，$A_{old}=0$ 时改善项为 0。已知答案 `A_old=80, A_new=20, c_A=1, L^(-p)=1` 精确断言 `1-exp(-0.75)`。
- 因子 43 `score_queue_dilution_response` 遵循 `ShockStrength × K_t × ActionConsistency`。预注册简版 `queue_ahead_increase_fraction_v1` 以净前方量增幅除以撤前前方量；冲击锚为撤单前最近的独立同侧更优价 order，ActionConsistency 为 $L^{(-p)}\times QueueImprovement$。该版本没有历史条件基准、超额冲击或 placebo，未虚报为完整版。
- `PLAN/factor_preregister.yaml` 升为 `preregister_v4_20260716_queue_fifo`，登记 `fifo_queue_v1=ready`、`chain_v1=blocked/producer Prompt 9`。因子 34 三口径均新增 `chain` 依赖并保持 blocked；fail-closed scorer 注册 `chain_end_ts` 接口，正常引擎会先按 blocked 跳过。CLI 校验实测仍为 53 个主因子、5 个 ctrl、68 个规格、204 列，状态变为 `198 preregistered + 3 blocked + 3 rejected`。
- scorer 首轮因 factor 43 相邻 seq 的 event distance 按公共核定义为 0 而出现 `1 failed, 8 passed`；修正合成用例为中间隔一条消息后，`test_formal_layer2_scorers.py` 实测 `9 passed in 1.00s`。FIFO/scorer/engine/preregister 焦点组合实测 `34 passed in 12.03s`。

### 最终离线验证与红线复核

- 从 `因子/algobench` 按项目既有相对配置入口运行，显式设置 `SIRUI_REPO_ROOT`、`SIRUI_OUTPUT_ROOT`，最终全量实测 `218 passed, 1 skipped in 41.21s`；skip 为既有真实慢流水线门禁。末次小型性能整理后的 FIFO/scorer/engine/preregister 组合复核为 `48 passed in 14.40s`。本轮第一次误从仓库根运行得到 `199 passed, 1 skipped, 3 failed, 16 errors`，其中 18 项均为旧 attention 配置相对路径被解析到仓库根，另 1 项为 scorer 数量旧断言；改回既有工作目录并更新新增 scorer 的库存断言后全绿，未修改 attention 业务路径。
- `python -m compileall -q`、`python scripts/validate_preregister.py --json` 与 `git diff --check` 均通过；validator 实测 53 个主因子、5 个 ctrl、68 个规格、204 列、状态 `198 preregistered + 3 blocked + 3 rejected`。新增三个业务模块的 Windows/server 绝对路径扫描无命中。
- diff 仅涉及 AlgoBench FIFO/pre-state、formal scorer/engine、预注册 validator、对应 tests、PLAN/RUN_NOTES 与实施计划；`snapshot.io/query_plan/scheduler`、`research/旧factors`、`outputs/attention` 均无改动。未访问 Doris/RQData，未执行 git commit/push。

## 正式全样本 runner、跨年份 pilot、formal notebook 与服务器 RUNBOOK（2026-07-16，本步）

### 全样本 runner 与深市双保险

- 新增 `src/algobench/formal_panel.py` 与仓库根 `scripts/run_formal_panel.py`。CLI 默认研究窗口 2020-01-02—2026-07-01，提供 `--start/--end/--workers/--resume/--phase all|train|validation|holdout`；phase 与显式日期取交集。`--workers` 控制既有 `DailyScheduler` 的有界整日并发，未新增调度器或查询入口。
- 每日 universe 继续读取现有 RQData instruments + Doris L2 availability 缓存，只保留 XSHE common share `0/3` 代码；这些 codes 显式进入唯一 `QueryPlan`。消费者在网关抽回后逐表再次断言 code 为任务 code 且只以 `0/3` 开头，再用一次完整日 `events_from_tables(..., continuous_only=False, passthrough_vendor_side=True)` 交给正式 engine 的唯一三视图入口。
- 日 shard/telemetry 使用 engine config、preregister、scorer registry、formal columns、universe 和 codes 的组合 fingerprint。只有 parquet 行数、code set、正式列和 telemetry 全部匹配才 resume；缺列、失败任务或不完整日不落正式 shard。telemetry 保存 universe version/fingerprint/count、三表行数、股票日耗时和逐规格状态计数。
- 当前 scorer registry 如实覆盖 31 个规格/93 个 YAML 列，内含因子 34 的 3 个 blocked 列；全 YAML 198 个活跃列中的第二阶段缺口没有补 NaN 占位后冒充已计算。无原始行的显式 universe 股票使用 engine 的 schema-complete empty row，仍保留股票—日键和 no-evidence telemetry。

### Pilot、九标签与 notebook

- 新增 `scripts/run_pilot.py`：从缓存交易日选 2020/2023/2026 各靠近 7 月 1 日的连续 5 日，从 15 日共同可用 universe 等距选最多 10 股票。正式 factor consumer 与现有 `FormalLabelPriceConsumer` 注册在同一个日计划内，D1 10:30 原始价不触发第二次同日抽取；D2—D4 只从锁定 RQData price batch 组装。
- pilot 独立写 `$SIRUI_OUTPUT_ROOT/pilot_win0930_1030/algobench`，结束逐列打印 factor 非 NaN 覆盖率、shard/engine/YAML 列顺序契约、93 个当前 engine 列与 198 个 YAML 活跃列的明确缺口、分年份单股票日耗时和九标签覆盖率。若 frozen theta 不存在，代表 notebook 只生成不执行并如实保留 0 覆盖；存在非 NaN 因子时默认执行代表 notebook。
- `research/factor_lab.py` 新增 schema/键验证后的 `load_formal_panel`。新增 `scripts/build_formal_notebooks.py`，按 YAML 排除 rejected/blocked，支持 `--execute/--only-layer`；每本为 1 markdown + 4 code cells，固定 `fl.evaluate(..., labels="formal9")`。
- 历史冻结 YAML 的 layer1/2/4/5 展示路径含 Windows 非法 `*`；遵守其 append-only 规则，本步未回写 YAML。生成器只在输出边界把 `*` 规范为 `_`，同时拒绝绝对路径和多级/穿越目录。生成 198 本 notebook，layer1/2/3/4/5/6/ctrl 实测 `33/42/21/36/24/21/21`，每本 metadata formal column 与 YAML 一一对应。
- `configs/default.yaml` 的 RQData target-price 余量延至 2026-07-10；`labels_d1_1030.yaml` 显式登记 `price_margin_end=2026-07-10`。D1 因子/标签结束日仍为 2026-07-01，余量不得进入因子。

### RUNBOOK 与容量门

- 新增 `PLAN/RUNBOOK_服务器执行顺序.md`，固定 pilot → 2026-06-30 重日 → 训练期候选/θ 人工冻结 → 全量一期 → 历史 27 列只读基准/二阶段 fail-closed → 九标签 → notebook 的顺序；每步含命令、产物、验收和 resume 方法。
- 原始分区实测基准为约 1.5 TB、2026 单月 23—42 GB、重日 trade 约 1.7 亿行。候选边按 0.5—1.5 倍原始体积作 0.75—2.25 TB 情景，加 panel/标签/二阶段预留/notebook 后乘 40% 安全系数，正式开跑前暂要求至少 3.6 TB 可用输出空间与 300 GB scratch；pilot/重日必须用实测候选字节重新外推，安全后才放行。
- 第二阶段当前没有完整 scorer 生产入口，RUNBOOK 明确用库存命令非零退出，不能把 198 本 notebook 的存在当成 198 列因子已经计算。历史 attention 27 列只读检查，不运行 `--force`。

### TDD、离线实测与红线复核

- TDD 首轮在实现前因 `algobench.formal_panel` 不存在而 collection error；实现后第一次默认系统 temp 运行得到 `5 passed, 4 errors`，4 errors 均为 Windows pytest 临时根拒绝访问。改用仓库既有短 basetemp 后新增焦点测试实测 `9 passed in 3.51s`；runner/engine/factor_lab/notebook 合并焦点为 `21 passed in 12.71s`。
- AlgoBench 全量离线回归在按 `server-env.sh` 模式显式设置隔离的 `SIRUI_REPO_ROOT/SIRUI_OUTPUT_ROOT` 后最终实测 `227 passed, 1 skipped, 1 warning in 47.11s`；skip 为既有真实慢流水线门禁，warning 为 Jupyter platformdirs 迁移提示。最终复跑前有一次未设置这两个变量的命令得到 `220 passed, 1 skipped, 2 failed, 5 errors in 44.69s`，7 项均在 attention 配置加载时因 `${SIRUI_OUTPUT_ROOT}` 未展开而停止；补齐环境后同一测试集全绿。snapshot 全量 `62 passed in 8.47s`，lowlat 全量 `24 passed in 2.60s`，clusterlob 全量 `29 passed in 9.09s`。
- `python -m compileall -q` 通过；`python scripts/validate_preregister.py --json` 通过并实测 53 主因子、5 ctrl、68 规格、204 列、状态 `198 preregistered + 3 blocked + 3 rejected`；`git diff --check` 通过。198 本 notebook 全量静态审计为每本 4 个 code cells、formal column metadata 与 YAML 一致。
- 新业务代码/生成 notebook 的 Windows/服务器绝对路径扫描无命中；`snapshot.io/query_plan/scheduler`、`research/旧factors`、`outputs/attention` diff 为空。本地没有访问 Doris/RQData，没有生成或伪造真实 pilot coverage/耗时、1.7 亿行重日 telemetry、正式 theta 或全样本 shard；未执行 git commit/push。

## PLAN §3.2/§4 因子 8/9/§6.5 历史条件基准（2026-07-16，本步）

### 基准与活动率时钟

- 新增 `因子/algobench/src/algobench/historical_baselines.py` 与服务器入口 `scripts/build_hist_baselines.py`。脚本只读标准化的 `activity/cancel_intensity/lifetime.parquet`，拒绝 return/label/target/forward/future/IC 列，不访问 Doris/RQData。产物按 `hist_baselines/hist_baseline_v1/date=.../` 版本化，并在每行保存严格早于目标日的 `version_date`。
- 活动率以同股票×距 09:30 的 60s 桶计算训练期跨日中位数；stock 历史不足才选同流动性组×同条件累积器，并写为 `calib_histmed_liqfallback`。因子 8 基准保存条件撤单强度均值/标准差；因子 9 保存精确条件中位数与 v1 固定直方图 CDF。样本充足阈值写入日 manifest，本地未将默认值冒充为真实定标结果。
- `formal_primitives` 已解除 `historical_activity_rate` 的保留异常，支持标量或 `ActivityRateBucket` 分段的 $\Delta\tau=\int\lambda du$ 与活动率核；`formal_naming.FORMAL_CLOCKS` 追加 `clock_activity`，未替换任何既有正式列。

### scorer、引擎与预注册

- `score_cancel_burst_membership` 以当前 60s 桶内同向撤单数/60 作当日强度，只对 `(local-mean)/(std+epsilon)` 正部做 `sat(c_x)`；低于或等于条件正常强度得 0。`score_conditional_lifetime_surprise` 先用条件中位数硬门，再由条件 CDF 计算 $-\Phi^{-1}(F)$ 并乘撤单比例；中位数及更长寿命为 0。
- `formal_engine.SharedArtifacts` 追加只读当日 baseline bundle；scorer registration 显式声明所需 baseline kind/calibration。缺失时该规格 telemetry 为 `blocked: missing_hist_baseline:*`并保持 NaN；传入 `effective_date` 错位、code 错位或 `version_date>=current_date` 则引擎直接拒绝。`formal_panel` 在既有单日消费者内从 `SIRUI_OUTPUT_ROOT` 读基准，每个 worker 对每日 parquet 缓存一次，没有新增 SQL 或第二条数据网关。
- `PLAN/factor_preregister.yaml` 升为 `preregister_v5_20260716_hist_baseline_f08_f09`，冻结 strict `d'<d`、60s 桶、`hist_baseline_v1` 与 fallback 规则；因子 8/9 在不改动原 stock 列的前提下追加 2 个 fallback 规格/6 列。validator 实测为 53 主因子、5 ctrl、70 规格、210 列，状态 `204 preregistered + 3 blocked + 3 rejected`。当前 scorer registry 为 29 个 logic、35 个支持规格/105 个 YAML 列。

### TDD、离线实测与红线复核

- TDD 首轮：基准测试因 `algobench.historical_baselines` 尚不存在而 collection error；时钟/命名测试因 `ActivityRateBucket/FORMAL_CLOCKS` 尚不存在而 2 个 collection errors；scorer 测试因因子 8 函数尚不存在而 collection error。实现后历史基准定向为 `2 passed`，时钟/命名定向为 `23 passed`，scorer 定向为 `16 passed`，引擎定向为 `11 passed`；包含 formal panel/preregister 的焦点组实测 `68 passed in 15.33s`，日基准 worker 缓存整理后末次复核为 `68 passed in 16.23s`。
- AlgoBench 全量离线回归按 `scripts/server-env.sh` 模式显式设置 `SIRUI_REPO_ROOT/SIRUI_OUTPUT_ROOT`后实测 `235 passed, 1 skipped, 1 warning in 45.92s`；skip 为既有真实慢流水线门禁，warning 为 Jupyter platformdirs 迁移提示。首次未设置环境时得到 `228 passed, 1 skipped, 2 failed, 5 errors in 45.69s`，7 项全部是旧 attention 配置的 `${SIRUI_OUTPUT_ROOT}` 未展开；补齐环境且不修改 attention 业务代码后全绿。
- 已知中位数、目标日极端值不入自身基准、fallback calibration、因子 9 “越短越高/中位数及以上为 0”、缺基准 blocked 与非前日版本拒绝均有合成断言。业务代码绝对路径扫描无命中；未修改 `snapshot.io/query_plan/scheduler`、`research/旧factors`或 `outputs/attention`，未访问 Doris/RQData，未执行 git commit/push。真实流动性组观察表、充足阈值审核、全样本基准与因子 8/9 panel 仍待服务器运行，未虚报为已完成。

## Prompt 9：`chain_v1` 与同方向正式主动成交簇 artifact（2026-07-16，步骤一）

- 新增 `src/algobench/formal_chains.py`：`chain_v1` 只消费 lifecycle/prestate 与 scorer 已评分候选边，按注册 matching 选边后取连通分量，保存节点/根/尾、边均值/几何均值/20% 分位、数量守恒、价格与 BBO 路径、根任务量、累计成交完成度和链尾时间；没有读取原始事件或 10:30 后数据，也没有新增 Doris/RQData 路径。
- 同模块新增 `aggressive_cluster_v1`：只使用正式主动方判定为当前 lifecycle 订单的 trade 子事件，按同方向和 K_t=0.01 对应软时间观察域切簇；vendor side 仅留在 lifecycle 交叉验证字段，完全不参与入簇或得分统计。
- TDD 红灯为两个新测试模块 collection error（缺 `formal_chains` 和新增 scorer 符号）；artifact 实现后 `python -m pytest tests/test_formal_chains.py -q --basetemp=tests/.pytest_tmp_prompt9_artifact` 实测 `2 passed in 0.70s`。scorer 红灯继续保留到下一步骤；真实定标与服务器全样本尚未运行，未执行 git commit/push。

## Prompt 9：因子 26—37/40 与三项 control scorer（2026-07-16，步骤二）

- `formal_scorers.py` 新增 26 aggressive burst、27 child sequence、28 liquidity switching、29—37（含 factor 34 queue optimizing）、40 replenishment，以及 periodic/fixed-clip/volume-participation controls；registry 从 29 logic/35 支持规格扩为 44 logic/50 支持规格，即 150 个现有 YAML 正式列。所有链证据沿用 `EvidenceAssignment` max 回落，29 为逐节点 incident-edge saturation，其他链级证据按 §1.4 回落全链。
- factor 29/30/31 的三节点闭式答案分别断言端点/中间节点 $1-e^{-1},1-e^{-2}$、全链 $1-e^{-2}$、全链 $1-e^{-2}$；factor 31 固定使用 artifact 边质量 20% 分位，不在均值/几何均值/低分位间择优。32/35/36 均有同幅方向单调性对照；periodic control 断言等间隔弱状态响应序列高于非等间隔强响应序列。
- 所有链 scorer 返回 `chain_end_ts` 动态锚点；合成链尾 09:40 可判定、10:29:59 右删失，未读取 10:30 后事件。26/27/三项 control 返回 `cluster_end_ts`；factor 40 仍明确作为程序化/被动可能性的对照诊断。
- `PLAN/factor_preregister.yaml` registry version 更新为 `preregister_v6_20260716_chain_v1_ready`：`chain_v1` producer 固定到仓库相对业务模块并标 ready；factor 34 原三记录只把 blocked→preregistered、reason→null，正式列名/score_v1/params_set34/三段数据期均不变。validator 实测 `53 main + 5 ctrl, 70 specs, 210 columns, 207 preregistered + 3 rejected`，其测试 `9 passed in 4.12s`。
- 新 artifact/scorer/engine/preregister 焦点组使用仓库内 basetemp 实测 `44 passed in 15.69s`；更早 scorer-only 首轮为 `6 passed in 1.08s`。本地未访问 Doris/RQData，真实 theta、activity baseline、深市全期 coverage 与 panel 仍待服务器；未执行 git commit/push。

### 最终离线回归与红线复核

- 修正 replenishment 的可判定基准：无 run 订单以 `last_trade_ts`（无成交则 `submit_ts`）作为 0 分观察起点，run 节点统一使用末端订单 `terminal_ts`，避免复用 pair helper 后把无撤单订单错误排出分母。另增加 factor 34 队列改善优于队列恶化的正向断言；artifact/scorer 组合末次定向实测 `9 passed in 1.26s`。
- 从 `因子/algobench` 按 `scripts/server-env.sh` 的仓库根/输出根环境变量模式运行最终全量离线回归，实测 `244 passed, 1 skipped in 48.97s`；skip 为既有需显式启用真实 Doris 的慢流水线门禁。设置 `JUPYTER_PLATFORM_DIRS=1` 后无 warning。
- `python -m compileall -q`、`python scripts/validate_preregister.py --json`、`git diff --check` 均通过；validator 实测 `53 main + 5 ctrl, 70 specs, 210 columns, 207 preregistered + 3 rejected`。新增业务模块/测试/实施计划的 Windows 与 `/home/...` 绝对路径扫描无命中。
- `snapshot.io/query_plan/scheduler`、`research/旧factors`、`outputs/attention` diff 均为空；未访问 Doris/RQData，未生成真实深市 panel/coverage/耗时或 theta，未执行 git commit/push。

## `market_impact_v1` 统一冲击 artifact（2026-07-16，步骤一）

- 新增 `src/algobench/formal_impacts.py`，只消费现有 `event_prestate_v1`，以后一条唯一事件的 pre-state 作为当前事件 post-state，按事件×响应侧输出本方/对手方 BBO、队列稀释、深度消耗/正常成交量归一的大成交、价差收窄/扩大、不平衡翻转与短/正常窗波动上升；12 个 strength 列全部在构建边界验证为有限 `[0,1]`。
- `formal_engine.build_shared_artifacts` 在既有股票日内存切片中构建一次 `market_impacts` 并交给所有 scorer；没有读取原始表第二遍，没有改动 Doris 网关、query plan 或 scheduler。
- TDD 红灯为新测试 collection 时 `algobench.formal_impacts` 不存在；实现后 artifact 定向实测 `3 passed in 0.83s`。artifact+formal engine 首次组合得到 `11 passed, 3 errors`，3 项均为本机全局 pytest temp 根权限拒绝；改用仓库内 basetemp 后同一组合实测 `14 passed in 11.69s`。响应 scorer、条件延迟历史基准和真实数据定标仍待后续步骤；未访问 Doris/RQData，未执行 git commit/push。

## 因子 38/41/42–47、43 formal v2 与统一响应 scorer（2026-07-16，步骤二）

- `formal_scorers.py` 增加统一 pair-response 核：冲击必须严格位于旧单申报与首个撤/替动作之间，排除旧单/替代单自身触发，得分为有界 `ShockStrength × hybrid K_t × ActionConsistency`。因子 42 的 own/opponent BBO 两版、44、45 narrowing/widening 两版、46、47 均已注册；45 冻结为收窄奖励激进、扩大奖励撤退。
- 38/41 复用 `chain_v1` 和同一冲击响应核；38 为链质量×链长饱和×状态响应，41 再乘申报间隔 $CV/(1+CV)$。无冲击的同链为 0，非周期不能脱离状态响应单独得分。
- 43 旧 `queue_ahead_increase_fraction_v1` scorer 保留以维持旧已知答案；`ScoreParameters.registered_logic` 让同一 base scorer 路由到追加的 `queue_dilution_response_formal`。三元对照覆盖冲击后一致动作高分、无冲击同动作 0 分、冲击后矛盾动作 0 分；45 另有相反语义断言。

## 因子 50 条件响应延迟基准与 fail-closed scorer（2026-07-16，步骤三）

- `hist_baseline_v1` 新增 `response_latency` kind，按流动性组、现有五个盘口条件、response kind/direction 和 action-consistency 五分位箱，只累积训练期严格 $d'<d$ 的延迟中位数/固定直方图。`scripts/build_hist_baselines.py` 已接入 `response_latency.parquet`，`paths.py`/加载/日 manifest 全链支持该 kind；未新增数据访问路径。
- `score_unexpected_response` 使用 `ShockStrength × ActionConsistency × (1-F_null(latency))`。缺整套 `calib_placebo` 基准、缺精确的 order/response-seq/kind/direction/consistency 条件或条件不唯一都抛 `HistoricalBaselineBlocked`，引擎 telemetry 保持 blocked/NaN，不把缺失当 0。基准构建/写入与 scorer 聚焦组实测 `14 passed in 1.63s`。

## 预注册、全量离线回归与红线复核（2026-07-16，步骤四）

- `factor_preregister.yaml` 升为 `preregister_v7_20260716_market_impact_v1_ready`，登记 repository-relative `market_impact_v1` producer 并标 ready。保留旧 f43 记录，追加 `params_set43_formal_v2` 与 `f43_formal_v2` 三口径记录，逐条写明 `supersedes_record_id`。validator 实测 53 main + 5 ctrl、71 specs、213 columns，状态 `210 preregistered + 3 rejected`；测试 `9 passed in 4.65s`。
- artifact/scorer/engine/historical/preregister 聚焦回归实测 `69 passed in 21.88s`。按 `scripts/server-env.sh` 模式设置隔离的 `SIRUI_REPO_ROOT/SIRUI_OUTPUT_ROOT`后，AlgoBench 全量离线回归实测 `259 passed, 1 skipped in 55.10s`；skip 为既有需显式启用真实 Doris 的慢流水线门禁。
- `python -m compileall -q`、`python scripts/build_hist_baselines.py --help`、`python scripts/validate_preregister.py --json` 与 `git diff --check` 均通过；新业务模块/脚本的 Windows 和 `/home/...` 绝对路径扫描无命中。`snapshot.io/query_plan/scheduler`、`research/旧factors`、`outputs/attention` 均无 diff，本地未访问 Doris/RQData，未生成或伪造真实 response-latency shard/theta/panel/coverage，未执行 git commit/push。因子 50 在服务器产出真实条件基准前仍如实 blocked；热门股/全市场共同冲击校正和 raw/idiosyncratic 成对产物仍待后续版本。

## L1 参考数据切换（2026-07-16，方案 2 落地）

- 新增 `anchors/l1_io.py`（Doris l1 只读 SQL 网关，独立于 snapshot.io 唯一 L2 网关，SELECT-only、日期/标识符白名单）与 `anchors/l1_fetch.py`（产出 trading_calendar/instruments/daily_price/st_status/daily_price_adjusted 五数据集，schema 与 rqdata_fetch 逐列一致，manifest `provider=DorisL1`）；入口 `scripts/run_l1_fetch.py` 与 `python -m algobench.cli l1-fetch`（`--skip-availability` 可跳过 L2 可用性扫描）。米筐 `rqdata-fetch` 保留为回退。
- 映射规则依据服务器实测 SQL 冻结：日历 `market='cn'`；instruments 取 `instrument_daily` XSHE 按 order_book_id 最新截面（退市股保留）；`is_suspended = (volume == 0)`；raw daily 镜像米筐 `skip_suspended=True` 语义剔除停牌行；前复权 `px_adj = px × ex_cum_factor_asof(d) / ex_cum_factor_asof(anchor)`，anchor 固定为 `adjusted_end_date`（默认 2026-07-09），首个复权事件前因子取 1。
- 缓存目录按评审决策改名 `anchors/raw/rqdata/` → `anchors/raw/reference/`（`paths.rqdata_raw_path` 单点改动 + `anchors/build.py`、`formal_label_pipeline` 默认值、`configs/labels_d1_1030.yaml` 与 4 个测试文件的字面量）；`configs/default.yaml` 新增 `l1:` 段，`scripts/server-env.sh` 新增 `SIRUI_L1_DB_NAME=l1`。
- 离线实测（本地 venv，pandas 3.x）：`test_l1_fetch.py` 8 passed（含复权重锚定手算已知答案、停牌 volume=0、断点续跑零重复 SQL、故障入 manifest 不抛异常、SQL 字面量校验）；改名波及面 `test_rqdata_fetch` 15 passed、`test_formal_label_pipeline` 5 passed、`test_attention_parallel` 4 passed、`test_attention_panel` 6 passed + 1 failed（`test_table_event_vendor_side_mapping_*`，已用未改动代码对照复跑同样失败，属环境/前置遗留，与本次改名无关）；formal engine/scorers/hist_baselines/validate_preregister 聚焦回归 38 passed。本地未访问 Doris/RQData，未生成真实数据，未执行 git commit/push。
- 待办：README/docs/storage-boundary.md/PLAN 最初构建因子.md 的红线措辞修订待用户确认后写入；服务器端 `l1-fetch` 真实运行与 §5 验收（日历 1,579 天对账、抽 3 股跨除权日与米筐对照、VWAP 单位审计、pilot 全链路）未执行。

## VWAP 单位审计容差升级 v2（2026-07-16）

- 服务器首跑 `audit_rqdata_vwap_units`（l1 数据、price-batch e396f0c9…、anchor 2026-07-09）实测:eligible=valid=4,186,515,coverage=1.0,越界 1,854 行(0.044%)。逐行取证:越界幅度 max 0.000094 元/股 = 0.08 bp、中位 0.0003 bp,方向 100% 低于 low、0 行高于 high,集中在 2020(1300)/2021(549)/2024(5),典型样本为创业板新股一字板日(low==high,如 300846 2020-07-02:5.34×21744 股,成交额截断到分,商差 0.08 bp)。结论:交易所成交额按 0.01 元截断的舍入噪声,非单位错误。
- 审计规则升级 `rqdata-vwap-unit-audit-v1` → `v2`:区间判定加入 `relative_tolerance=1e-4`(1 bp,高出实测噪声上界一个数量级,距真实单位错误 ≥100x 仍差 4 个数量级),绝对容差 1e-8 保留;报告新增两个容差字段。新增测试 `test_vwap_unit_audit_tolerates_turnover_fen_truncation`(截断噪声放行),原 1000x 单位错误拒绝用例不变。实测 `test_formal_labels.py + test_formal_label_pipeline.py` 11 passed。

## data_time 时区双重偏移修复（2026-07-16，服务器 pilot 首跑发现）

- 症状:pilot 150 股票日 `price_d1_1030_close` 全 NaN → 九标签全 NaN;telemetry 显示 Doris 数据健康(单日 order 441k/trade 299k/cancel 89k),l1 缓存价 D2-D4 覆盖率 1.0。服务器实测 `SELECT data_time FROM l2.trade WHERE date='2026-06-30' LIMIT 3` 首笔 09:25:00.050、末笔 15:00:02.080 → **Doris DATETIME 为北京时间裸值**。
- 根因:`formal_labels.extract_d1_1030_close_raw` 与 `snapshot/events.py:_copy_common` 对裸时间戳强制 `pd.to_datetime(utc=True)` 再转 Asia/Shanghai,等效 +8 小时,把全部早盘事件挪出 [09:30,10:30) 窗口。旧单测全部使用 tz-aware 合成时间戳,该转换对 tz-aware 输入无害,故从未暴露;影响面包括标签 D1 价与**全部因子的证据窗口**(此前被 pending_calibration 跳过所掩盖)。
- 修复:两处统一为"naive 视为交易所本地时间原样保留;tz-aware 转 Asia/Shanghai 后去时区;object 混合列回退 utc 解析"。新增回归测试 `test_event_stream_keeps_naive_beijing_timestamps_and_converts_aware`(lv2)与 `test_d1_close_accepts_naive_beijing_data_time`(algobench),两种输入同一时刻必须同结果。实测 lv2 全套 + formal_labels/label_pipeline/event_windows/formal_lifecycle 共 86 passed;formal_engine/event_prestate/formal_impacts 亦通过。
- 注意:首轮 pilot 的分年耗时(0.13~0.17 s/股票日)是在证据窗口为空的状态下测得,**不可用于全量外推**;修复后须重跑 pilot 重新计时。

## 非随机校准、完整主动闭环与 raw/idiosyncratic 分解（2026-07-16）

### 共享 placebo 与第一阶段充分统计

- 新增 `formal_placebo.py`：`placebo_sufficient_v1` 在第一次、也是唯一一次整日回放中保存不可逆的撤单锚点、订单生命周期终态、聚合 eligibility、动作前 BBO/状态等最小充分统计，不保存原始 L2 行；与既有 `pair_candidates_v1` 一起由 `SharedArtifacts` 构造并写入正式股票日 artifact 路径。`conditional_placebo_v1` 实现四种条件空样本：同状态撤单时点平移、状态箱内替代量打乱、非撤单时点同方向新单抽样、保持局部强度/边际分布的撤单—替代/响应关系随机化。
- 条件键显式包含股票、日期、channel、方向、5 分钟局部时段、spread/imbalance、60 秒消息强度和价格箱；硬限制 `[09:30,10:30)`，不跨股票、日期、频道或方向。seed、置换数、最小状态箱、最小有效置换和 batch size 全部来自 `factor_preregister.yaml:stage2_processor_registry`，没有函数内魔法随机参数；样本不足按原因 fail closed，不用全市场无条件分布补洞。
- 结果保存 schema version、输入/充分统计 fingerprint、config hash、真实/空样本数、逐机制有效数、有效置换数和失败原因。置换按股票日分层索引和 permutation batch 向量化，避免逐候选×逐置换 Python 双循环及无界中间表；任何 return/label/target/forward/future/IC 输入列在入口拒绝。

### 第六层 scorer 与正式二阶段身份

- `formal_scorers.py` 注册 f51 `active_revision_cycle` 和 f52 `cost_improving_completed_cycle` 为 stock-day scorer。f51 按 `K_bbo × CancelEvidence × L_repost × CostOrQueueLogic × ResponseOrNonrandomness` 五项几何平均，缺失证据面保持 NaN，完整可观测但环节不存在为 0。f52 只在 evidence 窗口内比较实际成交价与撤单基准价、mid、microprice、短窗 VWAP/TWAP 和可见立即成交成本，买低/卖高才为正，并乘完成度、按 spread/局部波动归一；10:30 及以后 lifecycle child 会先被剔除。
- f39 `two_sided_quote_management` 已有保守 scorer，但 preregister 身份为 `experimental + blocked`：必须同时存在近 BBO 的真实买卖两侧、近同步维护、数量/时序对称、两个独立明确冲击、`common_shock_controlled=true` 和 placebo artifact；单边、远离 BBO、共同机械冲击或不可判定都拒绝。由于 L2 没有账户/参与者 ID，当前不能声称两侧属于同一参与者；服务器共同冲击基准也尚未验收，故不发布正式 f39 值。
- 新增 `formal_stage2.py` 和 `scripts/build_nonrandom_placebo.py`。`nonrandom_placebo_v1` 明确注册 f48/f49；f48 的真实连接与四类 null 复用完全相同的 `L_full/L_minus_p` kernel 和 matching 口径，f49 对多边链的链长、边质量低分位、数量守恒、价格/BBO 路径和完成度联合求条件百分位，单条边显式为 `observed_no_multiedge_chain`/0，不能冒充高质量链。三口径继续使用统一 coverage 与动态 horizon anchor/H_k。
- 新增 `idio_decomposition.py` 和 `scripts/build_idio_decomposition.py`。`idiosyncratic_active_v1` 明确注册 f53 reciprocal raw/idio 两个规格，底层同时覆盖 `soft_repost` 与 `cancel_urgency`；共同基准为同日 `market time × strict-prior liquidity group × observable state` 的 leave-one-stock-out 横截面。同股票同状态多事件先聚合为一个股票值，避免高消息量股票重复加权；横截面不足/状态不可识别时 idio 为 NaN，raw 仍保留。count/qty/amount 分别成对发布，日 shard/manifest 原子写入并由 raw panel、telemetry、pair/sufficient artifacts、分组文件和配置联合 fingerprint 驱动 resume 失效。
- `factor_lab.py` 可按日合并独立 stage-2 shards；f53 notebook 标题 metadata 记录 reciprocal decomposition，并展示 raw 高/低 × idio 高/低四象限含义。`paths.py` 固定 `stage2/nonrandom_placebo_v1` 与 `stage2/idiosyncratic_active_v1` 版本目录。

### 预注册事实基线与文档差异

- `factor_preregister.yaml` 升为 `preregister_v8_20260716_stage2_processors_ready`，新增 artifact 与 stage-2 processor registry。validator 不再只问 stock-day engine 是否有同名 scorer，而是逐规格区分 `stock_day_scorer / stage2_processor / blocked / rejected`，并拒绝活跃规格无 producer 或同时有两个 producer；没有给 f53 伪造 stock-day scorer。
- 2026-07-16 末次 `python scripts/validate_preregister.py --json` 实测：53 main、5 ctrl、71 specifications、213 columns；状态为 201 preregistered、9 blocked、3 rejected；执行身份为 stock-day 63 specs/189 columns、stage-2 4/12、blocked 3/9、rejected 1/3。旧 RUNBOOK/RUN_NOTES 中的 93/198/204/210 等数字只是历史阶段快照，不再作为当前门禁。
- 当前代码与旧文档的真实差异已收敛：f48/f49/f53 已有正式二阶段入口，不再写成“二阶段未实现”；f03 wall/event 两个未注册变体此前仍是 active 文本，本轮按事实标 blocked，已实现的 hybrid 版本不受影响；f39 虽有实验 scorer，仍因参与者身份和共同冲击控制不足而 blocked。`RUNBOOK_服务器执行顺序.md` 已写明第一阶段整日 L2 回放只做一次，placebo/idio 只读允许落盘的派生 artifact/panel，并补齐命令、输入、产物、resume、资源门和失败排查。

### 合成测试、静态验证与红线复核

- 本阶段相关测试命令（placebo/stage-2/idio/scorer/engine/panel/validator/notebook 共 10 个模块）末次实测 `82 passed in 25.80s`。覆盖固定种子逐值复现、局部置换分配近似均匀、不跨 channel/股票/日期/方向/边界、强真实联系与高质量多边链、单边链拒绝、f51 五环缺失语义、f52 买低卖高及 10:30 后不变性、f39 四类拒绝、idio 四象限/等股票权重/横截面不足、reciprocal 三口径/列顺序/范围、nonrandom/idio 两入口的 resume/fingerprint 失效及 forbidden outcome 字段拒绝。
- 按旧测试相对配置约定从 `因子/algobench` 运行 `python -m pytest tests -q --basetemp ../../.pytest_tmp/full_final3`，末次全量实测 `287 passed, 1 skipped in 53.91s`；skip 为既有真实慢流水线门禁。两次从子模块根直接运行用户给出的路径形式均为 `267 passed, 1 skipped, 2 failed, 16 errors`，18 项全部因为旧 `load_config("configs/...")` 按当前目录解析到不存在的子模块根 `configs/`；另一次把 basetemp 嵌到测试目录深层时为 `282 passed, 1 skipped, 5 failed`，5 项均为旧 L1 写临时 parquet 时超过 Windows 路径长度。改回测试套件既有工作目录和仓库根短 basetemp 后未改旧 attention/L1 业务代码即全绿。
- `python -m compileall -q 因子/algobench/src scripts`、`python scripts/validate_preregister.py --json`、两个新 stage-2 CLI 的 `--help` 与 `git diff --check` 均通过。新增业务模块/入口的 Windows 绝对路径和 `/home/...` 扫描无命中；`lv2_snapshot_workspace/src/snapshot/io.py`、`research/旧factors`、`outputs/attention` diff 均为空，未新增第二条 L2 网关、小时切片或同日重复抽取，未恢复 `anchors/raw/rqdata/`。
- 本地没有访问 Doris、RQData 或互联网，没有运行真实 pilot、没有读取收益/formal9/未来价格来定参或构造 placebo，也没有填写真实 coverage、耗时、磁盘、placebo 分布或 idio 统计。L1 `anchors/raw/reference/` 和 naive Beijing `data_time` 修复保持不变。修复后的服务器 pilot 仅运行到 27/150 股票日后人工中止，只证明 L1 cache/audit 与真实因子计算能启动，**不代表 panel、formal9 labels、notebook 或完整 coverage 通过**。未执行 git commit/push，改动只留在本子模块工作区。

### 仍 blocked 与服务器验收清单

- f39：缺账户/参与者 ID，且真实共同冲击基准和条件 placebo 尚未做服务器全样本验收；维持 experimental blocked/NaN。
- f03 wall/event 两变体：没有独立注册 scorer，不能借 hybrid scorer 冒充；维持 blocked。f50：服务器真实 `response_latency` 条件基准仍未产出时必须继续 `missing_hist_baseline:response_latency` fail-closed/NaN。
- f48/f49：代码与合成已通过，但需要服务器先完成 frozen 参数、逐日 pair/placebo sufficient，再验收四类条件箱样本量、有效置换率、真实 null 分布、coverage、资源和跨日 resume；不足条件必须保留 blocked/NaN。
- f53：需要服务器生成并审核 strict-prior liquidity group 文件，完成每个交易日 raw panel/telemetry 后验收分组覆盖、可识别横截面、raw/idio reciprocal 三口径、四象限、fingerprint/resume 及真实资源；不得用当日未来信息或收益构组。
- 全链路仍需服务器完成：修复后 150 股票日 pilot 全跑、panel/telemetry/manifest、formal9 labels、notebook 全量执行、正式列 coverage/H_k、磁盘/内存/耗时、第一阶段只回放一次审计。此前 27/150 的人工中止运行不能复用为通过证据。

## 最终总装回归与生产 RUNBOOK 定稿（2026-07-17）

### 当前动态 preregister / execution inventory

- 本节数字来自本轮实际运行 `python scripts/validate_preregister.py --json`，不是复制历史快照：53 个 main base logic、5 个 ctrl、71 个 specification、213 个 formal column；状态为 201 active/preregistered、9 blocked、3 rejected。
- 执行分类：stock-day scorer 63 specs / 189 columns；stage-2 4 / 12；blocked 3 / 9；rejected 1 / 3。
- stock-day scorer 映射（logic → specification IDs）：`cancel_presence→f01_default_v1`；`cancel_fraction→f02_default_v1`；`cancel_urgency→f03_hybrid_v1`；`subhuman_latency_cancel→f04_50ms_v1`；`fleeting_unfilled→f05_default_v1`；`near_touch_fleeting→f06_default_v1`；`partial_fill_exit→f07_default_v1`；`cancel_burst_membership→f08_default_v1,f08_liqfallback_v1`；`conditional_lifetime_surprise→f09_default_v1,f09_liqfallback_v1`；`soft_repost→f10_both_v1,f10_cancel_first_v1,f10_replace_first_v1`；`urgent_repost→f11_default_v1`；`residual_size_repost→f12_default_v1`；`same_level_refresh→f13_default_v1`；`price_saving_repost→f14_default_v1`；`aggressive_repost→f15_default_v1`；`queue_improving_repost→f16_default_v1`；`split_reallocation→f17_default_v1`；`merge_reallocation→f18_default_v1`；`cancel_to_marketable→f19_default_v1`；`fill_then_reallocate→f20_default_v1`；`cancel_repost_burst→f21_default_v1`；`marketable_fill→f22_default_v1`；`instant_fill_fraction→f23_default_v1`；`depth_consuming→f24_default_v1`；`multi_level_sweep→f25_default_v1`；`aggressive_burst→f26_default_v1`；`child_execution_sequence→f27_default_v1`；`liquidity_switching_cycle→f28_default_v1`；`soft_run_membership→f29_default_v1`；`long_run_saturation→f30_default_v1`；`high_confidence_run→f31_default_v1`；`repricing_run→f32_default_v1`；`bbo_following_run→f33_default_v1`；`queue_optimizing_run→f34_default_v1`；`cost_saving_run→f35_default_v1`；`aggressive_escalation_run→f36_default_v1`；`execution_completing_run→f37_default_v1`；`state_adaptive_run→f38_default_v1`；`iceberg_like_replenishment→f40_default_v1`；`reactive_nonperiodic_run→f41_default_v1`；`best_quote_response→f42_opposite_bbo_v1,f42_own_bbo_v1`；`queue_dilution_response→f43_default_v1,f43_formal_v2`；`depletion_or_large_trade_response→f44_default_v1`；`spread_regime_response→f45_narrowing_v1,f45_widening_v1`；`imbalance_flip_response→f46_default_v1`；`volatility_jump_response→f47_default_v1`；`unexpected_response→f50_default_v1`；`active_revision_cycle→f51_default_v1`；`cost_improving_completed_cycle→f52_default_v1`；ctrl 为 `ctrl_fixed_clip→ctrl02_default_v1`、`ctrl_one_shot_taker→ctrl04_default_v1`、`ctrl_periodic_slicing→ctrl01_default_v1`、`ctrl_random_cancel→ctrl05_default_v1,ctrl05_pairing_v3,ctrl05_wide_no_same_side_v2`、`ctrl_volume_participation→ctrl03_default_v1`。
- stage-2：`nonrandom_placebo_v1`（panel_stage2；inputs raw panel/pair_candidates/placebo_sufficient；outputs f48_default_v1 + f49_default_v1 六列）；`idiosyncratic_active_v1`（panel_stage2；再加 strict-prior liquidity_group；source specs f10_both_v1 + f03_hybrid_v1；outputs f53_raw_v1 + f53_idio_v1 六列）。
- blocked 精确映射：`f03_wall_v1` 没有独立 wall-only scorer，不能借 hybrid 冒充；`f03_event_v1` 没有独立 event-only scorer；`f39_default_v1` 虽有实验 stock motif，但参与者身份与 panel common-shock/placebo control 不能同时识别。三者各三口径均保持 NaN。rejected `f04_20ms_v1` 理由仍是 data_time 10ms 网格不能分辨 20ms 尺度。

### 总装实现与回归事实

- validator 新增完整 formal naming、唯一性/路径长度、aggregation 固定顺序、raw/idio reciprocal/base/params/version 对齐、supersession existence/cycle、stock registration capability/baseline kinds、stage-2 execution/input/source/output 和 provider-neutral naming/provenance 校验；JSON 输出 execution mappings 和 blocked/rejected reasons。
- 2 股票 × 2 日合成测试贯通 context/evidence/future_forbidden、pre-state、formal lifecycle、FIFO、cancel/replace 两时序、多步链、拆合数量守恒、扫单/多档、部分成交后撤、queue、iceberg、固定周期 ctrl、impact 响应/无冲击/矛盾动作、双边维护、placebo、H_k/09:30/10:30、stage-2、raw/idio、formal9 和 notebook。断言键/列/范围/coverage/telemetry、10:30 后不变、乱序确定性、固定 seed、stage-2 幂等/失效、manifest/schema、naive/aware 等价。两股仅为机制测试，不是生产分布证据。
- 总装测试真实发现 f53 入口仍引用不存在的 `f10_default_v1`；最小修复为当前 preregister 的 `f10_both_v1`，并将 f10/f03 source IDs 写入 stage-2 registry/YAML/validator。未改公式或新增因子假设。
- notebook generator 对全 201 active inventory dry-run：别名/层级/路径安全，1 markdown + 4 code cells，标题写完整身份/版本/参数/aggregation/decomposition/splits/execution，固定 formal panel + formal9，f53 四象限；列缺失/全 NaN 时 fail-closed，不读 attention 27 列。
- pilot 保持默认 full（2020/2023/2026 各 5 日、最多 10 股、执行 notebook）兼容，新增 `--smoke`（各 1 日、最多 2 股、默认不执行）与显式覆盖；v2 smoke/full 输出分根，启动和 reference/VWAP/L2/stock-day/panel/labels/notebook 均 flush 进度。pilot 不提供虚假 resume，正式 runner 仍只按完整日 shard resume。
- L1 方案 2 状态闭合：`anchors/raw/reference/`、provider `DorisL1`、RQData fallback、SELECT-only/fetch-only、五数据集共享 schema；一次 fetch 冻结单一 fetched_at，混合 generation preflight fail-closed。README、storage boundary、PLAN、RUNBOOK 和 configs 已同步，旧 `anchors/raw/rqdata/` 只留在迁移历史/反例测试。
- data_time 文档统一为：服务器 Doris naive DATETIME 是北京时间裸值，naive 原样解释；tz-aware 转 Asia/Shanghai 后去时区；seq 定因果顺序，data_time 定窗口/自然时差。旧本地 Arrow UTC 表示已标明来源，不再覆盖生产语义；旧 RUN_NOTES 历史句不删除，本节作为勘误。
- `PLAN/RUNBOOK_服务器执行顺序.md` 已按 16 步写明命令、输入、输出、schema/manifest、验收、fail-closed、resume、资源、磁盘、排查和用户真实回填项。旧时区错误 pilot 与 27/150 `ABORTED` 均不可验收；smoke≠full pilot≠theta 审批；不授权删除产物。

### 服务器仍需完成

- 最终 revision 的 L1 manifest/schema/date/fetched_at 与 VWAP audit；naive Beijing SQL 抽查；v2 smoke；v2 full pilot；2026-06-30 重日中试。
- 训练候选/theta 定标与人工批准；全量第一阶段；四类 strict-prior baseline observation 的来源/producer 人工批准及 baseline 构建（当前仓库只提供 builder，来源未批准时 f08/f09/f50 fail-closed）；正式 f48/f49/f53 二阶段；全量 formal9 与 notebook；coverage/fingerprint/resource/disk/failure 归档。
- 本轮本地未访问 Doris/RQData/互联网，未运行服务器 pilot/重日/全量，未填写或伪造生产统计，未 commit/push，未更新上层 submodule pointer。

### 最终离线验证记录（2026-07-17）

- 最终动态库存命令 `python scripts/validate_preregister.py --json` 返回成功：53 main、5 ctrl、71 specifications、213 formal columns；201 active/preregistered、9 blocked、3 rejected；stock-day 63/189、stage-2 4/12、blocked 3/9、rejected 1/3。
- L1/reference 聚焦回归 `python -m pytest 因子/algobench/tests/test_l1_fetch.py 因子/algobench/tests/test_reference_cache_contract.py -q` 实测 `12 passed in 4.13s`。除 manifest batch provenance 外，正式 cache 内容自身的 provider 必须且只能为 `DorisL1`；含 `RQData` provider 的旧/回退内容不能冒充正式 L1 cache。
- 用户指定全量命令 `python -m pytest 因子/algobench/tests -q` 实测 `303 passed, 1 skipped, 1 warning in 82.72s`；唯一 skip 是必须显式启用 `RUN_ALGOBENCH_SLOW=1` 且会访问真实 Doris 的慢流水线，本任务按数据边界未启用；warning 是 Jupyter platformdirs 迁移提示。
- `python -m compileall -q 因子/algobench/src scripts` 与 `git diff --check` 均返回 0。新增业务代码未命中 Windows 或 `/home/...` 绝对路径；旧 reference 路径只命中 validator 反例和路径防回退测试；snapshot L2 网关/调度器、旧 factors、attention 27 列仍无 diff。

## RUNBOOK 前五步服务器实跑与门禁勘误（2026-07-17）

- 第 1 步：revision `4194cfd653c132bc370c694153a03323b984d9b2`，工作区 clean；动态 inventory 仍为 53 main、5 ctrl、71 specs、213 columns、201 active/9 blocked/3 rejected；三项聚焦测试 `19 passed in 52.09s`。`$SIRUI_SCRATCH_ROOT=/home/wenjie/hdd-store/scratch/sirui` 不存在，且 output 所在 s3fs 的 `64P` 虚拟 `df` 不能作为真实配额证明，因此资源/磁盘门未通过。
- 第 2 步：普通 `l1-fetch` 全部命中 cache，报告 239 个正式 batches、12,598,491 行。旧 preflight 把 fetched_at 降为 UTC 日期再判断，导致同日多时间戳仍误报 passed；该结果不得登记为单 generation 验收通过。
- 第 3 步：旧 RUNBOOK inline audit 把 raw manifest 内的 `doris_l2_availability`（provider `Apache Doris`）混入正式 L1 provider 检查，产生 provider 假阳性；同时输出确实展示多个完整 `fetched_at`。现改为 `scripts/validate_reference_cache.py`：只读四个 raw 正式 dataset 与独立 adjusted manifest 的 latest 记录，核对根路径、schema、hash、provider 和完整时间戳；availability 不参与 L1 唯一 provider/generation 判定。
- 第 4 步真实通过：VWAP audit fingerprint `e396f0c997d6d85755e32ac6f0e2748e9ee0bdf8d02871d000e9a235cba68917`，anchor 2026-07-09，eligible/valid 均为 4,186,515，coverage 1.0，越界 0，`passed=true`。
- 第 5 步 SQL 对 2026-06-30/000001 trade 得到 09:25:00–15:00:00、100,304 行，与 naive 北京时间墙钟事实一致；旧命令引用不存在的 `lv2_snapshot_workspace/tests/test_events.py`，实际 0 tests。RUNBOOK 已改为 orderbook naive/aware 与 formal-label naive Beijing 两个精确测试。
- 当前总门仍为 blocked：先部署本轮修复、选择真实 scratch、重跑只读 validator；经用户明确批准后才可执行正式五数据集 `--force --skip-availability` 完整刷新。不得通过批量改写旧 parquet `fetched_at` 伪造同代，也不得在这些门通过前进入 smoke。

### 2026-07-17 scratch 门禁勘误（追加，不改写上述历史记录）

- 服务器实测 `$HOME/hdd-store` 是用户已有的可写 s3fs namespace；`/cache-data` 属于受管 XFS 挂载，`wenjie` 无创建目录权限。不再尝试 `/cache-data`、`/fdb`、`/minio-data*` 或要求 sudo/运维授权；继续使用 `scripts/server-env.sh` 已声明的 `$HOME/hdd-store/scratch/sirui`。
- RUNBOOK 修正为：第 1 步在用户 hdd-store 下 `mkdir -p` 默认 output/scratch，只打印可写性，不再用 `exit 2` 退出交互 shell；第 1–5 步的代码、L1 reference、VWAP 和时区验收不以本地 scratch 挂载为前置条件。
- `s3fs df` 显示的 `64P` 仍不能作为真实容量证据。这不阻断第 1–5 步，但第 6 步 smoke 前需记录 hdd-store 实际配额或存储策略；full pilot/重日/全量仍只能根据实测产物和有效配额放行。
- 因此上文“先选择真实 scratch”已被本追加勘误取代；当前下一项是在 hdd-store 默认路径重跑修正后的只读 reference validator，而不是寻找新挂载。

### 2026-07-17 严格 reference validator 服务器结果

- 修正后的只读 validator 实测：`passed=false`、`formal_batches=239`、`providers=["DorisL1"]`、`generation_count=239`，时间范围 `2026-07-16T10:19:21+00:00`–`2026-07-16T10:41:29+00:00`。唯一 issue 为 `formal cache has 239 exact fetched_at generations; expected 1`，JSON SHA-256 为 `280bfa9c66fcd3a74c71a71921c7b8ea456c4ff5fe7fcb06e8c7505483daf3d9`。
- 五数据集实测库存：trading_calendar 1 batch/1,579 rows，instruments 1/3,024，daily_price 79/4,189,405，st_status 79/4,203,689，daily_price_adjusted 79/4,200,794；raw date_max 为 2026-07-10，adjusted date_max 为 2026-07-09。路径、schema、hash 和 provider 未报其他 issue。
- 这 239 个 timestamp 是 2026-07-16 旧刷新在约 22 分钟内逐 batch 打印的历史 cache。当前 `fetch_l1_reference()` 已在 invocation 开始冻结一个 `generation_timestamp`并写入所有新 shard；回归测试额外使 `_now()` 每次返回不同分钟，防止“测试跑在同一秒内假通过”。下一步是用当前 revision 执行经用户批准的完整 `--force --skip-availability` 刷新，然后重跑 validator 和 VWAP audit；不改写旧 metadata、不重查 L2 availability。

### 2026-07-17 L1 完整刷新后的验收推进

- 用户已在服务器重新获取全部正式 batches；刷新后只读 validator 实测 `passed=true`、`formal_batches=239`、`providers=["DorisL1"]`、`generation_count=1`、generation=`2026-07-17T02:34:57+00:00`、`issues=[]`，返回码 0。validation JSON SHA-256 为 `2d35981225289f8dc8c09298e88c01592ba7fe6551102f418fdb2198595dfbeb`。
- 刷新后库存保持：trading_calendar 1 batch/1,579 rows，instruments 1/3,024，daily_price 79/4,189,405，st_status 79/4,203,689，daily_price_adjusted 79/4,200,794；raw date_max 2026-07-10，adjusted date_max 2026-07-09。validator 未报告路径、schema、hash、provider 或 generation 问题。
- L1 reference cache 的 provider/schema/单代 generation 门现已闭合。旧 VWAP fingerprint `e396f0c9…` 不再可用于当前 cache 验收；下一项必须重跑 VWAP audit 并记录新的 fingerprint、coverage、越界数和返回码，然后重跑第 5 步两个精确时区测试。此状态仍不代表 smoke/full pilot 或生产验收通过。

### 前五步修复的最终本地回归

- `l1_fetch` 和 formal label cache loader 均从“同 UTC 日期”收紧为“唯一完整 UTC timestamp”；同日不同秒的 partial refresh/adjusted shard 现在都会 fail-closed。新增 `scripts/validate_reference_cache.py` 只读两个 manifest 的 latest 正式记录，检查五数据集根路径、列顺序、schema version、content hash、manifest/content provider 和精确 generation；合成 availability 的 `Apache Doris` provider 不参与正式 L1 判定。
- 聚焦回归 `28 passed in 4.55s`；AlgoBench 全量 `306 passed, 1 skipped, 1 warning in 98.28s`。snapshot 首轮因本机系统 pytest temp 无权限得到 `60 passed, 3 setup errors`，使用仓库内短 basetemp 原样重跑为 `63 passed in 8.56s`，没有 snapshot 业务断言失败。preregister validator、validator CLI `--help`、compileall 均通过。
- revision `4194cfd` 曾误纳入 1,954 个 `.pytest_tmp` 文件；本轮已将这些确定的测试产物从工作区交付中删除，并在 `.gitignore` 增加 `.pytest_tmp/`，避免再次提交。该清理不涉及业务输出、历史 attention 或服务器产物。
