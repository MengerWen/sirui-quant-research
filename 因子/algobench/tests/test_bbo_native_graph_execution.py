from dataclasses import replace
import os
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from algobench.formal_bbo_matching import BboEdgeAccumulator,BboResponseCollector
from algobench.formal_bbo_side_execution import NativeBboEdgeAccumulator,compare_complete_graphs,native_graph_accumulator
from algobench.formal_pair_native import current_pair_native_execution
from test_production_pair_shards import _append,_graph_rows


def test_bbo_diagnostic_uses_the_same_scored_prefix_for_both_collectors(monkeypatch):
    from algobench import formal_bbo_side_execution as execution
    from algobench.formal_response_engine import ScoredPairArrays

    class Collector:
        _accumulator = None
        traversal_diagnostics = {}

        def consume(self, arrays):
            seen.append((arrays.array('edge_score').tolist(), arrays.cancel_anchor_position.tolist()))

    seen = []
    reference, candidate = Collector(), Collector()
    monkeypatch.setattr('algobench.formal_bbo_matching.BboResponseCollector',
        lambda artifacts, params, *, inputs=None: candidate)
    monkeypatch.setattr(execution, 'compare_complete_graphs', lambda *args: {'passed': True})
    spec = type('Spec', (), {'signature': 's', 'params': None})()
    sink = object.__new__(execution.BboSideSink)
    sink.first_batch_diagnostic = True
    sink.diagnostic_rows = 2
    sink._bbo_collectors = {spec: reference}
    sink._native_artifacts = None
    scores = ScoredPairArrays({'edge_score': np.array([.1, .3, .2])}, np.array([3, 3, 5]))

    with pytest.raises(execution.BboBatchDiagnostic) as stopped:
        sink._consume_response_sources(SimpleNamespace(num_rows=5), {'s': scores}, {})
    assert seen == [([.1, .3], [3, 3])] * 2
    assert stopped.value.record['input_candidate_rows'] == 2
    assert stopped.value.record['available_batch_rows'] == 5


def test_interval_order_bounds_count_only_the_selected_replacement_side():
    from algobench.formal_bbo_interval import interval_order_bounds, njit
    if njit is None:
        pytest.skip('requires the interval graph engine')
    orders = pd.DataFrame(dict(submit_ts=pd.to_datetime([8, 8, 15], unit='s'), side=['B', 'S', 'S']))
    times = np.array([0, 2, 4, 7, 8, 9, 10, 15], dtype=np.int64) * 1_000_000_000
    starts, stops = interval_order_bounds(orders, times, side='S')
    np.testing.assert_array_equal(starts, [0, 1, 5])
    np.testing.assert_array_equal(stops, [0, 5, 8])


def test_interval_replacement_sample_keeps_the_same_orders_and_input_order():
    from algobench.formal_bbo_side_execution import BboSideSink
    from algobench.formal_response_engine import ScoredPairArrays

    sink = BboSideSink.__new__(BboSideSink)
    sink.diagnostic_replacements = 2
    sink.diagnostic_rows = 3
    for received, wanted in (([13, 11, 19, 13, 19, 11, 23], [13, 11, 13]),
                             ([19, 11, 23, 13, 19, 13], [11, 13, 13])):
        ids = np.array(received, dtype=np.int64)
        arrays = ScoredPairArrays({'replacement_order_id': ids}, np.arange(len(ids), dtype=np.int64))
        sampled = sink._diagnostic_pair_sample(arrays)
        np.testing.assert_array_equal(sampled.array('replacement_order_id'), wanted)
        np.testing.assert_array_equal(sampled.cancel_anchor_position, np.flatnonzero(np.isin(ids, [11, 13]))[:3])
    np.testing.assert_array_equal(sink._replacement_sample, [11, 13])


