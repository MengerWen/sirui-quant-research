"""p03定标与评分共享的先行冲击、耗尽及订单恢复原语。"""

from __future__ import annotations

from dataclasses import dataclass
import math

import numpy as np
import pandas as pd
from numba import njit

from .formal_open5m_observation import causal_quote_rows
from .formal_datetime import to_datetime


RECOVERY_SCHEMA = "open5m_discounted_shock_recovery_v1"
LIQUIDITY_SHOCK_COMPONENTS = (
    "queue_dilution_strength", "aggressive_trade_pressure_strength",
    "own_bbo_retreat_strength", "spread_widening_strength",
)


def _visible_submitted_depth(orders, sides):
    """Batch equal-width Top-5 books while preserving missing-book masks."""
    visible = np.full(len(orders), np.nan)
    market = orders.ord_type.astype(str).str.upper().eq("M").to_numpy()
    visible[market & (sides >= 0)] = 0.
    qty = pd.to_numeric(orders.qty, errors="coerce").to_numpy(dtype=float)
    price = pd.to_numeric(orders.get("amount_reference_price_tick_pre", orders.price_tick), errors="coerce").to_numpy(dtype=float)
    for side, column in ((0, "bid_prices_topn_pre"), (1, "ask_prices_topn_pre")):
        prefix = "bid" if side == 0 else "ask"
        count, boundary = f"{prefix}_topn_count_pre", f"{prefix}_topn_boundary_pre"
        if count in orders and boundary in orders:
            widths = orders[count].to_numpy(dtype=np.int64)
            edge = orders[boundary].to_numpy(dtype=float)
            valid = ((sides == side) & ~market & np.isfinite(qty) & (qty >= 0)
                & np.isfinite(price) & (price > 0) & (widths > 0) & np.isfinite(edge))
            inside = (widths < 5) | (price >= edge if side == 0 else price <= edge)
            visible[valid] = np.where(inside[valid], qty[valid], 0.)
            continue
        if column not in orders:
            continue
        books = orders[column].to_numpy()
        widths = np.fromiter((len(book) if isinstance(book, (list, tuple, np.ndarray)) else -1 for book in books), dtype=np.int64, count=len(books))
        valid = (sides == side) & ~market & np.isfinite(qty) & (qty >= 0) & np.isfinite(price) & (price > 0)
        for width in np.unique(widths[valid & (widths > 0)]):
            selected = np.flatnonzero(valid & (widths == width))
            levels = np.stack(books[selected]).astype(float)
            finite = np.isfinite(levels).all(axis=1)
            inside = np.ones(len(selected), dtype=bool) if width < 5 else (price[selected] >= levels.min(axis=1) if side == 0 else price[selected] <= levels.max(axis=1))
            visible[selected[finite]] = np.where(inside[finite], qty[selected[finite]], 0.)
    return visible


@dataclass(frozen=True)
class RecoveryPrimitives:
    order_ids: np.ndarray
    shock_event_positions: np.ndarray
    shock_strength: np.ndarray
    depletion: np.ndarray
    added_depth: np.ndarray
    observed: np.ndarray
    right_censored: np.ndarray


