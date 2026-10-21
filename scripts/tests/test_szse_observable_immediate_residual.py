"""可观测即时全撤在公共回放、前态及历史合同中的定义。"""
from pathlib import Path
import sys

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_szse_visible_tables import DAY, frames
from test_szse_replay_book import normalized
from test_native_replay_migration import numeric_kernel
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.event_prestate import build_event_prestate
from algobench.replay_options import ReplayOptions, validate_replay_plan
from algobench.szse_replay import ReplayPlan
from snapshot.replay.visible import szse_visible_tables


CONTRACT = 'szse-observable-immediate-residual-v1'
VERSION = 'szse-matching-episodes-v6'


def immediate_source(shape='single', side='B'):
    if shape == 'zero':
        source = frames([(1, 10, 'B', 200, 0., 'M', '09:30:00')],
            cancels=[(2, 10, 'B', 200, '09:30:00')])
    else:
        orders = [(1, 1, 'S', 200 if shape == 'partial_first' else 100, 10., 'L', '09:29:00')]
        if shape != 'single':
            orders.append((2, 2, 'S', 100, 10.50 if shape == 'outside_cage' else 10.01, 'L', '09:29:00'))
        seq = len(orders)+1
        orders.append((seq, 10, 'B', 300 if shape == 'multi' else 200, 0., 'M', '09:30:00'))
        trades = [(seq+1, 10, 1, 100, 10., 'N', '09:30:00')]
        if shape == 'multi':
            trades.append((seq+2, 10, 2, 100, 10.01, 'N', '09:30:00'))
        source = frames(orders, trades, [(seq+len(trades)+1, 10, 'B', 100, '09:30:00')])
    if side == 'S':
        source[0]['side'] = source[0].side.map({'B': 'S', 'S': 'B'})
        source[0]['price'] = source[0].price.map(lambda value: 20.-value if value else 0.)
        if len(source[1]):
            source[1][['bid_id', 'ask_id']] = source[1][['ask_id', 'bid_id']].to_numpy()
            source[1]['price'] = 20.-source[1].price
        source[2]['side'] = 'S'
    return source


@pytest.mark.parametrize('shape', ['single', 'second_inside', 'outside_cage', 'partial_first', 'multi', 'zero'])
@pytest.mark.parametrize('side', ['B', 'S'])
def test_observable_full_adjacent_cancel_has_execution_only_quantity(shape, side):
    source = immediate_source(shape, side)
    options = ReplayOptions.corrected()
    assert options.version == VERSION
    assert options.cancel_classification == CONTRACT
    plan = ReplayPlan.from_tables(*source, day=DAY, cancel_classification=options.cancel_classification,
        terminal_closure=options.terminal_closure)
    validate_replay_plan(options, plan, events=normalized(source))
    row = plan.classifications[10]
    assert row.label == 'immediate_no_residual' and not row.uncertain and not row.ambiguous
    assert row.visible_quantity == row.initial_quantity
    assert row.published_remainder == 0 and not row.has_visible_add
    out = szse_visible_tables(*source, day=DAY, cancel_classification=CONTRACT)
    assert out.cancel.empty
    assert out.order.order_id.eq(10).sum() == (shape != 'zero')
    assert out.diagnostics['immediate_residual_orders'] == 1
    assert out.diagnostics['immediate_residual_removed_quantity'] == (200 if shape == 'zero' else 100)
    assert out.diagnostics['original_quantity'] == (2*out.diagnostics['trade_quantity']
        + out.diagnostics['original_cancel_quantity'] + out.diagnostics['source_live_quantity'])


@pytest.mark.parametrize('accelerated', [False, True])
def test_public_prestate_excludes_immediate_remainder_and_investor_cancel(numeric_kernel, accelerated):
    source = immediate_source('second_inside')
    result = build_event_prestate(split_event_windows(canonicalize_event_block(normalized(source))),
        accelerated=accelerated, _capture_post=True)
    assert result.attrs['replay_options']['version'] == VERSION
    assert result.attrs['szse_cancel_classification_diagnostics']['immediate_residual_orders'] == 1
    assert not result.event_leg.eq('cancel').any()
    post = result.attrs['szse_post_state_frame'].frame
    assert not post.best_bid_qty_pre.gt(0).any()