@pytest.mark.parametrize('side', [0, 1])
def test_bbo_diagnostic_starts_at_original_side_cancel_percent(monkeypatch, side):
    from hashlib import sha256
    from algobench import formal_bbo_side_execution as execution
    from algobench.formal_pair_stream import PreparedPairCandidateInputs
    from test_formal_pair_native import native_stock_fixture, stock_bbo_setup

    fixture = native_stock_fixture(count=103)
    orders, cancels, csr = fixture[:3]
    axis = np.flatnonzero(orders.side_code[cancels.cancel_old_position] == (1 if side == 0 else -1))
    begin = len(axis)*50//100
    remaining = axis[begin:]
    artifacts, specs = stock_bbo_setup(fixture)
    monkeypatch.setattr(execution.BboSideSink, 'bind_context', lambda *_: None)
    monkeypatch.setattr('algobench.formal_worker_memory.reclaim_worker_memory', lambda: None)

    def produce(*args, prepared_inputs, **kwargs):
        assert prepared_inputs.orders is orders and prepared_inputs.child_csr is csr
        np.testing.assert_array_equal(prepared_inputs.cancels.cancel_ts_ns, cancels.cancel_ts_ns[remaining])
        raise execution.BboBatchDiagnostic({'diagnostic': True})

    monkeypatch.setattr('algobench.formal_engine._produce_pair_candidate_source', produce)
    result = execution.run_bbo_side(dict(lifecycle=artifacts.lifecycle, prestate=artifacts.event_prestate,
        context=artifacts.pair_stock_context, bbo_specs=specs.bbo_specs, bbo_first_batch_diagnostic=True,
        bbo_diagnostic_cancel_start_percent=50,
        kwargs=dict(prepared_inputs=PreparedPairCandidateInputs(orders, cancels, csr))), (0, side))
    assert result['cancel_sample'] == dict(cancel_start_percent=50, side_start_position=begin,
        side_cancel_count=len(axis), sampled_axis_count=len(remaining),
        original_cancel_positions_sha256=sha256(remaining.astype('<i8').tobytes()).hexdigest(),
        full_replacement_and_event_context=True)


@pytest.mark.parametrize('tied', [False, True])
def test_sparse_bbo_uses_adjusted_canonical_csr_and_preserves_matching(tied):
    from scipy import sparse
    from algobench.formal_bbo_side_execution import bind_shared_sparse_assignment
    from algobench.formal_sparse_assignment import rectangular_sparse_assignment
    from test_formal_bbo_node_axes import complete_graph

    graph, ts, seq = complete_graph(tied=tied)
    expected = graph.match(ts, seq, .2)
    visited = []

    def solve(weights, penalty, first, width):
        assert penalty == 0 and first == 0 and width == weights.shape[1]
        assert weights.has_canonical_format and np.all(weights.data > 0)
        dummy = sparse.eye(weights.shape[0], format='csr') * np.nextafter(0., 1.)
        rows, columns = rectangular_sparse_assignment(sparse.hstack((weights, dummy), format='csr'),
                                                       maximize=True)
        np.testing.assert_array_equal(rows, np.arange(weights.shape[0]))
        visited.append(weights.shape)
        return columns

    build = SimpleNamespace(shared_f40=True, identity={'frozen': 'assignment'}, solve_f40=solve)
    observed = bind_shared_sparse_assignment(graph, build)
    pd.testing.assert_frame_equal(graph.match(ts, seq, .2), expected, check_exact=True)
    assert visited == [(400, 200), (400, 200)]
    assert observed['identity'] == build.identity
    assert [(record['rows'], record['columns']) for record in observed['components']] == visited


def test_native_graph_context_is_confined_to_graph_mutation(monkeypatch):
    import algobench.formal_bbo_matching as matching
    source=_graph_rows();reference=BboEdgeAccumulator();_append(reference,source)
    monkeypatch.setattr('algobench.formal_pair_native.current_native_library',
        lambda:SimpleNamespace(identity={'frozen':'identity'}, library=SimpleNamespace()))
    seen=[]
    def selected(name,function):
        settings=current_pair_native_execution()
        assert settings.enabled and settings.threads==1 and not settings.production_algorithms
        seen.append(name)
        return function
    monkeypatch.setattr(matching,'_graph_function',selected)
    native=NativeBboEdgeAccumulator('frozen-build');_append(native,source)
    assert seen and not current_pair_native_execution().enabled
    np.testing.assert_array_equal(reference.data[:,:reference.count],native.data[:,:native.count])
    np.testing.assert_array_equal(reference.scores[:reference.count].view(np.uint64),native.scores[:native.count].view(np.uint64))


