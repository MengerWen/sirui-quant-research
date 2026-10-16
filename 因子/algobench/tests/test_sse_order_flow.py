from __future__ import annotations

import pandas as pd
import pytest

from algobench.cancel_phase_panel import WINDOW
from algobench.paths import ensure_reuse_paths
from algobench.sse_order_flow import ClockProfile, equivalent_sequence, profiled_sequence, sse_to_szse_tables

DAY = "2026-06-30"


def at(time):
    return pd.Timestamp(f"{DAY} {time}")


def tables(orders, trades=(), cancels=(), code="600000"):
    order = pd.DataFrame([dict(seq=s, channel_no=5, code=code, qty=q, price=p, data_time=at(t), received_time=at(t),
                               side=side, order_id=oid, ord_type="L") for s, t, oid, side, q, p in orders])
    trade = pd.DataFrame([dict(seq=s, channel_no=5, code=code, qty=q, price=p, data_time=at(t), received_time=at(t),
                               side=side, bid_id=b, ask_id=a) for s, t, b, a, side, q, p in trades],
                         columns=["seq", "channel_no", "code", "qty", "price", "data_time", "received_time", "side",
                                  "bid_id", "ask_id"])
    cancel = pd.DataFrame([dict(seq=s, channel_no=5, code=code, qty=q, data_time=at(t), received_time=at(t),
                                side=side, order_id=oid) for s, t, oid, side, q in cancels],
                          columns=["seq", "channel_no", "code", "qty", "data_time", "received_time", "side", "order_id"])
    return order, trade, cancel


def book():
    return [(1, "09:29:58", 1, "B", 500, 9.99), (2, "09:29:58", 2, "S", 600, 10.00), (3, "09:29:58", 3, "S", 2000, 10.01)]


def test_residual_merges_into_entry_row_before_first_execution():
    order, trade, cancel = tables(book() + [(6, "09:30:00", 10, "B", 400, 10.00)],
                                  [(5, "09:30:00", 10, 2, "B", 600, 10.00)],
                                  [(7, "09:30:02", 10, "B", 100)])
    out = sse_to_szse_tables(order, trade, cancel, window_spec=WINDOW)
    entry = out.order.set_index("order_id").loc[10]
    assert (entry.seq, entry.qty, entry.price, entry.ord_type) == (5, 1000, 10.00, "L")
    assert entry.data_time == at("09:30:00")
    assert out.order.seq.tolist() == [1, 2, 3, 5]
    assert out.trade.seq.tolist() == [6] and out.cancel.seq.tolist() == [8]
    assert out.diagnostics["merged_residuals"] == 1 and out.diagnostics["quantity_lower_bound"] == 0


def test_execution_only_order_has_visible_quantity_and_unknown_original_attributes():
    order, trade, cancel = tables(book(), [(5, "09:30:00", 10, 2, "B", 600, 10.00)])
    out = sse_to_szse_tables(order, trade, cancel, window_spec=WINDOW)
    entry = out.order.set_index("order_id").loc[10]
    assert entry.qty == 600 and pd.isna(entry.price) and pd.isna(entry.ord_type)
    assert out.diagnostics["quantity_lower_bound"] == 1


def test_multi_level_execution_keeps_unknown_original_price_and_type():
    order, trade, cancel = tables(book(), [(5, "09:30:00", 10, 2, "B", 600, 10.00),
                                           (6, "09:30:00", 10, 3, "B", 500, 10.01)])
    out = sse_to_szse_tables(order, trade, cancel, window_spec=WINDOW)
    entry = out.order.set_index("order_id").loc[10]
    assert (entry.seq, entry.qty) == (5, 1100)
    assert pd.isna(entry.price) and pd.isna(entry.ord_type)
    assert out.trade.seq.tolist() == [6, 7]
    assert out.diagnostics["quantity_lower_bound"] == 0


