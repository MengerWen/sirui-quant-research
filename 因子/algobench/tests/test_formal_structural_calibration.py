from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

import algobench.formal_structural_calibration as structural_calibration
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.formal_lifecycle import build_formal_lifecycle
from algobench.formal_structural_calibration import (
    PARAMETER_GROUP_IDS,
    StockMetadata,
    StructuralCalibrationParameters,
    _f42_best_responses,
    _global_positive_matching_pairs,
    _p03_depletions_python,
    _ragged_window_pairs,
    best_positive_per_anchor,
    build_f40_candidates,
    build_f40_trade_episodes,
    complete_v32,
    f16_priority_raw_observations,
    global_positive_matching,
    matching_path_lengths,
    p03_depletions,
    simple_path_bottlenecks,
    two_sided_best_depth,
)


def test_v2_schema_contains_exactly_nine_parameter_groups() -> None:
    assert PARAMETER_GROUP_IDS == (
        "f16_priority_scales",
        "f31_bottleneck_threshold",
        "f40_matching_gates",
        "lambda40",
        "lambda42",
        "f85_depth_scale",
        "lambda_RV",
        "z12_depth_scales",
        "p03_depletion_scale",
    )


def test_f16_queue_and_price_observations_are_not_mixed() -> None:
    edges = pd.DataFrame(
        {
            "cancel_order_id": [1, 2],
            "cancel_seq": [10, 20],
            "replacement_order_id": [3, 4],
            "directed_price_change_ticks": [0.0, 2.0],
        }
    )
    cancel = pd.DataFrame(
        {"action_order_id": [1, 2], "seq": [10, 20], "qty_ahead_pre": [100.0, 30.0]}
    )
    orders = pd.DataFrame(
        {"action_order_id": [3, 4], "qty_ahead_pre": [25.0, 999.0]}
    )
    queue, price, observable = f16_priority_raw_observations(edges, cancel, orders)
    np.testing.assert_allclose(queue[np.isfinite(queue)], [0.75])
    np.testing.assert_allclose(price[np.isfinite(price)], [2.0])
    assert observable.tolist() == [True, True]


def test_f16_missing_prestate_is_unobservable_instead_of_raising() -> None:
    edges = pd.DataFrame(
        {
            "cancel_order_id": [1],
            "cancel_seq": [10],
            "replacement_order_id": [2],
            "directed_price_change_ticks": [0.0],
        }
    )
    cancel = pd.DataFrame(
        {"action_order_id": [1], "seq": [10], "qty_ahead_pre": [100.0]}
    )
    orders = pd.DataFrame(
        {
            "action_order_id": pd.Series([2], dtype="Int64"),
            "qty_ahead_pre": pd.Series([pd.NA], dtype="Float64"),
        }
    )
    queue, price, observable = f16_priority_raw_observations(edges, cancel, orders)
    assert np.isnan(queue[0])
    assert np.isnan(price[0])
    assert observable.tolist() == [False]


@pytest.mark.parametrize('dtype',['int64','float64','Int64'])
@pytest.mark.parametrize('large',[False,True])
def test_f16_numeric_key_preparation_matches_scalar_lookup_with_missing_and_duplicates(dtype,large):
    from algobench.formal_structural_calibration import build_f16_priority_primitives
    offset=2**53+3 if large else 0
    edges=pd.DataFrame(dict(cancel_order_id=[offset+1,offset+2,offset+1,offset+9],
        cancel_seq=[10,20,10,30],replacement_order_id=[offset+3,offset+4,offset+3,offset+5],
        directed_price_change_ticks=[0.,2.,-1.,0.]))
    for name in ('cancel_order_id','cancel_seq','replacement_order_id'):
        edges[name]=edges[name].astype(dtype)
    if dtype=='Int64':edges.loc[3,'replacement_order_id']=pd.NA
    cancel=pd.DataFrame(dict(action_order_id=[offset+1,offset+2,offset+1],seq=[10,20,10],
        qty_ahead_pre=[120.,30.,100.]))
    orders=pd.DataFrame(dict(action_order_id=[offset+3,offset+4,offset+3],qty_ahead_pre=[25.,pd.NA,90.]))
    expected=build_f16_priority_primitives(edges.astype({name:object for name in
        ('cancel_order_id','cancel_seq','replacement_order_id')}),cancel,orders)
    actual=build_f16_priority_primitives(edges,cancel,orders)
    for name in expected.__dataclass_fields__:
        a,b=getattr(expected,name),getattr(actual,name)
        assert a.dtype==b.dtype and a.tobytes()==b.tobytes()


def test_f31_uses_only_causal_simple_path_bottlenecks() -> None:
    edges = pd.DataFrame(
        {
            "cancel_order_id": [1, 2, 10, 11],
            "cancel_seq": [2, 4, 2, 3],
            "replacement_order_id": [2, 3, 12, 12],
            "replacement_submit_seq": [3, 5, 4, 5],
            "edge_score": [0.8, 0.2, 0.9, 0.7],
        }
    )
    np.testing.assert_allclose(simple_path_bottlenecks(edges), [0.2])


