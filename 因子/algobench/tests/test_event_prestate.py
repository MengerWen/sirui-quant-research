"""原版本前态的字段、因果顺序及标量与编译路径一致性。"""
from __future__ import annotations

import inspect

import numpy as np
import pandas as pd
import pytest

from algobench.replay_options import ReplayOptions

import algobench.event_prestate as prestate_module
from algobench.event_prestate_accel import (
    acceleration_available,
    build_event_prestate_accelerated,
)
from algobench.event_prestate import (
    EVENT_PRESTATE_COLUMNS,
    PAIR_CANDIDATE_PRESTATE_COLUMNS,
    PAIR_CANDIDATE_PRESTATE_LEGS,
    PRE_STATE_FEATURE_COLUMNS,
    build_event_prestate,
)
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.formal_evaluation_specs import load_formal_evaluation_specs


@pytest.mark.parametrize('code',['600000','000001'])
def test_selected_execution_source_preserves_position_lookup_with_repeats_and_wide_prices(code):
    from algobench.replay_options import execution_event_fields,_execution_fields_from_source
    events=pd.DataFrame(dict(code=[code]*4,event_pos=np.arange(4,dtype=np.int64),
        etype=['order','order','trade','trade'],order_id=[1,2,0,0],bid_id=[0,0,1,1],
        ask_id=[0,0,2,2],seq=[10,11,12,13],side=['B','S','B','S'],
        price_tick=np.asarray([2**53+1,2**53+3,2**53+1,2**53+3],dtype=np.int64)))
    selected=events.iloc[[3,2,0,2]]
    expected=execution_event_fields(events,selected.event_pos)
    actual=_execution_fields_from_source(events,selected)
    for a,b in zip(actual,expected):
        assert a.dtype==b.dtype
        np.testing.assert_array_equal(a,b)


@pytest.mark.skipif(
    not acceleration_available(),
    reason="Numba event-prestate accelerator is not installed",
)
def test_compiled_event_prestate_is_frame_exact() -> None:
    windows = _causal_windows()
    expected = build_event_prestate(
        windows,
        top_n=2,
        trade_lookback_ms=1000,
        accelerated=False,
        replay_options=ReplayOptions(),
    )

    actual = build_event_prestate(
        windows,
        top_n=2,
        trade_lookback_ms=1000,
        replay_options=ReplayOptions(),
    )

    pd.testing.assert_frame_equal(expected, actual, check_exact=True)
    assert expected.attrs == actual.attrs


@pytest.mark.skipif(not acceleration_available(), reason="Numba event-prestate accelerator is not installed")
@pytest.mark.parametrize("projected", [False, True])
def test_native_prestate_hashes_match_independent_rows_and_keep_snapshot_ownership(projected):
    from algobench.formal_exactness import frame_exactness_identity, frame_exactness_identities
    windows = _causal_windows()
    columns = ("seq", "bid_prices_topn_pre", "ask_qty_topn_pre") if projected else None
    hashes = {}
    actual = build_event_prestate(windows, projected_columns=columns, _column_hashes=hashes, replay_options=ReplayOptions())
    expected = build_event_prestate(windows, projected_columns=columns, accelerated=False, replay_options=ReplayOptions())
    pd.testing.assert_frame_equal(actual, expected, check_exact=True)
    assert actual.attrs == expected.attrs
    assert set(hashes) == ({"bid_prices_topn_pre", "ask_qty_topn_pre"} if projected else {
        "bid_prices_topn_pre", "bid_qty_topn_pre", "ask_prices_topn_pre", "ask_qty_topn_pre",
        "date", "code", "event_leg", "action_side", "ord_type", "amount_reference_reason_pre"})
    identity = frame_exactness_identities(actual, {"full": tuple(actual.columns)}, _column_hashes=hashes)["full"]
    assert identity == frame_exactness_identity(expected)
    assert all(not value.flags.writeable for value in hashes.values())
    before = {name: value.copy() for name, value in hashes.items()}
    actual.at[0, "bid_prices_topn_pre"].append(42)
    assert frame_exactness_identity(actual) != identity
    for name, value in hashes.items():
        np.testing.assert_array_equal(value, before[name])


