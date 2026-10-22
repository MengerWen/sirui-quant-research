from __future__ import annotations

import pandas as pd
import pytest

from algobench.event_prestate import (
    attach_lagged_opponent_depth,
    build_depth_checkpoints,
    build_event_prestate,
)
from algobench.event_prestate_accel import (
    acceleration_available,
    attach_lagged_opponent_depth_accelerated,
    build_event_prestate_with_depth_accelerated,
    count_lagged_opponent_depth_accelerated,
)
from algobench.event_windows import canonicalize_event_block, split_event_windows


DAY = "2026-04-01"


def _event(seq: int, time: str, etype: str, **values) -> dict[str, object]:
    row = {
        "channel_no": 1,
        "seq": seq,
        "ts": pd.Timestamp(f"{DAY} {time}"),
        "etype": etype,
        "code": "000001",
        "side": "",
        "price_tick": 0,
        "qty": 0,
        "order_id": 0,
        "bid_id": 0,
        "ask_id": 0,
        "ord_type": "",
    }
    row.update(values)
    return row


def _windows():
    events = pd.DataFrame(
        [
            _event(1, "09:29:59.000", "order", order_id=1, side="B", price_tick=99, qty=100, ord_type="L"),
            _event(2, "09:29:59.100", "order", order_id=2, side="S", price_tick=101, qty=200, ord_type="L"),
            _event(3, "09:29:59.200", "order", order_id=3, side="S", price_tick=102, qty=300, ord_type="L"),
            _event(4, "09:30:00.000", "order", order_id=4, side="B", price_tick=101, qty=200, ord_type="L"),
            _event(5, "09:30:00.000", "trade", bid_id=4, ask_id=2, price_tick=101, qty=50),
            _event(6, "09:30:00.100", "cancel", order_id=2, qty=50),
            _event(7, "09:30:00.200", "order", order_id=7, side="S", price_tick=100, qty=75, ord_type="L"),
        ]
    )
    return split_event_windows(canonicalize_event_block(events))


def _order(seq: int = 4, ts: str = "09:30:00.000") -> pd.DataFrame:
    return pd.DataFrame(
        {
            "date": [DAY],
            "code": ["000001"],
            "channel_no": [1],
            "side": ["B"],
            "submit_seq": [seq],
            "submit_ts": [pd.Timestamp(f"{DAY} {ts}")],
            "submit_qty": [200],
        }
    )


def test_second_level_prices_follow_channel_sequence() -> None:
    checkpoints = build_depth_checkpoints(_windows())
    before = checkpoints.loc[checkpoints["seq"].eq(3)].iloc[0]
    after = checkpoints.loc[checkpoints["seq"].eq(7)].iloc[0]
    assert (before["best_ask_tick"], before["second_ask_tick"]) == (101, 102)
    assert (after["best_ask_tick"], after["second_ask_tick"]) == (100, 101)


def test_lagged_depth_uses_state_effective_at_target_time() -> None:
    result = attach_lagged_opponent_depth(
        _order(ts="09:30:00.200"), build_depth_checkpoints(_windows()), offsets_ms=[-100, 0]
    )
    assert result.loc[0, "opponent_best_qty_lag_m100ms"] == 100
    assert result.loc[0, "opponent_best_qty_lag_z0ms"] == 100


def test_lagged_depth_does_not_use_nearest_order_snapshot() -> None:
    result = attach_lagged_opponent_depth(
        _order(ts="09:30:00.150"), build_depth_checkpoints(_windows()), offsets_ms=[0]
    )
    assert result.loc[0, "opponent_best_qty_lag_z0ms"] == 100


def test_same_timestamp_is_resolved_by_event_sequence() -> None:
    result = attach_lagged_opponent_depth(
        _order(seq=5), build_depth_checkpoints(_windows()), offsets_ms=[0]
    )
    assert result.loc[0, "opponent_best_qty_lag_z0ms"] == 200


def test_future_offsets_are_marked_descriptive_only() -> None:
    result = attach_lagged_opponent_depth(
        _order(), build_depth_checkpoints(_windows()), offsets_ms=[-100, 100]
    )
    assert not result.loc[0, "lag_descriptive_only_lag_m100ms"]
    assert result.loc[0, "lag_descriptive_only_lag_p100ms"]
    assert result.attrs["positive_offsets_descriptive_only"] is True


