# LV2 Snapshot Workspace

This workspace rebuilds 100ms snapshots from raw LV2 event Parquet files.

## Scope

- Source data is read-only and selected by `SIRUI_DATASET_ROOT`.
- Generated artifacts go under `$SIRUI_OUTPUT_ROOT/lv2_snapshot_workspace/`.
- Prices are stored as integer ticks with `price_scale=10000`.
- Event replay order is `channel_no, seq`; snapshot grid points consume all events with `data_time <= t`.
- `src/snapshot/orderbook.py` only consumes standardized events and does not read Parquet directly.

## Quick Start

```bash
python -m pip install -e '.[dev]'
python -m snapshot.cli --help
python -m pytest
```

Build the mentor sample after Ricequant reference data is cached or a previous close is known:

```bash
python -m snapshot.cli build-day --code 000001 --date 2024-01-02 --prev-close 9.39
python -m snapshot.cli build-day --code 000001 --date 2024-01-02 --grid-ms 3000 --prev-close 9.39
python -m snapshot.cli compare3 --code 000001 --date 2024-01-02
```

The sample artifacts are `outputs/sample/000001_2024-01-02_100ms.parquet` and `outputs/sample/000001_2024-01-02_3s.parquet`. The three-way validation outputs are written under `outputs/reports/threeway/code=000001/date=2024-01-02/`.

## 000001 Range Workflow

Phase 3 is run through the resumable range command. With `--compare-ref`, the command also fetches/caches Ricequant tick data, uses its `prev_close` for the day, splits top-5 book diffs from trade-stat diffs, and records anomalous days without stopping the whole batch unless `--fail-fast` is supplied.
The summary CSV is merged by `code,date` on each run, so smaller batches can be run repeatedly without losing earlier dates. Use `--replace-summary` only when intentionally rebuilding the report from scratch.

```bash
python -m snapshot.cli eventwise-ref --code 000001 --date 2024-01-02
python -m snapshot.cli build-range --code 000001 --compare-ref --skip-existing --max-days 26 --replace-summary
python -m snapshot.cli report-range --code 000001
```

Outputs:

- Historical 100ms range outputs: `outputs/snapshots/code=000001/date=YYYY-MM-DD/snapshots.parquet`
- New grid-partitioned range outputs: `outputs/snapshots/code=000001/grid=<grid_label>/date=YYYY-MM-DD/snapshots.parquet`
- `outputs/reports/000001_range_summary.csv`
- `outputs/reports/000001_validation_report.md`
- `outputs/reports/eventwise/code=000001/date=YYYY-MM-DD/summary.csv`
- `outputs/reports/diffs/code=000001/date=YYYY-MM-DD/diffs.csv` when Ricequant comparison has differences

For validation-only refreshes, keep the range locked to existing snapshot partitions with `--skip-existing --max-days <existing_day_count>`. The current regenerated report covers 26 existing days and does not expand to the full 595-day manifest.

The primary proof for `000001 / 2024-01-02` is eventwise replay against Ricequant ticks: open call, continuous trading, and close call all hit 100% within the reported empirical window. Grid-sampled comparison is retained as an auxiliary measurement; it now really compares top-5 book fields and reports the remaining timing-window diffs instead of claiming `book_diff_rows=0`.

## SZ/SSE Seven-Day Mentor Pack

Plan 03 validates one Shanghai stock and one Shenzhen stock over the first seven manifest dates only:

- SSE: `600000` (Shanghai main board)
- SZSE: `000001` (Shenzhen main board)
- Dates: `available_dates()[:7]`, 2024-01-02 through 2024-01-10 trading days

The bounded workflow is:

```bash
python -m snapshot.cli cache-ref --code 600000 --date 2024-01-02
python -m snapshot.cli build-day --code 600000 --date 2024-01-02 --grid-ms 100 --non-strict
python -m snapshot.cli build-day --code 600000 --date 2024-01-02 --grid-ms 3000 --non-strict
python -m snapshot.cli eventwise-ref --code 600000 --date 2024-01-02 --non-strict
python -m snapshot.cli compare3 --code 600000 --date 2024-01-02
python -m snapshot.cli render-sz-sh --codes 600000 000001 --representative-date 2024-01-02 --max-days 7
```

Repeat the first five commands for each `(code, date)` in `{600000, 000001} x available_dates()[:7]`. Do not run an unbounded `build-range`; keep batch scope pinned to seven dates. For Fix 02, rebuild the 14 sample 100ms/3s files because auction encoding changed.

Outputs:

- `outputs/reports/summary_sz_vs_sh.csv`
- `outputs/reports/summary_sz_vs_sh.png`
- `outputs/reports/auction_boundary_misses.csv`
- `outputs/reports/crossed_book_points.csv`
- `outputs/reports/threeway/code=<code>/date=2024-01-02/threeway_overlay.png`
- `outputs/reports/threeway/code=<code>/date=2024-01-02/threeway_table.png`
- `notebooks/05_sz_sh.ipynb`

SSE details that should not be misread as reconstruction bugs:

- Shanghai `order_id` is not the same as `seq`; replay order remains `channel_no, seq`, while book identity remains `order_id`.
- Shanghai trades can reference an aggressor order id that never appeared as a standalone order record. This is normal for immediately filled aggressor orders. Run SSE with `--non-strict`; `missing_refs` is not a correctness criterion.
- The authority metric for the continuous session is `volume_keyed_cont_hit_rate`: same cumulative volume and same top-5 book signature, with no wall-clock window. In the Plan 03 run, both `600000` and `000001` are 100% on all seven dates.
- `600000` has small `continuous_crossed_book` counts on the seven dates. Inspection shows these are session-boundary grid points around 09:25 and/or 15:00, not continuous trading mismatches; the volume-keyed Ricequant proof remains 100%.

Fix 02 notes:

- `compare_to_ref` uses nearest-grid alignment inside a 1600ms symmetric window for Ricequant wall-clock ticks. This fixes the SSE sub-second timestamp artifact without changing field equality checks.
- `indicative_auction` returns `(0, 0, 0)` when the accumulated auction book has no executable overlap (`matched_vol == 0`). Crossed auction behavior is unchanged.
- The mentor-facing table leads with `c1_exact_rate`, `cont_volume_keyed_hit_rate`, and `auction_hit_rate`. `c2_wallclock_match_rate` is a diagnostic column only.
- 墙钟对齐为诊断用途，受米筐快照打标时刻与逐笔事件时间的差异影响（深市标签滞后约 0.1–1s；沪市时间戳带约 0.7s 亚秒偏移），故数值偏低且沪深不可直接横比；正确性以“成交量对齐命中率”列为准。
- After Fix 02, all 14 daily rows keep `c1_exact_rate=1.0`, `c1_mismatch_count=0`, and `cont_volume_keyed_hit_rate=1.0`. SSE diagnostic C2 is no longer 0.0 and falls in the same broad range as SZSE. Remaining auction misses are listed in `outputs/reports/auction_boundary_misses.csv`; they are Ricequant boundary placeholder rows with zero top-1 auction quote.