@pytest.mark.parametrize('own',[True,False])
@pytest.mark.parametrize('layout',['hash','interval','cross'])
def test_frozen_native_graph_preserves_complete_edges_and_matching(own,layout):
    manifest=os.environ.get('PAIR_NATIVE_TEST_BUILD')
    if not manifest:pytest.skip('requires an explicitly frozen PAIR_NATIVE_TEST_BUILD')
    from algobench.formal_bbo_interval import BboIntervalAccumulator
    from test_formal_bbo_matching import _fixture,_pairs,_ts,PARAMS
    artifacts=_fixture(side='B' if own else 'S',old_price=99 if own else 105)
    params=replace(PARAMS,registered_logic='best_quote_response_own_bbo' if own else 'best_quote_response_opposite_bbo')
    interval = layout != 'hash'
    if interval:
        artifacts.lifecycle['submit_ts']=artifacts.lifecycle['submit_ts'].astype('datetime64[ns]')
        artifacts.lifecycle.loc[artifacts.lifecycle.order_id==2,'submit_ts']=_ts(2.01)
    reference,candidate=(BboResponseCollector(artifacts,params) for _ in range(2))
    if not interval:
        reference._accumulator,candidate._accumulator=BboEdgeAccumulator(),BboEdgeAccumulator()
    if layout == 'cross':
        reference._accumulator = native_graph_accumulator(BboEdgeAccumulator(),manifest)
    candidate._accumulator=native_graph_accumulator(candidate._accumulator,manifest)
    assert isinstance(candidate._accumulator,BboIntervalAccumulator)==interval
    for score,replacement in ((.4,2),(.9,3),(.9,2),(np.nextafter(.9,1.),2)):
        arrays=_pairs(edge_score=[score],replacement_order_id=[replacement],side=['B' if own else 'S'])
        reference.consume(arrays);candidate.consume(arrays)
    left, right = (candidate, reference) if layout=='cross' else (reference, candidate)
    assert compare_complete_graphs(left,right)['passed']
    pd.testing.assert_frame_equal(reference.finish().matches,candidate.finish().matches,check_exact=True)
    assert not current_pair_native_execution().enabled


@pytest.mark.parametrize('buy,own', [(True, True), (False, False), (True, False), (False, True)])
def test_native_bbo_linear_windows_preserve_ragged_chunks_and_score_bits(buy, own):
    manifest = os.environ.get('PAIR_NATIVE_TEST_BUILD')
    if not manifest:
        pytest.skip('requires an explicitly frozen PAIR_NATIVE_TEST_BUILD')
    from algobench.formal_bbo_response_features import _linear_features
    from algobench.formal_primitives import DEFAULT_RAGGED_PAIR_BATCH, _ragged_window_pairs
    accumulation = NativeBboEdgeAccumulator(manifest)
    if accumulation.linear_windows is None:
        pytest.skip('requires the native linear windows translation unit')
    length = DEFAULT_RAGGED_PAIR_BATCH + 9
    sequence = np.arange(length, dtype=np.int64)
    inputs = SimpleNamespace(seq=sequence, ts=1_000_001 * sequence,
        bid=np.full(length, 101.), ask=np.full(length, 104.),
        delta=np.where(sequence % 2, -1., 1.))
    inputs.bid[3] = 111.
    inputs.ask[3] = 90.
    prepared = dict(buy=np.full(3, buy), old_price=np.full(3, 102.),
        submit_seq=np.array([-1., 15., 0.]), submit_ts=np.array([-1, -1, 0]),
        terminal_ts=np.full(3, inputs.ts[-1]), terminal_seq=np.array([np.inf, 20., np.nan]),
        action_seq=np.full(3, length + 2), action_ts=np.full(3, inputs.ts[-1] + 1_000_001))
    starts, stops, groups = np.array([3, 20, 7]), np.array([length, 20, 37]), np.arange(3)
    theta_wall, theta_events = 2.3, 9_123.7
    expected = [_linear_features(group, event, np.full(length, buy == own), inputs.bid, inputs.ask,
        inputs.ts, inputs.seq, own, prepared['buy'], prepared['old_price'], prepared['submit_seq'],
        prepared['submit_ts'], prepared['terminal_ts'], prepared['terminal_seq'], prepared['action_seq'],
        prepared['action_ts'], inputs.delta, theta_wall, theta_events)
        for group, event in _ragged_window_pairs(starts, stops)]
    observed = list(accumulation.linear_windows(inputs, prepared,
        [(groups, starts, stops, sequence)], theta_wall, theta_events))
    assert len(expected) == len(observed) == 2
    for actual_chunk, expected_chunk in zip(observed, expected):
        for actual, reference in zip(actual_chunk, expected_chunk):
            assert actual.dtype == reference.dtype and actual.tobytes() == reference.tobytes()