def test_clock_scale_stretches_native_gaps_and_keeps_entry_slots():
    order, trade, cancel = tables(book(), [(10, "09:30:00", 10, 2, "B", 600, 10.00)],
                                  [(20, "09:30:02", 1, "B", 500)])
    out = sse_to_szse_tables(order, trade, cancel, window_spec=WINDOW, clock_scale=2.0)
    assert out.order.seq.tolist() == [2, 4, 6, 20]
    assert out.trade.seq.tolist() == [21] and out.cancel.seq.tolist() == [41]


def test_equivalent_sequence_stays_strictly_increasing_when_compressed():
    mapped = equivalent_sequence([1, 2, 3, 10, 11], 0.5)
    assert mapped.tolist() == [0, 1, 2, 5, 6]
    with pytest.raises(ValueError):
        equivalent_sequence([1, 1], 1.0)


def test_szse_replay_of_adapted_tables_reproduces_the_native_book():
    ensure_reuse_paths()
    from snapshot.events import build_event_stream
    from snapshot.orderbook import OrderBook
    from snapshot.sse_orderbook import SSEOrderBook

    order, trade, cancel = tables(book() + [(6, "09:30:00", 10, "B", 100, 10.00),
                                         (8, "09:30:01", 11, "B", 300, 10.01)],
                                  [(5, "09:30:00", 10, 2, "B", 600, 10.00), (7, "09:30:01", 11, 3, "B", 2000, 10.01)],
                                  [(9, "09:30:02", 11, "B", 100)])
    native = SSEOrderBook()
    for row in build_event_stream(order, trade, cancel).rename(
            columns={"evtype": "etype", "price_i": "price_tick"}).itertuples(index=False):
        native.apply_source_event(row)
    out = sse_to_szse_tables(order, trade, cancel, window_spec=WINDOW)
    events = build_event_stream(*(frame.assign(code="000001") for frame in (out.order, out.trade, out.cancel)))
    szse = OrderBook(strict=True)
    for row in events.itertuples(index=False):
        if row.evtype == "order":
            szse.apply_order(row.order_id, row.side, row.price_i, row.qty, row.ord_type)
        elif row.evtype == "trade":
            szse.apply_trade(row.bid_id, row.ask_id, row.qty)
        else:
            szse.apply_cancel(row.order_id, row.qty)
    assert szse.bid_book == native.bid_book and szse.ask_book == native.ask_book


def test_factor_event_entry_rejects_unknown_visible_original_attributes():
    from algobench.data import events_from_tables, build_event_stream_from_tables
    order, trade, cancel = tables(book(), [(5, '09:30:00', 10, 2, 'B', 600, 10.)])
    out = sse_to_szse_tables(order, trade, cancel, window_spec=WINDOW)
    for function in (events_from_tables, build_event_stream_from_tables):
        with pytest.raises(ValueError, match='original price/type unknown'):
            function(out.order, out.trade, out.cancel, None)


def test_profiled_sequence_integrates_native_boundaries_across_seconds():
    profile = ClockProfile("09:30:00", 10, (10., 20., 30.), (0., 10., 30.), 1.5)
    ts = pd.Series([at("09:29:59"), at("09:30:05"), at("09:30:15")])
    assert profiled_sequence([10, 20, 30], ts, profile).tolist() == [15, 25, 45]
    np = __import__('numpy')
    np.testing.assert_array_equal(profile.map_sequence([5, 10, 15, 20, 25, 30, 40]), [-7.5, 0, 5, 10, 20, 30, 45])
    with pytest.raises(ValueError):
        ClockProfile("09:30:00", 10, (10., 10.), (0., 20.), 1.)


def test_clock_profile_matches_constant_scale_and_keeps_entry_slots():
    order, trade, cancel = tables(book(), [(10, "09:30:00", 10, 2, "B", 600, 10.00)],
                                  [(20, "09:30:02", 1, "B", 500)])
    profile = ClockProfile("09:30:00", 10, (0., 100.), (0., 200.), 2.0)
    out = sse_to_szse_tables(order, trade, cancel, window_spec=WINDOW, clock_profile=profile)
    assert out.order.seq.tolist() == [2, 4, 6, 20]
    assert out.trade.seq.tolist() == [21] and out.cancel.seq.tolist() == [41]
    assert out.diagnostics["clock_profile"]["buckets"] == 1