def test_f40_episodes_use_consumed_qty_and_skip_unrelated_successor() -> None:
    lifecycle = pd.DataFrame(
        {
            "order_id": [1, 2, 3],
            "side": ["B", "B", "B"],
            "ord_type": ["L", "L", "L"],
            "submit_seq": [1, 20, 30],
            "submit_ts": pd.to_datetime(["2026-04-22 09:30:00", "2026-04-22 09:30:01", "2026-04-22 09:30:02"]),
            "submit_price_tick": [100.0, 80.0, 100.0],
            "submit_qty": [1_000.0, 1.0, 100.0],
            "trade_events": [
                [
                    {"seq": 10, "ts": pd.Timestamp("2026-04-22 09:30:00.5"), "qty": 40, "price_tick": 100},
                    {"seq": 11, "ts": pd.Timestamp("2026-04-22 09:30:00.6"), "qty": 60, "price_tick": 100},
                ],
                [],
                [],
            ],
        }
    )
    episodes, wall, event = build_f40_trade_episodes(
        lifecycle, episode_wall_seconds=1.0, episode_event_gap=5
    )
    assert episodes.iloc[0]["consumed_qty"] == 100.0
    np.testing.assert_allclose(wall, [0.1])
    np.testing.assert_allclose(event, [1.0])
    candidates, _ = build_f40_candidates(
        episodes,
        lifecycle,
        StructuralCalibrationParameters(f40_search_wall_seconds=3.0),
    )
    assert set(candidates["replacement_order_id"]) == {2, 3}
    best = candidates.sort_values("W", ascending=False).iloc[0]
    assert best["replacement_order_id"] == 3


def test_f40_episode_wall_samples_preserve_nanosecond_precision() -> None:
    start = pd.Timestamp("2026-04-22 09:30:00")
    lifecycle = pd.DataFrame(
        {
            "order_id": [1],
            "side": ["B"],
            "ord_type": ["L"],
            "submit_price_tick": [100.0],
            "trade_events": [[
                {"seq": 10, "ts": start, "qty": 1.0, "price_tick": 100.0},
                {
                    "seq": 11,
                    "ts": start + pd.Timedelta(nanoseconds=1_848_000_123),
                    "qty": 1.0,
                    "price_tick": 100.0,
                },
            ]],
        }
    )

    _, wall, _ = build_f40_trade_episodes(
        lifecycle,
        episode_wall_seconds=3.11,
        episode_event_gap=10,
    )

    assert wall[0] == 1_848_000_123 / 1e9


def test_f40_canonical_event_projection_matches_full_lifecycle() -> None:
    day = "2026-04-22"

    def event(
        seq: int,
        time_text: str,
        etype: str,
        *,
        order_id: int = 0,
        bid_id: int = 0,
        ask_id: int = 0,
        qty: int = 10,
        price_tick: int = 100,
        side: str = "",
        ord_type: str = "",
    ) -> dict[str, object]:
        return {
            "channel_no": 2014,
            "seq": seq,
            "ts": pd.Timestamp(f"{day} {time_text}"),
            "etype": etype,
            "code": "000001",
            "side": side,
            "price_tick": price_tick,
            "qty": qty,
            "order_id": order_id,
            "bid_id": bid_id,
            "ask_id": ask_id,
            "ord_type": ord_type,
            "vendor_aggressor_side_raw": pd.NA,
            "vendor_cancel_side_raw": pd.NA,
        }

    block = canonicalize_event_block(
        pd.DataFrame(
            [
                event(
                    1,
                    "09:29:59.998",
                    "order",
                    order_id=901,
                    price_tick=99,
                    side="B",
                    ord_type="L",
                ),
                event(
                    2,
                    "09:29:59.999",
                    "order",
                    order_id=900,
                    price_tick=101,
                    side="S",
                    ord_type="L",
                ),
                event(
                    10,
                    "09:30:00.000",
                    "order",
                    order_id=1,
                    price_tick=101,
                    side="B",
                    ord_type="L",
                ),
                event(
                    11,
                    "09:30:00.010",
                    "trade",
                    bid_id=1,
                    ask_id=900,
                    price_tick=101,
                    qty=3,
                ),
                event(
                    20,
                    "09:30:01.000",
                    "order",
                    order_id=2,
                    price_tick=99,
                    side="B",
                    ord_type="L",
                ),
                event(
                    21,
                    "09:30:01.010",
                    "trade",
                    bid_id=2,
                    ask_id=900,
                    price_tick=101,
                    qty=4,
                ),
                event(
                    22,
                    "09:30:01.020",
                    "trade",
                    bid_id=2,
                    ask_id=900,
                    price_tick=101,
                    qty=2,
                ),
            ]
        )
    )
    from test_formal_lifecycle import _diagnostic_lifecycle
    lifecycle = _diagnostic_lifecycle(split_event_windows(block))
    expected = build_f40_trade_episodes(
        lifecycle,
        episode_wall_seconds=1.0,
        episode_event_gap=5,
    )
    actual = build_f40_trade_episodes(
        lifecycle,
        episode_wall_seconds=1.0,
        episode_event_gap=5,
        canonical_events=block.frame,
    )

    pd.testing.assert_frame_equal(actual[0], expected[0], check_exact=True)
    np.testing.assert_array_equal(actual[1], expected[1])
    np.testing.assert_array_equal(actual[2], expected[2])


