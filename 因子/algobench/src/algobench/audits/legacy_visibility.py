"""Reduce one SZSE stock-day of company tables to SSE-visible information.

Orders that execute on entry keep executions plus any published residual as
their quantity. Without a resting residual the order becomes type L at its
least favourable execution price. A market-order remainder cancelled with the
last execution is unpublished on SSE: its cancel is removed and the order
quantity becomes the executed quantity. A market order cancelled without any
execution is removed entirely. Trades and all other rows are unchanged.
"""
from __future__ import annotations

import json
import os

import numpy as np
import pandas as pd


def _text(series):
    return series.map(lambda v: v.decode("ascii", "ignore") if isinstance(v, (bytes, bytearray)) else str(v))


def _like(series, value):
    sample = series.dropna().head(1)
    return value.encode("ascii") if not sample.empty and isinstance(sample.iloc[0], (bytes, bytearray)) else value


def mask_tables(order, trade, cancel):
    order, trade, cancel = order.copy(), trade.copy(), cancel.copy()
    stats = dict(orders=len(order), aggressive=0, execution_only=0, execution_only_attribute_changed=0,
                 hidden_remainder=0, unpublished_zero_fill=0, type_changed=0)
    if order.empty or trade.empty:
        return order, trade, cancel, stats
    if order.order_id.duplicated().any():
        raise ValueError("duplicate SZSE order id")
    kinds = _text(order.ord_type).str.upper()
    sides = _text(order.side).str.upper()
    o_ts = pd.to_datetime(order.data_time)
    seq = pd.Series(order.seq.to_numpy(np.int64), index=order.order_id.to_numpy(np.int64))
    t_ts = pd.to_datetime(trade.data_time)
    day = t_ts.dt.normalize().iloc[0]
    bid_seq = seq.reindex(trade.bid_id.to_numpy(np.int64)).to_numpy(float)
    ask_seq = seq.reindex(trade.ask_id.to_numpy(np.int64)).to_numpy(float)
    continuous = ((t_ts >= day + pd.Timedelta(hours=9, minutes=30)) &
                  (t_ts < day + pd.Timedelta(hours=14, minutes=57))).to_numpy() & ~np.isnan(bid_seq) & ~np.isnan(ask_seq)
    executions = pd.DataFrame(dict(
        aggressor=np.where(bid_seq > ask_seq, trade.bid_id, trade.ask_id)[continuous],
        qty=trade.qty.to_numpy(np.int64)[continuous], price=trade.price.to_numpy(float)[continuous],
        ts=t_ts.to_numpy()[continuous]))
    initial = executions.groupby("aggressor").agg(executed=("qty", "sum"), high=("price", "max"),
                                                  low=("price", "min"), last_ts=("ts", "max"))
    c_ts = pd.to_datetime(cancel.data_time)
    first_cancel = (cancel.assign(_ts=c_ts.to_numpy(), _row=cancel.index)
                    .sort_values("seq", kind="mergesort").drop_duplicates("order_id")
                    .set_index("order_id"))
    row_of = pd.Series(order.index, index=order.order_id.to_numpy(np.int64))
    limit_text = _like(order.ord_type, "L")
    drop_orders, drop_cancels = [], []
    stats["aggressive"] = len(initial)
    for oid, run in initial.iterrows():
        i = row_of[oid]
        kind, qty = kinds[i], int(order.at[i, "qty"])
        remainder = qty - int(run.executed)
        convention = float(run.high if sides[i] == "B" else run.low)
        hidden = (remainder > 0 and kind == "M" and oid in first_cancel.index
                  and first_cancel.at[oid, "_ts"] == run.last_ts
                  and int(first_cancel.at[oid, "qty"]) == remainder)
        if hidden:
            stats["hidden_remainder"] += 1
            drop_cancels.append(first_cancel.at[oid, "_row"])
            order.at[i, "qty"] = int(run.executed)
        if remainder == 0 or hidden:
            stats["execution_only"] += 1
            stats["execution_only_attribute_changed"] += int(kind != "L" or float(order.at[i, "price"]) != convention)
        if remainder == 0 or hidden or kind == "M":
            stats["type_changed"] += int(kind != "L")
            order.at[i, "ord_type"] = limit_text
            order.at[i, "price"] = convention
    for i in order.index[(kinds == "M").to_numpy() & ~order.order_id.isin(initial.index).to_numpy()]:
        oid = int(order.at[i, "order_id"])
        if oid in first_cancel.index and first_cancel.at[oid, "_ts"] == o_ts[i] \
                and int(first_cancel.at[oid, "qty"]) == int(order.at[i, "qty"]):
            stats["unpublished_zero_fill"] += 1
            drop_orders.append(i)
            drop_cancels.append(first_cancel.at[oid, "_row"])
    return (order.drop(index=drop_orders), trade, cancel.drop(index=drop_cancels), stats)


def compress_channel_sequence(order, trade, cancel, scale):
    """Slow the channel message clock by `scale` while keeping every row unique and ordered.

    Factor event distances are channel sequence gaps. A slower SSE channel is
    emulated by scaling gaps; adjacent rows keep a gap of at least one.
    """
    if not 0 < scale < 1:
        raise ValueError("sequence scale must be in (0, 1)")
    seqs = np.unique(np.concatenate([frame.seq.to_numpy(np.int64) for frame in (order, trade, cancel)]))
    steps = np.arange(len(seqs), dtype=np.int64)
    # Strictly increasing after scaling: mapped - position must be non-decreasing.
    mapped = np.maximum.accumulate(np.floor(seqs * scale).astype(np.int64) - steps) + steps
    lookup = pd.Series(mapped, index=seqs)
    return tuple(frame.assign(seq=lookup.reindex(frame.seq.to_numpy(np.int64)).to_numpy().astype(frame.seq.dtype))
                 for frame in (order, trade, cancel))


def mask_from_environment(order, trade, cancel, *, date, code):
    """Apply the reduction only when SIRUI_SSE_VISIBILITY_MASK=1; record counts per stock-day.

    SIRUI_SSE_SEQ_SCALE additionally slows the channel message clock.
    """
    if os.environ.get("SIRUI_SSE_VISIBILITY_MASK") != "1":
        return order, trade, cancel
    order, trade, cancel, stats = mask_tables(order, trade, cancel)
    scale = os.environ.get("SIRUI_SSE_SEQ_SCALE")
    if scale:
        order, trade, cancel = compress_channel_sequence(order, trade, cancel, float(scale))
        stats["seq_scale"] = float(scale)
    path = os.environ.get("SIRUI_SSE_VISIBILITY_MASK_LOG")
    if path:
        line = json.dumps(dict(date=str(date), code=str(code), **stats)) + "\n"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o664)
        try:
            os.write(fd, line.encode("ascii"))
        finally:
            os.close(fd)
    return order, trade, cancel
