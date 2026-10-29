import numpy as np
import pandas as pd
import pytest

from algobench import formal_window_states_v2 as states
from test_formal_window_states_v2 import full_path
from test_window_purpose_quote_projection import attached


@pytest.mark.parametrize('mode', ['pre', 'post', 'execution_post'])
@pytest.mark.parametrize('layout', ['ordered', 'shuffled', 'duplicates', 'missing_optional'])
@pytest.mark.parametrize('subset', [False, True])
def test_window_input_projection_preserves_complete_consumer(monkeypatch, mode, layout, subset):
    rows = full_path(100. + np.cumsum(np.tile([-1., 2.], 150)))
    rows['unused_book_lists'] = [[1, 2, 3]] * len(rows)
    rows['last_trade_direction_pre'] = np.tile([-1., 1.], 150)
    rows.attrs['diagnostic'] = ['retained']
    if layout == 'shuffled':
        rows = rows.sample(frac=1, random_state=73)
    elif layout == 'duplicates':
        rows = pd.concat([rows, rows.iloc[[7, 21]]]).sample(frac=1, random_state=73)
    elif layout == 'missing_optional':
        rows = rows.drop(columns=['trade_direction', 'last_trade_direction_pre'])
    if mode != 'pre':
        post = rows.copy()
        post['best_bid_tick_pre'] += .25
        post['best_ask_qty_pre'] *= 1.5
        rows, _ = attached(rows, post)
    if mode == 'execution_post':
        rows['trade_price_tick'] = rows.price_tick + 2.
        rows.attrs['trade_price_source'] = 'execution-v1'
    original = rows.copy(deep=True)
    attrs = rows.attrs.copy()
    options = dict(lambda_rv=.1, bid_depth_scale=1000., ask_depth_scale=1000.,
        raw_units_per_tick=1., state_ids=states.WINDOW_STATE_IDS_V2[5:] if subset else None)
    actual = states.build_window_states_v2(rows, **options)
    with monkeypatch.context() as patch:
        patch.setattr(states, '_window_event_inputs', lambda frame: frame)
        expected = states.build_window_states_v2(rows, **options)
    assert actual.ids == expected.ids
    np.testing.assert_array_equal(actual.values.view(np.uint64), expected.values.view(np.uint64))
    np.testing.assert_array_equal(actual.coverage, expected.coverage)
    assert actual.telemetry == expected.telemetry
    pd.testing.assert_frame_equal(rows, original)
    assert rows.attrs == attrs
    projected = states._window_event_inputs(rows)
    assert 'unused_book_lists' not in projected and not projected.attrs


def test_projection_preserves_execution_price_contract_error():
    rows = full_path()
    rows.attrs['trade_price_source'] = 'execution-v1'
    with pytest.raises(ValueError, match='execution price contract requires trade_price_tick'):
        states.build_window_states_v2(rows, lambda_rv=.1, bid_depth_scale=1000.,
            ask_depth_scale=1000., raw_units_per_tick=1.)
