"""Compare SZSE factor values with SSE-visible SZSE inputs.

For each SZSE stock-day the company events are reduced to what the SSE feed
publishes, then filled with one reconstruction convention:

* an order that executes on entry keeps its published residual; its quantity is
  executions plus residual, and a remainder cancelled with the last execution
  by a market order is treated as unpublished (quantity = executions);
* an order without a resting residual gets type L and limit = its least
  favourable execution price;
* a market order cancelled without any execution is unpublished and removed.

Both streams run through the unchanged SZSE cancel-phase and depth-match code.
Only stock-day factor values and counts are written; raw events stay in memory.
"""
from __future__ import annotations

import argparse
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(os.environ.get("SIRUI_REPO_ROOT", "/home/wenjie/src/sirui-quant-research"))
for variable in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMBA_NUM_THREADS"):
    os.environ[variable] = "1"
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
sys.path.insert(0, str(ROOT / "lv2_snapshot_workspace/src"))

import numpy as np
import pandas as pd
from algobench.cancel_phase_panel import compute_cancel_phase_directions_stock_day
from algobench.depth_match_panel import project_depth_match_events
from algobench.depth_match_factors import aggregate_depth_match
from snapshot.events import build_event_stream
from snapshot.io import iter_table_by_code, TABLE_COLUMNS, validate_date
from snapshot.query_plan import QueryPlan


def select_codes(day, count):
    """Spread the sample across window activity ranks of SZSE A shares."""
    sql = (f"SELECT code, COUNT(*) n FROM l2.`order` WHERE date='{day}' "
           f"AND data_time>='{day} 09:30:00' AND data_time<'{day} 09:35:00' "
           "AND (code LIKE '00%' OR code LIKE '30%') GROUP BY code HAVING n>=200 ORDER BY n DESC, code;")
    out = subprocess.run(["mysql", "--login-path=l2", "-N", "--batch", "--raw"], input=sql, text=True,
                         capture_output=True, check=True, timeout=300).stdout
    ranked = pd.read_csv(io.StringIO(out), sep="\t", names=["code", "n"], dtype={"code": str})
    picks = np.unique(np.linspace(0, len(ranked) - 1, min(count, len(ranked))).round().astype(int))
    return ranked.code.iloc[picks].tolist(), len(ranked)