def test_native_backend_preserves_selected_interval_layout(monkeypatch):
    import algobench.formal_bbo_interval as intervals
    from algobench.formal_bbo_interval import BboIntervalAccumulator
    storage=BboIntervalAccumulator(np.array([7]),np.array([0]),np.array([3]),
        np.array([0,0,0],dtype=np.int8))
    original=storage.slots
    monkeypatch.setattr('algobench.formal_pair_native.current_native_library',
        lambda:SimpleNamespace(identity={'frozen':'identity'}, library=SimpleNamespace()))
    seen=[]

    def selected(name,function):
        settings=current_pair_native_execution()
        assert settings.enabled and settings.threads==1 and not settings.production_algorithms
        seen.append(name)
        return function

    monkeypatch.setattr(intervals,'_graph_function',selected)
    assert native_graph_accumulator(storage,'frozen-build') is storage
    assert storage.slots is original
    _append(storage,_graph_rows())
    assert storage.native_identity == {'frozen':'identity'}
    assert seen == ['accumulate_intervals'] and not current_pair_native_execution().enabled


def test_interval_clock_sample_compares_lifecycle_and_pair_order_timestamps():
    from algobench.formal_bbo_side_execution import BboBatchDiagnostic, BboSideSink
    from algobench.formal_response_engine import ScoredPairArrays

    sink = BboSideSink.__new__(BboSideSink)
    sink.diagnostic_backend = 'interval_clock'
    sink.diagnostic_batch_count = 2
    sink.diagnostic_pair_orders = SimpleNamespace(order_id=np.array([1, 2, 3]),
        submit_ts_ns=np.array([11, 19, 25], dtype=np.int64))
    reference = SimpleNamespace(orders=SimpleNamespace(index=pd.Index([2, 1])),
        inputs=SimpleNamespace(order_projection={'submit_ts': np.array([18, 11], dtype=np.int64)}))
    arrays = ScoredPairArrays({
        'replacement_order_id': np.array([1, 2, 3]),
        'replacement_submit_ts': np.array([11, 19, 25], dtype='datetime64[ns]'),
        'cancel_ts': np.array([11, 19, 3_110_000_026], dtype='datetime64[ns]'),
    })
    sink._record_interval_clock_sample(arrays, reference, 105)
    with pytest.raises(BboBatchDiagnostic) as error:
        sink._record_interval_clock_sample(arrays, reference, 101)
    record = error.value.record
    assert not record['factor_production_accepted'] and record['input_candidate_rows'] == 6
    first, second = record['clock_batches']
    assert [first['available_rows'], second['available_rows']] == [105, 101]
    assert first['lifecycle'] == dict(missing_orders=1, comparable_rows=2, differing_rows=1,
        minimum_delta_ns=0, maximum_delta_ns=1)
    assert first['prepared_orders'] == dict(missing_orders=0, comparable_rows=3, differing_rows=0,
        minimum_delta_ns=0, maximum_delta_ns=0)
    assert first['outside_pair_window'] == 1