@njit(cache=True, nogil=True)
def _recovery_kernel(times, seq, strengths, depths, order_positions, sides, visible_qty, lookback_ns, theta_wall, theta_events):
    count = len(times)
    n_orders = len(order_positions)
    winners = np.full(n_orders, -1, dtype=np.int64)
    depletion = np.zeros(n_orders)
    added = np.zeros(n_orders)
    observed = np.zeros(n_orders, dtype=np.bool_)
    size = 1
    while size < count:
        size *= 2
    tree = np.full((2, 2 * size), np.inf)
    missing = np.zeros((2, count + 1), dtype=np.int64)
    priorities = np.full((2, count), -np.inf)
    for side in range(2):
        for pos in range(count):
            good = math.isfinite(depths[side, pos]) and depths[side, pos] >= 0
            missing[side, pos + 1] = missing[side, pos] + int(not good)
            if good:
                tree[side, size + pos] = depths[side, pos]
            strength = strengths[side, pos]
            if math.isfinite(strength) and strength > 0:
                priorities[side, pos] = math.log(strength) + .5 * ((times[pos] - times[0]) / 1e9 / theta_wall + (seq[pos] - seq[0]) / theta_events)
        for pos in range(size - 1, 0, -1):
            tree[side, pos] = min(tree[side, pos * 2], tree[side, pos * 2 + 1])
    queues = np.empty((2, count), dtype=np.int64)
    heads, tails = np.zeros(2, dtype=np.int64), np.zeros(2, dtype=np.int64)
    available = 0
    for query in range(n_orders):
        pos = order_positions[query]
        while available < pos and times[available] < times[pos] and seq[available] < seq[pos]:
            for side in range(2):
                priority = priorities[side, available]
                if math.isfinite(priority):
                    # 后到达候选在相同强度时具有更短lag、更大seq。
                    while tails[side] > heads[side] and priorities[side, queues[side, tails[side] - 1]] <= priority:
                        tails[side] -= 1
                    queues[side, tails[side]] = available
                    tails[side] += 1
            available += 1
        for side in range(2):
            while heads[side] < tails[side] and times[queues[side, heads[side]]] < times[pos] - lookback_ns:
                heads[side] += 1
        side = sides[query]
        if side < 0 or not math.isfinite(visible_qty[query]) or pos + 1 >= count:
            continue
        if missing[side, pos + 2] - missing[side, pos] != 0:
            continue
        if heads[side] == tails[side]:
            observed[query] = True
            continue
        shock = queues[side, heads[side]]
        winners[query] = shock
        if missing[side, pos + 2] - missing[side, shock] != 0:
            continue
        left, right = shock + 1 + size, pos + 1 + size
        minimum = np.inf
        while left < right:
            if left & 1:
                minimum = min(minimum, tree[side, left])
                left += 1
            if right & 1:
                right -= 1
                minimum = min(minimum, tree[side, right])
            left //= 2
            right //= 2
        depletion[query] = max(depths[side, shock] - minimum, 0.)
        added[query] = min(visible_qty[query], max(depths[side, pos + 1] - depths[side, pos], 0.))
        observed[query] = True
    return winners, depletion, added, observed


def _reference(times, seq, strengths, depths, positions, sides, visible, lookback, theta_wall, theta_events):
    winners, depletion, added, observed = np.full(len(positions), -1, dtype=np.int64), np.zeros(len(positions)), np.zeros(len(positions)), np.zeros(len(positions), dtype=bool)
    for query, pos in enumerate(positions):
        side = sides[query]
        if side < 0 or pos + 1 >= len(times) or not np.isfinite(visible[query]):
            continue
        if not np.isfinite(depths[side, pos:pos + 2]).all() or np.any(depths[side, pos:pos + 2] < 0):
            continue
        candidates = [e for e in range(pos) if times[e] < times[pos] and seq[e] < seq[pos] and times[pos] - times[e] <= lookback and np.isfinite(strengths[side, e]) and strengths[side, e] > 0]
        if not candidates:
            observed[query] = True
            continue
        def rank(e):
            return (math.log(strengths[side, e]) + .5 * ((times[e] - times[0]) / 1e9 / theta_wall + (seq[e] - seq[0]) / theta_events), times[e], seq[e], -e)
        shock = max(candidates, key=rank)
        winners[query] = shock
        interval = depths[side, shock:pos + 2]
        if not np.isfinite(interval).all() or np.any(interval < 0):
            continue
        depletion[query] = max(depths[side, shock] - np.min(depths[side, shock + 1:pos + 1]), 0.)
        added[query] = min(visible[query], max(depths[side, pos + 1] - depths[side, pos], 0.))
        observed[query] = True
    return winners, depletion, added, observed


def _recovery_event_inputs(frame: pd.DataFrame) -> pd.DataFrame:
    columns = ["event_pos", "seq", "ts", "event_leg", "action_side", "action_order_id",
        "ord_type", "price_tick", "qty", "amount_reference_price_tick_pre",
        "bid_depth_topn_pre", "ask_depth_topn_pre"]
    for side in ("bid", "ask"):
        boundary = (f"{side}_topn_count_pre", f"{side}_topn_boundary_pre")
        columns.extend(boundary if all(name in frame for name in boundary)
            else (f"{side}_prices_topn_pre",))
    source = pd.DataFrame(frame, copy=False)
    return source.loc[:, [name for name in columns if name in source]]