def mask_to_sse_visibility(events, day):
    ev = events.sort_values(["channel_no", "seq"], kind="mergesort").reset_index(drop=True)
    is_order, is_trade, is_cancel = (ev.etype.eq(kind) for kind in ("order", "trade", "cancel"))
    orders = ev.loc[is_order, ["order_id", "seq", "qty", "price_tick", "side", "ord_type", "ts"]]
    if orders.order_id.duplicated().any():
        raise ValueError("duplicate SZSE order id")
    orders = orders.set_index("order_id")
    trades = ev.loc[is_trade].copy()
    start, close = pd.Timestamp(day + " 09:30:00"), pd.Timestamp(day + " 14:57:00")
    bid_seq = orders.seq.reindex(trades.bid_id).to_numpy(dtype=float)
    ask_seq = orders.seq.reindex(trades.ask_id).to_numpy(dtype=float)
    continuous = (trades.ts.ge(start) & trades.ts.lt(close)).to_numpy() & ~np.isnan(bid_seq) & ~np.isnan(ask_seq)
    trades["aggressor"] = np.where(bid_seq > ask_seq, trades.bid_id, trades.ask_id)
    initial = trades.loc[continuous].groupby("aggressor").agg(
        executed=("qty", "sum"), high=("price_tick", "max"), low=("price_tick", "min"), last_ts=("ts", "max"))
    cancels = ev.loc[is_cancel].sort_values("seq", kind="mergesort")
    first_cancel = cancels.groupby("order_id").agg(cancel_ts=("ts", "first"), cancel_qty=("qty", "first"))
    first_cancel_row = pd.Series(cancels.index, index=cancels.order_id).groupby(level=0).first()
    drop_rows, stats = [], dict(orders=len(orders), aggressive=len(initial), hidden_remainder=0,
                                unpublished_zero_fill=0, execution_only_limit_changed=0,
                                execution_only=0, type_changed=0)
    qty, price, kind = ev.qty.to_numpy().copy(), ev.price_tick.to_numpy().copy(), ev.ord_type.to_numpy(dtype=object).copy()
    position = pd.Series(ev.index[is_order], index=ev.loc[is_order, "order_id"].to_numpy())
    for oid, row in initial.iterrows():
        order = orders.loc[oid]
        remainder = int(order.qty - row.executed)
        convention = int(row.high if order.side == "B" else row.low)
        hidden = (remainder > 0 and order.ord_type == "M" and oid in first_cancel.index
                  and first_cancel.at[oid, "cancel_ts"] == row.last_ts
                  and int(first_cancel.at[oid, "cancel_qty"]) == remainder)
        i = position[oid]
        if hidden:
            stats["hidden_remainder"] += 1
            drop_rows.append(first_cancel_row[oid])
            qty[i] = int(row.executed)
        if remainder == 0 or hidden:
            stats["execution_only"] += 1
            stats["execution_only_limit_changed"] += int(order.ord_type != "L" or order.price_tick != convention)
        if remainder == 0 or hidden or order.ord_type == "M":
            stats["type_changed"] += int(order.ord_type != "L")
            kind[i], price[i] = "L", convention
    for oid, order in orders.loc[orders.ord_type.eq("M") & ~orders.index.isin(initial.index)].iterrows():
        if oid in first_cancel.index and first_cancel.at[oid, "cancel_ts"] == order.ts \
                and int(first_cancel.at[oid, "cancel_qty"]) == int(order.qty):
            stats["unpublished_zero_fill"] += 1
            drop_rows.extend([position[oid], first_cancel_row[oid]])
    masked = ev.assign(qty=qty.astype("int64"), price_tick=price.astype("int64"), ord_type=kind)
    masked["ord_type"] = masked.ord_type.astype(ev.ord_type.dtype)
    return masked.drop(index=drop_rows).reset_index(drop=True), stats


def factor_values(events, day, code):
    phase = compute_cancel_phase_directions_stock_day(events, day=day, code=code)
    values = {f"{side}:{column}": float(value) for side, data in phase.items()
              for column, value in data[0].items() if column not in ("date", "code")}
    depth, _ = aggregate_depth_match(project_depth_match_events(events))
    values.update({f"depth:{column}": float(value) for column, value in depth.items()})
    return values


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", action="append", required=True)
    parser.add_argument("--stocks-per-date", type=int, default=100)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("output must be new")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    with args.output.open("x", encoding="utf-8") as handle:
        for day in (validate_date(value) for value in args.date):
            codes, eligible = select_codes(day, args.stocks_per_date)
            plan = QueryPlan.create(day, tuple(codes), data_time_upper_bound=day + " 09:35:00")
            tables = {}
            for spec in plan.specs():
                parts = {}
                for stock, frame in iter_table_by_code(spec):
                    parts.setdefault(stock, []).append(frame)
                tables[spec.table] = {stock: pd.concat(chunks, ignore_index=True) for stock, chunks in parts.items()}
            for code in codes:
                frames = [tables[name].get(code, pd.DataFrame(columns=TABLE_COLUMNS[name]))
                          for name in ("order", "trade", "cancel")]
                events = build_event_stream(*frames).rename(columns={"evtype": "etype", "price_i": "price_tick"})
                record = dict(date=day, code=code, eligible_codes=eligible)
                try:
                    masked, stats = mask_to_sse_visibility(events, day)
                    record.update(stats=stats, original=factor_values(events, day, code),
                                  masked=factor_values(masked, day, code))
                except Exception as error:  # recorded per stock-day; the sample summary counts failures
                    record.update(error=f"{type(error).__name__}: {error}")
                handle.write(json.dumps(record, ensure_ascii=True, allow_nan=True) + "\n")
                handle.flush()
            print(json.dumps(dict(date=day, stocks=len(codes), elapsed=time.perf_counter() - started)), flush=True)


if __name__ == "__main__":
    main()