@pytest.mark.skipif(
    not acceleration_available(),
    reason="Numba event-prestate accelerator is not installed",
)
def test_compiled_event_prestate_accepts_preinterval_order_references() -> None:
    windows = split_event_windows(
        canonicalize_event_block(
            pd.DataFrame(
                [
                    _event(
                        10,
                        "09:30:00.000",
                        "order",
                        order_id=10,
                        qty=50,
                        price_tick=100,
                        side="B",
                        ord_type="L",
                    ),
                    _event(
                        11,
                        "09:30:00.010",
                        "trade",
                        bid_id=10,
                        ask_id=900,
                        qty=10,
                        price_tick=100,
                    ),
                    _event(
                        12,
                        "09:30:00.020",
                        "cancel",
                        order_id=901,
                        qty=10,
                    ),
                ]
            )
        )
    )
    events = windows.canonical_block.frame.iloc[
        windows.canonical_block.replay_positions
    ]
    expected = build_event_prestate(windows, accelerated=False, replay_options=ReplayOptions())

    actual = build_event_prestate_accelerated(
        windows,
        events,
        top_n=5,
        trade_lookback_ms=1000,
        event_prestate_columns=EVENT_PRESTATE_COLUMNS,
        replay_options=ReplayOptions(),
    )

    assert actual is not None
    pd.testing.assert_frame_equal(expected, actual, check_exact=True)
    assert expected.attrs == actual.attrs


DAY = "2024-01-02"
CODE = "000001"
CHANNEL = 2014


def _event(
    seq: int,
    time: str,
    etype: str,
    *,
    order_id: int = 0,
    bid_id: int = 0,
    ask_id: int = 0,
    qty: int = 0,
    price_tick: int = 0,
    side: str = "",
    ord_type: str = "",
) -> dict[str, object]:
    return {
        "channel_no": CHANNEL,
        "seq": seq,
        "ts": pd.Timestamp(f"{DAY} {time}"),
        "etype": etype,
        "code": CODE,
        "side": side,
        "price_tick": price_tick,
        "qty": qty,
        "order_id": order_id,
        "bid_id": bid_id,
        "ask_id": ask_id,
        "ord_type": ord_type,
    }


def _causal_windows():
    return split_event_windows(
        pd.DataFrame(
            [
                # Context restores the opening book, but its trade is not part
                # of evidence-window recent-trade intensity.
                _event(1, "09:29:59.970", "order", order_id=1, qty=100, price_tick=99, side="B", ord_type="L"),
                _event(2, "09:29:59.980", "order", order_id=2, qty=80, price_tick=102, side="S", ord_type="L"),
                _event(3, "09:29:59.990", "trade", bid_id=1, ask_id=2, qty=10, price_tick=101),
                _event(10, "09:30:00.000", "order", order_id=10, qty=50, price_tick=102, side="B", ord_type="L"),
                _event(11, "09:30:00.010", "cancel", order_id=10, qty=20),
                _event(12, "09:30:00.020", "trade", bid_id=10, ask_id=2, qty=10, price_tick=102),
                _event(13, "09:30:00.030", "order", order_id=11, qty=40, price_tick=102, side="S", ord_type="L"),
                _event(14, "09:30:00.040", "order", order_id=12, qty=15, price_tick=0, side="B", ord_type="M"),
                _event(15, "09:30:00.050", "order", order_id=13, qty=20, price_tick=0, side="S", ord_type="U"),
                # This would improve the ask if consumed, but is forbidden.
                _event(100, "10:30:00.000", "order", order_id=100, qty=999, price_tick=90, side="S", ord_type="L"),
            ]
        )
    )


def _row(frame: pd.DataFrame, seq: int, leg: str) -> pd.Series:
    return frame.loc[frame["seq"].eq(seq) & frame["event_leg"].eq(leg)].iloc[0]


def test_native_prestate_requires_a_classified_complete_source(monkeypatch):
    from snapshot.replay import visible_numeric
    if visible_numeric._scan is None:
        monkeypatch.setattr(visible_numeric, '_scan', visible_numeric._scan_impl)
    with pytest.raises(ValueError, match='visible quantity does not equal executions'):
        build_event_prestate(_causal_windows())


