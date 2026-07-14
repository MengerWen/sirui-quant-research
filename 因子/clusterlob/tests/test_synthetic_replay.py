from __future__ import annotations

import pandas as pd

from clusterlob.book_state import _apply_synthetic_order, _prepare_synthetic_orders
from clusterlob.features import BUY, SELL, FeatureState, normalize_side


class SyntheticMiniBook:
    def __init__(self) -> None:
        self.orders = {}
        self.bid_book = {100: 100, 99: 50}
        self.ask_book = {102: 80}

    def best_price(self, side: str) -> int | None:
        side = normalize_side(side)
        book = self.bid_book if side == BUY else self.ask_book
        if not book:
            return None
        return max(book) if side == BUY else min(book)

    def apply_order(self, order_id: int, side: str, price_i: int, qty: int, ord_type: str) -> None:
        side = normalize_side(side)
        book = self.bid_book if side == BUY else self.ask_book
        book[int(price_i)] = book.get(int(price_i), 0) + int(qty)
        self.orders[int(order_id)] = (side, int(price_i), int(qty), ord_type)


def test_prepare_synthetic_orders_fills_stable_negative_ids() -> None:
    raw = pd.DataFrame(
        {
            "data_time": pd.to_datetime(["2024-01-02 10:00:01", "2024-01-02 10:00:00"]),
            "synthetic_agent": ["a", "a"],
        }
    )
    out = _prepare_synthetic_orders(raw)
    assert out["data_time"].is_monotonic_increasing
    assert out["order_id"].tolist() == [-9_000_000_001, -9_000_000_000]
    assert out["channel_no"].tolist() == [-1, -1]


def test_apply_synthetic_order_reads_pre_arrival_state_and_updates_book() -> None:
    book = SyntheticMiniBook()
    feature_rows: list[dict[str, object]] = []
    event_rows: list[dict[str, object]] = []
    row = pd.Series(
        {
            "data_time": pd.Timestamp("2024-01-02 10:00:00"),
            "side": "B",
            "qty": 25,
            "price_tick": 0,
            "ord_type": "L",
            "order_id": -1,
            "seq": -1,
            "channel_no": -1,
            "synthetic_agent": "synthetic_twap",
            "synthetic_child_idx": 0,
        }
    )

    _apply_synthetic_order(
        book,
        FeatureState(),
        feature_rows,
        event_rows,
        code="000001",
        date="2024-01-02",
        row=row,
        clusterable_types={"L", "U"},
        continuous_only=True,
    )

    assert feature_rows[0]["is_synthetic"] is True
    assert feature_rows[0]["synthetic_agent"] == "synthetic_twap"
    assert feature_rows[0]["price_tick"] == 100
    assert feature_rows[0]["V"] == 100
    assert book.bid_book[100] == 125
    assert event_rows[0]["event_type"] == "add"
