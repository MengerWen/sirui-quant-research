from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_szse_replay_book import normalized, sweeping_limit
from test_szse_visible_tables import frames
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.event_prestate import build_event_prestate, EVENT_PRESTATE_COLUMNS
from algobench.szse_replay import ReplayPlan, SZSEReplayBook, ChannelClosureEvidence
from algobench.replay_options import ReplayOptions, MATCHING_EPISODES_REPLAY, LIMIT_EPISODES_REPLAY


@pytest.fixture
def numeric_kernel(monkeypatch):
    from algobench import event_prestate_accel as module
    monkeypatch.setattr(module, "NUMBA_EVENT_PRESTATE_AVAILABLE", True)
    if module.njit is None:
        monkeypatch.setattr(module, "_compiled_replay", module._compiled_replay_impl)


def market_source():
    return frames([(1, 1, 'B', 100, 9.99, 'L', '09:24:00'),
        (2, 2, 'S', 100, 10., 'L', '09:24:00'),
        (3, 10, 'B', 200, 0., 'M', '09:30:00'),
        (5, 20, 'B', 100, 0., 'U', '09:30:01'),
        (6, 30, 'S', 100, 10., 'L', '09:30:02'),
        (8, 40, 'S', 100, 10.01, 'L', '09:30:03')],
        [(4, 10, 2, 100, 10., 'N', '09:30:00'),
         (7, 10, 30, 100, 10., 'N', '09:30:02')])


def test_replay_plan_reuses_native_order_positions_for_known_trade_references(monkeypatch):
    original = pd.Series.map
    def mapped(series, *args, **kwargs):
        assert series.name not in ('bid_id', 'ask_id'), '成交引用应复用同一原生订单位置'
        return original(series, *args, **kwargs)
    monkeypatch.setattr(pd.Series, 'map', mapped)
    plan = ReplayPlan.from_tables(*market_source(), day='2026-06-30')
    assert plan.market_prices == {10: 100000}
    assert plan.diagnostics['limit_price_violations'] == 0


@pytest.mark.parametrize("source", [sweeping_limit, market_source])
@pytest.mark.parametrize("version", ["original", LIMIT_EPISODES_REPLAY, MATCHING_EPISODES_REPLAY])
def test_numeric_pre_and_post_match_audit(numeric_kernel, source, version):
    raw = source()
    events = normalized(raw)
    windows = split_event_windows(canonicalize_event_block(events))
    plan = ReplayPlan.from_tables(*raw, day='2026-06-30')
    options = ReplayOptions(version, post_event_hold=True)
    reference = build_event_prestate(windows, accelerated=False, _capture_post=True,
        replay_options=options,
        _replay_book=SZSEReplayBook(plan, fix_a=options.fix_a, fix_c=options.fix_c, validate=False))
    result = build_event_prestate(windows, replay_options=options, replay_plan=plan)
    assert result.attrs['szse_replay_accelerated']
    pd.testing.assert_frame_equal(result, reference, check_exact=True)
    pd.testing.assert_frame_equal(result.attrs['szse_post_state_frame'].frame,
        reference.attrs['szse_post_state_frame'].frame, check_exact=True)


def test_channel_successor_certifies_terminal_residual(numeric_kernel):
    raw = frames([(1, 1, 'S', 100, 10., 'L', '09:24:00'),
        (2, 10, 'B', 200, 10., 'L', '09:34:59.900')],
        [(3, 10, 1, 100, 10., 'N', '09:34:59.900')])
    other = frames([(4, 40, 'B', 100, 9.9, 'L', '09:34:59.950')])[0]
    other['code'] = '000002'
    evidence = ChannelClosureEvidence.from_tables(pd.concat([raw[0], other]), raw[1], raw[2])
    plan = ReplayPlan.from_tables(*raw, day='2026-06-30')
    assert plan.classifications[10].terminal_incomplete
    closed = plan.with_channel_closures(evidence)
    assert closed.closure_proofs == {10: 4}
    assert closed.closure_diagnostics['terminal_unclosed'] == 0
    options = ReplayOptions(MATCHING_EPISODES_REPLAY, True)
    windows = split_event_windows(canonicalize_event_block(normalized(raw)))
    for candidate, expected in ((plan, []), (closed, [100000])):
        result = build_event_prestate(windows, replay_options=options, replay_plan=candidate)
        assert result.attrs['szse_post_state_frame'].frame.bid_prices_topn_pre.iloc[-1] == expected


def test_same_channel_proof_requires_non_order_trade_and_does_not_cross_channels():
    evidence = ChannelClosureEvidence({1: np.array([[3, 10, 1], [4, 10, 2], [7, 20, 21]], np.int64),
                                       2: np.array([[5, 0, 0]], np.int64)})
    assert evidence.successor(1, 3, 10) == 7
    assert evidence.successor(1, 7, 10) is None
    assert evidence.successor(3, 3, 10) is None


