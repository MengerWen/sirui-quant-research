import pandas as pd
import pytest

from snapshot.auction import indicative_auction
from snapshot.events import _decode_series, build_event_stream
from snapshot.orderbook import OrderBook
from snapshot.sessions import iter_time_grid
from snapshot.snapshot import build_snapshots, build_trade_stat_boundary_snapshots
from snapshot.validate import compare_three_way, compare_to_ref, validate_against_ref_eventwise


def test_string_columns_skip_elementwise_event_decoding(monkeypatch):
    values = pd.Series(["000001", "300001"], dtype="string")

    monkeypatch.setattr(
        pd.Series,
        "map",
        lambda self, *args, **kwargs: pytest.fail(
            "StringDtype input must not use elementwise decoding"
        ),
    )

    result = _decode_series(values)

    assert result.tolist() == ["000001", "300001"]
    assert isinstance(result.dtype, pd.StringDtype)


def test_limit_order_trade_cancel_lifecycle():
    book = OrderBook()
    book.apply_order(1, "B", 10000, 100, "L")
    book.apply_order(2, "S", 10100, 80, "L")
    assert book.depth("B") == ([10000], [100])
    assert book.depth("S") == ([10100], [80])

    book.apply_trade(1, 2, 30)
    assert book.depth("B") == ([10000], [70])
    assert book.depth("S") == ([10100], [50])

    book.apply_cancel(1, 20)
    assert book.depth("B") == ([10000], [50])


def test_market_and_same_side_best_orders_do_not_pollute_zero_price():
    book = OrderBook()
    book.apply_order(1, "B", 10000, 100, "L")
    book.apply_order(2, "B", 0, 50, "U")
    book.apply_order(3, "S", 0, 20, "M")
    assert book.depth("B") == ([10000], [150])
    assert book.depth("S") == ([], [])
    assert book.orders[3].resting is False


def test_sse_aggressor_without_order_record_is_benign():
    book = OrderBook(strict=False)
    book.apply_order(200, "S", 10100, 80, "L")

    book.apply_trade(999, 200, 30)

    assert book.missing_refs == 1
    assert book.depth("S") == ([10100], [50])
    assert book.depth("B") == ([], [])


def test_call_auction_indicative_price_and_imbalance():
    book = OrderBook()
    book.apply_order(1, "B", 98000, 246000, "L")
    book.apply_order(2, "S", 98000, 255600, "L")
    indic = indicative_auction(book, reference_price_i=93900)
    assert indic.price_i == 98000
    assert indic.matched_vol == 246000
    assert indic.imbalance == -9600


def test_indicative_auction_uncrossed_book_is_zero():
    book = OrderBook()
    book.apply_order(1, "B", 97000, 100, "L")
    book.apply_order(2, "S", 98000, 80, "L")

    indic = indicative_auction(book, reference_price_i=97500)

    assert indic.price_i == 0
    assert indic.matched_vol == 0
    assert indic.imbalance == 0


def test_indicative_auction_crossed_unchanged():
    book = OrderBook()
    book.apply_order(1, "B", 98000, 246000, "L")
    book.apply_order(2, "S", 98000, 255600, "L")

    indic = indicative_auction(book, reference_price_i=93900)

    assert (indic.price_i, indic.matched_vol, indic.imbalance) == (98000, 246000, -9600)