def test_f40_candidate_eligibility_matches_vectorized_contract():
    from algobench.formal_structural_calibration import _f40_eligible_pairs
    rng = np.random.default_rng(83117)
    size = 2000
    sequence = rng.integers(0, 10000, size).astype(float)
    price = rng.normal(100, 20, size)
    qty = rng.uniform(1, 1000, size)
    ids = np.arange(size, dtype=float)
    end_seq = rng.integers(0, 10000, size)
    episode_price = rng.normal(100, 20, size)
    consumed = rng.uniform(-10, 1000, size)
    sequence[:7] = [np.nan, np.inf, -np.inf, 0, 1, 2**53, 2**63]
    price[:6] = [np.nan, np.inf, -np.inf, 0, -0., np.nextafter(100., np.inf)]
    qty[:3] = [np.nan, np.inf, -np.inf]
    ids[:3] = [np.nan, np.inf, -np.inf]
    consumed[3:7] = [np.nan, np.inf, 0, -1]
    ep = np.r_[np.arange(size), rng.integers(0, size, 10000)]
    op = np.r_[np.arange(size), rng.integers(0, size, 10000)]
    for unit, event_limit, price_limit in ((1., 100., 2.), (.01, 10000., 500.), (2., 0., 0.)):
        with np.errstate(invalid="ignore", over="ignore"):
            gap = sequence[op] - end_seq[ep]
            distance = np.abs(price[op] - episode_price[ep]) / unit
            expected = (np.isfinite(gap) & (gap > 0) & np.isfinite(price[op])
                & np.isfinite(qty[op]) & np.isfinite(ids[op]) & np.isfinite(episode_price[ep])
                & np.isfinite(consumed[ep]) & (consumed[ep] > 0)
                & (gap <= event_limit) & (distance <= price_limit))
        actual, count = _f40_eligible_pairs(ep, op, sequence, price, qty, ids, end_seq,
            episode_price, consumed, unit, event_limit, price_limit)
        np.testing.assert_array_equal(actual, expected)
        assert count == np.count_nonzero(expected)


def test_ragged_window_pairs_preserve_each_bounded_interval() -> None:
    batches = list(
        _ragged_window_pairs(
            np.array([0, 3, 7, 7], dtype=np.int64),
            np.array([3, 7, 7, 10], dtype=np.int64),
            max_pairs=5,
        )
    )

    pairs = [
        (int(episode), int(order))
        for episodes, orders in batches
        for episode, order in zip(episodes, orders, strict=True)
    ]
    assert pairs == [
        (0, 0),
        (0, 1),
        (0, 2),
        (1, 3),
        (1, 4),
        (1, 5),
        (1, 6),
        (3, 7),
        (3, 8),
        (3, 9),
    ]
    assert all(len(episodes) <= 5 for episodes, _ in batches)


def test_ragged_window_pairs_split_one_large_interval() -> None:
    batches = list(
        _ragged_window_pairs(
            np.array([4], dtype=np.int64),
            np.array([17], dtype=np.int64),
            max_pairs=5,
        )
    )

    assert [len(episodes) for episodes, _ in batches] == [5, 5, 3]
    np.testing.assert_array_equal(
        np.concatenate([orders for _, orders in batches]),
        np.arange(4, 17, dtype=np.int64),
    )


@pytest.mark.parametrize("limit", [1, 7, 23, 250000])
def test_ragged_batches_match_ordered_interval_oracle(limit):
    rng = np.random.default_rng(20260908)
    for size in [0, 1, 71]:
        starts = rng.integers(-50, 200, size, dtype=np.int64)
        stops = starts + rng.integers(0, 40, size, dtype=np.int64)
        expected = [(i, j) for i, (a, b) in enumerate(zip(starts, stops)) for j in range(a, b)]
        batches = list(_ragged_window_pairs(starts, stops, max_pairs=limit))
        assert len(batches) == (len(expected) + limit - 1) // limit
        for k, (episodes, orders) in enumerate(batches):
            assert list(zip(episodes, orders)) == expected[k * limit:(k + 1) * limit]


@pytest.mark.parametrize("starts,stops,limit", [([0], [1], 0), ([0], [-1], 5), ([0, 1], [1], 5), ([[0]], [[1]], 5)])
def test_ragged_batches_reject_invalid_intervals(starts, stops, limit):
    with pytest.raises(ValueError):
        list(_ragged_window_pairs(starts, stops, max_pairs=limit))