def test_open3m_prestate_excludes_0933_and_later_events() -> None:
    open3m = load_formal_evaluation_specs().factor_windows["open3m_v1"]
    base = pd.DataFrame(
        [
            _event(1, "09:29:59.999", "order", order_id=1, qty=100, price_tick=99, side="B", ord_type="L"),
            _event(2, "09:30:00.000", "order", order_id=2, qty=100, price_tick=101, side="S", ord_type="L"),
            _event(3, "09:32:59.999", "order", order_id=3, qty=10, price_tick=100, side="B", ord_type="L"),
        ]
    )
    perturbed = pd.concat(
        [
            base,
            pd.DataFrame(
                [
                    _event(4, "09:33:00.000", "cancel", order_id=3, qty=10),
                    _event(5, "09:44:00.000", "order", order_id=5, qty=999, price_tick=1, side="S", ord_type="L"),
                ]
            ),
        ],
        ignore_index=True,
    )

    expected = build_event_prestate(split_event_windows(base, window_spec=open3m))
    actual = build_event_prestate(split_event_windows(perturbed, window_spec=open3m))

    pd.testing.assert_frame_equal(actual, expected)
    assert actual.attrs["window"] == "win_0930_0933"


def test_incremental_depth_index_matches_orderbook_random_stream():
    from snapshot.orderbook import OrderBook

    rng = np.random.default_rng(20260720)
    prices = list(range(95, 106))
    book = OrderBook(strict=False)
    depth = prestate_module._DepthIndex(prices)
    next_order_id = 1

    for _ in range(500):
        live_ids = [
            order_id
            for order_id, state in book.orders.items()
            if int(state.remaining) > 0
        ]
        operation = (
            "order"
            if not live_ids or rng.random() < 0.55
            else str(rng.choice(["cancel", "trade"]))
        )
        if operation == "order":
            side = str(rng.choice(["B", "S"]))
            ord_type = str(rng.choice(["L", "M", "U"]))
            price = int(rng.choice(prices)) if ord_type == "L" else 0
            quantity = int(rng.integers(1, 200))
            before = prestate_module._resting_depth_state(
                book, next_order_id
            )
            book.apply_order(
                next_order_id,
                side,
                price,
                quantity,
                ord_type,
            )
            prestate_module._sync_depth_order(
                depth,
                before=before,
                after=prestate_module._resting_depth_state(
                    book, next_order_id
                ),
            )
            next_order_id += 1
        elif operation == "cancel":
            order_id = int(rng.choice(live_ids))
            state = book.orders[order_id]
            quantity = int(rng.integers(1, int(state.remaining) + 1))
            before = prestate_module._resting_depth_state(book, order_id)
            book.apply_cancel(order_id, quantity)
            prestate_module._sync_depth_order(
                depth,
                before=before,
                after=prestate_module._resting_depth_state(book, order_id),
            )
        else:
            bids = [
                order_id
                for order_id in live_ids
                if str(book.orders[order_id].side) == "B"
            ]
            asks = [
                order_id
                for order_id in live_ids
                if str(book.orders[order_id].side) == "S"
            ]
            if not bids or not asks:
                continue
            bid_id = int(rng.choice(bids))
            ask_id = int(rng.choice(asks))
            quantity = int(
                rng.integers(
                    1,
                    min(
                        int(book.orders[bid_id].remaining),
                        int(book.orders[ask_id].remaining),
                    )
                    + 1,
                )
            )
            before = {
                order_id: prestate_module._resting_depth_state(
                    book, order_id
                )
                for order_id in (bid_id, ask_id)
            }
            book.apply_trade(bid_id, ask_id, quantity)
            for order_id, previous in before.items():
                prestate_module._sync_depth_order(
                    depth,
                    before=previous,
                    after=prestate_module._resting_depth_state(
                        book, order_id
                    ),
                )

        expected = prestate_module._book_prestate(
            book,
            top_n=5,
            buy="B",
            sell="S",
        )
        actual = prestate_module._book_prestate(
            book,
            top_n=5,
            buy="B",
            sell="S",
            depth_index=depth,
        )
        pd.testing.assert_series_equal(
            pd.Series(actual),
            pd.Series(expected),
            check_names=False,
            check_exact=True,
        )


