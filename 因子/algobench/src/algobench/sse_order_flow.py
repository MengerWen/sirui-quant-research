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
scaled by ``clock_scale`` (or, with a ``ClockProfile``, each gap scaled by the
SZSE/SSE channel-rate ratio of its time bucket), plus one slot before the first
execution of each own order whose entry SSE did not publish. A single daily
scale is not enough: SSE channel rates fall far below SZSE in the opening
seconds. Residual A rows are merged into their entry rows; their native slots
stay unused.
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


@dataclass(frozen=True)
class ClockProfile:
    """Time-bucketed clock scales: SZSE over SSE channel message rate per bucket.

    ``scales[i]`` applies to messages in ``[start + i*bucket_seconds, start + (i+1)*bucket_seconds)``
    of the exchange date; ``default`` applies outside the buckets.
    """

    start: str
    bucket_seconds: float
    scales: tuple[float, ...]
    default: float

    def __post_init__(self):
        values = (*self.scales, self.default)
        if not self.scales or not np.isfinite(self.bucket_seconds) or self.bucket_seconds <= 0 or not all(np.isfinite(v) and v > 0 for v in values):
            raise ValueError("clock profile needs positive finite scales and bucket width")

    def scale_at(self, ts: pd.Series) -> np.ndarray:
        ts = pd.to_datetime(ts)
        offset = (ts - (ts.dt.normalize() + pd.Timedelta(self.start))).dt.total_seconds().to_numpy()
        bucket = np.floor(offset / self.bucket_seconds).astype(np.int64)
        inside = (bucket >= 0) & (bucket < len(self.scales))
        scales = np.asarray(self.scales, dtype=float)
        return np.where(inside, scales[np.clip(bucket, 0, len(scales) - 1)], self.default)


def profiled_sequence(seqs: np.ndarray, ts: pd.Series, profile: ClockProfile) -> np.ndarray:
    """Scale each gap between consecutive native messages by the bucket scale of the later message."""
    seqs = np.asarray(seqs, dtype=np.int64)
    if len(seqs) and np.any(np.diff(seqs) <= 0):
        raise ValueError("native sequence must be strictly increasing")
    if not len(seqs):
        return seqs
    scale = profile.scale_at(pd.Series(ts).reset_index(drop=True))
    gaps = np.maximum(1, np.round(np.diff(seqs) * scale[1:])).astype(np.int64)
    first = int(np.floor(seqs[0] * profile.default))
    return np.concatenate([[first], first + np.cumsum(gaps)])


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
                       window_spec: FactorWindowSpec, clock_scale: float = 1.0,
                       clock_profile: ClockProfile | None = None) -> SZSEFormatTables:
    """Convert one SSE stock-day (pre-cutoff company tables) into SZSE-format tables.

    ``clock_profile`` replaces the constant ``clock_scale`` with time-bucketed scales.
    """
    ensure_reuse_paths()
    from snapshot.events import build_event_stream
    from snapshot.io import TABLE_COLUMNS
    from snapshot.order_semantics import SEMANTICS_KEY, SSE_ADAPTED, table_semantics

    if table_semantics(order, trade, cancel) is not None:
        raise ValueError("adapter requires native SSE tables")

    def pre_cutoff(table):
        timestamps = pd.to_datetime(table["data_time"], errors="raise")
        if isinstance(timestamps.dtype, pd.DatetimeTZDtype):
            timestamps = timestamps.dt.tz_convert("Asia/Shanghai").dt.tz_localize(None)
        end = window_spec.evidence_end_exclusive
        cutoff = timestamps.dt.normalize() + pd.Timedelta(hours=end.hour, minutes=end.minute, seconds=end.second)
        return table.loc[timestamps.lt(cutoff)].copy()

    order, trade, cancel = (pre_cutoff(table) for table in (order, trade, cancel))

    events = build_event_stream(order, trade, cancel, price_scale=PRICE_SCALE)
    replay = reconstruct_sse_orders(events, window_spec=window_spec)
    frame = replay.events
    seqs = frame.seq.to_numpy(np.int64)
    births = {o.initial_trades[0][0]: o for o in replay.orders.values() if o.initial_trades}
    is_birth = np.isin(seqs, np.fromiter(births, dtype=np.int64, count=len(births)))
    base = (equivalent_sequence(seqs, clock_scale) if clock_profile is None
            else profiled_sequence(seqs, frame.ts, clock_profile))
    mapped = base + np.cumsum(is_birth)
    new_seq = dict(zip(seqs.tolist(), mapped.tolist()))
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
                         o.side, o.order_id, qty, price))
        else:
            rows.append((new_seq[o.native_add_seq], o.native_add_ts,
                         o.side, o.order_id, o.native_add_qty, o.resting_price))
    orders = pd.DataFrame(rows, columns=["seq", "data_time", "side", "order_id", "qty", "price_tick"])
    orders = orders.assign(channel_no=channel, code=code, ord_type="L",
                           price=orders.price_tick / PRICE_SCALE).drop(columns="price_tick")

    def native(kind, columns):
        part = frame.loc[frame.etype.eq(kind)]
        out = pd.DataFrame(dict(seq=part.seq.map(new_seq).to_numpy(np.int64), channel_no=channel, code=code,
                                qty=part.qty.to_numpy(np.int64), data_time=part.ts.to_numpy(),
                                side=part.side.to_numpy()))
        for column in columns:
            out[column] = (part.price_tick.to_numpy() / PRICE_SCALE if column == "price"
                           else part[column].to_numpy(np.int64))
        return out

    trades = native("trade", ["price", "bid_id", "ask_id"])
    cancels = native("cancel", ["order_id"])
    order_columns = ["seq", "channel_no", "code", "qty", "price", "data_time", "side",
                     "order_id", "ord_type"]
    orders = orders[order_columns].sort_values("seq", kind="stable").reset_index(drop=True)
    # Keep the gateway schema unchanged; the explicit marker lives in metadata.
    for table in (orders, trades, cancels):
        for name in ("seq", "channel_no", "qty", "order_id", "bid_id", "ask_id"):
            if name in table:
                table[name] = table[name].astype("int64")
        for name in ("code", "side", "ord_type"):
            if name in table:
                table[name] = table[name].astype("string")
        if "price" in table:
            table["price"] = table["price"].astype("float64")
        table["data_time"] = pd.to_datetime(table["data_time"])
        table.attrs[SEMANTICS_KEY] = SSE_ADAPTED
    every = np.concatenate([orders.seq.to_numpy(), trades.seq.to_numpy(), cancels.seq.to_numpy()])
    if len(np.unique(every)) != len(every):
        raise ValueError("equivalent sequence is not unique")
    diagnostics = dict(convention=CONVENTION, clock_scale=float(clock_scale),
                       clock_profile=None if clock_profile is None else
                       dict(start=clock_profile.start, bucket_seconds=clock_profile.bucket_seconds,
                            buckets=len(clock_profile.scales), default=clock_profile.default),
                       source_rows=int(len(frame)),
                       logical_orders=len(replay.orders), execution_born=len(births),
                       merged_residuals=len(merged_residuals), quantity_lower_bound=lower_bound)
    outputs = [table[[c for c in TABLE_COLUMNS[name] if c != "received_time"]].reset_index(drop=True)
               for name, table in (("order", orders), ("trade", trades), ("cancel", cancels))]
    return SZSEFormatTables(*outputs, diagnostics)