@pytest.mark.parametrize("theta_qty", [0.001, 0.1069152039165119, 1., 1e300])
def test_f40_weight_envelope_preserves_complete_thresholded_graph(theta_qty):
    rng = np.random.default_rng(51219)
    base = pd.Timestamp("2026-01-13 09:30:00")
    orders = pd.DataFrame(dict(order_id=np.arange(200), side="B", ord_type="L",
        submit_seq=np.arange(200)+10, submit_ts=base+pd.to_timedelta(np.arange(200)+1, unit="ms"),
        submit_price_tick=rng.integers(10, 1000, 200).astype(float),
        submit_qty=np.exp(rng.uniform(-30, 30, 200))))
    episodes = pd.DataFrame(dict(episode_id=np.arange(8), side="B", end_seq=np.arange(8),
        end_ts=base, price_tick=rng.integers(10, 1000, 8).astype(float), consumed_qty=np.ones(8)))
    params = StructuralCalibrationParameters(theta_qty=theta_qty)
    full, anchors = build_f40_candidates(episodes, orders, params)
    positive = full.W.to_numpy()[full.W.to_numpy() > 0]
    thresholds = [np.nextafter(0., 1.), 1e-300, 1e-12, .034539461103939885, .5, 1., 2.]
    for value in positive[:3]:
        thresholds.extend([np.nextafter(value, 0.), value, np.nextafter(value, np.inf)])
    for threshold in thresholds:
        actual, current_anchors = build_f40_candidates(episodes, orders, params, minimum_weight=threshold)
        expected = full.loc[full.W > threshold].reset_index(drop=True)
        pd.testing.assert_frame_equal(actual, expected, check_exact=True, check_dtype=bool(len(expected)))
        assert actual.attrs["full_candidate_count"] == full.attrs["full_candidate_count"]
        for name in anchors:
            np.testing.assert_array_equal(current_anchors[name], anchors[name])


def test_f40_candidate_anchors_preserve_episode_order_across_sides() -> None:
    base = pd.Timestamp("2026-04-22 09:30:00")
    episodes = pd.DataFrame(
        {
            "episode_id": [1, 2],
            "side": ["S", "B"],
            "price_tick": [101.0, 100.0],
            "end_seq": [10, 20],
            "end_ts": [base, base],
            "consumed_qty": [10.0, 10.0],
        }
    )
    lifecycle = pd.DataFrame(
        {
            "order_id": [11, 12],
            "side": ["B", "S"],
            "ord_type": ["L", "L"],
            "submit_seq": [21, 11],
            "submit_ts": [
                base + pd.Timedelta(milliseconds=100),
                base + pd.Timedelta(milliseconds=300),
            ],
            "submit_price_tick": [100.0, 101.0],
            "submit_qty": [10.0, 10.0],
        }
    )

    candidates, anchors = build_f40_candidates(
        episodes, lifecycle, StructuralCalibrationParameters()
    )

    np.testing.assert_allclose(anchors["wall"], [0.3, 0.1])
    assert candidates.attrs["independent_matching_slices"] == ((0, 1), (1, 2))


def test_f40_candidate_grouping_does_not_propagate_array_attrs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lifecycle = pd.DataFrame(
        {
            "order_id": [1, 2],
            "side": ["B", "B"],
            "ord_type": ["L", "L"],
            "submit_seq": [10, 20],
            "submit_ts": pd.to_datetime(
                ["2026-04-22 09:30:00", "2026-04-22 09:30:01"]
            ),
            "submit_price_tick": [100, 100],
            "submit_qty": [10, 10],
        }
    )
    lifecycle.attrs["_prepared_pair_candidate_inputs"] = SimpleNamespace(
        values=np.arange(3)
    )
    episodes = pd.DataFrame(
        {
            "episode_id": [0],
            "order_id": [1],
            "side": ["B"],
            "price_tick": [100.0],
            "end_ts": [pd.Timestamp("2026-04-22 09:30:00.500")],
            "end_seq": [15],
            "consumed_qty": [10.0],
        }
    )
    original_groupby = pd.DataFrame.groupby

    def checked_groupby(frame, by=None, *args, **kwargs):
        if "_submit_ts" in frame:
            assert not frame.attrs
            if isinstance(by, pd.Series):
                assert not by.attrs
        return original_groupby(frame, by, *args, **kwargs)

    monkeypatch.setattr(pd.DataFrame, "groupby", checked_groupby)

    candidates, _ = build_f40_candidates(
        episodes, lifecycle, StructuralCalibrationParameters()
    )

    assert candidates["replacement_order_id"].tolist() == [2]


def test_global_matching_beats_conflicting_per_anchor_greedy_choice() -> None:
    candidates = pd.DataFrame(
        {
            "episode_id": [1, 1, 2, 2],
            "replacement_order_id": [10, 11, 10, 11],
            "W": [0.9, 0.8, 0.85, 0.1],
        }
    )
    matched = global_positive_matching(
        candidates, left="episode_id", right="replacement_order_id", value="W", penalty=0.0
    )
    assert set(zip(matched["episode_id"], matched["replacement_order_id"], strict=True)) == {
        (1, 11),
        (2, 10),
    }
    np.testing.assert_allclose(best_positive_per_anchor(candidates, anchor="episode_id", value="W"), [0.9, 0.85])


