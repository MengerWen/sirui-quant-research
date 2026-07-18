# algobench

## Current Mainline

The current research mainline is the unsigned active-algorithm attention factor
pipeline defined by `configs/attention_ic_1d3d.yaml`. Every `attn__*` factor is
oriented so that a higher value means more suspected active-algorithm attention;
buy and sell traces are counted identically. Its future-return labels, RankIC-led
evaluation, and artifacts are isolated under `outputs/attention/` by development,
validation, and holdout period.

The detection, anchor, `evalv2`, scorecard, and fuse commands documented below
are legacy workflows. They remain available for reproducibility, but their
active/passive/noise labels and grades do not define or validate the new mainline.

`algobench` is an independent benchmark package for reproducing six paper-derived
algorithmic trading footprint detectors on the same SZSE Level-2 order flow,
the same stock/date universe, and the same configurable 1-second default window.

It is a detection and attribution package, not a return-prediction backtest.
It does not compute IC, RankIC, grouped returns, or strategy PnL.

## Reuse Contract

- Raw event loading uses the shared date-level `snapshot.QueryPlan`, scheduler,
  and `snapshot.io` Apache Doris gateway; event
  standardization and continuous-session filtering reuse
  `../lowlat/src/lowlat/events.py`.
- Each date queries every required table once with explicit fields and exactly
  one `date`; full-market jobs omit a code predicate, while subset jobs carry a
  complete explicit universe. `` `order` `` stays backticked.
- Concurrent extraction is measured in in-flight trading dates, not fixed
  stock batches. Panel execution is fixed at 4 extraction workers, 8 compute
  workers, and 8 Arrow parser threads. Tables within one date are drained
  sequentially at full speed; there is no database-facing consumer backpressure.
- Raw Doris rows are never written to Parquet. Lifecycle, flags, availability
  checks, factor panels and evaluation outputs are derived intermediates.
- Any workflow that checks Doris availability requires caller-authored
  `universe.stocks` and `universe.dates`. The attention configs intentionally
  leave these lists empty until a reviewed stock/date scope is supplied; their
  evaluation-period ranges are RQData/reporting metadata, not Doris SQL ranges.
- Lifecycle reconstruction reuses `../lowlat/src/lowlat/lifecycle.py`; algobench
  only appends BBO distance, depth rank, normalized size and time-of-day columns.
- SRuns reuses `../lowlat/src/lowlat/runs.py`.
- Clock periodicity reuses `../lowlat/src/lowlat/periodicity.py`.
- Book replay uses the validated `../../lv2_snapshot_workspace/src/snapshot/orderbook.py`.

## Commands

Use the same interpreter as `lowlat`:

```bash
python -m pip install -e '因子/algobench'
cd '因子/algobench'
python -m algobench.cli run --config configs/default.yaml --code 000001 --date 2024-01-02
python -m algobench.cli gb-train --config configs/default.yaml
python -m algobench.cli panel --config configs/default.yaml
python -m algobench.cli eval --config configs/default.yaml
python -m algobench.cli fuse --config configs/default.yaml

# Current attention mainline. --workers is date-level extraction concurrency.
python -m algobench.cli attention-panel \
  --config configs/attention13_m202507.yaml \
  --date 2025-07-01 --workers 4 --compute-workers 8 --parser-threads 8
```

Date ranges or named periods are expanded through the reviewed research
calendar before the Doris gateway is called; no range predicate is sent to
Doris. Full-history/full-product execution remains disabled until storage
capacity sizing is complete.

`python -m algobench.cli all` runs `run`, `gb-train`, `panel`, `eval`, and `fuse` in order.
Existing lifecycle and flags caches are skipped unless `--force` is supplied.
FIX1 changed GB to a two-stage workflow: `run` writes weak seed labels, while
`gb-train` trains one global model across cached stock-days, writes
`outputs/eval/gb_oos.parquet` and `outputs/eval/gb_rules.parquet`, and backfills
`score_gb` into each flags cache.

## Outputs

- `outputs/lifecycle/code=XXXXXX/date=YYYY-MM-DD/lifecycle.parquet`
- `outputs/flags/code=XXXXXX/date=YYYY-MM-DD/order_flags.parquet`
- `outputs/panel/panel_stock_day.parquet`
- `outputs/panel/panel_stock_bucket.parquet`
- `outputs/eval/scorecard.parquet`
- `outputs/eval/fuse_scores.parquet`
- `outputs/eval/fuse_loadings.parquet`
- `outputs/eval/gb_oos.parquet`
- `outputs/eval/gb_rules.parquet`

Large outputs are ignored by git via `outputs/.gitignore`.
