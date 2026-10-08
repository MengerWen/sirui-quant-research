"""Present SSE source events as SZSE-format order, trade and cancel tables.

The old raw-bank reads SZSE company tables, where every order publishes an
entry message before its executions. SSE publishes executions first and only
a resting residual afterwards. This adapter rebuilds one entry row per
logical order from ``reconstruct_sse_orders`` and fills the attributes SSE
does not publish with the registered convention ``sse-visible-v1``:

- quantity: the identified original quantity; otherwise executions plus the
  published residual (an unpublished IOC remainder is treated as absent);
- price: the residual's resting price when it rests; otherwise the least
  favourable execution price;
- type: ``L``, because SSE publishes only resting residuals.

Message distances use an SZSE-equivalent clock: the native channel sequence
scaled by ``clock_scale``, plus one slot before the first execution of each
own order whose entry SSE did not publish. Residual A rows are merged into
their entry rows; their native slots stay unused.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .formal_evaluation_specs import FactorWindowSpec
from .paths import ensure_reuse_paths
from .sse_reconstruction import reconstruct_sse_orders

CONVENTION = "sse-visible-v1"
PRICE_SCALE = 10000


@dataclass(frozen=True)
class SZSEFormatTables:
    order: pd.DataFrame
    trade: pd.DataFrame
    cancel: pd.DataFrame
    diagnostics: dict


def equivalent_sequence(seqs: np.ndarray, scale: float) -> np.ndarray:
    """Scale strictly increasing native sequence numbers, keeping them strictly increasing."""
    if not np.isfinite(scale) or scale <= 0:
        raise ValueError("clock scale must be positive and finite")
    seqs = np.asarray(seqs, dtype=np.int64)
    if len(seqs) and np.any(np.diff(seqs) <= 0):
        raise ValueError("native sequence must be strictly increasing")
    steps = np.arange(len(seqs), dtype=np.int64)
    # mapped - position must be non-decreasing for a strictly increasing result.
    return np.maximum.accumulate(np.floor(seqs * scale).astype(np.int64) - steps) + steps


def sse_to_szse_tables(order: pd.DataFrame, trade: pd.DataFrame, cancel: pd.DataFrame, *,
                       window_spec: FactorWindowSpec, clock_scale: float = 1.0) -> SZSEFormatTables:
    """Convert one SSE stock-day (pre-cutoff company tables) into SZSE-format tables."""
    ensure_reuse_paths()
    from snapshot.events import build_event_stream

    events = build_event_stream(order, trade, cancel, price_scale=PRICE_SCALE)
    replay = reconstruct_sse_orders(events, window_spec=window_spec)
    frame = replay.events
    seqs = frame.seq.to_numpy(np.int64)
    births = {o.initial_trades[0][0]: o for o in replay.orders.values() if o.initial_trades}
    is_birth = np.isin(seqs, np.fromiter(births, dtype=np.int64, count=len(births)))
    mapped = equivalent_sequence(seqs, clock_scale) + np.cumsum(is_birth)
    new_seq = dict(zip(seqs.tolist(), mapped.tolist()))
    received = frame.received_ts if "received_ts" in frame else frame.ts
    received_at = dict(zip(seqs.tolist(), received.tolist()))
    code, channel = replay.code, replay.channel_no

    rows, merged_residuals, lower_bound = [], set(), 0
    for o in replay.orders.values():
        if o.initial_trades:
            first_seq = o.initial_trades[0][0]
            executed = sum(t[2] for t in o.initial_trades)
            if o.native_add_seq is not None:
                merged_residuals.add(o.native_add_seq)
                price = o.resting_price
            else:
                prices = [t[3] for t in o.initial_trades]
                price = max(prices) if o.side == "B" else min(prices)
            qty = o.original_qty
            if qty is None:
                qty = executed + (o.native_add_qty if o.native_add_seq is not None else 0)
                lower_bound += 1
            rows.append((new_seq[first_seq] - 1, o.submit_ts if o.submit_ts is not None else o.first_ts,
                         received_at[first_seq], o.side, o.order_id, qty, price))
        else:
            rows.append((new_seq[o.native_add_seq], o.native_add_ts, received_at[o.native_add_seq],
                         o.side, o.order_id, o.native_add_qty, o.resting_price))
    orders = pd.DataFrame(rows, columns=["seq", "data_time", "received_time", "side", "order_id", "qty", "price_tick"])
    orders = orders.assign(channel_no=channel, code=code, ord_type="L",
                           price=orders.price_tick / PRICE_SCALE).drop(columns="price_tick")

    def native(kind, columns):
        part = frame.loc[frame.etype.eq(kind)]
        out = pd.DataFrame(dict(seq=part.seq.map(new_seq).to_numpy(np.int64), channel_no=channel, code=code,
                                qty=part.qty.to_numpy(np.int64), data_time=part.ts.to_numpy(),
                                received_time=part.seq.map(received_at).to_numpy(),
                                side=part.side.to_numpy()))
        for column in columns:
            out[column] = (part.price_tick.to_numpy() / PRICE_SCALE if column == "price"
                           else part[column].to_numpy(np.int64))
        return out

    trades = native("trade", ["price", "bid_id", "ask_id"])
    cancels = native("cancel", ["order_id"])
    order_columns = ["seq", "channel_no", "code", "qty", "price", "data_time", "received_time", "side",
                     "order_id", "ord_type"]
    orders = orders[order_columns].sort_values("seq", kind="stable").reset_index(drop=True)
    every = np.concatenate([orders.seq.to_numpy(), trades.seq.to_numpy(), cancels.seq.to_numpy()])
    if len(np.unique(every)) != len(every):
        raise ValueError("equivalent sequence is not unique")
    diagnostics = dict(convention=CONVENTION, clock_scale=float(clock_scale), source_rows=int(len(frame)),
                       logical_orders=len(replay.orders), execution_born=len(births),
                       merged_residuals=len(merged_residuals), quantity_lower_bound=lower_bound)
    return SZSEFormatTables(orders, trades.reset_index(drop=True), cancels.reset_index(drop=True), diagnostics)