def test_large_sparse_matching_avoids_dense_assignment(monkeypatch: pytest.MonkeyPatch) -> None:
    component_size = 200
    component_offsets = np.repeat(
        np.arange(2, dtype=np.int64) * component_size, component_size * 3
    )
    within_component = np.tile(
        np.repeat(np.arange(component_size, dtype=np.int64), 3), 2
    )
    offsets = np.tile(np.arange(3, dtype=np.int64), component_size * 2)
    left = component_offsets + within_component
    candidates = pd.DataFrame(
        {
            "episode_id": left,
            "replacement_order_id": component_offsets
            + (within_component + offsets) % component_size,
            "W": 1.0 - offsets.astype(np.float64) * 0.01,
        }
    )

    def reject_dense_assignment(*args: object, **kwargs: object) -> None:
        raise AssertionError("large sparse components must not use dense assignment")

    monkeypatch.setattr("scipy.optimize.linear_sum_assignment", reject_dense_assignment)
    matched = global_positive_matching(
        candidates,
        left="episode_id",
        right="replacement_order_id",
        value="W",
        penalty=0.0,
    )

    assert len(matched) == component_size * 2
    assert (matched["episode_id"].to_numpy() == matched["replacement_order_id"].to_numpy()).all()


def test_sparse_global_matching_matches_dense_oracle(monkeypatch: pytest.MonkeyPatch) -> None:
    rng = np.random.default_rng(20260903)
    row, column = np.indices((12, 12))
    keep = (row == column) | (rng.random((12, 12)) < 0.3)
    candidates = pd.DataFrame(
        {
            "episode_id": row[keep],
            "replacement_order_id": column[keep] + 100,
            "W": rng.random(np.count_nonzero(keep)) + np.arange(np.count_nonzero(keep)) * 1e-9,
        }
    )
    expected = global_positive_matching(
        candidates,
        left="episode_id",
        right="replacement_order_id",
        value="W",
        penalty=0.15,
    )

    monkeypatch.setattr(structural_calibration, "_DENSE_MATCHING_MAX_NODES", 0)
    actual = global_positive_matching(
        candidates,
        left="episode_id",
        right="replacement_order_id",
        value="W",
        penalty=0.15,
    )

    pd.testing.assert_frame_equal(actual, expected)


def test_disconnected_sparse_matching_matches_dense_oracle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rng = np.random.default_rng(20260905)
    parts = []
    for component in range(40):
        row, column = np.indices((8, 9))
        keep = (row == column) | (rng.random(row.shape) < 0.25)
        parts.append(
            pd.DataFrame(
                {
                    "episode_id": row[keep] + component * 8,
                    "replacement_order_id": column[keep] + component * 9 + 10_000,
                    "W": rng.random(np.count_nonzero(keep)) + 0.01,
                }
            )
        )
    candidates = pd.concat(parts, ignore_index=True)
    expected = global_positive_matching(
        candidates,
        left="episode_id",
        right="replacement_order_id",
        value="W",
        penalty=0.0,
    )

    monkeypatch.setattr(structural_calibration, "_DENSE_MATCHING_MAX_NODES", 0)
    actual = global_positive_matching(
        candidates,
        left="episode_id",
        right="replacement_order_id",
        value="W",
        penalty=0.0,
    )

    pd.testing.assert_frame_equal(actual, expected)


def test_disconnected_small_components_use_dense_unmatched_assignment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parts = []
    for component in range(100):
        left = component * 3
        right = 10_000 + component * 3
        parts.append(
            pd.DataFrame(
                {
                    "episode_id": [left, left, left, left + 1, left + 2],
                    "replacement_order_id": [
                        right,
                        right + 1,
                        right + 2,
                        right,
                        right,
                    ],
                    "W": [0.9, 0.8, 0.7, 0.6, 0.5],
                }
            )
        )
    candidates = pd.concat(parts, ignore_index=True)
    candidates.attrs["unique_pairs"] = True
    dense_calls = 0
    original_dense = structural_calibration.scipy_optimize.linear_sum_assignment

    def counted_dense(*args, **kwargs):
        nonlocal dense_calls
        dense_calls += 1
        return original_dense(*args, **kwargs)

    monkeypatch.setattr(
        structural_calibration.scipy_optimize,
        "linear_sum_assignment",
        counted_dense,
    )
    actual = _global_positive_matching_pairs(
        candidates,
        left="episode_id",
        right="replacement_order_id",
        value="W",
        penalty=0.0,
    )

    assert dense_calls == 100
    assert len(actual) == 200
    expected = {
        pair
        for component in range(100)
        for pair in (
            (component * 3, 10_000 + component * 3 + 1),
            (component * 3 + 1, 10_000 + component * 3),
        )
    }
    assert set(
        zip(
            actual["episode_id"],
            actual["replacement_order_id"],
            strict=True,
        )
    ) == expected