def test_fenwick_cached_total_matches_prefix_sum_under_appends_and_updates():
    rng = np.random.default_rng(20260728)
    tree = prestate_module._FenwickTree()
    values: list[int] = []

    for _ in range(200):
        if not values or rng.random() < 0.35:
            value = int(rng.integers(0, 100))
            values.append(value)
            tree.append(value)
        else:
            position = int(rng.integers(0, len(values)))
            delta = int(rng.integers(-values[position], 50))
            values[position] += delta
            tree.add(position + 1, delta)

        assert tree.total == sum(values)
        assert tree.total == tree.prefix_sum(tree.size)


def test_event_prestate_schema_is_evidence_only_and_pre_only():
    frame = build_event_prestate(_causal_windows(), top_n=2, trade_lookback_ms=1000, replay_options=ReplayOptions())

    assert tuple(frame.columns) == EVENT_PRESTATE_COLUMNS
    assert frame[["seq", "event_leg"]].values.tolist() == [
        [10, "order"],
        [11, "cancel"],
        [12, "trade_bid"],
        [12, "trade_ask"],
        [13, "order"],
        [14, "order"],
        [15, "order"],
    ]
    assert not set(frame["seq"]).intersection({1, 2, 3, 100})
    assert all(column.endswith("_pre") for column in PRE_STATE_FEATURE_COLUMNS)
    assert not any("_post" in column for column in frame.columns)
    assert "qty_ahead_pre" in frame.columns
    source = inspect.getsource(build_event_prestate)
    assert "snapshot.snapshot" not in source


def test_pair_candidate_prestate_projection_is_exact() -> None:
    full = build_event_prestate(_causal_windows(), top_n=2, replay_options=ReplayOptions())
    expected = (
        full.loc[
            full["event_leg"].isin(PAIR_CANDIDATE_PRESTATE_LEGS),
            list(PAIR_CANDIDATE_PRESTATE_COLUMNS),
        ]
        .reset_index(drop=True)
        .copy()
    )
    expected.attrs.update(full.attrs)

    actual = build_event_prestate(
        _causal_windows(),
        top_n=2,
        projected_columns=PAIR_CANDIDATE_PRESTATE_COLUMNS,
        emitted_event_legs=PAIR_CANDIDATE_PRESTATE_LEGS,
        replay_options=ReplayOptions(),
    )

    pd.testing.assert_frame_equal(expected, actual, check_exact=True)
    assert expected.attrs == actual.attrs


def test_single_trade_leg_projection_is_exact() -> None:
    columns = (
        "seq",
        "event_leg",
        "action_order_id",
        "bid_depth_topn_pre",
        "ask_depth_topn_pre",
    )
    full = build_event_prestate(_causal_windows(), top_n=2, replay_options=ReplayOptions())
    expected = (
        full.loc[
            full["event_leg"].isin(("order", "trade_bid", "cancel")),
            list(columns),
        ]
        .reset_index(drop=True)
        .copy()
    )
    expected.attrs.update(full.attrs)

    actual = build_event_prestate(
        _causal_windows(),
        top_n=2,
        projected_columns=columns,
        emitted_event_legs=("order", "trade_bid", "cancel"),
        replay_options=ReplayOptions(),
    )

    pd.testing.assert_frame_equal(expected, actual, check_exact=True)
    assert expected.attrs == actual.attrs


@pytest.mark.parametrize("accelerated", [False, True])
def test_topn_boundary_projection_matches_full_book_prices(accelerated):
    if accelerated and not acceleration_available():
        pytest.skip("requires the Linux numeric replay runtime")
    from algobench.event_prestate import TOPN_BOUNDARY_COLUMNS
    full = build_event_prestate(_causal_windows(), top_n=5, accelerated=False,
        replay_options=ReplayOptions())
    projected = build_event_prestate(_causal_windows(), top_n=5, accelerated=accelerated,
        projected_columns=("seq", "event_leg", *TOPN_BOUNDARY_COLUMNS), replay_options=ReplayOptions())
    for side, reduce in (("bid", np.min), ("ask", np.max)):
        books = full[f"{side}_prices_topn_pre"]
        np.testing.assert_array_equal(projected[f"{side}_topn_count_pre"], [len(book) for book in books])
        np.testing.assert_array_equal(projected[f"{side}_topn_boundary_pre"],
            [float(reduce(book)) if len(book) else np.nan for book in books])


