import numpy as np
import pandas as pd
import pytest

from algobench.algorithm_purpose_factors import _cancel_price_association
from algobench.event_prestate import _PostStateFrame
from algobench.formal_window_states_v2 import build_window_states_v2, WINDOW_STATE_IDS_V2
from test_formal_window_states_v2 import full_path


def attached(rows, post):
    calls = []
    def materialize(*, columns=None):
        calls.append(columns)
        return post.copy() if columns is None else post.loc[:, list(columns)].copy()
    rows = rows.copy()
    rows.attrs.update(szse_post_event_hold=True,
        szse_post_state_frame=_PostStateFrame.deferred(materialize, projection_factory=materialize))
    return rows, calls


@pytest.mark.parametrize('pattern', ['flat', 'moving', 'missing', 'shuffled'])
@pytest.mark.parametrize('selected', [None, WINDOW_STATE_IDS_V2[5:]])
def test_window_projection_equals_full_post_state_bits_and_telemetry(pattern, selected):
    rows = full_path(100 + np.cumsum(np.tile([-1., 2.], 150)))
    post = rows.copy()
    post['best_bid_tick_pre'] += .5
    post['best_ask_qty_pre'] *= 1.5
    post['unused_book_lists'] = [[1, 2, 3]] * len(post)
    if pattern == 'flat':
        post['best_bid_tick_pre'] = 100.
        post['best_ask_tick_pre'] = 102.
    elif pattern == 'missing':
        post.loc[::11, 'best_bid_tick_pre'] = np.nan
    elif pattern == 'shuffled':
        post = post.sample(frac=1, random_state=7)
    frame, calls = attached(rows, post)
    args = dict(lambda_rv=.1, bid_depth_scale=1000., ask_depth_scale=1000.,
        raw_units_per_tick=1., state_ids=selected)
    expected = build_window_states_v2(rows, _temporal_quote_rows=post, **args)
    actual = build_window_states_v2(frame, **args)
    np.testing.assert_array_equal(actual.values.view(np.uint64), expected.values.view(np.uint64))
    np.testing.assert_array_equal(actual.coverage, expected.coverage)
    assert actual.telemetry == expected.telemetry
    assert calls and all(columns is not None and 'unused_book_lists' not in columns for columns in calls)


def test_selected_window_states_accept_narrow_external_post_quotes():
    rows = full_path()
    post = rows.drop(columns=['seq', 'bid_depth_topn_pre', 'ask_depth_topn_pre'])
    frame, calls = attached(rows, post)
    args = dict(lambda_rv=.1, bid_depth_scale=None, ask_depth_scale=None, raw_units_per_tick=1.,
        state_ids=WINDOW_STATE_IDS_V2[:5])
    expected = build_window_states_v2(rows, _temporal_quote_rows=post, **args)
    actual = build_window_states_v2(frame, **args)
    np.testing.assert_array_equal(actual.values.view(np.uint64), expected.values.view(np.uint64))
    assert actual.telemetry == expected.telemetry and calls[-1] is None


@pytest.mark.parametrize('missing_micro', [False, True])
def test_cancel_endpoint_projection_preserves_complete_scalar_contract(missing_micro):
    rows = full_path(100. + np.arange(300))
    rows['microprice_tick_pre'] = rows.best_bid_tick_pre + 1.
    rows['spread_ticks_pre'] = 2.
    post = rows[['event_pos', 'microprice_tick_pre']].copy()
    post['microprice_tick_pre'] += .5
    post['unused_book_lists'] = [[1, 2, 3]] * len(post)
    if missing_micro:
        post.loc[::7, 'microprice_tick_pre'] = np.nan
    frame, calls = attached(rows, post)
    life = pd.DataFrame({'first_cancel_ts': pd.to_datetime([
        '2026-04-22 09:30:00.000', '2026-04-22 09:31:00.000', None, '2026-04-22 09:34:59.751'])})
    expected = _cancel_price_association(life, rows, tick_size=1., _endpoint_quote_rows=post)
    actual = _cancel_price_association(life, frame, tick_size=1.)
    for left, right in zip(actual, expected, strict=True):
        np.testing.assert_array_equal(left.view(np.uint64) if left.dtype.kind == 'f' else left,
            right.view(np.uint64) if right.dtype.kind == 'f' else right)
    assert calls == [('event_pos', 'microprice_tick_pre')]