@pytest.mark.parametrize('exception', ['partial_cancel', 'delayed_multilevel', 'missing_multilevel_cancel',
    'noncontiguous', 'unclosed', 'unknown_reference', 'limit_price_violation', 'after_cutoff'])
def test_observable_contract_preserves_input_and_matching_failures(exception):
    source = immediate_source('multi' if 'multilevel' in exception else 'second_inside')
    if exception == 'partial_cancel':
        source[2]['qty'] = 50
    elif exception == 'delayed_multilevel':
        source[2]['seq'] += 1
    elif exception == 'missing_multilevel_cancel':
        source = (pd.concat([source[0], frames([(20, 20, 'B', 100, 9.9, 'L', '09:30:01')])[0]]),
            source[1], source[2].iloc[:0])
    elif exception == 'noncontiguous':
        source[1]['seq'] += 1
        source[2]['seq'] += 1
    elif exception == 'unclosed':
        source = (*source[:2], source[2].iloc[:0])
    elif exception == 'unknown_reference':
        source[1]['ask_id'] = 999
    elif exception == 'limit_price_violation':
        source[1]['price'] = 9.99
    else:
        source[2]['data_time'] = pd.Timestamp(DAY+' 09:35:00')
    options = ReplayOptions.corrected()
    with pytest.raises(ValueError):
        plan = ReplayPlan.from_tables(*source, day=DAY, cancel_classification=options.cancel_classification,
            terminal_closure=options.terminal_closure)
        validate_replay_plan(options, plan, events=normalized(source))


@pytest.mark.parametrize('field', ['seq', 'data_time'])
def test_separate_single_level_investor_cancel_remains_visible(field):
    source = immediate_source('second_inside')
    source[2][field] += 1 if field == 'seq' else pd.Timedelta(milliseconds=1)
    options = ReplayOptions.corrected()
    plan = ReplayPlan.from_tables(*source, day=DAY, cancel_classification=options.cancel_classification)
    validate_replay_plan(options, plan)
    assert plan.classifications[10].has_visible_add
    assert plan.classifications[10].visible_quantity == 200
    assert plan.classifications[10].label == 'active_cancel'


def test_explicit_v5_preserves_its_signed_cancel_and_ambiguity_contract():
    options = ReplayOptions('szse-matching-episodes-v5', True)
    plan = ReplayPlan.from_tables(*immediate_source('second_inside'), day=DAY,
        cancel_classification=options.cancel_classification, terminal_closure=options.terminal_closure)
    validate_replay_plan(options, plan)
    assert plan.classifications[10].visible_quantity == 200
    assert plan.diagnostics['rule_supported_investor_cancels'] == 1
    ambiguous = ReplayPlan.from_tables(*immediate_source('single'), day=DAY,
        cancel_classification=options.cancel_classification)
    with pytest.raises(ValueError, match='uncertain or ambiguous'):
        validate_replay_plan(options, ambiguous)


def test_observable_plan_requires_the_matching_version_contract():
    source = immediate_source('single')
    plan = ReplayPlan.from_tables(*source, day=DAY, cancel_classification=CONTRACT)
    with pytest.raises(ValueError, match='classification'):
        validate_replay_plan(ReplayOptions('szse-matching-episodes-v5', True), plan)


def test_zero_fill_own_best_without_a_quote_has_no_observable_submission(numeric_kernel):
    source = immediate_source('zero')
    source[0]['ord_type'] = 'U'
    visible = szse_visible_tables(*source, day=DAY, cancel_classification=CONTRACT)
    assert visible.order.empty and visible.cancel.empty
    windows = split_event_windows(canonicalize_event_block(normalized(source)))
    result = build_event_prestate(windows)
    assert result.empty
    assert result.attrs['szse_cancel_classification_diagnostics']['immediate_residual_orders'] == 1


