from __future__ import annotations

import pandas as pd
import pytest

from algobench.event_prestate import build_event_prestate
from algobench.event_prestate_accel import acceleration_available
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.cancel_phase_panel import WINDOW
from snapshot.events import build_event_stream


def event(seq, kind, *, time="09:30:00", **values):
    return dict(code="600000", channel_no=5, seq=seq,
                ts=pd.Timestamp("2026-06-30 " + time), etype=kind,
                **(dict(side="", ord_type="", price_tick=0, qty=100,
                        order_id=0, bid_id=0, ask_id=0) | values))


def residual_events():
    return pd.DataFrame([
        event(1, "order", time="09:29:59", order_id=1, side="B", ord_type="L", price_tick=99900, qty=500),
        event(2, "order", time="09:29:59", order_id=2, side="S", ord_type="L", price_tick=100000, qty=600),
        event(3, "order", time="09:29:59", order_id=3, side="S", ord_type="L", price_tick=100100, qty=2000),
        event(4, "trade", bid_id=10, ask_id=2, side="B", price_tick=100000, qty=600),
        event(5, "order", order_id=10, side="B", ord_type="L", price_tick=100000, qty=400),
        event(6, "cancel", time="09:30:01", order_id=10, side="B", qty=100),
    ])


def windows(frame):
    return split_event_windows(canonicalize_event_block(frame, window_spec=WINDOW))


@pytest.mark.parametrize("accelerated", [False, True])
def test_sse_passive_reference_and_last_trade_direction(accelerated):
    p = build_event_prestate(windows(residual_events()), top_n=2, accelerated=accelerated)
    passive = p.loc[p.seq.eq(4) & p.event_leg.eq("trade_ask")].iloc[0]
    assert bool(passive.ref_complete_pre)
    residual = p.loc[p.seq.eq(5)].iloc[0]
    assert residual.last_trade_direction_pre == 1
    assert residual.bid_depth_total_pre == 500
    assert residual.ask_depth_total_pre == 2000
    cancel = p.loc[p.seq.eq(6)].iloc[0]
    assert cancel.bid_depth_total_pre == 900


def test_sse_source_direction_survives_company_table_normalization():
    columns = ["seq", "channel_no", "code", "qty", "price", "data_time", "received_time",
               "side", "order_id", "ord_type", "bid_id", "ask_id"]
    rows = residual_events().rename(columns={"ts": "data_time", "price_tick": "price"})
    rows["price"] /= 10000
    rows["received_time"] = rows.data_time + pd.Timedelta(milliseconds=20)
    result = build_event_stream(*(rows.loc[rows.etype.eq(kind), columns] for kind in ("order", "trade", "cancel")))
    assert result.loc[result.seq.eq(4), "side"].iloc[0] == "B"


@pytest.mark.parametrize("accelerated", [False, True])
def test_sse_missing_passive_reference_fails(accelerated):
    frame = residual_events()
    frame.loc[frame.seq.eq(4), "ask_id"] = 999
    with pytest.raises((ValueError, KeyError), match="passive"):
        build_event_prestate(windows(frame), accelerated=accelerated)


def test_observed_quantity_is_not_original_submission_quantity():
    from snapshot.sse_orderbook import SSEOrderBook
    book = SSEOrderBook()
    for row in residual_events().itertuples(index=False):
        book.apply_source_event(row)
    book.assert_conservation()
    ledger = book.observed_orders[10]
    assert (ledger.observed_qty, ledger.traded_qty, ledger.cancelled_qty) == (1000, 600, 100)
    assert book.orders[10].remaining == 300
    assert ledger.first_seq == 4 and ledger.native_add_seq == 5
    assert ledger.original_limit_price is None and ledger.original_submit_qty is None
    assert book.missing_refs == 0 and book.legal_unrested_trade_legs == 1


