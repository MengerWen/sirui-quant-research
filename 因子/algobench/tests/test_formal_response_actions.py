import math

import numpy as np
import pandas as pd
import pytest

from algobench.formal_response_actions import encoded_response_actions, prepare_response_action_kernel
from algobench.formal_response_templates import build_response_action_table, _build_response_action_table_reference


KWARGS = dict(theta_wall_seconds=.347, theta_events=13.2, theta_qty=.2, encoded_only=True)


def inputs(size=60):
    ids = np.arange(size, dtype=np.int64) + 2**54
    seq = np.arange(size, dtype=np.int64) * 4 + 1
    ts = pd.Timestamp("2026-01-13 09:30:00") + pd.to_timedelta(seq, unit="ms")
    sides = np.asarray(["B", "S", "U"])[np.arange(size) % 3]
    lifecycle = pd.DataFrame(dict(order_id=ids, submit_seq=seq, submit_ts=ts, side=sides,
        ord_type=np.where(seq % 3, "L", "M"), effective_price_tick_pre=(seq % 15 + 100.).astype(float),
        terminal_seq=seq + 100, cancel_events=[[
            dict(qty=float(i % 3)*30, remaining_before=100., seq=int(s+2), ts=t+pd.Timedelta(milliseconds=2))
        ] if i % 4 else [] for i, s, t in zip(range(size), seq, ts)]))
    pre = pd.DataFrame(dict(action_order_id=ids, event_leg="order", best_ask_tick_pre=113.,
        best_bid_tick_pre=100., qty_ahead_pre=np.arange(size, dtype=float)))
    old = np.tile(np.arange(max(0, size-1)), 3)
    new = old + 1
    edges = pd.DataFrame(dict(cancel_order_id=ids[old], replacement_order_id=ids[new], side=sides[new],
        replacement_submit_seq=seq[new], replacement_submit_ts=ts[new],
        abs_delta_t_seconds=.001*old, abs_delta_event_count=old.astype(float),
        replacement_submit_qty=100.+old % 12, cancel_remaining_before=100.,
        directed_price_change_ticks=(old % 7-3).astype(float), abs_log_qty_ratio_residual=.03))
    return lifecycle, pre, edges


def same(actual, expected):
    assert len(actual) == len(expected)
    for a, b in zip(actual.action_arrays, expected.action_arrays, strict=True):
        assert a.dtype == b.dtype
        if a.dtype.kind == "f":
            np.testing.assert_array_equal(a.view(np.uint64), b.view(np.uint64))
        else:
            np.testing.assert_array_equal(a, b)
    assert actual.audit_columns.keys() == expected.audit_columns.keys()
    for key in actual.audit_columns:
        a, b = actual.audit_columns[key], expected.audit_columns[key]
        if a.dtype.kind == "f":
            np.testing.assert_array_equal(a.view(np.uint64), b.view(np.uint64))
        else:
            np.testing.assert_array_equal(a, b)


@pytest.mark.parametrize("size", [0, 1, 60])
def test_complete_encoded_actions_preserve_float_bits_order_and_source_ownership(size):
    args = inputs(size)
    prepare_response_action_kernel()
    actual = build_response_action_table(*args, **KWARGS)
    expected = _build_response_action_table_reference(*args, **KWARGS)
    same(actual, expected)
    for frame in args:
        for name in frame.columns:
            if frame[name].dtype.kind in "if":
                frame[name] = 0
    same(actual, expected)


@pytest.mark.parametrize("variant", ["missing", "unknown", "nullable", "nullable_unsigned", "float_terminal", "duplicates", "fallback", "absent", "strided"])
def test_complete_actions_keep_unobservable_reasons_and_schema_fallbacks(variant):
    lifecycle, pre, edges = inputs()
    if variant == "missing":
        columns = ("abs_delta_t_seconds", "abs_delta_event_count", "replacement_submit_qty", "cancel_remaining_before",
            "directed_price_change_ticks", "abs_log_qty_ratio_residual")
        for i, column in enumerate(columns):
            edges.loc[i::7, column] = [np.nan, np.inf, -np.inf, -1.][i % 4]
        lifecycle.loc[::9, "effective_price_tick_pre"] = np.nan
        pre.loc[::5, "best_ask_tick_pre"] = np.nan
        pre.loc[::7, "best_bid_tick_pre"] = np.nan
        pre.loc[::11, "qty_ahead_pre"] = np.inf
        for i in range(1, 20):
            if lifecycle.at[i, "cancel_events"]:
                lifecycle.at[i, "cancel_events"][0]["qty"] = [None, -1, np.inf, 150.][i % 4]
    elif variant == "unknown":
        edges.loc[::5, "cancel_order_id"] = -100
        edges.loc[::7, "replacement_order_id"] = -200
        pre = pre.iloc[::2]
    elif variant == "nullable":
        lifecycle["terminal_seq"] = lifecycle.terminal_seq.astype("Int64")
        lifecycle.loc[::7, "terminal_seq"] = pd.NA
        lifecycle["effective_price_tick_pre"] = lifecycle.effective_price_tick_pre.astype("Float64")
        lifecycle.loc[::9, "effective_price_tick_pre"] = pd.NA
    elif variant == "nullable_unsigned":
        lifecycle["terminal_seq"] = pd.Series(pd.NA, index=lifecycle.index, dtype="UInt64")
    elif variant == "float_terminal":
        lifecycle["terminal_seq"] = lifecycle.terminal_seq.astype(float)
        lifecycle.loc[::7, "terminal_seq"] = np.nan
    elif variant == "duplicates":
        pre = pd.concat([pre, pre.iloc[::3].assign(qty_ahead_pre=333.)], ignore_index=True)
    elif variant == "fallback":
        edges["directed_price_change_ticks"] = edges.directed_price_change_ticks.astype(str)
    elif variant == "absent":
        pre = pd.DataFrame()
        edges = edges.drop(columns=["abs_log_qty_ratio_residual", "directed_price_change_ticks"])
    elif variant == "strided":
        lifecycle, pre, edges = lifecycle.iloc[::-2], pre.iloc[::-2], edges.iloc[::-2]
    same(build_response_action_table(lifecycle, pre, edges, **KWARGS),
        _build_response_action_table_reference(lifecycle, pre, edges, **KWARGS))


