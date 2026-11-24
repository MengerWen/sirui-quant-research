from dataclasses import replace
import math
import os
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from algobench.formal_engine import ScoreParameters
from algobench.formal_response_engine import IntColumnarLookup, PairStockContext, build_pair_stock_context
from algobench import formal_scorers as scorers


def inputs():
    random = np.random.default_rng(7893)
    count = 512
    day = pd.Timestamp('2024-01-02').value
    start = day + 34_200_000_000_000
    first = start + random.integers(-1_000_000_000, 3_601_000_000_000, count, dtype=np.int64)
    last = first + random.integers(-2_000_000_000, 2_000_000_000, count, dtype=np.int64)
    first[::131], last[::127] = pd.NaT.value, pd.NaT.value
    ids = np.arange(count, dtype=np.int64) + 2**54
    sequences = ids.copy()
    lifecycle = pd.DataFrame({'order_id': ids, 'submit_ts': pd.to_datetime(first), 'submit_seq': sequences})
    requested = ids.copy()
    requested[1] = 2**54 + 9999
    edges = pd.DataFrame({'cancel_order_id': requested, 'cancel_ts': pd.to_datetime(last),
        'cancel_seq': sequences + random.integers(-10, 11, count, dtype=np.int64)})
    lookup = IntColumnarLookup.from_frame(lifecycle, key_column='order_id')
    context = PairStockContext(code='000001', date='2024-01-02', lifecycle=lookup,
        order_prestate=None, cancel_prestate=None, response=None)
    artifacts = SimpleNamespace(code='000001', date='2024-01-02', pair_stock_context=context)
    return artifacts, edges


@pytest.mark.parametrize('power', [1., 1.3, 2.7])
@pytest.mark.parametrize('native', [False, True])
def test_batch_urgency_matches_scalar_bits_with_missing_and_large_integer_coordinates(power, native):
    from algobench.formal_pair_native import PairNativeExecution, pair_native_execution
    artifacts, edges = inputs()
    params = ScoreParameters(theta_wall_seconds=20., theta_events=100., theta_qty=1., theta_price=1., p=power)
    expected = []
    for edge in edges.itertuples(index=False):
        old = artifacts.pair_stock_context.lifecycle.get(edge.cancel_order_id)
        expected.append(math.nan if old is None else scorers._hybrid_kernel(
            old.submit_ts, edge.cancel_ts, old.submit_seq, edge.cancel_seq, params))
    with pair_native_execution(PairNativeExecution(enabled=native, build_manifest="unused-by-f51")):
        actual = scorers._active_revision_urgencies(artifacts, params, edges)
    assert actual is not None
    np.testing.assert_array_equal(actual.view(np.uint64), np.asarray(expected).view(np.uint64))
    assert np.count_nonzero(actual > 0) > 450


@pytest.mark.parametrize('change', ['small', 'unbound', 'floating_sequence', 'nullable_sequence',
    'timezone', 'other_day', 'negative_sequence'])
def test_unproven_urgency_inputs_use_the_scalar_path(change):
    artifacts, edges = inputs()
    params = ScoreParameters(theta_wall_seconds=20., theta_events=100., theta_qty=1., theta_price=1.)
    if change == 'small':
        edges = edges.iloc[:127]
    elif change == 'unbound':
        artifacts.pair_stock_context = replace(artifacts.pair_stock_context, date='2024-01-03')
    elif change == 'floating_sequence':
        edges['cancel_seq'] = edges.cancel_seq.astype(float)
    elif change == 'nullable_sequence':
        edges['cancel_seq'] = edges.cancel_seq.astype('Int64')
        edges.loc[2, 'cancel_seq'] = pd.NA
    elif change == 'timezone':
        edges['cancel_ts'] = edges.cancel_ts.dt.tz_localize('Asia/Shanghai')
    elif change == 'other_day':
        edges.loc[2, 'cancel_ts'] += pd.Timedelta(days=1)
    elif change == 'negative_sequence':
        edges.loc[2, 'cancel_seq'] = -1
    assert scorers._active_revision_urgencies(artifacts, params, edges) is None