def test_native_striped_intervals_preserve_complete_graph_and_winner_ordinals():
    from algobench.formal_bbo_interval import BboIntervalAccumulator, side_interval_geometry
    from algobench.formal_pair_native import current_native_library, pair_native_execution

    manifest = os.environ.get('PAIR_NATIVE_TEST_BUILD')
    if not manifest:
        pytest.skip('requires an explicitly frozen PAIR_NATIVE_TEST_BUILD')
    reference = NativeBboEdgeAccumulator(manifest)
    with pair_native_execution(reference.execution):
        if not hasattr(current_native_library().library, 'pair_bbo_graph_striped_side_intervals'):
            pytest.skip('requires a native build with striped interval traversal')
    orders = np.array([41, 43, 47, 53], dtype=np.int64)
    left, right = np.array([0, 0, 4, 0]), np.array([20, 15, 20, 20])
    event_sides = np.array([0] * 18 + [1] * 2, dtype=np.int8)
    order_sides = np.array([0, 0, 0, 1], dtype=np.int8)
    geometry = side_interval_geometry(left, right, event_sides, order_sides)
    unstriped = native_graph_accumulator(BboIntervalAccumulator(
        orders, left, right, event_sides, order_sides=order_sides,
        geometry=geometry), manifest)
    candidate = native_graph_accumulator(BboIntervalAccumulator(
        orders, left, right, event_sides, order_sides=order_sides,
        geometry=geometry, striped=True), manifest)

    source = np.arange(7, dtype=np.int64)
    prepared = dict(positions=source, new_id=np.array([41, 41, 43, 47, 53, 97, 41]),
        old_id=np.array([15, 11, 51, 56, 21, 31, 11]),
        buy=np.array([True, True, True, True, False, False, True]), new_ts=source + 60,
        new_seq=source + 80, action_ts=np.array([5, 5, 4, 3, 6, 7, 5]),
        action_seq=np.array([3, 3, 1, 2, 4, 5, 3]))
    events = np.r_[np.arange(10), np.arange(10, 20), 10, 10].astype(np.int64)
    first = np.arange(len(events), dtype=np.int64) % 3
    last = np.full(len(events), len(source), dtype=np.int64)
    weights = np.where(events % 4 == 0, .5, .75)
    amplitudes = np.array([.4, .4, .6, .8, .3, .4, .4])
    for block_size in (39, 113):
        for graph in (reference, unstriped, candidate):
            graph.append_ranges(first, last, events, weights, amplitudes, source, prepared,
                                block_size=block_size)
    def collector(graph):
        return SimpleNamespace(_accumulator=graph, positive_count=0, rejected_count=0,
                               best=np.zeros(1, dtype=np.float64))
    assert compare_complete_graphs(collector(candidate), collector(reference))['passed']
    assert not np.array_equal(candidate.direct.data[0, :candidate.direct.count],
                              unstriped.direct.data[0, :unstriped.direct.count])
    assert compare_complete_graphs(collector(candidate), collector(unstriped))['passed']
    evidence = candidate.telemetry()
    assert evidence['striped_products'] > 0 and evidence['striped_windows'] >= 4
    assert evidence['fallback_candidates'] > 0
    axis = np.arange(len(event_sides), dtype=np.int64)
    pd.testing.assert_frame_equal(candidate.match(axis, axis, 0.0),
                                  reference.match(axis, axis, 0.0), check_exact=True)


def test_interval_layout_passes_matching_helpers_to_its_complete_graph():
    from algobench.formal_bbo_interval import BboIntervalAccumulator
    storage = BboIntervalAccumulator(np.array([7]), np.array([0]), np.array([3]), np.zeros(3, dtype=np.int8))
    def solver(graph):
        pytest.fail('an empty graph has no sparse components')
    for helper in ('sparse_solver', 'single_side_node_codes', 'component_finder', 'positive_axes'):
        setattr(storage, helper, solver)
    assert storage.match(np.arange(3), np.arange(3), 0.).empty
    for helper in ('sparse_solver', 'single_side_node_codes', 'component_finder', 'positive_axes'):
        assert getattr(storage.direct, helper) is solver