@pytest.mark.parametrize('accelerated', [False, True])
def test_observable_lifecycle_has_no_immediate_cancel_or_remainder(numeric_kernel, accelerated):
    from algobench.formal_lifecycle import build_formal_lifecycle
    windows = split_event_windows(canonicalize_event_block(normalized(immediate_source('second_inside'))))
    prestate = build_event_prestate(windows, accelerated=accelerated)
    assert prestate.loc[prestate.event_leg.eq('order'), 'qty'].tolist() == [100]
    lifecycle = build_formal_lifecycle(windows, event_prestate=prestate, accelerated=accelerated)
    row = lifecycle.set_index('order_id').loc[10]
    assert row.submit_qty == row.traded_qty == 100
    assert row.cancelled_qty == 0
    assert row.cancel_events == []
    assert row.conservation_ok


@pytest.mark.parametrize('direct', [False, True])
def test_formal_pair_inputs_use_observable_order_and_cancel_quantities(numeric_kernel, direct):
    from algobench.formal_artifact_graph import Artifact
    from algobench.formal_engine import build_shared_artifacts
    block = canonicalize_event_block(normalized(immediate_source('second_inside')))
    shared = build_shared_artifacts(block, required_artifacts={Artifact.LIFECYCLE},
        build_pair_stock_context_on_return=False, pair_lifecycle_projection=True,
        pair_direct_preparation=direct)
    row = shared.lifecycle.set_index('order_id').loc[10]
    assert row.submit_qty == 100
    assert row.cancel_events == (None if direct else [])
    if direct:
        from algobench.formal_engine import _prepare_direct_pair_inputs
        _, prepared = _prepare_direct_pair_inputs(split_event_windows(block), shared.event_prestate)
        assert len(prepared.cancels.cancel_seq) == 0
    assert shared.canonical_events.loc[shared.canonical_events.etype.eq('order')
        & shared.canonical_events.order_id.eq(10), 'qty'].tolist() == [100]
    assert not shared.canonical_events.etype.eq('cancel').any()


@pytest.mark.parametrize('shape', ['single', 'multi', 'zero', 'partial_first', 'outside_cage'])
def test_native_tables_and_reused_events_have_identical_public_plan(shape):
    source = immediate_source(shape)
    options = ReplayOptions.corrected()
    kwargs = dict(cancel_classification=options.cancel_classification, terminal_closure=options.terminal_closure)
    tables = ReplayPlan.from_tables(*source, day=DAY, **kwargs)
    events = ReplayPlan.from_events(normalized(source), **kwargs)
    assert events.source_identity == tables.source_identity
    assert events.diagnostics == tables.diagnostics
    assert events.market_prices == tables.market_prices
    assert events.terminal_price_proofs == tables.terminal_price_proofs
    pd.testing.assert_frame_equal(pd.DataFrame(events.classifications.values()),
        pd.DataFrame(tables.classifications.values()), check_exact=True)


def test_calibration_numeric_block_preserves_public_frame_and_prestate():
    import numpy as np
    from snapshot.events import build_event_stream
    from run_open5m_kernel_calibration_szse_history import build_calibration_event_block, _load_open5m_window_cached
    source = immediate_source('multi')
    reference = canonicalize_event_block(build_event_stream(*source), window_spec=_load_open5m_window_cached())
    actual = build_calibration_event_block(*source, date=DAY, code='000001', include_preopen_context=True)
    pd.testing.assert_frame_equal(actual.frame, reference.frame, check_exact=True)
    np.testing.assert_array_equal(actual.context_positions, reference.context_positions)
    np.testing.assert_array_equal(actual.evidence_positions, reference.evidence_positions)
    options = ReplayOptions.corrected()
    plan = ReplayPlan.from_events(reference.frame, cancel_classification=options.cancel_classification,
        terminal_closure=options.terminal_closure)
    left = build_event_prestate(split_event_windows(reference), replay_options=options, replay_plan=plan)
    right = build_event_prestate(split_event_windows(actual), replay_options=options, replay_plan=plan)
    pd.testing.assert_frame_equal(left, right, check_exact=True)