def test_native_post_event_checkpoints_follow_resting_residuals():
    from algobench.event_prestate import build_depth_checkpoints
    checkpoints = build_depth_checkpoints(windows(residual_events())).set_index("seq")
    assert checkpoints.loc[4, "best_bid_qty"] == 500
    assert checkpoints.loc[4, "best_ask_qty"] == 2000
    assert checkpoints.loc[5, "best_bid_qty"] == 400
    assert checkpoints.loc[6, "best_bid_qty"] == 300


@pytest.mark.parametrize("time", ["09:25:00", "09:30:00"])
def test_undirected_match_reduces_two_known_auction_orders(time):
    from snapshot.sse_orderbook import SSEOrderBook
    book = SSEOrderBook()
    frame = pd.DataFrame([
        event(1, "order", time="09:24:00", order_id=1, side="B", ord_type="L", qty=1000, price_tick=100100),
        event(2, "order", time="09:24:00", order_id=2, side="S", ord_type="L", qty=1200, price_tick=99900),
        event(3, "trade", time=time, bid_id=1, ask_id=2, side="N", qty=1000, price_tick=100000),
    ])
    for row in frame.itertuples(index=False): book.apply_source_event(row)
    book.assert_conservation()
    assert book.totals() == (0, 200)
    assert book.legal_unrested_trade_legs == 0


def test_fully_executed_active_order_is_retained_without_virtual_depth():
    from snapshot.sse_orderbook import SSEOrderBook
    book = SSEOrderBook()
    frame = residual_events().loc[lambda x: x.seq.le(4)]
    for row in frame.itertuples(index=False): book.apply_source_event(row)
    ledger = book.observed_orders[10]
    assert ledger.observed_qty == ledger.traded_qty == 600
    assert ledger.initial_episode_end_seq is None
    assert 10 not in book.orders
    assert book.totals() == (500, 2000)
    book.assert_conservation()


def test_execution_level_exhaustion_is_recorded_on_the_aggressor():
    from snapshot.sse_orderbook import SSEOrderBook
    for traded, exhausted in ((600, True), (400, False)):
        book = SSEOrderBook()
        frame = residual_events().loc[lambda x: x.seq.le(4)].copy()
        frame.loc[frame.seq.eq(4), "qty"] = traded
        for row in frame.itertuples(index=False): book.apply_source_event(row)
        assert book.observed_orders[10].last_execution_exhausted_level is exhausted


def test_residual_after_non_exhausting_execution_is_rejected():
    frame = residual_events()
    frame.loc[frame.seq.eq(4), "qty"] = 500
    with pytest.raises(ValueError, match="non-exhausting"):
        build_event_prestate(windows(frame))


def test_sse_sequence_reversal_and_multiple_channels_are_rejected():
    frame = residual_events()
    frame.loc[frame.seq.eq(4), "ts"] += pd.Timedelta(milliseconds=10)
    with pytest.raises(ValueError, match="time reverses"):
        build_event_prestate(windows(frame))
    frame = residual_events()
    frame.loc[frame.seq.eq(5), "channel_no"] = 6
    with pytest.raises(ValueError, match="channel"):
        build_event_prestate(windows(frame))


def test_szse_trade_side_normalization_remains_unchanged():
    from snapshot.events import normalize_trade
    row = dict(seq=1, channel_no=1, code="000001", qty=100, price=10,
               data_time="2026-06-30 09:30:00", side="B", bid_id=1, ask_id=2)
    assert normalize_trade(pd.DataFrame([row])).side.iloc[0] == ""


