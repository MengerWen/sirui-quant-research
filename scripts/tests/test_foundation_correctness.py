"""独立手算的成交价格、截止与研究版本合同。"""
import math
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_szse_replay_book import normalized, sweeping_limit
from test_szse_visible_tables import frames
from algobench.event_prestate import build_event_prestate
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.formal_window_states_v2 import build_window_states_v2
from algobench.replay_options import ReplayOptions
from algobench.szse_replay import ChannelClosureEvidence, ReplayPlan
from test_szse_replay_production import numeric_kernel


def states(frame):
    return build_window_states_v2(frame, lambda_rv=1., bid_depth_scale=1.,
        ask_depth_scale=1., raw_units_per_tick=100.,
        state_ids=('z06_trade_price_concentration', 'z07_trade_direction_price_change_alignment'))


def trade_rows(action_prices, execution_prices):
    n = len(action_prices)
    frame = pd.DataFrame(dict(event_pos=np.arange(n), seq=np.arange(n),
        ts=pd.date_range('2026-06-30 09:30:00', periods=n, freq='s'),
        event_leg='trade_bid', price_tick=action_prices, trade_price_tick=execution_prices,
        trade_direction=1))
    frame.attrs['trade_price_source'] = 'execution-v1'
    return frame


def test_trade_concentration_counts_market_executions_and_deduplicates_legs():
    frame = trade_rows([0, 100500, 101000], [100000, 100100, 100000])
    other = frame.copy()
    other['event_leg'] = 'trade_ask'
    other['price_tick'] = 99900
    both = pd.concat([frame, other]).sort_values(['event_pos', 'event_leg'], ascending=[True, False])
    both.attrs = frame.attrs.copy()
    result = states(both)
    expected = 1. + ((2/3) * math.log(2/3) + (1/3) * math.log(1/3)) / math.log(2)
    assert result.coverage[0]
    assert result.values[0] == pytest.approx(expected)


def test_price_direction_uses_execution_changes_instead_of_buy_limit_changes():
    result = states(trade_rows([100000, 101000] * 6, [100000] * 12))
    assert result.coverage.all()
    assert result.values[0] == 1.
    assert result.values[1] == 0.


def test_execution_contract_requires_execution_column():
    frame = trade_rows([100000], [100000]).drop(columns='trade_price_tick')
    with pytest.raises(ValueError, match='trade_price_tick'):
        states(frame)


def test_channel_closure_rejects_messages_at_or_after_factor_cutoff():
    raw = frames([(1, 1, 'S', 100, 10., 'L', '09:24:00'),
        (2, 10, 'B', 200, 10., 'L', '09:34:59.900')],
        [(3, 10, 1, 100, 10., 'N', '09:34:59.900')])
    later = frames([(4, 40, 'B', 100, 9.9, 'L', '09:35:00')])[0]
    later['code'] = '000002'
    with pytest.raises(ValueError, match='exclusive cutoff'):
        ChannelClosureEvidence.from_tables(pd.concat([raw[0], later]), raw[1], raw[2])


@pytest.mark.parametrize('accelerated', [False, True])
def test_corrected_replay_exposes_actual_price_without_changing_order_action_price(numeric_kernel, accelerated):
    options = ReplayOptions('szse-matching-episodes-v3', True)
    raw = sweeping_limit()
    result = build_event_prestate(split_event_windows(canonicalize_event_block(normalized(raw))),
        replay_options=options, accelerated=accelerated)
    trades = result.loc[result.event_leg.eq('trade_bid')]
    assert trades.price_tick.tolist() == [100100, 100100]
    assert trades.trade_price_tick.tolist() == [100000, 100100]
    assert result.attrs['trade_price_source'] == 'execution-v1'


def test_corrected_projection_preserves_execution_fields(numeric_kernel):
    options = ReplayOptions.corrected()
    windows = split_event_windows(canonicalize_event_block(normalized(sweeping_limit())))
    for accelerated in (False, True):
        result = build_event_prestate(windows, replay_options=options, accelerated=accelerated,
            projected_columns=('event_pos', 'seq', 'event_leg', 'price_tick'))
        assert {'trade_price_tick', 'trade_direction'} <= set(result)
        assert result.loc[result.event_leg.eq('trade_bid'), 'trade_direction'].eq(1).all()


def test_execution_fields_keep_native_sequence_precision():
    from algobench.replay_options import execution_event_fields
    source = normalized(sweeping_limit())
    source['seq'] += 2**53
    prices, directions = execution_event_fields(source, source.event_pos)
    assert prices[source.etype.eq('trade')].tolist() == [100000, 100100]
    assert directions[source.etype.eq('trade')].tolist() == [1, 1]


@pytest.mark.parametrize('field', ['trade_price', 'limit_price', 'quantity'])
def test_corrected_replay_rejects_nonpositive_prices_and_quantities(field):
    events = normalized(sweeping_limit())
    if field == 'trade_price':
        events.loc[events.etype.eq('trade'), 'price_tick'] = 0
    elif field == 'limit_price':
        events.loc[events.etype.eq('order'), 'price_tick'] = 0
    else:
        events.loc[events.etype.eq('trade'), 'qty'] = 0
    with pytest.raises(ValueError, match='positive'):
        build_event_prestate(split_event_windows(canonicalize_event_block(events)),
            replay_options=ReplayOptions.corrected(), accelerated=False)