def test_missing_history_and_missing_second_level_are_explicit() -> None:
    checkpoints = build_depth_checkpoints(_windows())
    result = attach_lagged_opponent_depth(_order(), checkpoints, offsets_ms=[-5000, 0])
    assert not result.loc[0, "lag_observable_lag_m5000ms"]
    assert pd.isna(result.loc[0, "opponent_best_qty_lag_m5000ms"])
    one_level = checkpoints.loc[checkpoints["seq"].eq(2)].iloc[0]
    assert pd.isna(one_level["second_ask_tick"])


@pytest.mark.skipif(not acceleration_available(), reason="数值深度检查点需要 Numba")
def test_one_pass_compact_checkpoints_match_dataframe_reference() -> None:
    windows = _windows()
    columns = (
        "date",
        "code",
        "channel_no",
        "seq",
        "event_leg",
        "action_order_id",
        "action_side",
        "ord_type",
        "price_tick",
        "best_bid_tick_pre",
        "best_ask_tick_pre",
        "opponent_best_qty_pre",
        "bid_prices_topn_pre",
        "ask_prices_topn_pre",
        "pre_state_complete_pre",
    )
    accelerated = build_event_prestate_with_depth_accelerated(
        windows,
        top_n=2,
        event_prestate_columns=columns,
    )
    assert accelerated is not None
    prestate, compact = accelerated
    expected_prestate = build_event_prestate(
        windows,
        top_n=2,
        projected_columns=columns,
        emitted_event_legs=("order",),
    )
    pd.testing.assert_frame_equal(prestate, expected_prestate)
    orders = pd.concat(
        [
            _order(seq=4, ts="09:30:00.000"),
            _order(seq=5, ts="09:30:00.000"),
            _order(seq=7, ts="09:30:00.200"),
        ],
        ignore_index=True,
    )
    offsets = (-5000, -100, 0, 100)
    expected = attach_lagged_opponent_depth(
        orders,
        build_depth_checkpoints(windows),
        offsets_ms=offsets,
    )
    actual = attach_lagged_opponent_depth_accelerated(
        orders,
        compact,
        offsets_ms=offsets,
    )
    lag_columns = [
        column
        for column in expected
        if column.startswith("opponent_") or column.startswith("lag_")
    ]
    pd.testing.assert_frame_equal(actual[lag_columns], expected[lag_columns])
    counts = count_lagged_opponent_depth_accelerated(
        orders,
        compact,
        offsets_ms=offsets,
    ).set_index("offset_ms")
    for offset in offsets:
        token = f"lag_{'m' if offset < 0 else 'p' if offset > 0 else 'z'}{abs(offset)}ms"
        observable = expected[f"lag_observable_{token}"].astype(bool)
        q = expected.loc[observable, "submit_qty"]
        d = expected.loc[observable, f"opponent_best_qty_{token}"]
        assert counts.loc[offset, "eligible_orders"] == len(expected)
        assert counts.loc[offset, "observable_orders"] == int(observable.sum())
        assert counts.loc[offset, "q_lt_d_orders"] == int((q < d).sum())
        assert counts.loc[offset, "q_eq_d_orders"] == int((q == d).sum())
        assert counts.loc[offset, "q_gt_d_orders"] == int((q > d).sum())


@pytest.mark.skipif(not acceleration_available(), reason="数值深度检查点需要 Numba")
def test_checkpoint_only_replay_matches_full_emission():
    import numpy as np
    windows = _windows()
    common = dict(top_n=5, include_future=False, checkpoint_top_n=5)
    full = build_event_prestate_with_depth_accelerated(windows, event_prestate_columns=('seq',), **common)
    compact = build_event_prestate_with_depth_accelerated(windows, event_prestate_columns=(), emitted_event_legs=(), **common)
    assert compact[0].empty
    for name in ('ts_ns', 'seq', 'values'):
        np.testing.assert_array_equal(getattr(compact[1], name), getattr(full[1], name))
