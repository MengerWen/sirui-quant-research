# RUN_NOTES

This file records real algobench runs. The CLI appends date, config hash,
elapsed seconds and failed stock-days here.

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
- config: D:\MG\_GitLinked\Quant_Research-Trading\26 Summer\❗思瑞投资\因子\algobench\configs\default.yaml
- config_hash: e2c7497623f76b60
- 000001 2024-01-02: error 11.86s KeyError('flag_ee')

## Run 2026-07-06T16:14:44
- config: D:\MG\_GitLinked\Quant_Research-Trading\26 Summer\❗思瑞投资\因子\algobench\configs\default.yaml
- config_hash: e2c7497623f76b60
- 002141 2024-01-02: ok 38.11s 

## Run 2026-07-06T16:34:45
- config: D:\MG\_GitLinked\Quant_Research-Trading\26 Summer\❗思瑞投资\因子\algobench\configs\default.yaml
- config_hash: e2c7497623f76b60
- 000001 2024-01-02: ok 151.72s 

## Run 2026-07-06T17:11:02
- config: D:\MG\_GitLinked\Quant_Research-Trading\26 Summer\❗思瑞投资\因子\algobench\configs\default.yaml
- config_hash: bb680caa57be0376
- 002141 2024-01-02: error 151.14s MergeError("incompatible merge keys [0] dtype('<M8[ms]') and dtype('<M8[ns]'), must be the same type")

## Run 2026-07-06T17:13:47
- config: D:\MG\_GitLinked\Quant_Research-Trading\26 Summer\❗思瑞投资\因子\algobench\configs\default.yaml
- config_hash: bb680caa57be0376
- 002141 2024-01-02: slow 131.83s 

## Run 2026-07-06T17:17:50
- config: D:\MG\_GitLinked\Quant_Research-Trading\26 Summer\❗思瑞投资\因子\algobench\configs\default.yaml
- config_hash: bb680caa57be0376
- 002141 2024-01-02: ok 37.88s 

## Run 2026-07-06T17:27:14
- config: D:\MG\_GitLinked\Quant_Research-Trading\26 Summer\❗思瑞投资\因子\algobench\configs\default.yaml
- config_hash: bb680caa57be0376
- 000001 2024-01-02: ok 0.00s 

## Run 2026-07-06T17:29:26
- config: D:\MG\_GitLinked\Quant_Research-Trading\26 Summer\❗思瑞投资\因子\algobench\configs\default.yaml
- config_hash: bb680caa57be0376
- 000001 2024-01-02: ok 111.53s 

## Run 2026-07-06T17:35:48
- config: D:\MG\_GitLinked\Quant_Research-Trading\26 Summer\❗思瑞投资\因子\algobench\configs\default.yaml
- config_hash: bb680caa57be0376
- 002141 2024-01-03: ok 19.82s 

## Run 2026-07-06T21:35:26
- config: D:\MG\_GitLinked\Quant_Research-Trading\26 Summer\❗思瑞投资\因子\algobench\configs\default.yaml
- config_hash: bb680caa57be0376
- 000001 2024-01-02: slow 256.90s 

## Run 2026-07-06T21:39:21
- config: D:\MG\_GitLinked\Quant_Research-Trading\26 Summer\❗思瑞投资\因子\algobench\configs\default.yaml
- config_hash: bb680caa57be0376
- 000001 2024-01-02: slow 126.76s 

## Run 2026-07-06T21:41:46
- config: D:\MG\_GitLinked\Quant_Research-Trading\26 Summer\❗思瑞投资\因子\algobench\configs\default.yaml
- config_hash: bb680caa57be0376
- 000001 2024-01-02: ok 106.15s 

## Run 2026-07-06T21:44:57
- config: D:\MG\_GitLinked\Quant_Research-Trading\26 Summer\❗思瑞投资\因子\algobench\configs\default.yaml
- config_hash: bb680caa57be0376
- 000001 2024-01-02: ok 99.18s 

## Run 2026-07-07T01:30:32
- config: D:\MG\_GitLinked\Quant_Research-Trading\26 Summer\❗思瑞投资\因子\algobench\configs\default.yaml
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
- config: D:\MG\_GitLinked\Quant_Research-Trading\26 Summer\❗思瑞投资\因子\algobench\configs\wide.yaml
- config_hash: 326a9c58d5787136
- output: D:\MG\_GitLinked\Quant_Research-Trading\26 Summer\❗思瑞投资\因子\algobench\outputs\panel\panel_stock_day_wide.parquet
- stock_days: 1
- avg_elapsed_seconds: 25.7228
- 000001 2024-01-02: ok 25.72s 
- deferred_na_columns: kx__burst_count: requires reliable L1 quote-change reconstruction; deferred from PLAN 03 lite run.; kx__burst_seconds: requires reliable L1 quote-change reconstruction; deferred from PLAN 03 lite run.; ccp__flick: requires stable sub-bucket quote flicker bars; deferred from PLAN 03 lite run.

## Litepanel Run 2026-07-09T17:24:13
- config: D:\MG\_GitLinked\Quant_Research-Trading\26 Summer\❗思瑞投资\因子\algobench\configs\wide.yaml
- config_hash: 326a9c58d5787136
- output: D:\MG\_GitLinked\Quant_Research-Trading\26 Summer\❗思瑞投资\因子\algobench\outputs\panel\panel_stock_day_wide.parquet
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
- config: D:\MG\_GitLinked\Quant_Research-Trading\26 Summer\❗思瑞投资\因子\algobench\configs\wide.yaml
- config_hash: 326a9c58d5787136
- output: D:\MG\_GitLinked\Quant_Research-Trading\26 Summer\❗思瑞投资\因子\algobench\outputs\panel\panel_stock_day_wide.parquet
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