def test_snapshot_consumes_events_at_or_before_grid_time_and_encodes_call():
    order = pd.DataFrame(
        [
            {"seq": 1, "channel_no": 2014, "code": b"000001", "qty": 100, "price": 9.80, "data_time": "2024-01-02T01:15:00Z", "received_time": "2024-01-02T01:15:00Z", "side": b"B", "order_id": 1, "ord_type": b"L"},
            {"seq": 2, "channel_no": 2014, "code": b"000001", "qty": 80, "price": 9.80, "data_time": "2024-01-02T01:15:00Z", "received_time": "2024-01-02T01:15:00Z", "side": b"S", "order_id": 2, "ord_type": b"L"},
        ]
    )
    trade = pd.DataFrame(
        [
            {"seq": 3, "channel_no": 2014, "code": b"000001", "qty": 80, "price": 9.80, "data_time": "2024-01-02T01:25:00Z", "received_time": "2024-01-02T01:25:00Z", "bid_id": 1, "ask_id": 2}
        ]
    )
    cancel = pd.DataFrame(columns=["seq", "channel_no", "code", "qty", "data_time", "received_time", "order_id"])
    events = build_event_stream(order, trade, cancel)
    snapshots = build_snapshots(events, code="000001", date="2024-01-02", prev_close_i=93900)
    first = snapshots.iloc[0]
    assert first["phase"] == "open_call"
    assert first["a1"] == 98000
    assert first["b1"] == 98000
    assert first["a1_v"] == 80
    assert first["b2_v"] == 20
    match = snapshots[snapshots["dt"] == pd.Timestamp("2024-01-02 09:25:00")].iloc[0]
    assert match["phase"] == "cont"
    assert match["b1"] == 98000
    assert match["b1_v"] == 20
    assert match["a1"] == 0
    assert match["cum_vol"] == 80


def test_3s_grid_is_subset_of_100ms_and_on_3s():
    fine = set(iter_time_grid("2024-01-02", grid_ms=100))
    coarse = list(iter_time_grid("2024-01-02", grid_ms=3000))
    assert coarse
    assert set(coarse).issubset(fine)
    assert all(t.microsecond == 0 and t.second % 3 == 0 for t in coarse)


def test_coarse_equals_fine_on_shared_timestamps():
    order = pd.DataFrame(
        [
            {"seq": 1, "channel_no": 2014, "code": b"000001", "qty": 100, "price": 9.81, "data_time": "2024-01-02T01:15:00Z", "received_time": "2024-01-02T01:15:00Z", "side": b"B", "order_id": 1, "ord_type": b"L"},
            {"seq": 2, "channel_no": 2014, "code": b"000001", "qty": 80, "price": 9.81, "data_time": "2024-01-02T01:30:00Z", "received_time": "2024-01-02T01:30:00Z", "side": b"S", "order_id": 2, "ord_type": b"L"},
        ]
    )
    trade = pd.DataFrame(
        [
            {"seq": 3, "channel_no": 2014, "code": b"000001", "qty": 80, "price": 9.81, "data_time": "2024-01-02T01:30:03Z", "received_time": "2024-01-02T01:30:03Z", "bid_id": 1, "ask_id": 2}
        ]
    )
    cancel = pd.DataFrame(columns=["seq", "channel_no", "code", "qty", "data_time", "received_time", "order_id"])
    events = build_event_stream(order, trade, cancel)
    fine = build_snapshots(events, code="000001", date="2024-01-02", prev_close_i=93900, grid_ms=100)
    coarse = build_snapshots(events, code="000001", date="2024-01-02", prev_close_i=93900, grid_ms=3000)
    merged = fine.merge(coarse, on="dt", suffixes=("_fine", "_coarse"))
    fields = [col for col in coarse.columns if col != "dt"]
    assert len(merged) == len(coarse)
    for field in fields:
        left = merged[f"{field}_fine"].tolist()
        right = merged[f"{field}_coarse"].tolist()
        assert left == right


def test_compare_three_way_flags_c1_mismatch():
    fine = pd.DataFrame([_synthetic_snapshot_row(pd.Timestamp("2024-01-02 09:30:00"))])
    coarse = fine.copy()
    coarse.loc[0, "b1_v"] = 999
    ref = pd.DataFrame([_synthetic_ref_row(pd.Timestamp("2024-01-02 09:30:00"))])
    sidebyside, summary = compare_three_way(fine, coarse, ref, top_n=5, align_window_ms=0)
    assert summary["c1_mismatch_count"] == 1
    assert summary["c1_field_diff_counts"] == {"b1_v": 1}
    assert sidebyside[["dt", "c1_equal"]].to_dict("records") == [{"dt": pd.Timestamp("2024-01-02 09:30:00"), "c1_equal": False}]