@pytest.mark.parametrize("fault", ["quantity", "price", "fifo", "side", "duplicate", "direction"])
def test_sse_invalid_transitions_are_rejected(fault):
    frame = residual_events()
    if fault == "quantity": frame.loc[frame.seq.eq(4), "qty"] = 601
    if fault == "price": frame.loc[frame.seq.eq(4), "price_tick"] = 100100
    if fault == "side": frame.loc[frame.seq.eq(2), "side"] = "B"
    if fault == "duplicate": frame.loc[frame.seq.eq(3), "order_id"] = 2
    if fault == "direction": frame.loc[frame.seq.eq(4), "side"] = ""
    if fault == "fifo":
        frame.loc[frame.seq.eq(3), "price_tick"] = 100000
        frame.loc[frame.seq.eq(4), "ask_id"] = 3
    with pytest.raises(ValueError):
        build_event_prestate(windows(frame))


def test_sse_cutoff_and_acceleration_preserve_native_prestate():
    frame = residual_events()
    expected = build_event_prestate(windows(frame), accelerated=False)
    future = event(7, "trade", time="09:35:00", qty=-10, bid_id=999, ask_id=998)
    actual = build_event_prestate(windows(pd.concat([frame, pd.DataFrame([future])], ignore_index=True)))
    pd.testing.assert_frame_equal(actual, expected, check_exact=True)
    assert actual.attrs == expected.attrs


@pytest.mark.parametrize("side", ["B", "S"])
@pytest.mark.skipif(not acceleration_available(), reason="深市参考深度投影需要 Numba")
def test_original_scores_are_not_identified_by_complete_visible_sse_events(side):
    from algobench.depth_match_panel import project_depth_match_events
    from algobench.depth_match_factors import score_depth_match, aggregate_depth_match
    from algobench.depth_match_registry import NAMES

    p1, p2 = (100000, 100100) if side == "B" else (100000, 99900)
    opponent = "S" if side == "B" else "B"
    common = [
        event(1, "order", time="09:29:59", order_id=1, side=side, ord_type="L", price_tick=99800 if side == "B" else 100200, qty=500),
        event(2, "order", time="09:29:59", order_id=2, side=opponent, ord_type="L", price_tick=p1, qty=1000),
        event(3, "order", time="09:29:59", order_id=3, side=opponent, ord_type="L", price_tick=p2, qty=2000),
    ]
    visible, scores, aggregate = [], [], []
    for limit in (p1, p2):
        source = pd.DataFrame(common + [
            event(4, "order", time="09:30:01", order_id=10, side=side, ord_type="L", price_tick=limit, qty=1000),
            event(5, "trade", time="09:30:01", bid_id=10 if side == "B" else 2,
                  ask_id=2 if side == "B" else 10, side=side, price_tick=p1, qty=1000),
        ])
        source["code"] = "000001"
        projection = project_depth_match_events(source)
        score, _ = score_depth_match(projection)
        scores.append(dict(zip(NAMES, score[0])))
        aggregate.append(aggregate_depth_match(projection)[0])
        native = source.loc[source.seq.ne(4)].copy().reset_index(drop=True)
        native["code"] = "600000"
        visible.append(native)
    pd.testing.assert_frame_equal(*visible, check_exact=True)
    assert (scores[0]["dm03_price_room"], scores[1]["dm03_price_room"]) == (0., 1.)
    assert (scores[0]["dm04_price_cap"], scores[1]["dm04_price_cap"]) == (1., 0.)
    direction = "buy" if side == "B" else "sell"
    assert aggregate[0][f"dm03_price_room_{direction}"] != aggregate[1][f"dm03_price_room_{direction}"]


@pytest.mark.parametrize("builder", ["lifecycle", "pair", "fused"])
def test_submission_consumers_require_original_sse_attributes(builder):
    from algobench.formal_lifecycle import build_formal_lifecycle, build_pair_lifecycle
    from algobench.formal_event_replay import build_formal_event_replay
    w = windows(residual_events())
    functions = dict(lifecycle=lambda: build_formal_lifecycle(w),
                     pair=lambda: build_pair_lifecycle(w, event_prestate=build_event_prestate(w)),
                     fused=lambda: build_formal_event_replay(w, mode="fused"))
    with pytest.raises(ValueError, match="original submission"):
        functions[builder]()
