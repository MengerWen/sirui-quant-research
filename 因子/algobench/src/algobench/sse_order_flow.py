"""旧 sse-visible-v2 入口；正式 v5 路径使用 sse_public_adapter。

Present SSE source events as SZSE-format order, trade and cancel tables.

The old raw-bank reads SZSE company tables, where every order publishes an
entry message before its executions. SSE publishes executions first and only
a resting residual afterwards. This adapter rebuilds one entry row per
logical order from ``reconstruct_sse_orders`` and fills the attributes SSE
does not publish with the registered contract ``sse-visible-v2``:

- quantity: initial executions plus the published residual;
- price/type: the residual's resting price and L when an A exists; otherwise
  unknown. Original attributes of execution-only orders are not imputed.

Formal SSE distances use Q_equity: observed stock messages of the whole
channel, plus reconstructed entry slots and minus merged residual A slots.
Native and ClockProfile mappings are explicit descriptive controls.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
import time

from .formal_evaluation_specs import FactorWindowSpec
from .paths import ensure_reuse_paths
from .sse_reconstruction import reconstruct_sse_orders
from .sse_channel_sequence import CLOCK as RECONSTRUCTED_CLOCK, EQUITY_CLOCK, ChannelSequenceIndex

CONVENTION = "sse-visible-v2"
PRICE_SCALE = 10000


@dataclass(frozen=True)
class SZSEFormatTables:
    order: pd.DataFrame
    trade: pd.DataFrame
    cancel: pd.DataFrame
    diagnostics: dict


@dataclass(frozen=True)
class ClockProfile:
    """Monotone native-sequence to cumulative SZSE-equivalent message map."""

    start: str
    bucket_seconds: float
    native_boundaries: tuple[float, ...]
    equivalent_boundaries: tuple[float, ...]
    default: float

    def __post_init__(self):
        native, equivalent = np.asarray(self.native_boundaries), np.asarray(self.equivalent_boundaries)
        if (native.ndim != 1 or len(native) < 2 or native.shape != equivalent.shape
                or not np.isfinite(native).all() or not np.isfinite(equivalent).all()
                or np.any(np.diff(native) <= 0) or np.any(np.diff(equivalent) <= 0)
                or not np.isfinite(self.bucket_seconds) or self.bucket_seconds <= 0
                or not np.isfinite(self.default) or self.default <= 0):
            raise ValueError("clock profile needs increasing finite sequence/message boundaries and positive width/scale")

    @property
    def scales(self):
        return tuple(np.diff(self.equivalent_boundaries) / np.diff(self.native_boundaries))

    def map_sequence(self, seqs) -> np.ndarray:
        seqs = np.asarray(seqs, dtype=float)
        native, equivalent = np.asarray(self.native_boundaries), np.asarray(self.equivalent_boundaries)
        mapped = np.interp(seqs, native, equivalent)
        # Auction batches can publish out of timestamp order, and the causal
        # cutoff leaves the final boundary unobserved. A window-average slope
        # avoids assigning either tail the extreme opening/last-second rate.
        mapped = np.where(seqs < native[0], equivalent[0] + (seqs-native[0])*self.default, mapped)
        return np.where(seqs > native[-1], equivalent[-1] + (seqs-native[-1])*self.default, mapped)

def profiled_sequence(seqs: np.ndarray, ts: pd.Series, profile: ClockProfile) -> np.ndarray:
    """Map native endpoints, then retain integer uniqueness for entry slots."""
    seqs = np.asarray(seqs, dtype=np.int64)
    if len(seqs) and np.any(np.diff(seqs) <= 0):
        raise ValueError("native sequence must be strictly increasing")
    if not len(seqs):
        return seqs
    if len(ts) != len(seqs):
        raise ValueError("clock timestamps and sequences differ in length")
    # This constant origin keeps pre-open integer sequences nonnegative without
    # changing any mapped distance. Uniqueness corrections are integer slots.
    mapped = np.rint(profile.map_sequence(seqs) + profile.native_boundaries[0]*profile.default).astype(np.int64)
    steps = np.arange(len(seqs), dtype=np.int64)
    return np.maximum.accumulate(mapped-steps)+steps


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
                       clock_profile: ClockProfile | None = None,
                       clock: str | None = None,
                       channel_index: ChannelSequenceIndex | None = None) -> SZSEFormatTables:
    """Convert one SSE stock-day (pre-cutoff company tables) into SZSE-format tables.

    ``clock_profile`` replaces the constant ``clock_scale`` with a sequence map.
    The reconstructed clock reads a daily all-security channel index; kappa is
    descriptive and does not change these integer message positions.
    """
    started=time.perf_counter()
    ensure_reuse_paths()
    from snapshot.events import build_event_stream
    from snapshot.io import TABLE_COLUMNS
    from snapshot.order_semantics import SEMANTICS_KEY, SSE_ADAPTED, table_semantics

    if table_semantics(order, trade, cancel) is not None:
        raise ValueError("adapter requires native SSE tables")
    if clock not in (None, RECONSTRUCTED_CLOCK, EQUITY_CLOCK):
        raise ValueError("unsupported SSE adapter clock")
    if (clock in (RECONSTRUCTED_CLOCK, EQUITY_CLOCK)) != (channel_index is not None):
        raise ValueError("reconstructed clock requires an explicit channel index")
    if channel_index is not None and clock != channel_index.clock:
        raise ValueError("adapter and channel index clock identities differ")
    if channel_index is not None and (clock_profile is not None or clock_scale != 1.0):
        raise ValueError("reconstructed sequence cannot combine with a scaled/profile clock")

    def pre_cutoff(table):
        timestamps = pd.to_datetime(table["data_time"], errors="raise")
        if isinstance(timestamps.dtype, pd.DatetimeTZDtype):
            timestamps = timestamps.dt.tz_convert("Asia/Shanghai").dt.tz_localize(None)
        end = window_spec.evidence_end_exclusive
        cutoff = timestamps.dt.normalize() + pd.Timedelta(hours=end.hour, minutes=end.minute, seconds=end.second)
        return table.loc[timestamps.lt(cutoff)].copy()

    order, trade, cancel = (pre_cutoff(table) for table in (order, trade, cancel))

    events = build_event_stream(order, trade, cancel, price_scale=PRICE_SCALE)
    reconstruction_started=time.perf_counter()
    replay = reconstruct_sse_orders(events, window_spec=window_spec)
    reconstruction_seconds=time.perf_counter()-reconstruction_started
    mapping_started=time.perf_counter()
    frame = replay.events
    seqs = frame.seq.to_numpy(np.int64)
    births = {o.initial_trades[0][0]: o for o in replay.orders.values() if o.initial_trades}
    is_birth = np.isin(seqs, np.fromiter(births, dtype=np.int64, count=len(births)))
    if channel_index is None:
        base = (equivalent_sequence(seqs, clock_scale) if clock_profile is None
                else profiled_sequence(seqs, frame.ts, clock_profile))
        mapped = base + np.cumsum(is_birth)
    else:
        if (channel_index.day != replay.day.strftime("%Y-%m-%d")
                or channel_index.channel_no != replay.channel_no
                or channel_index.completeness["cutoff_exclusive"] != str(replay.cutoff)):
            raise ValueError("channel index date/channel/cutoff mismatch")
        if not np.isin(seqs, channel_index.observed).all():
            raise ValueError("stock input not covered by channel index")
        if not np.isin(seqs[is_birth], channel_index.births).all():
            raise ValueError("stock logical births differ from channel index")
        mapped = channel_index.map_sequence(seqs)
    new_seq = dict(zip(seqs.tolist(), mapped.tolist()))
    mapping_seconds=time.perf_counter()-mapping_started
    emission_started=time.perf_counter()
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
                price = np.nan
            qty = executed + (o.native_add_qty if o.native_add_seq is not None else 0)
            if o.original_qty is None:
                lower_bound += 1
            rows.append((new_seq[first_seq] - 1, o.submit_ts if o.submit_ts is not None else o.first_ts,
                         o.side, o.order_id, qty, price, o.native_add_seq is not None))
        else:
            rows.append((new_seq[o.native_add_seq], o.native_add_ts,
                         o.side, o.order_id, o.native_add_qty, o.resting_price, True))
    orders = pd.DataFrame(rows, columns=["seq", "data_time", "side", "order_id", "qty", "price_tick", "has_add"])
    orders['ord_type'] = pd.array(np.where(orders.has_add, 'L', None), dtype='string')
    orders = orders.assign(channel_no=channel, code=code,
                           price=orders.price_tick / PRICE_SCALE).drop(columns=["price_tick", "has_add"])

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
    clock_identity=channel_index.identity if channel_index is not None else dict(clock='descriptive-control')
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
        table.attrs['visible_contract'] = 'visible-orders-v2'
        table.attrs['sse_clock_identity'] = clock_identity
    every = np.concatenate([orders.seq.to_numpy(), trades.seq.to_numpy(), cancels.seq.to_numpy()])
    if len(np.unique(every)) != len(every):
        raise ValueError("equivalent sequence is not unique")
    diagnostics = dict(convention=CONVENTION, clock_scale=float(clock_scale),
                       unknown_original_price_orders=int(orders.price.isna().sum()),
                       unknown_original_type_orders=int(orders.ord_type.isna().sum()),
                       phase_seconds=dict(source_event_preparation=reconstruction_started-started,
                                          reconstruction=reconstruction_seconds,sequence_mapping=mapping_seconds,
                                          table_adaptation=time.perf_counter()-emission_started),
                       clock_profile=None if clock_profile is None else
                       dict(start=clock_profile.start, bucket_seconds=clock_profile.bucket_seconds,
                            buckets=len(clock_profile.scales), default=clock_profile.default),
                       source_rows=int(len(frame)),
                       logical_orders=len(replay.orders), execution_born=len(births),
                       merged_residuals=len(merged_residuals), quantity_lower_bound=lower_bound)
    if channel_index is not None:
        if not np.isin(list(merged_residuals), channel_index.residuals).all():
            raise ValueError("stock residuals differ from channel index")
        diagnostics.update(clock=channel_index.clock, kappa_enabled=False,
                           channel_index_identity=clock_identity)
    outputs = [table[[c for c in TABLE_COLUMNS[name] if c != "received_time"]].reset_index(drop=True)
               for name, table in (("order", orders), ("trade", trades), ("cancel", cancels))]
    return SZSEFormatTables(*outputs, diagnostics)