def test_compare_to_ref_actually_compares_book():
    snapshots = pd.DataFrame(
        [
            {
                "dt": pd.Timestamp("2024-01-02 09:30:00"),
                "phase": "cont",
                "a1": 10100,
                "a1_v": 90,
                "b1": 10000,
                "b1_v": 100,
                "a2": 10200,
                "a2_v": 80,
                "b2": 9900,
                "b2_v": 70,
                "a3": 10300,
                "a3_v": 60,
                "b3": 9800,
                "b3_v": 50,
                "a4": 10400,
                "a4_v": 40,
                "b4": 9700,
                "b4_v": 30,
                "a5": 10500,
                "a5_v": 20,
                "b5": 9600,
                "b5_v": 10,
                "last_px": 10000,
                "open_px": 10000,
                "high_px": 10100,
                "low_px": 9900,
                "cum_vol": 100,
                "cum_amt": 1000.0,
                "n_trades": 1,
            }
        ]
    )
    ref = pd.DataFrame(
        [
            {
                "dt": pd.Timestamp("2024-01-02 09:30:00"),
                "a1_i": 10100,
                "a1_v": 90,
                "b1_i": 10000,
                "b1_v": 999,
                "a2_i": 10200,
                "a2_v": 80,
                "b2_i": 9900,
                "b2_v": 70,
                "a3_i": 10300,
                "a3_v": 60,
                "b3_i": 9800,
                "b3_v": 50,
                "a4_i": 10400,
                "a4_v": 40,
                "b4_i": 9700,
                "b4_v": 30,
                "a5_i": 10500,
                "a5_v": 20,
                "b5_i": 9600,
                "b5_v": 10,
                "last_i": 10000,
                "open_i": 10000,
                "high_i": 10100,
                "low_i": 9900,
                "volume": 100,
                "total_turnover": 1000.0,
                "num_trades": 1,
            }
        ]
    )
    compared = compare_to_ref(snapshots, ref, top_n=5, align_window_ms=0)
    mismatches = compared[~compared["matched"]]
    assert set(compared["field"]).issuperset({"a1", "a1_v", "b1", "b1_v"})
    assert len([c for c in compared.attrs["compared_book_fields"] if c.startswith(("a", "b"))]) >= 10
    assert mismatches[["field", "ref", "ours"]].to_dict("records") == [{"field": "b1_v", "ref": 999, "ours": 100}]


def test_align_to_ref_with_subsecond_offset():
    snapshots = pd.DataFrame([_synthetic_snapshot_row(pd.Timestamp("2024-01-02 09:30:00"))])
    ref_offset = pd.DataFrame([_synthetic_ref_row(pd.Timestamp("2024-01-02 09:30:00.747"))])
    ref_exact = pd.DataFrame([_synthetic_ref_row(pd.Timestamp("2024-01-02 09:30:00"))])

    narrow = compare_to_ref(snapshots, ref_offset, top_n=5, align_window_ms=300)
    widened = compare_to_ref(snapshots, ref_offset, top_n=5, align_window_ms=1600)
    exact = compare_to_ref(snapshots, ref_exact, top_n=5, align_window_ms=1600)

    assert narrow["field"].tolist() == ["__alignment__"]
    assert "__alignment__" not in set(widened["field"])
    assert widened.attrs["summary"]["aligned_points"] == 1
    assert widened.attrs["summary"]["match_rate"] == 1.0
    assert set(widened["lag_ms"]) == {-747.0}
    assert "__alignment__" not in set(exact["field"])
    assert exact.attrs["summary"]["match_rate"] == 1.0
    assert set(exact["lag_ms"]) == {0.0}