def build_recovery_primitives(event_prestate: pd.DataFrame, market_impacts: pd.DataFrame, *, theta_wall: float = 1.9476383052001007, theta_events: float = 24785.500802472394, max_latency_seconds: float = 3.11, reference: bool = False) -> RecoveryPrimitives:
    if not all(np.isfinite(v) and v > 0 for v in (theta_wall, theta_events, max_latency_seconds)):
        raise ValueError("recovery kernel scales and lookback must be positive")
    events = causal_quote_rows(_recovery_event_inputs(event_prestate))
    if events.empty:
        empty = np.empty(0)
        return RecoveryPrimitives(empty.astype(np.int64), empty.astype(np.int64), empty, empty, empty, empty.astype(bool), empty.astype(bool))
    timestamps = to_datetime(events.ts, errors="raise")
    day = timestamps.dt.normalize()
    if day.nunique() != 1:
        raise ValueError("recovery requires one trading date")
    in_window = (timestamps >= day + pd.Timedelta(hours=9, minutes=30)) & (timestamps < day + pd.Timedelta(hours=9, minutes=35))
    events = events.loc[in_window].reset_index(drop=True)
    if events.empty:
        return build_recovery_primitives(events, market_impacts)
    times = to_datetime(events.ts).to_numpy(dtype="datetime64[ns]").astype(np.int64)
    seq = pd.to_numeric(events.seq, errors="raise").to_numpy(dtype=np.int64)
    if np.any(np.diff(times) < 0) or np.any(np.diff(seq) < 0):
        raise ValueError("recovery requires causal event order")
    event_ids = pd.to_numeric(events.event_pos, errors="raise").to_numpy(dtype=np.int64)
    index = pd.Index(event_ids)
    strengths = np.zeros((2, len(events)))
    has_strength = "liquidity_shock_strength" in market_impacts or set(LIQUIDITY_SHOCK_COMPONENTS).issubset(market_impacts.columns)
    flow_known = not market_impacts.empty and has_strength and {"shock_event_pos", "response_side"}.issubset(market_impacts.columns)
    if flow_known:
        if "liquidity_shock_strength" in market_impacts:
            raw = pd.to_numeric(market_impacts.liquidity_shock_strength, errors="coerce").to_numpy(dtype=float)
        else:
            raw = market_impacts.loc[:, LIQUIDITY_SHOCK_COMPONENTS].apply(pd.to_numeric, errors="coerce").to_numpy(dtype=float).max(axis=1)
        impact_positions = index.get_indexer(market_impacts.shock_event_pos)
        impact_sides = market_impacts.response_side.astype(str).map({"B": 0, "S": 1}).fillna(-1).to_numpy(dtype=np.int64)
        good = (impact_positions >= 0) & (impact_sides >= 0)
        flow_known = bool(np.isfinite(raw[good]).all())
        good &= np.isfinite(raw)
        np.maximum.at(strengths, (impact_sides[good], impact_positions[good]), raw[good])
    positions = np.flatnonzero(events.event_leg.astype(str).eq("order").to_numpy())
    orders = events.iloc[positions]
    sides = orders.action_side.astype(str).map({"B": 0, "S": 1}).fillna(-1).to_numpy(dtype=np.int64)
    visible = _visible_submitted_depth(orders, sides)
    depths = np.stack([pd.to_numeric(events[name], errors="coerce").to_numpy(dtype=float, na_value=np.nan) for name in ("bid_depth_topn_pre", "ask_depth_topn_pre")])
    kernel = _reference if reference else _recovery_kernel
    winners, depletion, added, observed = kernel(times, seq, strengths, depths, positions, sides, visible, int(max_latency_seconds * 1e9), theta_wall, theta_events)
    observed &= flow_known
    weighted = np.zeros(len(positions))
    chosen = winners >= 0
    selected = winners[chosen]
    weighted[chosen] = strengths[sides[chosen], selected] * np.exp(-.5 * ((times[positions[chosen]] - times[selected]) / 1e9 / theta_wall + (seq[positions[chosen]] - seq[selected]) / theta_events))
    shock_ids = np.full(len(positions), -1, dtype=np.int64)
    shock_ids[chosen] = event_ids[selected]
    return RecoveryPrimitives(pd.to_numeric(orders.action_order_id, errors="raise").to_numpy(dtype=np.int64), shock_ids, weighted, depletion, added, observed, positions + 1 >= len(events))
