"""Actual-only V3 ratio-line precheck: does order size sit on q = floor(alpha R / 100) * 100?

The contrast is built from real data only. The same order is compared against the
reference quantity R read from the live pre-order book, from fixed past lags, and
from a 3-second wall-clock grid at several phases. A sizing rule that reads R moves
hits toward its own information time; quantity habits and lot rounding do not care
which R is used. No permutation, shifting or synthetic orders are generated.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

REFERENCES = ("opp_l1", "own_l1", "opp_c5", "own_c5")
LAG_OFFSETS_MS = (0, -100, -500, -1000, -3000, -10000)
SNAPSHOT_PERIOD_MS = 3000
SNAPSHOT_PHASES_MS = (0, 500, 1000, 1500, 2000, 2500)
TIME_VARIANTS = tuple(f"lag_{abs(value)}ms" for value in LAG_OFFSETS_MS) + tuple(
    f"grid3s_phase_{value}ms" for value in SNAPSHOT_PHASES_MS
)
# Ratio histograms, the quantity inventory and stock rows keep the live book and the
# one-second-old book; every time variant is kept in the market hit table.
DETAIL_TIME_INDEX = (0, 3)
ORDER_CLASSES = ("aggr_at_opp", "aggr_through", "passive_at_own", "passive_other", "no_quote")
STOCK_CLASSES = ("aggressive", "passive_at_own", "passive_other")
_STOCK_CLASS_OF = np.array([0, 0, 1, 2, -1], dtype=np.int64)
HIT_QTY_CLASSES = ("round500", "lot_other")
HIST_QTY_CLASSES = ("k1000", "k500", "lot100", "odd")
RESOLUTION_BINS = ("r_ge_10000", "r_2000_9999", "r_100_1999")
ALPHAS = (
    (1, 20), (1, 10), (3, 20), (1, 5), (1, 4), (3, 10), (1, 3), (2, 5),
    (1, 2), (3, 5), (2, 3), (7, 10), (3, 4), (4, 5), (9, 10), (1, 1),
)
NEIGHBORS = (-1, 0, 1)
LOT = 100
MIN_TARGET = 2 * LOT
RATIO_BIN_SCALE = 2000
RATIO_BINS = 2500
LOG_BIN_START = 2.0
LOG_BIN_WIDTH = 0.1
LOG_BINS = 60

_T = len(TIME_VARIANTS)
_R = len(REFERENCES)
_A = len(ALPHAS)
_C = len(ORDER_CLASSES)
_SC = len(STOCK_CLASSES)
_QH = len(HIT_QTY_CLASSES)
_QR = len(HIST_QTY_CLASSES)
_S = len(RESOLUTION_BINS)
_J = len(NEIGHBORS)
_D = len(DETAIL_TIME_INDEX)
HIT_SHAPE = (_T, _R, _A, _C, _QH, _S, _J)
ELIGIBLE_SHAPE = (_T, _R, _A, _C, _QH, _S)
RATIO_SHAPE = (_D, _R, _C, _QR, _S, RATIO_BINS + 1)
JOINT_SHAPE = (_R, _C, _QH, LOG_BINS, LOG_BINS)
STOCK_HIT_SHAPE = (_D, _R, _A, _SC, _QH, _J)
STOCK_ELIGIBLE_SHAPE = (_D, _R, _A, _SC, _QH)
_NUM = np.array([value[0] for value in ALPHAS], dtype=np.int64)[:, None]
_DEN = np.array([value[1] for value in ALPHAS], dtype=np.int64)[:, None] * LOT


def alpha_labels() -> tuple[str, ...]:
    return tuple(f"{num}/{den}" for num, den in ALPHAS)


def axes_contract() -> dict[str, object]:
    """Axis labels written beside every dense array."""

    return {
        "schema_version": "v3-ratio-line-precheck-v1",
        "references": list(REFERENCES),
        "time_variants": list(TIME_VARIANTS),
        "detail_time_variants": [TIME_VARIANTS[index] for index in DETAIL_TIME_INDEX],
        "order_classes": list(ORDER_CLASSES),
        "stock_classes": list(STOCK_CLASSES),
        "hit_qty_classes": list(HIT_QTY_CLASSES),
        "hist_qty_classes": list(HIST_QTY_CLASSES),
        "resolution_bins": list(RESOLUTION_BINS),
        "alphas": alpha_labels(),
        "neighbors_lots": list(NEIGHBORS),
        "lot": LOT,
        "min_target_shares": MIN_TARGET,
        "rounding_rule": "target = floor(alpha * R / 100) * 100; hit when q == target + j * 100",
        "ratio_bin_width": 1 / RATIO_BIN_SCALE,
        "ratio_overflow_bin": RATIO_BINS,
        "log_bin_start": LOG_BIN_START,
        "log_bin_width": LOG_BIN_WIDTH,
        "log_bins": LOG_BINS,
        "shapes": {
            "hits": list(HIT_SHAPE), "eligible": list(ELIGIBLE_SHAPE),
            "ratio_hist": list(RATIO_SHAPE), "joint_log_hist": list(JOINT_SHAPE),
            "stock_hits": list(STOCK_HIT_SHAPE), "stock_eligible": list(STOCK_ELIGIBLE_SHAPE),
        },
        "snapshot_period_ms": SNAPSHOT_PERIOD_MS,
    }


def causal_sources(
    checkpoint_ts: np.ndarray,
    checkpoint_seq: np.ndarray,
    order_ts: np.ndarray,
    order_seq: np.ndarray,
    *,
    day_open_ns: int,
) -> np.ndarray:
    """Checkpoint row effective at each time variant; -1 when no prior state exists.

    The live book is the state immediately before the order in channel sequence.
    Past variants use the last event strictly before the target time, so an event
    stamped exactly at the target is not yet visible.
    """

    times = np.asarray(checkpoint_ts, dtype=np.int64)
    sequence = np.asarray(checkpoint_seq, dtype=np.int64)
    query = np.asarray(order_ts, dtype=np.int64)
    query_seq = np.asarray(order_seq, dtype=np.int64)
    if len(times) > 1 and (np.any(np.diff(times) < 0) or np.any(np.diff(sequence) <= 0)):
        raise ValueError("checkpoint time and sequence must preserve causal ordering")
    sources = np.empty((_T, len(query)), dtype=np.int64)
    left = np.searchsorted(times, query, side="left")
    right = np.searchsorted(times, query, side="right")
    position = np.searchsorted(sequence, query_seq, side="left")
    sources[0] = np.minimum(right, np.maximum(left, position)) - 1
    for index, offset in enumerate(LAG_OFFSETS_MS[1:], start=1):
        sources[index] = np.searchsorted(times, query + offset * 1_000_000, side="left") - 1
    period = SNAPSHOT_PERIOD_MS * 1_000_000
    base = len(LAG_OFFSETS_MS)
    for index, phase in enumerate(SNAPSHOT_PHASES_MS):
        anchor = int(day_open_ns) + phase * 1_000_000
        grid = anchor + np.floor_divide(query - anchor, period) * period
        sources[base + index] = np.searchsorted(times, grid, side="left") - 1
    return sources


def reference_quantities(
    values: np.ndarray, sources: np.ndarray, buy: np.ndarray
) -> np.ndarray:
    """Return R[time, reference, order]; -1 marks an unknown book state.

    ``values`` uses the five-level compact checkpoint layout: bid price, bid level-1
    quantity, second bid price, ask price, ask level-1 quantity, second ask price,
    bid five-level sum and ask five-level sum. Invalidated rows carry -1.
    """

    table = np.asarray(values, dtype=np.int64)
    if table.ndim != 2 or table.shape[1] < 8:
        raise ValueError("V3 requires five-level compact depth checkpoints")
    result = np.full((_T, _R, sources.shape[1]), -1, dtype=np.int64)
    if not len(table):
        return result
    safe = np.maximum(sources, 0)
    known = sources >= 0
    columns = {
        "opp_l1": (4, 1), "own_l1": (1, 4), "opp_c5": (7, 6), "own_c5": (6, 7),
    }
    for index, name in enumerate(REFERENCES):
        buy_column, sell_column = columns[name]
        picked = np.where(buy[None, :], table[safe, buy_column], table[safe, sell_column])
        invalid = (table[safe, 1] < 0) | (table[safe, 4] < 0) | (picked < 0)
        result[:, index] = np.where(known & ~invalid, picked, -1)
    return result


def order_classes(
    values: np.ndarray,
    live_source: np.ndarray,
    *,
    buy: np.ndarray,
    ord_type: np.ndarray,
    price_tick: np.ndarray,
) -> np.ndarray:
    """Classify each order against the live pre-order quote."""

    table = np.asarray(values, dtype=np.int64)
    count = len(live_source)
    result = np.full(count, 4, dtype=np.int64)
    if not len(table) or not count:
        return result
    known = live_source >= 0
    row = table[np.maximum(live_source, 0)]
    bid_price, bid_qty, ask_price, ask_qty = row[:, 0], row[:, 1], row[:, 3], row[:, 4]
    valid_row = known & (bid_qty >= 0) & (ask_qty >= 0)
    has_bid = valid_row & (bid_price > 0) & (bid_qty > 0)
    has_ask = valid_row & (ask_price > 0) & (ask_qty > 0)
    opp_price = np.where(buy, ask_price, bid_price)
    own_price = np.where(buy, bid_price, ask_price)
    has_opp = np.where(buy, has_ask, has_bid)
    has_own = np.where(buy, has_bid, has_ask)
    limit = (ord_type == "L") & (price_tick > 0)
    crosses = np.where(buy, price_tick >= opp_price, price_tick <= opp_price)
    limit_class = np.where(
        has_opp & crosses,
        np.where(price_tick == opp_price, 0, 1),
        np.where(has_own & (price_tick == own_price), 2, 3),
    )
    limit_class = np.where(has_bid | has_ask, limit_class, 4)
    result = np.where(limit & valid_row, limit_class, result)
    result = np.where((ord_type == "M") & has_opp, 1, result)
    result = np.where((ord_type == "U") & has_own, 2, result)
    return result.astype(np.int64)


def _resolution_bin(reference: np.ndarray) -> np.ndarray:
    return np.select(
        [reference >= 10_000, reference >= 2_000, reference >= LOT],
        [0, 1, 2],
        default=-1,
    ).astype(np.int64)


def _hit_qty_class(qty: np.ndarray) -> np.ndarray:
    lot = qty % LOT == 0
    return np.where(lot & (qty % 500 == 0), 0, np.where(lot, 1, -1)).astype(np.int64)


def _hist_qty_class(qty: np.ndarray) -> np.ndarray:
    return np.select(
        [qty % 1000 == 0, qty % 500 == 0, qty % LOT == 0], [0, 1, 2], default=3
    ).astype(np.int64)


@dataclass
class StockRatioSummary:
    hits: np.ndarray
    eligible: np.ndarray
    ratio_hist: np.ndarray
    joint_log_hist: np.ndarray
    stock_hits: np.ndarray
    stock_eligible: np.ndarray
    hit_qty_keys: np.ndarray
    hit_qty_counts: np.ndarray
    class_counts: np.ndarray
    unknown_reference: np.ndarray


def empty_market_arrays() -> dict[str, np.ndarray]:
    return {
        "hits": np.zeros(HIT_SHAPE, dtype=np.int64),
        "eligible": np.zeros(ELIGIBLE_SHAPE, dtype=np.int64),
        "ratio_hist": np.zeros(RATIO_SHAPE, dtype=np.int64),
        "joint_log_hist": np.zeros(JOINT_SHAPE, dtype=np.int64),
    }


def hit_qty_key(detail: int, reference: int, alpha: int, order_class: int) -> int:
    return ((detail * _R + reference) * _A + alpha) * _C + order_class


def decode_hit_qty_keys(keys: np.ndarray) -> dict[str, np.ndarray]:
    combo, qty = np.divmod(np.asarray(keys, dtype=np.int64), 1 << 40)
    combo, order_class = np.divmod(combo, _C)
    combo, alpha = np.divmod(combo, _A)
    detail, reference = np.divmod(combo, _R)
    return {"detail": detail, "reference": reference, "alpha": alpha,
            "order_class": order_class, "qty": qty}


def summarize_stock(
    *,
    qty: np.ndarray,
    buy: np.ndarray,
    order_class: np.ndarray,
    reference: np.ndarray,
) -> StockRatioSummary:
    """Reduce one stock-day of evidence orders to additive count arrays."""

    q = np.asarray(qty, dtype=np.int64)
    buy = np.asarray(buy, dtype=bool)
    cls = np.asarray(order_class, dtype=np.int64)
    ref = np.asarray(reference, dtype=np.int64)
    count = len(q)
    if ref.shape != (_T, _R, count) or len(cls) != count or len(buy) != count:
        raise ValueError("V3 stock arrays are misaligned")
    if count and (q <= 0).any():
        raise ValueError("V3 requires positive submitted quantities")
    hits = np.zeros(HIT_SHAPE, dtype=np.int64)
    eligible = np.zeros(ELIGIBLE_SHAPE, dtype=np.int64)
    ratio = np.zeros(RATIO_SHAPE, dtype=np.int64)
    joint = np.zeros(JOINT_SHAPE, dtype=np.int64)
    qh = _hit_qty_class(q)
    qr = _hist_qty_class(q)
    key_parts: list[np.ndarray] = []
    unknown = np.zeros((_T, _R), dtype=np.int64)
    log_q = np.clip(
        np.floor((np.log10(np.maximum(q, 1)) - LOG_BIN_START) / LOG_BIN_WIDTH), 0, LOG_BINS - 1
    ).astype(np.int64) if count else np.zeros(0, dtype=np.int64)
    eligible_size = int(np.prod(ELIGIBLE_SHAPE[3:]))
    hit_size = int(np.prod(HIT_SHAPE[3:]))
    for t in range(_T):
        detail = DETAIL_TIME_INDEX.index(t) if t in DETAIL_TIME_INDEX else -1
        for r in range(_R):
            values = ref[t, r]
            unknown[t, r] = int(np.count_nonzero(values < 0))
            res = _resolution_bin(values)
            usable = (values > 0) & (res >= 0) & (cls < 4)
            target = (_NUM * np.maximum(values, 0)[None, :]) // _DEN * LOT
            order_ok = usable & (qh >= 0)
            ok = order_ok[None, :] & (target >= MIN_TARGET)
            cell = (cls * _QH + np.maximum(qh, 0)) * _S + np.maximum(res, 0)
            alpha_index = np.broadcast_to(np.arange(_A)[:, None], target.shape)
            eligible_index = alpha_index * eligible_size + cell[None, :]
            eligible[t, r] += np.bincount(
                eligible_index[ok], minlength=_A * eligible_size
            ).reshape(ELIGIBLE_SHAPE[2:])
            delta = q[None, :] - target
            neighbor = delta // LOT + 1
            hit = ok & (delta % LOT == 0) & (neighbor >= 0) & (neighbor < _J)
            hit_index = (alpha_index * (hit_size // _J) + cell[None, :]) * _J + neighbor
            hits[t, r] += np.bincount(
                hit_index[hit], minlength=_A * hit_size
            ).reshape(HIT_SHAPE[2:])
            if detail < 0:
                continue
            exact = hit & (neighbor == 1)
            if exact.any():
                alpha_hit, order_hit = np.nonzero(exact)
                combo = hit_qty_key(detail, r, 0, 0) + alpha_hit * _C + cls[order_hit]
                key_parts.append((combo << 40) + q[order_hit])
            positive = usable
            if positive.any():
                bins = np.minimum((q[positive] * RATIO_BIN_SCALE) // values[positive], RATIO_BINS)
                ratio_index = ((cls[positive] * _QR + qr[positive]) * _S + res[positive]) * (RATIO_BINS + 1) + bins
                ratio[detail, r] += np.bincount(
                    ratio_index, minlength=int(np.prod(RATIO_SHAPE[2:]))
                ).reshape(RATIO_SHAPE[2:])
            if t == 0 and positive.any():
                log_r = np.clip(
                    np.floor((np.log10(values[positive]) - LOG_BIN_START) / LOG_BIN_WIDTH),
                    0, LOG_BINS - 1,
                ).astype(np.int64)
                joint_qty = np.where(qh[positive] == 0, 0, 1)
                joint_index = ((cls[positive] * _QH + joint_qty) * LOG_BINS + log_q[positive]) * LOG_BINS + log_r
                joint[r] += np.bincount(
                    joint_index, minlength=int(np.prod(JOINT_SHAPE[1:]))
                ).reshape(JOINT_SHAPE[1:])
    if key_parts:
        keys, counts = np.unique(np.concatenate(key_parts), return_counts=True)
    else:
        keys, counts = np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.int64)
    stock_hits = np.zeros(STOCK_HIT_SHAPE, dtype=np.int64)
    stock_eligible = np.zeros(STOCK_ELIGIBLE_SHAPE, dtype=np.int64)
    for detail, t in enumerate(DETAIL_TIME_INDEX):
        folded_hits = hits[t].sum(axis=4)
        folded_eligible = eligible[t].sum(axis=4)
        for source_class, target_class in enumerate(_STOCK_CLASS_OF):
            if target_class < 0:
                continue
            stock_hits[detail, :, :, target_class] += folded_hits[:, :, source_class]
            stock_eligible[detail, :, :, target_class] += folded_eligible[:, :, source_class]
    class_counts = np.bincount(cls, minlength=_C) if count else np.zeros(_C, dtype=np.int64)
    return StockRatioSummary(
        hits=hits, eligible=eligible, ratio_hist=ratio, joint_log_hist=joint,
        stock_hits=stock_hits, stock_eligible=stock_eligible,
        hit_qty_keys=keys.astype(np.int64), hit_qty_counts=counts.astype(np.int64),
        class_counts=class_counts.astype(np.int64), unknown_reference=unknown,
    )