def test_eventwise_ref_match_uses_event_cut_signature():
    order = pd.DataFrame(
        [
            {"seq": 1, "channel_no": 2014, "code": b"000001", "qty": 100, "price": 1.00, "data_time": "2024-01-02T01:30:00.030Z", "received_time": "2024-01-02T01:30:00.030Z", "side": b"B", "order_id": 1, "ord_type": b"L"},
            {"seq": 2, "channel_no": 2014, "code": b"000001", "qty": 80, "price": 1.01, "data_time": "2024-01-02T01:30:00.040Z", "received_time": "2024-01-02T01:30:00.040Z", "side": b"S", "order_id": 2, "ord_type": b"L"},
        ]
    )
    trade = pd.DataFrame(columns=["seq", "channel_no", "code", "qty", "price", "data_time", "received_time", "bid_id", "ask_id"])
    cancel = pd.DataFrame(columns=["seq", "channel_no", "code", "qty", "data_time", "received_time", "order_id"])
    events = build_event_stream(order, trade, cancel)
    ref = pd.DataFrame(
        [
            {
                "dt": pd.Timestamp("2024-01-02 09:30:00"),
                "a1_i": 10100,
                "a1_v": 80,
                "b1_i": 10000,
                "b1_v": 100,
                "volume": 0,
                **{f"a{i}_i": 0 for i in range(2, 6)},
                **{f"a{i}_v": 0 for i in range(2, 6)},
                **{f"b{i}_i": 0 for i in range(2, 6)},
                **{f"b{i}_v": 0 for i in range(2, 6)},
            }
        ]
    )
    detail, summary = validate_against_ref_eventwise(events, ref, window_ms=100, lookback_ms=0, prev_close_i=10000)
    assert summary["cont_hit_rate"] == 1.0
    assert bool(detail.iloc[0]["matched"]) is True


def test_legacy_eventwise_volume_keyed_no_window():
    order = pd.DataFrame(
        [
            {"seq": 1, "channel_no": 1, "code": b"600000", "qty": 100, "price": 1.00, "data_time": "2024-01-02T01:30:00.010Z", "received_time": "2024-01-02T01:30:00.010Z", "side": b"B", "order_id": 1, "ord_type": b"L"},
            {"seq": 2, "channel_no": 1, "code": b"600000", "qty": 80, "price": 1.01, "data_time": "2024-01-02T01:30:00.020Z", "received_time": "2024-01-02T01:30:00.020Z", "side": b"S", "order_id": 2, "ord_type": b"L"},
        ]
    )
    trade = pd.DataFrame(
        [
            {"seq": 3, "channel_no": 1, "code": b"600000", "qty": 20, "price": 1.01, "data_time": "2024-01-02T01:30:00.030Z", "received_time": "2024-01-02T01:30:00.030Z", "bid_id": 1, "ask_id": 2}
        ]
    )
    cancel = pd.DataFrame(columns=["seq", "channel_no", "code", "qty", "data_time", "received_time", "order_id"])
    events = build_event_stream(order, trade, cancel)
    ref = pd.DataFrame(
        [
            {
                "dt": pd.Timestamp("2024-01-02 09:31:00"),
                "a1_i": 10100,
                "a1_v": 60,
                "b1_i": 10000,
                "b1_v": 80,
                "volume": 20,
                **{f"a{i}_i": 0 for i in range(2, 6)},
                **{f"a{i}_v": 0 for i in range(2, 6)},
                **{f"b{i}_i": 0 for i in range(2, 6)},
                **{f"b{i}_v": 0 for i in range(2, 6)},
            }
        ]
    )

    window_detail, window_summary = validate_against_ref_eventwise(events, ref, window_ms=0, lookback_ms=0, prev_close_i=10000, replay_version='original')
    volume_detail, volume_summary = validate_against_ref_eventwise(events, ref, window_ms=0, lookback_ms=0, prev_close_i=10000, cont_no_window=True, replay_version='original')

    assert window_summary["cont_hit_rate"] == 0.0
    assert bool(window_detail.iloc[0]["matched"]) is False
    assert volume_summary["cont_hit_rate"] == 1.0
    assert bool(volume_detail.iloc[0]["matched"]) is True


def _synthetic_snapshot_row(dt: pd.Timestamp) -> dict[str, object]:
    row: dict[str, object] = {
        "code": "000001",
        "dt": dt,
        "phase": "cont",
        "bid_px": [10000, 9900, 9800, 9700, 9600],
        "bid_sz": [100, 90, 80, 70, 60],
        "ask_px": [10100, 10200, 10300, 10400, 10500],
        "ask_sz": [110, 120, 130, 140, 150],
        "total_bid_sz": 400,
        "total_ask_sz": 650,
        "indic_px": 0,
        "indic_matched_vol": 0,
        "indic_imbalance": 0,
        "last_px": 10000,
        "open_px": 10000,
        "high_px": 10100,
        "low_px": 9900,
        "cum_vol": 100,
        "cum_amt": 1000.0,
        "n_trades": 1,
    }
    for i in range(1, 6):
        row[f"b{i}"] = 10100 - i * 100
        row[f"b{i}_v"] = 110 - i * 10
        row[f"a{i}"] = 10000 + i * 100
        row[f"a{i}_v"] = 100 + i * 10
    return row