@pytest.mark.parametrize('top_n', [1,2,5])
def test_scalar_topn_buffers_keep_exact_pre_and_post_states(top_n, monkeypatch):
    import algobench.event_prestate_accel as module
    from algobench.event_prestate import TOPN_BOUNDARY_COLUMNS
    rows=[]
    for level in range(6):
        for side,seq,price in [('B',level*2+1,100-level),('S',level*2+2,110+level)]:
            rows.append(_event(seq,'09:29:59.970','order',order_id=seq,
                qty=100,price_tick=price,side=side,ord_type='L'))
    rows.extend([
        _event(13,'09:30:00.000','order',order_id=13,qty=20,price_tick=99,side='B',ord_type='L'),
        _event(14,'09:30:00.010','cancel',order_id=1,qty=100),
        _event(15,'09:30:00.020','cancel',order_id=2,qty=100),
        _event(16,'09:30:00.030','order',order_id=16,qty=30,price_tick=109,side='S',ord_type='L'),
        _event(17,'09:30:00.040','cancel',order_id=13,qty=20)])
    rows.extend(_event(18+i,f'09:30:00.{50+i:03d}','cancel',order_id=oid,qty=100)
        for i,oid in enumerate(range(3,13)))
    windows=split_event_windows(pd.DataFrame(rows))
    options=ReplayOptions()
    full = build_event_prestate(windows,top_n=top_n,accelerated=False,
        replay_options=options,capture_post=True)
    columns=('seq','event_leg',*TOPN_BOUNDARY_COLUMNS,'bid_depth_topn_pre',
        'ask_depth_topn_pre','book_imbalance_pre','microprice_tick_pre')
    kernel=module._compiled_replay if acceleration_available() else module._compiled_replay_impl
    widths=[]
    def replay(*args):
        output=kernel(*args)
        widths.append((args[15],tuple(output[i].shape[1] for i in (8,9,10,11,16,17,18,19))))
        return output
    monkeypatch.setattr(module,'NUMBA_EVENT_PRESTATE_AVAILABLE',True)
    monkeypatch.setattr(module,'_compiled_replay',replay)
    projected=build_event_prestate(windows,top_n=top_n,accelerated=True,
        projected_columns=columns,replay_options=options,capture_post=True)
    def expected(frame):
        frame=frame.copy()
        for side in ('bid','ask'):
            books=frame[f'{side}_prices_topn_pre']
            frame[f'{side}_topn_count_pre']=[len(book) for book in books]
            frame[f'{side}_topn_boundary_pre']=[float(book[-1]) if len(book) else np.nan for book in books]
        return frame.loc[:,list(columns)]
    pd.testing.assert_frame_equal(projected,expected(full),check_exact=True)
    assert widths==[(-top_n,(1,)*8)]
    post=projected.attrs['szse_post_state_frame']
    reference=full.attrs['szse_post_state_frame'].frame
    pd.testing.assert_frame_equal(post.project(columns),expected(reference),check_exact=True)
    assert len(widths)==1
    pd.testing.assert_frame_equal(post.frame,reference,check_exact=True)
    assert widths[-1]==(top_n,(top_n,)*8)