def test_native_replacement_math_matches_scalar_values_at_gates_and_extremes():
    from algobench.formal_response_actions import _replacement_features, _action_reason
    from algobench.formal_response_templates import (response_pair_quality, response_price_action_strength,
        response_marketability_gain, observed_max, THETA_PRICE_TICKS, THETA_MARKETABILITY_TICKS)
    rng = np.random.default_rng(98)
    size = 6000
    wall = rng.uniform(0, 3.12, size)
    event = rng.uniform(0, 1000, size)
    remaining = rng.uniform(.00001, 1e20, size)
    qty = remaining * rng.uniform(.89, 1.11, size)
    directed = rng.uniform(-100, 100, size)
    old, new, bbo = [rng.uniform(-100, 1e8, size) for _ in range(3)]
    buy, market = rng.integers(0, 2, (2, size)).astype(bool)
    wall[:7] = [3.11, np.nextafter(3.11, 0.), np.nextafter(3.11, np.inf), 0., -0., np.nan, np.inf]
    remaining[7:10] = 100.
    qty[7:10] = [110., np.nextafter(110., 0.), np.nextafter(110., np.inf)]
    for a in (wall, event, qty, remaining, directed, old, new, bbo):
        a[10:14] = [np.nan, np.inf, -np.inf, -1.]
    args = (wall, event, qty, remaining, directed, old, new, bbo, buy, market)
    values, reasons = _replacement_features(*args, .347, 13.2, .2, THETA_PRICE_TICKS, THETA_MARKETABILITY_TICKS)
    expected = np.full_like(values, np.nan)
    for i in range(size):
        pair = response_pair_quality(wall[i], event[i], qty[i], remaining[i], theta_wall_seconds=.347, theta_events=13.2, theta_qty=.2)
        chase = response_price_action_strength(directed[i], direction="chase")
        retreat = response_price_action_strength(directed[i], direction="retreat")
        active = response_marketability_gain(old[i], new[i], bbo[i], side_sign=1 if buy[i] else -1, new_is_market=market[i])
        priority = observed_max((chase, active))
        for row, value in enumerate((pair, chase, active, priority, retreat)):
            if value.observed:
                expected[row, i] = value.value
        assert _action_reason(*map(int, reasons[:, i])) == "|".join(sorted({v.reason for v in (pair, chase, retreat, priority) if not v.observed}))
    np.testing.assert_array_equal(values.view(np.uint64), expected.view(np.uint64))


def test_invalid_scales_keep_conditional_reference_errors():
    lifecycle, pre, edges = inputs()
    kwargs = {**KWARGS, "theta_qty": 0.}
    with pytest.raises(ValueError, match="scales must be positive"):
        build_response_action_table(lifecycle, pre, edges, **kwargs)
    edges["abs_delta_t_seconds"] = 4.
    same(build_response_action_table(lifecycle, pre, edges, **kwargs),
        _build_response_action_table_reference(lifecycle, pre, edges, **kwargs))


@pytest.mark.parametrize('builder',[build_response_action_table,_build_response_action_table_reference])
@pytest.mark.parametrize('definition',['v3','v4'])
def test_public_target_repair_uses_versioned_public_price_eligibility(builder, definition):
    from algobench.formal_factor_input import FactorInputOptions
    lifecycle,pre,edges=inputs(3)
    lifecycle['ord_type']='L'
    lifecycle['side']='B'
    edges['side']='B'
    lifecycle['visible_has_add']=[True,True,False]
    lifecycle['visible_initial_quantity']=[0,40,100]
    result=builder(lifecycle,pre,edges,**KWARGS,
        input_options=FactorInputOptions(public_order_behavior=True,response_variant='px',public_definition=definition))
    action_id=result.action_arrays[1]
    replacement=result.action_arrays[6]
    unavailable_for_target=result.action_arrays[13]
    partial=replacement & (action_id==lifecycle.order_id.iloc[1])
    pure=replacement & (action_id==lifecycle.order_id.iloc[2])
    assert partial.any() and pure.any()
    assert not unavailable_for_target[partial].any()
    assert unavailable_for_target[pure].all() if definition == 'v3' else not unavailable_for_target[pure].any()