def _synthetic_ref_row(dt: pd.Timestamp) -> dict[str, object]:
    snap = _synthetic_snapshot_row(dt)
    row = {
        "dt": dt,
        "last_i": snap["last_px"],
        "open_i": snap["open_px"],
        "high_i": snap["high_px"],
        "low_i": snap["low_px"],
        "volume": snap["cum_vol"],
        "total_turnover": snap["cum_amt"],
        "num_trades": snap["n_trades"],
    }
    for i in range(1, 6):
        row[f"a{i}_i"] = snap[f"a{i}"]
        row[f"a{i}_v"] = snap[f"a{i}_v"]
        row[f"b{i}_i"] = snap[f"b{i}"]
        row[f"b{i}_v"] = snap[f"b{i}_v"]
    return row


def test_event_stream_keeps_naive_beijing_timestamps_and_converts_aware() -> None:
    # Doris DATETIME arrives as naive Beijing wall-clock (server measured:
    # first trade 09:25:00.050); it must NOT be shifted.  The same instants
    # expressed as tz-aware UTC must land on identical event timestamps.
    def frames(data_time):
        order = pd.DataFrame(
            [
                {"seq": 1, "channel_no": 2014, "code": b"000001", "qty": 100, "price": 9.80,
                 "data_time": data_time[0], "received_time": data_time[0],
                 "side": b"B", "order_id": 1, "ord_type": b"L"},
            ]
        )
        trade = pd.DataFrame(
            [
                {"seq": 2, "channel_no": 2014, "code": b"000001", "qty": 100, "price": 9.80,
                 "data_time": data_time[1], "received_time": data_time[1],
                 "bid_id": 1, "ask_id": 9},
            ]
        )
        cancel = pd.DataFrame(
            columns=["seq", "channel_no", "code", "qty", "data_time", "received_time", "order_id"]
        )
        return order, trade, cancel

    naive = pd.to_datetime(["2026-06-30 09:25:00.050", "2026-06-30 09:31:00.000"])
    aware = naive.tz_localize("Asia/Shanghai").tz_convert("UTC")
    naive_events = build_event_stream(*frames(naive))
    aware_events = build_event_stream(*frames(aware))
    expected = pd.Timestamp("2026-06-30 09:25:00.050")
    assert naive_events["ts"].iloc[0] == expected
    assert list(naive_events["ts"]) == list(aware_events["ts"])


def test_trade_stat_boundary_snapshots_are_half_open_and_use_two_states() -> None:
    trades = pd.DataFrame(
        [
            {"seq": 1, "channel_no": 1, "code": "000001", "qty": 100, "price": 10.0,
             "data_time": pd.Timestamp("2026-04-01 09:25:00"), "bid_id": 1, "ask_id": 2},
            {"seq": 2, "channel_no": 1, "code": "000001", "qty": 200, "price": 10.1,
             "data_time": pd.Timestamp("2026-04-01 09:30:00"), "bid_id": 3, "ask_id": 4},
            {"seq": 3, "channel_no": 1, "code": "000001", "qty": 300, "price": 10.2,
             "data_time": pd.Timestamp("2026-04-01 09:32:59.999"), "bid_id": 5, "ask_id": 6},
            {"seq": 4, "channel_no": 1, "code": "000001", "qty": 400, "price": 99.0,
             "data_time": pd.Timestamp("2026-04-01 09:33:00"), "bid_id": 7, "ask_id": 8},
        ]
    )

    result = build_trade_stat_boundary_snapshots(
        trades, code="000001", date="2026-04-01", prev_close_i=99000
    ).set_index("boundary")

    assert list(result.index) == ["start_pre", "end_pre"]
    assert result.at["start_pre", "cum_vol"] == 100
    assert result.at["end_pre", "cum_vol"] == 600
    assert result.at["end_pre", "last_px"] == 102000
    assert result.at["end_pre", "open_px"] == 100000
    assert result.at["end_pre", "cum_amt"] - result.at["start_pre", "cum_amt"] == pytest.approx(5080.0)