@pytest.mark.parametrize('public_orders', [False, True])
def test_active_revision_output_keeps_all_five_rings_when_urgencies_are_batched(monkeypatch, public_orders):
    from algobench.formal_array_native import ArrayNativeExecution, array_native_execution
    from test_formal_response_scorers import _artifacts, _params
    artifacts = _artifacts(new_price=101, shock_column='own_bbo_aggressive_strength', replacement_ahead=0.)
    impacts = artifacts.market_impacts.loc[artifacts.market_impacts.index.repeat(2)].reset_index(drop=True)
    impacts.loc[1, 'response_side'] = 'S'
    artifacts = replace(artifacts, market_impacts=impacts, input_options=replace(artifacts.input_options,
        public_order_behavior=public_orders))
    artifacts = replace(artifacts, pair_stock_context=build_pair_stock_context(artifacts))
    params = replace(_params('active_revision_cycle'), theta_marketability_ticks=1.)
    edges = pd.concat([scorers._collect_local_best_pair_edges(artifacts, params, include_price=True)] * 128,
        ignore_index=True)
    monkeypatch.setattr(scorers, '_collect_local_best_pair_edges', lambda *args, **kwargs: edges.copy())
    monkeypatch.setattr(scorers, '_unified_response_scores_for_edges', lambda *args, **kwargs: np.full(len(edges), .75))
    assert scorers._active_revision_urgencies(artifacts, params, edges) is not None
    assert (scorers._active_revision_public_geometry(artifacts, edges) is not None) is public_orders
    manifest = os.environ.get('SIRUI_ARRAY_NATIVE_MANIFEST')
    with array_native_execution(ArrayNativeExecution(enabled=bool(manifest), build_manifest=manifest)):
        actual = scorers.score_active_revision_cycle(artifacts, params)
    monkeypatch.setattr(scorers, '_active_revision_urgencies', lambda *args: None)
    expected = scorers.score_active_revision_cycle(artifacts, params)
    pd.testing.assert_series_equal(actual.scores, expected.scores, check_exact=True)
    pd.testing.assert_series_equal(actual.horizon_anchors, expected.horizon_anchors, check_exact=True)


def test_native_five_rings_preserve_scalar_scores_and_missing_bits():
    from algobench.formal_array_native import load_array_library, _python_scalar_math
    manifest = os.environ.get('SIRUI_ARRAY_NATIVE_MANIFEST')
    if not manifest or _python_scalar_math() is None:
        pytest.skip('requires a native array build and the CPython scalar math runtime')
    library = load_array_library(manifest)
    if library.active_revision_kernel is None:
        pytest.skip('requires the native active revision translation unit')
    rng = np.random.default_rng(77123)
    count = 8192
    columns = rng.random((9, count))
    columns[:2] *= 120.
    columns[4:6] *= 1_000_000.
    columns[4, ::11] = np.nan
    columns[5, ::23] = -1.
    columns[6, ::17] = np.inf
    columns[6, 1::17] *= -50
    columns[2, ::37] = 0.
    columns[8, ::41] = 0.
    columns[0, ::47] = 987.5
    columns[7, ::59] = np.nextafter(0., 1.)
    available = np.arange(count) % 71 != 0
    params = ScoreParameters(theta_wall_seconds=1.5, theta_events=50., registered_logic='active_revision_cycle')
    expected = np.full(count, np.nan, dtype=np.float64)
    expected[available] = [scorers._active_revision_ring_score(params, *row)
        for row in zip(*(values[available] for values in columns), strict=True)]
    observed = library.active_revision_ring(columns, available, params)
    np.testing.assert_array_equal(observed.view(np.uint64), expected.view(np.uint64))
