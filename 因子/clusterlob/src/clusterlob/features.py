from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

import pandas as pd


BUY = "B"
SELL = "S"
FEATURE_COLUMNS = ["V", "Tm", "T1", "Tprev", "SBS", "OBS"]


class BookLike(Protocol):
    bid_book: dict[int, int]
    ask_book: dict[int, int]

    def best_price(self, side: str) -> int | None: ...


@dataclass
class FeatureState:
    last_mid_change_ts: pd.Timestamp | None = None
    last_mid: float | None = None
    first_seen_time: dict[tuple[str, int], pd.Timestamp] = field(default_factory=dict)
    last_seen_time: dict[tuple[str, int], pd.Timestamp] = field(default_factory=dict)


def normalize_side(value: object) -> str:
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("ascii", errors="ignore")
    text = str(value).strip().upper()
    if text in {"B", "BUY", "1"}:
        return BUY
    if text in {"S", "SELL", "2"}:
        return SELL
    raise ValueError(f"unknown side={value!r}")


def normalize_ord_type(value: object) -> str:
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("ascii", errors="ignore")
    text = str(value).strip().upper()
    return text[:1] if text else "L"


def midpoint_i(book: BookLike) -> float | None:
    bid = book.best_price(BUY)
    ask = book.best_price(SELL)
    if bid is None or ask is None:
        return None
    return (float(bid) + float(ask)) / 2.0


def mirror_price_tick(price_i: int, mid_i: float) -> int:
    return int(round(2.0 * float(mid_i) - int(price_i)))


def price_volume(book: BookLike, side: str, price_i: int) -> int:
    levels = book.bid_book if normalize_side(side) == BUY else book.ask_book
    return int(levels.get(int(price_i), 0))


def cumulative_same_side(book: BookLike, side: str, price_i: int) -> int:
    side = normalize_side(side)
    price_i = int(price_i)
    best = book.best_price(side)
    if best is None:
        return 0
    levels = book.bid_book if side == BUY else book.ask_book
    if side == BUY:
        lo, hi = min(price_i, best), max(price_i, best)
    else:
        lo, hi = min(best, price_i), max(best, price_i)
    return int(sum(q for p, q in levels.items() if lo <= p <= hi))


def cumulative_opposite_side(book: BookLike, side: str, price_i: int, mid_i: float | None = None) -> int:
    side = normalize_side(side)
    mid = midpoint_i(book) if mid_i is None else mid_i
    if mid is None:
        return 0
    mirror = mirror_price_tick(int(price_i), mid)
    opp = SELL if side == BUY else BUY
    best = book.best_price(opp)
    if best is None:
        return 0
    levels = book.ask_book if opp == SELL else book.bid_book
    lo, hi = min(best, mirror), max(best, mirror)
    return int(sum(q for p, q in levels.items() if lo <= p <= hi))


def is_at_best_or_better(book: BookLike, side: str, price_i: int) -> bool:
    side = normalize_side(side)
    best = book.best_price(side)
    if best is None:
        return True
    return int(price_i) >= best if side == BUY else int(price_i) <= best


def update_mid_change_state(state: FeatureState, book: BookLike, ts: pd.Timestamp) -> None:
    mid = midpoint_i(book)
    if mid is None:
        return
    if state.last_mid is None or mid != state.last_mid:
        state.last_mid = mid
        state.last_mid_change_ts = pd.Timestamp(ts)


def effective_order_price(book: BookLike, side: str, price_i: int, ord_type: str) -> tuple[int, bool]:
    side = normalize_side(side)
    ord_type = normalize_ord_type(ord_type)
    price_i = int(price_i)
    if ord_type == "U" or (ord_type != "L" and price_i == 0 and ord_type != "M"):
        best = book.best_price(side)
        return (int(best) if best is not None else 0, best is not None)
    return price_i, ord_type == "L" and price_i > 0


def compute_order_features(
    book: BookLike,
    state: FeatureState,
    *,
    ts: pd.Timestamp,
    side: str,
    price_i: int,
    ord_type: str = "L",
) -> dict[str, int | float | bool]:
    side = normalize_side(side)
    ord_type = normalize_ord_type(ord_type)
    update_mid_change_state(state, book, pd.Timestamp(ts))
    effective_price_i, clusterable = effective_order_price(book, side, price_i, ord_type)
    mid = midpoint_i(book)
    key = (side, int(effective_price_i))
    now = pd.Timestamp(ts)

    if state.last_mid_change_ts is None:
        tm_ms = 0.0
    else:
        tm_ms = (now - state.last_mid_change_ts).total_seconds() * 1000.0

    first = state.first_seen_time.get(key)
    prev = state.last_seen_time.get(key)
    t1_ms = 0.0 if first is None else (now - first).total_seconds() * 1000.0
    tprev_ms = 0.0 if prev is None else (now - prev).total_seconds() * 1000.0

    row = {
        "price_tick": int(effective_price_i),
        "clusterable": bool(clusterable),
        "V": price_volume(book, side, effective_price_i) if clusterable else 0,
        "Tm": float(tm_ms),
        "T1": float(t1_ms),
        "Tprev": float(tprev_ms),
        "SBS": cumulative_same_side(book, side, effective_price_i) if clusterable else 0,
        "OBS": cumulative_opposite_side(book, side, effective_price_i, mid) if clusterable else 0,
        "mid_tick": float(mid) if mid is not None else 0.0,
        "best_same_side_tick": int(book.best_price(side) or 0),
        "at_best": bool(clusterable and is_at_best_or_better(book, side, effective_price_i)),
    }

    if clusterable:
        state.first_seen_time.setdefault(key, now)
        state.last_seen_time[key] = now
    return row
