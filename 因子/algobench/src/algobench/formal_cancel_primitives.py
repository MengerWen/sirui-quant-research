"""按真实撤单增量生成生命周期分数，所有分量共享同一事件数组。"""

from dataclasses import dataclass
import math

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class CancelPrimitives:
    order_count: int
    parent: np.ndarray
    quantity: np.ndarray
    remaining_before: np.ndarray
    wall_seconds: np.ndarray
    event_gap: np.ndarray
    post_fill_wall_seconds: np.ndarray
    post_fill_event_gap: np.ndarray
    post_fill_remaining: np.ndarray
    submit_quantity: np.ndarray
    observable: np.ndarray


def build_cancel_primitives(lifecycle: pd.DataFrame) -> CancelPrimitives:
    count = len(lifecycle)
    parent, events, submit_times, submit_sequences, last_times, last_sequences, last_remaining = [], [], [], [], [], [], []
    quantities = pd.to_numeric(lifecycle.submit_qty, errors="coerce").to_numpy(dtype=float)
    observed = np.isfinite(quantities) & (quantities > 0)
    columns = [name for name in ("submit_qty", "cancel_events", "trade_events", "submit_ts", "submit_seq", "cancelled_qty")
               if name in lifecycle.columns]
    rows, positions = lifecycle.loc[:, columns], range(count)
    if (count >= 128 and all(name in lifecycle for name in ("cancel_events", "trade_events", "cancelled_qty"))
            and isinstance(lifecycle.cancelled_qty.dtype, np.dtype)
            and lifecycle.cancelled_qty.dtype.kind in "biuf"):
        selected = np.fromiter((not (type(cancel) in (list, tuple) and not cancel
            and type(trade) in (list, tuple)) for cancel, trade in zip(
                lifecycle.cancel_events.to_numpy(), lifecycle.trade_events.to_numpy())), dtype=bool, count=count)
        if np.count_nonzero(selected) < count * .75:
            observed[~selected & (lifecycle.cancelled_qty.to_numpy() > 0)] = False
            positions = np.flatnonzero(selected)
            rows = rows.iloc[positions]
    for position, row in zip(positions, rows.itertuples(index=False)):
        cancels = getattr(row, "cancel_events", None)
        trades = getattr(row, "trade_events", None)
        if not isinstance(cancels, (list, tuple)) or not isinstance(trades, (list, tuple)):
            observed[position] = False
            continue
        if not cancels:
            if getattr(row, "cancelled_qty", 0) > 0:
                observed[position] = False
            continue
        last = max(trades, key=lambda e: e["seq"]) if trades else None
        for event in cancels:
            parent.append(position)
            events.append(event)
            submit_times.append(row.submit_ts)
            submit_sequences.append(row.submit_seq)
            last_times.append(last.get("ts") if last else pd.NaT)
            last_sequences.append(last.get("seq", np.nan) if last else np.nan)
            last_remaining.append(last.get("remaining_after", np.nan) if last else np.nan)
    parent = np.asarray(parent, dtype=np.int64)
    def numbers(name):
        return pd.to_numeric(pd.Series([event.get(name, np.nan) for event in events], dtype=object), errors="coerce").to_numpy(dtype=float)
    def times(values):
        return pd.to_datetime(values, errors="coerce").to_numpy(dtype="datetime64[ns]")
    cancel_times = times([e.get("ts") for e in events])
    wall = (cancel_times-times(submit_times))/np.timedelta64(1, "s")
    sequence = numbers("seq")
    gap = sequence-np.asarray(submit_sequences, dtype=float)
    post_wall = (cancel_times-times(last_times))/np.timedelta64(1, "s")
    return CancelPrimitives(count, parent, numbers("qty"), numbers("remaining_before"), wall, gap,
        post_wall, sequence-np.asarray(last_sequences, dtype=float), np.asarray(last_remaining), quantities, observed)


def score_cancel_primitives(primitives: CancelPrimitives, *, theta_wall: float, theta_events: float, p: float, kind: str) -> np.ndarray:
    if kind not in {"urgency", "fast", "fleeting", "post_fill"}:
        raise ValueError("unknown incremental cancel score")
    if any(not math.isfinite(x) or x <= 0 for x in (theta_wall, theta_events, p)):
        raise ValueError("cancel kernels require positive finite scales")
    a = primitives
    valid = np.isfinite(a.quantity) & (a.quantity >= 0) & np.isfinite(a.wall_seconds) & (a.wall_seconds >= 0) & np.isfinite(a.event_gap) & (a.event_gap > 0)
    denominator = a.submit_quantity[a.parent]
    wall, gap = a.wall_seconds, a.event_gap
    relevant = np.ones(len(a.parent), dtype=bool)
    multiplier = np.ones(len(a.parent))
    if kind == "fleeting":
        valid &= np.isfinite(a.remaining_before) & (a.remaining_before > 0) & (a.quantity <= a.remaining_before)
        multiplier = np.divide(a.quantity, a.remaining_before, out=np.zeros(len(a.parent)), where=valid)
    elif kind == "post_fill":
        relevant = np.isfinite(a.post_fill_event_gap) & (a.post_fill_event_gap > 0)
        wall, gap, denominator = a.post_fill_wall_seconds, a.post_fill_event_gap, a.post_fill_remaining
        valid &= np.isfinite(wall) & (wall >= 0) & np.isfinite(denominator) & (denominator > 0)
    valid &= np.isfinite(denominator) & (denominator > 0) & (a.quantity <= denominator)
    used = relevant & valid
    values = np.zeros(len(a.parent))
    energy = (wall[used]/theta_wall)**p
    if kind != "fast":
        energy = .5*(energy + (np.maximum(gap[used]-1., 0.)/theta_events)**p)
    values[used] = a.quantity[used]/denominator[used] * np.exp(-energy) * multiplier[used]
    result = np.bincount(a.parent, weights=values, minlength=a.order_count).astype(np.float64, copy=False)
    invalid = np.bincount(a.parent[relevant & ~valid], minlength=a.order_count) > 0
    invalid |= ~a.observable | (result > 1+1e-12)
    result[invalid] = np.nan
    return np.minimum(result, 1.)