def test_native_single_side_node_codes_and_matching():
    manifest = os.environ.get('PAIR_NATIVE_TEST_BUILD')
    if not manifest:
        pytest.skip('requires an explicitly frozen PAIR_NATIVE_TEST_BUILD')
    from algobench.formal_bbo_matching import _complete_graph_node_codes

    native = NativeBboEdgeAccumulator(manifest)
    reference = BboEdgeAccumulator()
    rng = np.random.default_rng(20261123)
    event, order = np.indices((330, 230)).reshape(2, -1)
    shuffle = rng.permutation(len(event))
    event, order = event[shuffle], order[shuffle]
    ts = rng.permutation(len(np.unique(event))).astype(np.int64) // 2
    seq = rng.permutation(len(ts)).astype(np.int64)
    count = len(event)
    data = np.vstack((event, np.zeros(count, np.int64), 10**12 + order * 3,
        (event + order) % 4, event % 3, event % 2, order % 17, order % 13, np.arange(count)))
    scores = rng.choice([0.1, 0.2, 0.3, 0.4], size=count)
    for graph in (native, reference):
        graph.data, graph.scores, graph.count = data, scores, count
    actual = native.single_side_node_codes(data, ts, seq)
    assert actual is not None
    for result, expected in zip(actual, _complete_graph_node_codes(data, np.arange(count), ts, seq)):
        np.testing.assert_array_equal(result, expected)
    pd.testing.assert_frame_equal(native.match(ts, seq, .15), reference.match(ts, seq, .15), check_exact=True)
    from algobench.formal_f40_streaming import _solve_component
    candidate = native_graph_accumulator(BboEdgeAccumulator(), manifest, component_csr=True)
    candidate.data, candidate.scores, candidate.count = data, scores, count
    native.sparse_solver = candidate.sparse_solver = lambda graph: _solve_component(graph, 0., False)
    pd.testing.assert_frame_equal(candidate.match(ts, seq, .15), native.match(ts, seq, .15), check_exact=True)
    assert candidate.csr_measurements[0]['edges'] == int(np.count_nonzero(scores > .15))
    # A repeated timestamp and sequence must retain the stable edge-order fallback.
    ts[:2], seq[:2] = 0, 0
    assert native.single_side_node_codes(data, ts, seq) is None
    pd.testing.assert_frame_equal(native.match(ts, seq, .15), reference.match(ts, seq, .15), check_exact=True)
    data[1, -1] = 1
    assert native.single_side_node_codes(data, ts, seq) is None


def test_native_product_ranges_preserve_underflow_and_penalty_boundaries():
    from algobench.formal_bbo_matching import _product_ranges

    manifest = os.environ.get('PAIR_NATIVE_TEST_BUILD')
    if not manifest:
        pytest.skip('requires an explicitly frozen PAIR_NATIVE_TEST_BUILD')
    accumulator = NativeBboEdgeAccumulator(manifest)
    if not accumulator._native_product_ranges:
        pytest.skip('requires native BBO product ranges')
    smallest = np.nextafter(0., 1.)
    values = np.array([smallest, 1e-300, .25, np.nextafter(.25, 1.), 1., .5, 1.])
    offsets = np.array([0, 5, 5, 7], dtype=np.int64)
    groups = np.tile(np.arange(3, dtype=np.int64), 8)
    kernels = np.repeat([0., -0., smallest, 1e-30, .5, 1., np.inf, np.nan], 3)
    for penalty in (0., .125, np.nextafter(.125, 0.), 1.):
        expected = _product_ranges(values, offsets, groups, kernels, penalty)
        actual = accumulator.product_ranges(values, offsets, groups, kernels, penalty)
        assert expected[:2] == actual[:2]
        for native, reference in zip(actual[2:], expected[2:]):
            np.testing.assert_array_equal(native, reference)


