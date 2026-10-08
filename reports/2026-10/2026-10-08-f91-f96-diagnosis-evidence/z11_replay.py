"""Replay one SZSE stock-day with production code and dissect z11 quote coverage.

z11 (f96) uses each causal pre-state row's best quote for the interval until the
next row (capped at 1 s) and needs >= 80% quote-valid time in 09:30-09:35.
This script reproduces that coverage, splits the invalid time by reason, and
recomputes it with the post-event quote (the pre-state of the next row).
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMBA_NUM_THREADS"):
    os.environ[name] = "1"
REPO = Path(os.environ.get("SIRUI_REPO_ROOT", "/home/wenjie/src/sirui-quant-research"))
for sub in ("因子/algobench/src", "因子/lowlat/src", "lv2_snapshot_workspace/src"):
    sys.path.insert(0, str(REPO / sub))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import numpy as np
import pandas as pd

from algobench.event_prestate import build_event_prestate
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_open5m_observation import (MIN_PATH_COVERAGE, causal_quote_rows,
                                                 grid_from_causal_quote_rows, quote_microprice_spread)
from lowlat.events import events_from_tables
from snapshot.io import TABLE_COLUMNS, iter_table_by_code
from snapshot.query_plan import QueryPlan
from sse_visibility_mask import mask_tables


def load_tables(day, code):
    plan = QueryPlan.create(day, (code,), data_time_upper_bound=day + " 09:35:00")
    tables = {}
    for spec in plan.specs():
        frames = [frame for stock, frame in iter_table_by_code(spec) if stock == code]
        tables[spec.table] = (pd.concat(frames, ignore_index=True) if frames
                              else pd.DataFrame(columns=TABLE_COLUMNS[spec.table]))
    return tables["order"], tables["trade"], tables["cancel"]


def coverage(rows, bid, ask, bq, aq, start, end, times):
    valid = np.isfinite(bid) & np.isfinite(ask) & np.isfinite(bq) & np.isfinite(aq)
    valid &= (bid > 0) & (ask > bid) & (bq >= 0) & (aq >= 0) & ((bq + aq) > 0)
    duration = np.minimum(np.diff(np.r_[times, end]), 1_000_000_000) / 1e9
    return valid, duration


def dissect(prestate, raw_units_per_tick=100.0):
    rows_all = causal_quote_rows(prestate)
    grid = grid_from_causal_quote_rows(rows_all, raw_units_per_tick=raw_units_per_tick)
    times_all = pd.to_datetime(rows_all.ts).to_numpy(dtype="datetime64[ns]").astype(np.int64)
    start, end = grid.timestamps_ns[0], grid.timestamps_ns[0] + 300_000_000_000
    inside_idx = np.flatnonzero((times_all >= start) & (times_all < end))
    rows = rows_all.loc[inside_idx].reset_index(drop=True)
    times = times_all[inside_idx]

    def num(frame, name):
        return pd.to_numeric(frame[name], errors="coerce").to_numpy(dtype=float, na_value=np.nan)

    _, _, valid = quote_microprice_spread(rows)                 # production definition
    duration = np.minimum(np.diff(np.r_[times, end]), 1_000_000_000) / 1e9
    span = float(duration[valid].sum())
    bid, ask = num(rows, "best_bid_tick_pre"), num(rows, "best_ask_tick_pre")
    leg = rows.event_leg.astype(str).to_numpy()
    crossed = np.isfinite(bid) & np.isfinite(ask) & (ask < bid)
    locked = np.isfinite(bid) & np.isfinite(ask) & (ask == bid)
    other = ~valid & ~crossed & ~locked
    trade = np.char.startswith(leg.astype(str), "trade")
    out = dict(rows=int(len(rows)), spread_time_coverage=span / 300.0,
               invalid_seconds=dict(
                   crossed_trade=float(duration[~valid & crossed & trade].sum()),
                   crossed_other=float(duration[~valid & crossed & ~trade].sum()),
                   locked_trade=float(duration[~valid & locked & trade].sum()),
                   locked_other=float(duration[~valid & locked & ~trade].sum()),
                   other=float(duration[other].sum())),
               uncovered_gap_seconds=float(300.0 - duration.sum()))
    # Post-event quote: the state that actually holds during [t_i, t_{i+1}) is the
    # pre-state of row i+1. Take it from the full row set so the last inside row
    # also uses its true successor.
    succ = np.minimum(inside_idx + 1, len(rows_all) - 1)
    post = rows_all.loc[succ].reset_index(drop=True)
    _, _, post_valid = quote_microprice_spread(post)
    last_is_final = inside_idx + 1 >= len(rows_all)
    post_valid = np.where(last_is_final, valid, post_valid)
    out["post_event_spread_time_coverage"] = float(duration[post_valid].sum()) / 300.0
    out["passes_threshold"] = dict(production=span / 300.0 >= MIN_PATH_COVERAGE,
                                   post_event=float(duration[post_valid].sum()) / 300.0 >= MIN_PATH_COVERAGE)
    # The 1 s microprice grid behind z02-z05b, z08, z09 samples the same pre-state rows.
    quote_cols = ["best_bid_tick_pre", "best_ask_tick_pre", "best_bid_qty_pre", "best_ask_qty_pre"]
    shifted = rows_all.copy()
    shifted[quote_cols] = rows_all[quote_cols].shift(-1).fillna(rows_all[quote_cols])
    post_grid = grid_from_causal_quote_rows(shifted, raw_units_per_tick=raw_units_per_tick)
    out["path_coverage"] = dict(production=grid.coverage, post_event=post_grid.coverage)
    # Rows of non-resting market orders: their trades leave the quote uncrossed.
    kinds = rows.get("ord_type", pd.Series([""] * len(rows))).astype(str).to_numpy()
    out["market_order_rows"] = int(np.sum((leg == "order") & (kinds == "M")))
    return out


def main(day, codes):
    specs = load_formal_evaluation_specs(REPO / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml")
    window = specs.factor_windows["open5m_v1"]
    for code in codes:
        order, trade, cancel = load_tables(day, code)
        result = dict(day=day, code=code)
        for variant in ("orig", "masked"):
            o, t, c = order, trade, cancel
            if variant == "masked":
                o, t, c, stats = mask_tables(order, trade, cancel)
                result["mask_stats"] = stats
            events = events_from_tables(o, t, c, price_scale=10000, continuous_only=False,
                                        passthrough_vendor_side=True)
            windows = split_event_windows(canonicalize_event_block(events, window_spec=window))
            prestate = build_event_prestate(windows)
            result[variant] = dissect(prestate)
        print(json.dumps(result, default=lambda v: v.item() if hasattr(v, "item") else str(v)), flush=True)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