def test_order_prestate_excludes_the_current_order_and_restores_context_book():
    row = _row(build_event_prestate(_causal_windows(), top_n=2, replay_options=ReplayOptions()), 10, "order")

    assert row["best_bid_tick_pre"] == 99
    assert row["best_ask_tick_pre"] == 102
    assert row["best_bid_qty_pre"] == 90
    assert row["best_ask_qty_pre"] == 70
    assert row["bid_prices_topn_pre"] == [99]
    assert row["bid_qty_topn_pre"] == [90]
    assert row["ask_prices_topn_pre"] == [102]
    assert row["ask_qty_topn_pre"] == [70]
    assert row["bid_depth_topn_pre"] == row["bid_depth_total_pre"] == 90
    assert row["ask_depth_topn_pre"] == row["ask_depth_total_pre"] == 70
    assert row["spread_ticks_pre"] == 3
    assert row["same_best_qty_pre"] == 90
    assert row["opponent_best_qty_pre"] == 70
    assert row["same_depth_topn_pre"] == 90
    assert row["opponent_depth_topn_pre"] == 70
    assert row["book_imbalance_pre"] == pytest.approx(0.125)
    assert row["microprice_tick_pre"] == pytest.approx(100.6875)
    assert row["price_level_qty_pre"] == 0
    assert row["last_trade_direction_pre"] == 0
    assert row["last_trade_qty_pre"] == 0
    assert row["recent_trade_count_pre"] == 0
    assert row["trade_intensity_pre"] == 0.0


def test_cancel_and_trade_prestate_are_sampled_before_the_current_reduction():
    frame = build_event_prestate(_causal_windows(), top_n=2, replay_options=ReplayOptions())
    cancel = _row(frame, 11, "cancel")
    trade_bid = _row(frame, 12, "trade_bid")
    trade_ask = _row(frame, 12, "trade_ask")

    # The just-arrived order is visible to the next event in full.
    assert cancel["best_bid_tick_pre"] == 102
    assert cancel["best_bid_qty_pre"] == 50
    assert cancel["price_level_qty_pre"] == 50

    # The cancel has reduced 50 -> 30, but the current trade has not yet
    # reduced either side from 30/70 to 20/60.
    assert trade_bid["best_bid_qty_pre"] == 30
    assert trade_bid["best_ask_qty_pre"] == 70
    assert trade_bid["price_level_qty_pre"] == 30
    assert trade_ask["price_level_qty_pre"] == 70
    assert trade_bid["last_trade_qty_pre"] == 0
    assert trade_bid["recent_trade_count_pre"] == 0
    assert trade_bid["recent_trade_qty_pre"] == 0


def test_recent_trade_state_updates_only_after_the_trade():
    later = _row(build_event_prestate(_causal_windows(), top_n=2, replay_options=ReplayOptions()), 13, "order")

    assert later["best_bid_qty_pre"] == 20
    assert later["best_ask_qty_pre"] == 60
    assert later["price_level_qty_pre"] == 60
    assert later["last_trade_side_pre"] == "B"
    assert later["last_trade_direction_pre"] == 1
    assert later["last_trade_qty_pre"] == 10
    assert later["recent_trade_count_pre"] == 1
    assert later["recent_trade_qty_pre"] == 10
    assert later["trade_intensity_pre"] == 10.0


def test_m_and_u_amount_references_use_action_before_bbo():
    frame = build_event_prestate(_causal_windows(), top_n=2, replay_options=ReplayOptions())
    market = _row(frame, 14, "order")
    own_best = _row(frame, 15, "order")

    assert market["ord_type"] == "M"
    assert market["price_tick"] == 0
    assert market["amount_reference_price_tick_pre"] == 102
    assert market["amount_reference_reason_pre"] == "opponent_bbo"
    assert pd.isna(market["qty_ahead_pre"])
    assert bool(market["count_eligible_pre"])
    assert bool(market["qty_eligible_pre"])
    assert bool(market["amount_eligible_pre"])

    assert own_best["ord_type"] == "U"
    assert own_best["price_tick"] == 0
    assert own_best["amount_reference_price_tick_pre"] == 102
    assert own_best["amount_reference_reason_pre"] == "same_side_bbo"
    assert own_best["price_level_qty_pre"] == 100
    assert own_best["qty_ahead_pre"] == 100
    assert bool(own_best["amount_eligible_pre"])