def test_original_and_acb_contracts_keep_their_price_source():
    assert 'trade_price_source' not in ReplayOptions().metadata()
    assert 'trade_price_source' not in ReplayOptions('szse-matching-episodes-v2', True).metadata()
    assert ReplayOptions.corrected().metadata()['trade_price_source'] == 'execution-v1'


def test_corrected_shadow_replay_carries_execution_prices(numeric_kernel):
    from algobench.formal_event_replay import build_formal_event_replay
    windows = split_event_windows(canonicalize_event_block(normalized(sweeping_limit())))
    result = build_formal_event_replay(windows, mode='shadow', replay_options=ReplayOptions.corrected())
    frame = result.event_prestate
    assert frame.attrs['trade_price_source'] == 'execution-v1'
    assert frame.loc[frame.event_leg.eq('trade_bid'), 'trade_price_tick'].tolist() == [100000, 100100]


def test_corrected_numeric_pre_and_post_states_match_reference_exactly(numeric_kernel):
    windows = split_event_windows(canonicalize_event_block(normalized(sweeping_limit())))
    options = ReplayOptions.corrected()
    reference = build_event_prestate(windows, replay_options=options, accelerated=False)
    numeric = build_event_prestate(windows, replay_options=options, accelerated=True)
    pd.testing.assert_frame_equal(numeric, reference, check_exact=True)
    pd.testing.assert_frame_equal(numeric.attrs['szse_post_state_frame'].frame,
        reference.attrs['szse_post_state_frame'].frame, check_exact=True)


def test_execution_contract_ignores_future_trade_price_values():
    frame = trade_rows([100000, 101000] * 6, [100000] * 12)
    baseline = states(frame)
    future = frame.iloc[[-1]].copy()
    future['ts'] = pd.Timestamp('2026-06-30 09:35:00')
    future['event_pos'] = 100
    future['trade_price_tick'] = 99999999
    changed = pd.concat([frame, future], ignore_index=True)
    changed.attrs = frame.attrs.copy()
    actual = states(changed)
    np.testing.assert_array_equal(actual.values, baseline.values)
    np.testing.assert_array_equal(actual.coverage, baseline.coverage)


def test_corrected_replay_rejects_noncontiguous_initial_matches():
    raw = sweeping_limit()
    raw[1].loc[0, 'seq'] = 8
    with pytest.raises(ValueError, match='noncontiguous|sequence|initial'):
        build_event_prestate(split_event_windows(canonicalize_event_block(normalized(raw))),
            replay_options=ReplayOptions.corrected(), accelerated=False)


def test_corrected_replay_rejects_unknown_references_instead_of_disabling_fixes():
    raw = sweeping_limit()
    raw[1].loc[0, 'ask_id'] = 999999
    options = ReplayOptions('szse-matching-episodes-v3', True)
    with pytest.raises(ValueError, match='unknown.*reference'):
        build_event_prestate(split_event_windows(canonicalize_event_block(normalized(raw))),
            replay_options=options, accelerated=False)


@pytest.mark.parametrize('version,kind', [('v5', 'ambiguous'), ('v5', 'uncertain'), ('v6', 'uncertain')])
def test_replay_rejects_unresolved_order_types_under_their_version_contract(version, kind):
    from test_szse_visible_tables import b_case
    raw = b_case() if kind == 'ambiguous' else frames(
        [(1, 1, 'S', 100, 10., 'L', '09:29:00'),
         (2, 2, 'S', 100, 10.01, 'L', '09:29:00'),
         (3, 10, 'B', 300, 0., 'M', '09:30:00'),
         (6, 20, 'B', 100, 9.9, 'L', '09:30:01')],
        [(4, 10, 1, 100, 10., 'N', '09:30:00'),
         (5, 10, 2, 100, 10.01, 'N', '09:30:00')],
        [(8, 10, 'B', 100, '09:30:00')])
    with pytest.raises(ValueError, match='ambiguous|uncertain'):
        build_event_prestate(split_event_windows(canonicalize_event_block(normalized(raw))),
            replay_options=ReplayOptions('szse-matching-episodes-'+version, True), accelerated=False)


def test_corrected_replay_checks_hand_derived_market_remainder_and_own_best():
    raw = frames([(1, 1, 'B', 1000, 10., 'L', '09:24:00'),
        (2, 2, 'S', 500, 10.01, 'L', '09:24:00'),
        (3, 10, 'B', 800, 0., 'M', '09:30:00'),
        (5, 20, 'B', 200, 0., 'U', '09:30:01')],
        [(4, 10, 2, 500, 10.01, 'N', '09:30:00')])
    result = build_event_prestate(split_event_windows(canonicalize_event_block(normalized(raw))),
        replay_options=ReplayOptions('szse-matching-episodes-v3', True), accelerated=False)
    arrival = result.loc[result.seq.eq(5)].iloc[0]
    assert (arrival.best_bid_tick_pre, arrival.best_bid_qty_pre) == (100100, 300)
    post = result.attrs['szse_post_state_frame'].frame.iloc[-1]
    assert (post.best_bid_tick_pre, post.best_bid_qty_pre) == (100100, 500)
