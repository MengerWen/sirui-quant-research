from __future__ import annotations

import numpy as np
import pandas as pd

from algobench.formal_recovery import build_recovery_primitives


def recovery_case() -> tuple[pd.DataFrame, pd.DataFrame]:
    frame = pd.DataFrame({
        "event_pos": np.arange(6), "seq": np.arange(10, 16),
        "ts": pd.Timestamp("2026-04-22 09:30") + pd.to_timedelta([0, .1, 2, 2.1, 2.2, 2.3], unit="s"),
        "event_leg": ["trade_bid", "other", "trade_bid", "other", "order", "other"],
        "action_side": ["B"] * 6, "action_order_id": np.arange(100, 106),
        "ord_type": ["L"] * 6, "price_tick": [100.] * 6, "qty": [100.] * 6,
        "amount_reference_price_tick_pre": [100.] * 6,
        "bid_depth_topn_pre": [200., 100., 180., 140., 140., 170.],
        "ask_depth_topn_pre": [100.] * 6,
        "bid_prices_topn_pre": [[100, 99, 98, 97, 96]] * 6,
        "ask_prices_topn_pre": [[102, 103, 104, 105, 106]] * 6,
    })
    shocks = pd.DataFrame({
        "shock_event_pos": [0, 2], "shock_seq": [10, 12],
        "shock_ts": frame.ts.iloc[[0, 2]].to_numpy(),
        "response_side": ["B", "B"], "liquidity_shock_strength": [.8, .6],
    })
    return frame, shocks


def test_recovery_selects_discounted_shock_and_its_depletion() -> None:
    frame, shocks = recovery_case()
    result = build_recovery_primitives(frame, shocks)
    assert result.order_ids.tolist() == [104]
    assert result.shock_event_positions.tolist() == [2]
    np.testing.assert_allclose(result.depletion, [40.])
    np.testing.assert_allclose(result.added_depth, [30.])
    assert result.observed.tolist() == [True]


def test_recovery_zero_addition_retains_observable_positive_depletion() -> None:
    frame, shocks = recovery_case()
    frame.loc[5, "bid_depth_topn_pre"] = 140.
    result = build_recovery_primitives(frame, shocks)
    assert result.observed[0] and result.depletion[0] == 40 and result.added_depth[0] == 0


def test_recovery_missing_shock_feed_is_not_an_observed_zero() -> None:
    frame, shocks = recovery_case()
    assert not build_recovery_primitives(frame, pd.DataFrame()).observed.any()
    assert not build_recovery_primitives(frame, shocks.drop(columns="liquidity_shock_strength")).observed.any()


def test_recovery_missing_depth_and_unconfirmed_poststate_are_unobservable() -> None:
    frame, shocks = recovery_case()
    frame.loc[3, "bid_depth_topn_pre"] = np.nan
    assert not build_recovery_primitives(frame, shocks).observed[0]
    frame, shocks = recovery_case()
    assert not build_recovery_primitives(frame.iloc[:-1], shocks).observed[0]


def test_recovery_visible_addition_is_capped_by_actual_submitted_quantity() -> None:
    frame, shocks = recovery_case()
    frame.loc[4, "qty"] = 5.
    assert build_recovery_primitives(frame, shocks).added_depth[0] == 5.


def test_visible_depth_handles_book_width_side_market_orders_and_missing_prices():
    from algobench.formal_recovery import _visible_submitted_depth
    orders = pd.DataFrame({"ord_type": ["L", "L", "L", "L", "M", "U", "L"],
        "qty": [10.] * 7, "price_tick": [95., 95., 105., 106., np.nan, 100., np.nan],
        "bid_prices_topn_pre": [[100, 99, 98, 97, 96], [100, 99], [], [], [], [np.nan], [100]],
        "ask_prices_topn_pre": [[], [], [102, 103, 104, 105, 106], [102, 103, 104, 105, 106], [], [], []]})
    result = _visible_submitted_depth(orders, np.array([0, 0, 1, 1, 0, 0, 0]))
    np.testing.assert_allclose(result, [0., 10., 10., 10., 0., np.nan, np.nan], equal_nan=True)


def test_recovery_numba_matches_independent_reference_and_row_permutation() -> None:
    frame, shocks = recovery_case()
    fast = build_recovery_primitives(frame, shocks)
    slow = build_recovery_primitives(frame.sample(frac=1, random_state=3), shocks.iloc[::-1], reference=True)
    np.testing.assert_array_equal(fast.shock_event_positions, slow.shock_event_positions)
    np.testing.assert_array_equal(fast.observed, slow.observed)
    np.testing.assert_array_equal(fast.depletion, slow.depletion)


def test_numeric_book_boundaries_preserve_visible_quantity_and_recovery():
    from algobench.formal_recovery import _visible_submitted_depth
    rng = np.random.default_rng(20260908)
    n = 3000
    orders = pd.DataFrame(dict(ord_type=rng.choice(["L", "M", "U"], n),
        qty=rng.choice([0., 10., np.nan, -1.], n),
        price_tick=rng.choice([95., 100., 106., np.nan, 0.], n)))
    for side in ("bid", "ask"):
        books = [rng.integers(90, 111, size=width).tolist() for width in rng.integers(0, 8, n)]
        orders[f"{side}_prices_topn_pre"] = books
    sides = rng.integers(-1, 2, n)
    expected = _visible_submitted_depth(orders, sides)
    def project(frame):
        frame = frame.copy()
        for side in ("bid", "ask"):
            books = frame.pop(f"{side}_prices_topn_pre")
            frame[f"{side}_count_topn_pre"] = [len(book) for book in books]
            frame[f"{side}_worst_price_topn_pre"] = [
                (min(book) if side == "bid" else max(book)) if len(book) else np.nan for book in books]
        return frame
    np.testing.assert_array_equal(_visible_submitted_depth(project(orders), sides), expected)
    frame, shocks = recovery_case()
    expected_recovery = build_recovery_primitives(frame, shocks)
    actual_recovery = build_recovery_primitives(project(frame), shocks)
    for name in expected_recovery.__dataclass_fields__:
        np.testing.assert_array_equal(getattr(actual_recovery, name), getattr(expected_recovery, name))