def test_missing_special_order_reference_only_excludes_amount():
    windows = split_event_windows(
        pd.DataFrame(
            [
                _event(1, "09:29:59.999", "order", order_id=1, qty=100, price_tick=99, side="B", ord_type="L"),
                _event(10, "09:30:00.000", "order", order_id=10, qty=20, price_tick=0, side="B", ord_type="M"),
                _event(11, "09:30:00.010", "order", order_id=11, qty=20, price_tick=0, side="B", ord_type="U"),
                _event(12, "09:30:00.020", "order", order_id=12, qty=20, price_tick=0, side="S", ord_type="U"),
            ]
        )
    )
    frame = build_event_prestate(windows, replay_options=ReplayOptions())
    market = _row(frame, 10, "order")
    buy_u = _row(frame, 11, "order")
    sell_u = _row(frame, 12, "order")

    assert pd.isna(market["amount_reference_price_tick_pre"])
    assert market["amount_reference_reason_pre"] == "missing_opponent_bbo"
    assert bool(market["count_eligible_pre"])
    assert bool(market["qty_eligible_pre"])
    assert not bool(market["amount_eligible_pre"])

    assert buy_u["amount_reference_price_tick_pre"] == 99
    assert bool(buy_u["amount_eligible_pre"])
    assert pd.isna(sell_u["amount_reference_price_tick_pre"])
    assert sell_u["amount_reference_reason_pre"] == "missing_same_side_bbo"
    assert bool(sell_u["count_eligible_pre"])
    assert bool(sell_u["qty_eligible_pre"])
    assert not bool(sell_u["amount_eligible_pre"])


def test_qty_ahead_price_time_fifo_is_updated_before_every_action():
    windows = split_event_windows(
        pd.DataFrame(
            [
                _event(1, "09:29:59.980", "order", order_id=1, qty=60, price_tick=100, side="B", ord_type="L"),
                _event(2, "09:29:59.990", "order", order_id=900, qty=300, price_tick=101, side="S", ord_type="L"),
                _event(10, "09:30:00.000", "order", order_id=10, qty=100, price_tick=100, side="B", ord_type="L"),
                _event(11, "09:30:00.010", "order", order_id=11, qty=40, price_tick=100, side="B", ord_type="L"),
                # A partial fill of the front order advances both later orders.
                _event(12, "09:30:00.020", "trade", bid_id=1, ask_id=900, qty=20, price_tick=101),
                _event(13, "09:30:00.030", "cancel", order_id=10, qty=10),
                # A front cancellation shortens the queue again.
                _event(14, "09:30:00.040", "cancel", order_id=1, qty=15),
                _event(15, "09:30:00.050", "trade", bid_id=10, ask_id=900, qty=10, price_tick=101),
                _event(16, "09:30:00.060", "cancel", order_id=10, qty=80),
                # A same-price repost is a new order and must join behind id=11.
                _event(17, "09:30:00.070", "order", order_id=12, qty=50, price_tick=100, side="B", ord_type="L"),
                _event(18, "09:30:00.080", "cancel", order_id=11, qty=40),
                # A better-priced order has all live price-100 quantity ahead.
                _event(19, "09:30:00.090", "order", order_id=13, qty=30, price_tick=99, side="B", ord_type="L"),
            ]
        )
    )

    frame = build_event_prestate(windows, replay_options=ReplayOptions())

    assert [
        (_row(frame, seq, leg)["qty_ahead_pre"])
        for seq, leg in [
            (10, "order"),
            (11, "order"),
            (12, "trade_bid"),
            (13, "cancel"),
            (14, "cancel"),
            (15, "trade_bid"),
            (16, "cancel"),
            (17, "order"),
            (18, "cancel"),
            (19, "order"),
        ]
    ] == [60, 160, 0, 40, 0, 25, 25, 65, 25, 75]
    assert _row(frame, 12, "trade_ask")["qty_ahead_pre"] == 0
    assert _row(frame, 15, "trade_ask")["qty_ahead_pre"] == 0


def test_numeric_topn_lists_preserve_prefixes_and_wide_integers():
    from algobench.event_prestate_accel import _topn_lists
    values = np.asarray([[2**53+9,2**63-1,-7],[0,5,6],[8,9,10],[11,12,13]], dtype=np.int64)
    counts = np.asarray([3,0,1,2],dtype=np.int64)
    actual = _topn_lists(values,counts)
    assert actual == [values[i,:counts[i]].tolist() for i in range(len(values))]
    assert all(type(value) is int for row in actual for value in row)
    assert _topn_lists(values[:0],counts[:0]) == []
    assert _topn_lists(np.empty((2,0),dtype=np.int64),np.zeros(2,dtype=np.int64)) == [[],[]]