@pytest.mark.parametrize('start', (None, '2026-06-30 09:30:00'))
def test_closure_evidence_accepts_identical_messages_and_rejects_conflicting_payloads(start):
    raw = market_source()
    duplicated = pd.concat([raw[0], raw[0].iloc[[0]]], ignore_index=True)
    evidence = ChannelClosureEvidence.from_tables(duplicated, raw[1], raw[2], start=start)
    assert evidence.source_diagnostics['identical_duplicate_rows'] == 1
    assert evidence.successor(1, 2, 10) == 3
    duplicated.loc[len(duplicated)-1, 'qty'] += 1
    with pytest.raises(ValueError, match='conflicting_payload_identities'):
        ChannelClosureEvidence.from_tables(duplicated, raw[1], raw[2], start=start)


def test_replay_plan_from_canonical_events_preserves_classification():
    raw = market_source()
    expected = ReplayPlan.from_tables(*raw, day='2026-06-30')
    actual = ReplayPlan.from_events(normalized(raw))
    assert actual.market_prices == expected.market_prices
    assert actual.classifications == expected.classifications


def test_invalid_version_fails_before_replay():
    with pytest.raises(ValueError, match='unknown SZSE'):
        ReplayOptions('unregistered')


def test_explicit_options_reach_fused_shadow_and_depth(numeric_kernel):
    from algobench.formal_event_replay import build_formal_event_replay
    from algobench.depth_match_panel import project_depth_match_events
    from algobench.szse_replay import replay_context
    source = market_source()
    events = normalized(source)
    plan = ReplayPlan.from_tables(*source, day='2026-06-30')
    options = ReplayOptions(MATCHING_EPISODES_REPLAY, True)
    windows = split_event_windows(canonicalize_event_block(events))
    replay = build_formal_event_replay(windows, mode='shadow', replay_options=options, replay_plan=plan)
    assert replay.event_prestate.attrs['replay_options'] == options.metadata()
    actual = project_depth_match_events(events, replay_options=options, replay_plan=plan)
    with replay_context(plan, fix_a=True, fix_c=True, post_state=True):
        expected = project_depth_match_events(events, compact=False)
    pd.testing.assert_frame_equal(actual, expected, check_exact=True)


def test_B_endpoints_and_holding_use_explicit_metadata():
    from algobench.event_prestate import _PostStateFrame
    from algobench.algorithm_purpose_factors import _cancel_price_association
    from algobench.formal_open5m_observation import build_open5m_grid
    pre = pd.DataFrame(dict(event_pos=[0, 1, 2], seq=[1, 2, 3], event_leg=['cancel', 'trade', 'order'],
        action_order_id=[7, 0, 8], ts=pd.to_datetime(['2026-06-30 09:30:00.100',
        '2026-06-30 09:30:00.200', '2026-06-30 09:30:00.400']),
        microprice_tick_pre=[100., 100.1, 100.4], spread_ticks_pre=[2., 2., 2.],
        best_bid_tick_pre=[99., 99.1, 99.4], best_ask_tick_pre=[101., 101.1, 101.4],
        best_bid_qty_pre=100, best_ask_qty_pre=100))
    post = pre.copy()
    post['microprice_tick_pre'] = [999., 100.3, 100.5]
    post['best_bid_tick_pre'] += .1
    post['best_ask_tick_pre'] += .1
    lifecycle = pd.DataFrame(dict(order_id=[7], first_cancel_seq=[1], first_cancel_ts=[pre.ts.iloc[0]]))
    old = _cancel_price_association(lifecycle, pre, tick_size=1.)
    old_grid = build_open5m_grid(pre)
    pre.attrs.update(szse_post_event_hold=True, szse_post_state_frame=_PostStateFrame(post))
    actual = _cancel_price_association(lifecycle, pre, tick_size=1.)
    new_grid = build_open5m_grid(pre)
    assert np.isclose(old[0][0], np.tanh(.1/2))
    assert np.isclose(actual[0][0], np.tanh(.3/2))
    assert np.isclose(new_grid.microprice[1] - old_grid.microprice[1], .1)


def test_config_hash_preserves_original_and_separates_options():
    from algobench.formal_engine import EngineConfig
    from dataclasses import replace
    original = EngineConfig(replay_options=ReplayOptions())
    assert original.config_hash == replace(original, replay_options=ReplayOptions()).config_hash
    assert original.config_hash != EngineConfig().config_hash
    assert original.config_hash != replace(original,
        replay_options=ReplayOptions(MATCHING_EPISODES_REPLAY)).config_hash