def test_compact_unique_matching_returns_same_pairs_as_general_solver() -> None:
    rng = np.random.default_rng(20260903)
    row, column = np.indices((300, 320))
    keep = (row % 20 == column % 20) & (rng.random(row.shape) < 0.25)
    candidates = pd.DataFrame(
        {
            "episode_id": row[keep],
            "replacement_order_id": column[keep] + 100,
            "W": rng.random(np.count_nonzero(keep)),
        }
    )
    candidates.attrs["unique_pairs"] = True

    expected = global_positive_matching(
        candidates,
        left="episode_id",
        right="replacement_order_id",
        value="W",
        penalty=0.15,
    )[["episode_id", "replacement_order_id"]].sort_values(
        ["episode_id", "replacement_order_id"], kind="mergesort"
    ).reset_index(drop=True)
    actual = _global_positive_matching_pairs(
        candidates,
        left="episode_id",
        right="replacement_order_id",
        value="W",
        penalty=0.15,
    )

    pd.testing.assert_frame_equal(actual, expected)


def test_compact_matching_solves_independent_side_slices_separately(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rng = np.random.default_rng(20260904)

    def component(offset: int) -> pd.DataFrame:
        row, column = np.indices((270, 280))
        keep = (row == column) | (rng.random(row.shape) < 0.08)
        return pd.DataFrame(
            {
                "episode_id": row[keep] + offset,
                "replacement_order_id": column[keep] + offset + 10_000,
                "W": rng.random(np.count_nonzero(keep)) + 0.01,
            }
        )

    first = component(0)
    second = component(1_000)
    candidates = pd.concat((first, second), ignore_index=True)
    candidates.attrs["unique_pairs"] = True
    solve_calls = 0
    original_solve = structural_calibration._solve_matching_codes

    def counted_solve(*args, **kwargs):
        nonlocal solve_calls
        solve_calls += 1
        return original_solve(*args, **kwargs)

    monkeypatch.setattr(structural_calibration, "_solve_matching_codes", counted_solve)
    expected = _global_positive_matching_pairs(
        candidates,
        left="episode_id",
        right="replacement_order_id",
        value="W",
        penalty=0.0,
    )
    assert solve_calls == 1
    solve_calls = 0
    candidates.attrs["independent_matching_slices"] = (
        (0, len(first)),
        (len(first), len(candidates)),
    )

    actual = _global_positive_matching_pairs(
        candidates,
        left="episode_id",
        right="replacement_order_id",
        value="W",
        penalty=0.0,
    )

    pd.testing.assert_frame_equal(actual, expected)
    assert solve_calls == 2


def test_matching_path_lengths_follow_replacement_orders_into_later_episodes() -> None:
    episodes = pd.DataFrame(
        {
            "episode_id": [10, 11, 12],
            "order_id": [1, 2, 3],
        }
    )
    matches = pd.DataFrame(
        {
            "episode_id": [10, 11, 12],
            "replacement_order_id": [2, 3, 4],
        }
    )

    np.testing.assert_array_equal(
        matching_path_lengths(matches, episodes),
        np.asarray([3.0]),
    )


def test_matching_path_lengths_reject_order_level_branches() -> None:
    episodes = pd.DataFrame(
        {
            "episode_id": [10, 11, 12],
            "order_id": [1, 2, 2],
        }
    )
    matches = pd.DataFrame(
        {
            "episode_id": [10, 11, 12],
            "replacement_order_id": [2, 3, 4],
        }
    )

    assert matching_path_lengths(matches, episodes).size == 0


def test_f42_skips_orders_with_missing_prestate_quotes() -> None:
    lifecycle = pd.DataFrame(
        {
            "order_id": [1],
            "ord_type": ["L"],
            "side": ["B"],
            "submit_seq": [10],
            "submit_price_tick": [100.0],
            "pre_best_bid_tick": pd.Series([99.0], dtype="Float64"),
            "pre_best_ask_tick": pd.Series([pd.NA], dtype="Float64"),
        }
    )
    edges = pd.DataFrame(
        {
            "cancel_order_id": [1],
            "replacement_submit_ts": [pd.Timestamp("2026-04-22 09:30:02")],
            "replacement_submit_seq": [20],
            "edge_score": [0.8],
        }
    )
    impacts = pd.DataFrame(
        {
            "response_side": ["B"],
            "shock_ts": [pd.Timestamp("2026-04-22 09:30:01")],
            "shock_seq": [15],
        }
    )
    replay = SimpleNamespace(lifecycle=lifecycle, market_impacts=impacts)

    assert _f42_best_responses(replay, edges, StructuralCalibrationParameters()).size == 0


def test_f42_reduces_repeated_shocks_to_the_best_response() -> None:
    lifecycle = pd.DataFrame(
        {
            "order_id": [1, 2, 3],
            "ord_type": ["L", "L", "L"],
            "side": ["B", "B", "S"],
            "submit_seq": [10, 11, 10],
            "submit_price_tick": [100.0, 100.0, 101.0],
            "pre_best_bid_tick": [99.0, 99.0, 100.0],
            "pre_best_ask_tick": [101.0, 101.0, 102.0],
        }
    )
    edges = pd.DataFrame(
        {
            "cancel_order_id": [1, 2, 3],
            "replacement_submit_ts": pd.to_datetime(
                [
                    "2026-04-22 09:30:03",
                    "2026-04-22 09:30:02",
                    "2026-04-22 09:30:03",
                ]
            ),
            "replacement_submit_seq": [30, 25, 30],
            "edge_score": [0.5, 1.0, 0.75],
        }
    )
    impacts = pd.DataFrame(
        {
            "response_side": ["B", "B", "S"],
            "shock_ts": pd.to_datetime(
                [
                    "2026-04-22 09:30:01",
                    "2026-04-22 09:30:01",
                    "2026-04-22 09:30:01",
                ]
            ),
            "shock_seq": [20, 20, 20],
            "own_bbo_aggressive_strength": [0.4, 0.8, 0.6],
            "own_bbo_retreat_strength": [0.1, 0.1, 0.1],
            "opponent_bbo_away_strength": [0.1, 0.1, 0.1],
            "opponent_bbo_toward_strength": [0.1, 0.1, 0.1],
        }
    )
    replay = SimpleNamespace(lifecycle=lifecycle, market_impacts=impacts)
    parameters = StructuralCalibrationParameters(
        theta_wall_seconds=1.0,
        theta_events=10.0,
        p=1.0,
    )

    actual = np.sort(_f42_best_responses(replay, edges, parameters))
    preordered_impacts = impacts.copy()
    preordered_impacts.attrs["source_side_order_proven"] = True
    preordered = np.sort(
        _f42_best_responses(
            SimpleNamespace(
                lifecycle=lifecycle,
                market_impacts=preordered_impacts,
            ),
            edges,
            parameters,
        )
    )
    expected_bid = 0.8 * np.exp(-0.5 * 1.0 - 0.5 * 5.0 / 10.0)
    expected_ask = 0.6 * np.exp(-0.5 * 2.0 - 0.5 * 10.0 / 10.0) * 0.75
    np.testing.assert_allclose(actual, np.sort([expected_bid, expected_ask]))
    np.testing.assert_array_equal(preordered, actual)


def test_f42_interval_reduction_matches_ragged_oracle() -> None:
    rng = np.random.default_rng(20260903)
    base = pd.Timestamp("2026-04-22 09:30:00")
    parameters = StructuralCalibrationParameters(
        theta_wall_seconds=1.7,
        theta_events=80.0,
        p=1.0,
    )
    for _ in range(100):
        order_count = 60
        order_ids = np.arange(1, order_count + 1, dtype=np.int64)
        sides = np.where(rng.random(order_count) < 0.5, "B", "S")
        lifecycle = pd.DataFrame(
            {
                "order_id": order_ids,
                "ord_type": "L",
                "side": sides,
                "submit_seq": rng.integers(900, 1110, size=order_count),
                "submit_price_tick": np.where(sides == "B", 98.0, 102.0),
                "pre_best_bid_tick": 99.0,
                "pre_best_ask_tick": 101.0,
            }
        )
        action_seq = rng.integers(1001, 1210, size=140, dtype=np.int64)
        scores = rng.random(len(action_seq))
        scores[::11] = 0.5
        edges = pd.DataFrame(
            {
                "cancel_order_id": rng.choice(order_ids, size=len(action_seq)),
                "replacement_submit_ts": base
                + pd.to_timedelta(
                    np.sort(
                        rng.integers(
                            20_000_001,
                            4_200_000_000,
                            size=len(action_seq),
                            dtype=np.int64,
                        )
                    ),
                    unit="ns",
                ),
                "replacement_submit_seq": action_seq,
                "edge_score": scores,
            }
        )
        shock_seq = np.arange(1000, 1160, 2, dtype=np.int64)
        impacts = pd.DataFrame(
            {
                "response_side": np.where(
                    rng.random(len(shock_seq)) < 0.5, "B", "S"
                ),
                "shock_ts": base
                + pd.to_timedelta(
                    np.sort(
                        rng.integers(
                            1,
                            3_200_000_000,
                            size=len(shock_seq),
                            dtype=np.int64,
                        )
                    ),
                    unit="ns",
                ),
                "shock_seq": shock_seq,
                "own_bbo_aggressive_strength": rng.random(len(shock_seq)),
                "own_bbo_retreat_strength": rng.random(len(shock_seq)),
                "opponent_bbo_away_strength": rng.random(len(shock_seq)),
                "opponent_bbo_toward_strength": rng.random(len(shock_seq)),
            }
        )
        replay = SimpleNamespace(
            lifecycle=lifecycle, market_impacts=impacts
        )

        expected = _f42_best_responses(
            replay,
            edges,
            parameters,
            _use_interval_reduction=False,
        )
        actual = _f42_best_responses(replay, edges, parameters)

        np.testing.assert_array_equal(actual, expected)


def test_f85_is_same_plus_opposite_best_depth() -> None:
    prestate = pd.DataFrame(
        {"best_bid_qty_pre": [10.0, np.nan, 0.0], "best_ask_qty_pre": [20.0, 3.0, 0.0]}
    )
    np.testing.assert_allclose(two_sided_best_depth(prestate), [30.0])


def test_v32_uses_complete_fixed_one_second_windows() -> None:
    timestamps = pd.date_range("2026-04-22 09:30:00", periods=34, freq="1s")
    frame = pd.DataFrame(
        {"ts": timestamps, "event_pos": np.arange(34), "microprice_tick_pre": np.arange(34, dtype=float)}
    )
    frame["best_bid_tick_pre"] = 100.0 + np.arange(34)
    frame["best_ask_tick_pre"] = 101.0 + np.arange(34)
    frame["best_bid_qty_pre"] = frame["best_ask_qty_pre"] = 100.0
    np.testing.assert_allclose(complete_v32(frame), [1.0, 1.0, 31.0 / 32.0])


def test_v32_uses_last_causal_state_when_timestamps_repeat() -> None:
    timestamps = list(pd.date_range("2026-04-22 09:30:00", periods=34, freq="1s"))
    timestamps.insert(1, timestamps[0])
    values = np.arange(34, dtype=float).tolist()
    values.insert(1, 0.0)
    frame = pd.DataFrame(
        {
            "ts": timestamps,
            "event_pos": np.arange(35),
            "microprice_tick_pre": values,
        }
    )
    frame["best_bid_tick_pre"] = 100.0 + np.asarray(values)
    frame["best_ask_tick_pre"] = 101.0 + np.asarray(values)
    frame["best_bid_qty_pre"] = frame["best_ask_qty_pre"] = 100.0
    np.testing.assert_allclose(complete_v32(frame), [1.0, 1.0, 31.0 / 32.0])


def _recovery_fixture_shocks(frame: pd.DataFrame) -> pd.DataFrame:
    frame["action_order_id"] = np.arange(len(frame)) + 100
    frame["ord_type"] = "L"
    frame["price_tick"] = 100.
    frame["qty"] = 100.
    frame["bid_prices_topn_pre"] = [[100., 99., 98., 97., 96.]] * len(frame)
    frame["ask_prices_topn_pre"] = [[100., 101., 102., 103., 104.]] * len(frame)
    return pd.concat([
        pd.DataFrame({
            "shock_event_pos": frame.event_pos.iloc[:-1].to_numpy(),
            "shock_seq": frame.seq.iloc[:-1].to_numpy(),
            "shock_ts": frame.ts.iloc[:-1].to_numpy(),
            "response_side": side,
            "liquidity_shock_strength": np.clip(-np.diff(frame[column]) / 100., 0, 1),
        })
        for side, column in (("B", "bid_depth_topn_pre"), ("S", "ask_depth_topn_pre"))
    ], ignore_index=True)


def test_p03_collects_observable_positive_depletion() -> None:
    frame = pd.DataFrame(
        {
            "event_pos": [0, 1, 2, 3],
            "event_leg": ["trade", "other", "order", "other"],
            "action_side": ["", "", "B", ""],
            "ts": pd.to_datetime(
                [
                    "2026-04-22 09:30:00.000",
                    "2026-04-22 09:30:00.100",
                    "2026-04-22 09:30:00.200",
                    "2026-04-22 09:30:00.300",
                ],
                format="%Y-%m-%d %H:%M:%S.%f",
            ),
            "seq": [10, 11, 12, 13],
            "bid_depth_topn_pre": [100.0, 50.0, 50.0, 80.0],
            "ask_depth_topn_pre": [100.0, 100.0, 100.0, 100.0],
        }
    )
    shocks = _recovery_fixture_shocks(frame)
    np.testing.assert_allclose(p03_depletions(frame, market_impacts=shocks), [50.0])


def test_compiled_p03_matches_python_oracle_on_random_causal_events() -> None:
    rng = np.random.default_rng(20260903)
    for iteration in range(50):
        count = 200
        timestamp_steps = rng.integers(0, 4, size=count, dtype=np.int64)
        timestamps = np.cumsum(timestamp_steps) * 100_000_000
        bid = np.maximum(
            1.0,
            500.0 + np.cumsum(rng.integers(-80, 81, size=count)),
        )
        ask = np.maximum(
            1.0,
            500.0 + np.cumsum(rng.integers(-80, 81, size=count)),
        )
        order_mask = rng.random(count) < 0.35
        sides = np.where(rng.random(count) < 0.5, "B", "S")
        frame = pd.DataFrame(
            {
                "event_pos": np.arange(count, dtype=np.int64),
                "event_leg": np.where(order_mask, "order", "trade_bid"),
                "action_side": np.where(order_mask, sides, ""),
                "ts": pd.Timestamp("2026-04-22 09:30:00")
                + pd.to_timedelta(timestamps, unit="ns"),
                "seq": np.arange(10, count + 10, dtype=np.int64),
                "bid_depth_topn_pre": bid,
                "ask_depth_topn_pre": ask,
            }
        )
        if iteration % 2:
            frame.attrs["source_event_order_proven"] = True

        shocks = _recovery_fixture_shocks(frame)
        np.testing.assert_array_equal(
            p03_depletions(frame, market_impacts=shocks),
            _p03_depletions_python(frame, market_impacts=shocks),
        )


def test_bid_and_ask_group_identity_are_independent() -> None:
    metadata = StockMetadata("XSHE", "MainBoard", "L3")
    assert metadata.full_group == "XSHE|MainBoard|L3"
