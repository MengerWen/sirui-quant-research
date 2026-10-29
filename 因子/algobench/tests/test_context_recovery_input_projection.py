from dataclasses import fields

import numpy as np
import pandas as pd
import pytest

from algobench import formal_contexts as contexts
from algobench.formal_factor_input import FactorInputOptions
from test_formal_contexts import _order_inputs


def assert_bits(actual, expected):
    assert actual.dtype == expected.dtype
    np.testing.assert_array_equal(actual.view(np.uint64) if actual.dtype == np.float64 else actual,
        expected.view(np.uint64) if expected.dtype == np.float64 else expected)


def assert_context(actual, expected):
    assert actual.ids == expected.ids
    assert dict(actual.telemetry) == dict(expected.telemetry)
    for name in ('order_ids', 'values', 'coverage'):
        assert_bits(getattr(actual, name), getattr(expected, name))
    if actual.reference_contexts is not None:
        assert_context(actual.reference_contexts, expected.reference_contexts)
    assert (actual.scale_comparison is None) == (expected.scale_comparison is None)
    if actual.scale_comparison is not None:
        for name in actual.scale_comparison:
            assert_bits(actual.scale_comparison[name], expected.scale_comparison[name])


@pytest.mark.parametrize('mode', ['v1', 'v2', 'public_v3', 'public_v5'])
@pytest.mark.parametrize('layout', ['aligned', 'duplicates', 'index', 'missing_optional'])
def test_context_projection_preserves_complete_consumption(monkeypatch, mode, layout):
    life, prestate, events, impacts = _order_inputs()
    life['visible_initial_quantity'] = [0, 30]
    life['visible_has_add'] = [True, False]
    prestate['visible_display_best_bid_tick_pre'] = prestate.best_bid_tick_pre + 1.
    prestate['visible_display_best_ask_tick_pre'] = prestate.best_ask_tick_pre + 2.
    prestate['unused_book'] = [[1, 2, 3]] * len(prestate)
    prestate.attrs['diagnostic'] = ['retained']
    if layout == 'duplicates':
        extra = prestate.iloc[:1].copy()
        extra['best_bid_tick_pre'] = 10000.
        prestate = pd.concat([prestate.iloc[::-1], extra])
    elif layout == 'index':
        prestate = prestate.drop(columns=['action_order_id', 'event_pos'])
    elif layout == 'missing_optional':
        prestate = prestate.drop(columns=['qty_ahead_pre', 'book_imbalance_pre', 'ask_qty_topn_pre'])
    original = prestate.copy(deep=True)
    options = {} if mode == 'v1' else dict(depth_scale=900.,
        marketability_scale_ticks=2.8853900817779268, book_decay_ticks=4.328085122666891)
    if mode.startswith('public_'):
        options['input_options'] = FactorInputOptions(public_order_behavior=True,
            public_definition=mode.split('_')[1])
    actual = contexts.build_order_context_matrix(life, prestate, events,
        market_impacts=impacts, **options)
    with monkeypatch.context() as patch:
        patch.setattr(contexts, '_context_order_prestate', lambda frame: frame)
        expected = contexts.build_order_context_matrix(life, prestate, events,
            market_impacts=impacts, **options)
    assert_context(actual, expected)
    pd.testing.assert_frame_equal(prestate, original)
    assert prestate.attrs == original.attrs
    projected = contexts._context_order_prestate(prestate)
    assert 'unused_book' not in projected and not projected.attrs


@pytest.mark.parametrize('compact', ['none', 'both', 'bid', 'ask', 'incomplete'])
@pytest.mark.parametrize('layout', ['ordered', 'shuffled', 'duplicates', 'empty'])
def test_recovery_projection_preserves_complete_consumption(monkeypatch, compact, layout):
    pytest.importorskip('numba')
    from algobench import formal_recovery as recovery
    from test_formal_recovery import recovery_case
    frame, shocks = recovery_case()
    for side in ('bid', 'ask'):
        if compact in ('both', side, 'incomplete'):
            books = frame[f'{side}_prices_topn_pre']
            frame[f'{side}_topn_count_pre'] = books.map(len).astype(np.int64)
            frame[f'{side}_topn_boundary_pre'] = books.map(min if side == 'bid' else max)
    if compact == 'incomplete':
        frame = frame.drop(columns=['ask_topn_boundary_pre'])
    frame['unused_lists'] = [[9, 8, 7]] * len(frame)
    frame.attrs['diagnostic'] = ['retained']
    if layout == 'shuffled':
        frame = frame.sample(frac=1, random_state=31)
    elif layout == 'duplicates':
        frame = pd.concat([frame, frame.iloc[[0, 3]]]).sample(frac=1, random_state=31)
    elif layout == 'empty':
        frame = frame.iloc[:0]
    original = frame.copy(deep=True)
    actual = recovery.build_recovery_primitives(frame, shocks)
    with monkeypatch.context() as patch:
        patch.setattr(recovery, '_recovery_event_inputs', lambda frame: frame)
        expected = recovery.build_recovery_primitives(frame, shocks)
    for field in fields(actual):
        assert_bits(getattr(actual, field.name), getattr(expected, field.name))
    pd.testing.assert_frame_equal(frame, original)
    assert frame.attrs == original.attrs
    projected = recovery._recovery_event_inputs(frame)
    assert 'unused_lists' not in projected and not projected.attrs
    for side in ('bid', 'ask'):
        if all(f'{side}_{name}_pre' in frame for name in ('topn_count', 'topn_boundary')):
            assert f'{side}_prices_topn_pre' not in projected