def test_native_bbo_components_preserve_labels_and_complete_matching():
    from scipy import sparse
    from algobench.formal_bbo_matching import _positive_numeric_pairs
    from test_formal_bbo_node_axes import complete_graph

    manifest = os.environ.get('PAIR_NATIVE_TEST_BUILD')
    if not manifest:
        pytest.skip('requires an explicitly frozen PAIR_NATIVE_TEST_BUILD')
    accumulator = NativeBboEdgeAccumulator(manifest)
    if accumulator.component_finder is None:
        pytest.skip('requires native BBO connected components')
    rows = np.array([7, 3, 7, 0, 8, 1], dtype=np.int64)
    columns = np.array([1, 3, 3, 0, 4, 0], dtype=np.int64)
    graph = sparse.coo_matrix((np.ones(len(rows), dtype=np.int8), (rows, columns + 9)),
                              shape=(16, 16)).tocsr()
    expected_count, expected_labels = sparse.csgraph.connected_components(graph, directed=False)
    count, labels = accumulator.component_finder(rows, columns, 9, 7)
    assert count == expected_count
    np.testing.assert_array_equal(labels, expected_labels)
    assert labels.dtype == expected_labels.dtype

    for tied in (False, True):
        reference, ts, seq = complete_graph(tied=tied)
        accumulator.data, accumulator.scores, accumulator.count = reference.data, reference.scores, reference.count
        pd.testing.assert_frame_equal(accumulator.match(ts, seq, .2), reference.match(ts, seq, .2),
                                      check_exact=True)

    reference, _, _ = complete_graph(components=2)
    edges = reference.data[1, :reference.count] == 0
    left, right = reference.data[0, :reference.count][edges], reference.data[2, :reference.count][edges]
    scores = reference.scores[:reference.count][edges]
    expected = _positive_numeric_pairs(left, right, scores, .2)
    actual = _positive_numeric_pairs(left, right, scores, .2, component_finder=accumulator.component_finder)
    for first, second in zip(actual, expected):
        np.testing.assert_array_equal(first, second)


def test_native_bbo_compacts_positive_matching_axes_in_source_order():
    from algobench.formal_bbo_matching import _positive_numeric_pairs

    manifest = os.environ.get('PAIR_NATIVE_TEST_BUILD')
    if not manifest:
        pytest.skip('requires an explicitly frozen PAIR_NATIVE_TEST_BUILD')
    accumulator = NativeBboEdgeAccumulator(manifest)
    if accumulator.positive_axes is None:
        pytest.skip('requires native BBO positive matching axes')
    left = np.array([8, 1, 9, 1, 6, 8, 3, 11])
    right = np.array([4, 7, 1, 5, 0, 3, 2, 0])
    lo, hi = np.nextafter(.2, 0.), np.nextafter(.2, 1.)
    scores = np.array([1., hi, .2, lo, np.nan, 1., np.inf, -0.])
    positive_axes = accumulator.positive_axes
    for penalty in (0., .2, 2.):
        weights = scores - penalty
        valid = np.isfinite(weights) & (weights > 0)
        left_ids, rows = np.unique(left[valid], return_inverse=True)
        right_ids, columns = np.unique(right[valid], return_inverse=True)
        expected = left_ids, right_ids, rows, columns, weights[valid].view(np.uint64)
        result = positive_axes(left, right, scores, penalty)
        actual = (*result[:4], result[4].view(np.uint64))
        for first, second in zip(actual, expected, strict=True):
            np.testing.assert_array_equal(first, second)

    nodes = np.arange(512, dtype=np.int64)
    left = np.repeat(nodes, 2)
    right = np.stack([nodes, np.roll(nodes, 1)], axis=1).ravel()
    scores = np.where(right % 7 == 0, .2, .5)
    expected = _positive_numeric_pairs(left, right, scores, .2)
    actual = _positive_numeric_pairs(left, right, scores, .2,
        component_finder=accumulator.component_finder, positive_axes=positive_axes)
    for first, second in zip(actual, expected, strict=True):
        np.testing.assert_array_equal(first, second)
