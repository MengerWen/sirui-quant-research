from __future__ import annotations

import pandas as pd

from clusterlob.features import BUY, SELL, FeatureState, compute_order_features, update_mid_change_state


class MiniBook:
    def __init__(self) -> None:
        self.bid_book = {100: 100, 99: 50}
        self.ask_book = {102: 80, 103: 60}

    def best_price(self, side: str) -> int | None:
        return max(self.bid_book) if side == BUY else min(self.ask_book)


def test_six_features_use_pre_arrival_book_state() -> None:
    book = MiniBook()
    state = FeatureState()
    ts = pd.Timestamp("2024-01-02 09:30:00")

    first = compute_order_features(book, state, ts=ts, side="B", price_i=99, ord_type="L")
    assert first["V"] == 50
    assert first["SBS"] == 150
    assert first["OBS"] == 140
    assert first["T1"] == 0
    assert first["Tprev"] == 0

    # A future book mutation must not change the already-computed row.
    book.bid_book[99] += 999
    assert first["V"] == 50

    second = compute_order_features(book, state, ts=ts + pd.Timedelta(10, unit="ms"), side="B", price_i=99, ord_type="L")
    assert second["T1"] == 10
    assert second["Tprev"] == 10


def test_u_order_uses_same_side_best() -> None:
    book = MiniBook()
    state = FeatureState()
    row = compute_order_features(book, state, ts=pd.Timestamp("2024-01-02 09:30:00"), side=SELL, price_i=0, ord_type="U")
    assert row["clusterable"] is True
    assert row["price_tick"] == 102


def test_tm_uses_trade_or_cancel_mid_change_timestamp_before_next_order() -> None:
    book = MiniBook()
    state = FeatureState()
    first_ts = pd.Timestamp("2024-01-02 09:30:00.000")
    trade_ts = pd.Timestamp("2024-01-02 09:30:00.005")
    next_ts = pd.Timestamp("2024-01-02 09:30:00.010")

    compute_order_features(book, state, ts=first_ts, side=BUY, price_i=99, ord_type="L")
    book.ask_book.pop(102)
    update_mid_change_state(state, book, trade_ts)
    row = compute_order_features(book, state, ts=next_ts, side=BUY, price_i=99, ord_type="L")

    assert row["Tm"] == 5.0
