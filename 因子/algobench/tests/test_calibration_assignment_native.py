import os
import numpy as np
import pytest
from scipy import sparse

from algobench.formal_sparse_assignment import _rectangular_assignment
from algobench.formal_calibration_assignment_native import load_calibration_assignment


@pytest.fixture(scope='module')
def native():
    path=os.environ.get('SIRUI_TEST_CALIBRATION_ASSIGNMENT_BUILD')
    if not path:
        pytest.skip('requires the frozen calibration assignment build')
    return load_calibration_assignment(path)


def test_ordered_f40_weights_preserve_bits_and_retry_floating_point_errors(native):
    from algobench.formal_pair_native_batch import VERIFIED_NUMPY_MATH_VERSION, numpy_math_loops

    if not native.shared_f40 or np.__version__ != VERIFIED_NUMPY_MATH_VERSION:
        pytest.skip("requires the shared assignment build and verified NumPy math")
    binding = numpy_math_loops()
    rng = np.random.default_rng(10438)
    bases = -rng.uniform(0.0, 30.0, 131_073)
    ratios = np.exp(rng.uniform(-11.0, 11.0, len(bases)))
    theta = 0.83
    expected = np.exp((bases - np.abs(np.log(ratios)) / theta) / 3.0)
    actual = native.ordered_f40_weights(bases, ratios, theta, binding[0])
    assert actual is not None
    np.testing.assert_array_equal(actual.view(np.uint64), expected.view(np.uint64))
    ratios[0] = 0.0
    with np.errstate(all="raise"):
        assert native.ordered_f40_weights(bases, ratios, theta, binding[0]) is None
        assert ratios[0] == 0.0
        with pytest.raises(FloatingPointError, match="divide by zero"):
            np.log(ratios)


def test_large_ordered_f40_batch_preserves_candidate_output(native, monkeypatch):
    from algobench.formal_calibration_assignment_native import calibration_assignment_execution
    from algobench.formal_f40_candidates import linear_candidate_blocks
    from algobench.formal_pair_native_batch import VERIFIED_NUMPY_MATH_VERSION
    from algobench.formal_structural_calibration import StructuralCalibrationParameters

    if not native.shared_f40 or np.__version__ != VERIFIED_NUMPY_MATH_VERSION:
        pytest.skip("requires the shared assignment build and verified NumPy math")
    size = 145_007
    index = dict(sequence=np.arange(1, size+1, dtype=np.float64), price=np.full(size, 100.),
        quantity=np.linspace(2., 250., size), order_id=np.arange(size, dtype=np.float64),
        timestamp_ns=np.arange(size, dtype=np.int64))
    params = StructuralCalibrationParameters(f40_search_event_gap=size, theta_events=float(size))
    arrays = (np.array([0]), np.array([size]), index, np.array([0]), np.array([100.]),
              np.array([150.]), np.array([0]))
    def candidate():
        return list(linear_candidate_blocks(*arrays, 1., params, (100., 10., .001), max_pairs=250_000))
    expected = candidate()
    decorated = native.ordered_f40_weights
    calls = []
    def verify_used(*args):
        output = decorated(*args)
        assert output is not None
        calls.append(len(output))
        return output
    monkeypatch.setattr(native, "ordered_f40_weights", verify_used)
    with calibration_assignment_execution(os.environ["SIRUI_TEST_CALIBRATION_ASSIGNMENT_BUILD"]):
        actual = candidate()
    assert calls == [size]
    (ep, op, weight, accepted), = actual
    old_ep, old_op, old_weight, old_accepted = expected[0]
    assert accepted == old_accepted == size
    for new, old in ((ep, old_ep), (op, old_op), (weight.view(np.uint64), old_weight.view(np.uint64))):
        np.testing.assert_array_equal(new, old)


def test_grouped_f40_cost_keeps_candidate_counts_and_best_weight_bits(native, monkeypatch):
    from algobench.formal_calibration_assignment_native import calibration_assignment_execution
    from algobench.formal_f40_candidates import best_candidate_positions, linear_candidate_blocks
    from algobench.formal_f40_execution import F40Execution, f40_execution
    from algobench.formal_pair_native_batch import VERIFIED_NUMPY_MATH_VERSION
    from algobench.formal_structural_calibration import StructuralCalibrationParameters

    if np.__version__ != VERIFIED_NUMPY_MATH_VERSION:
        pytest.skip("requires verified NumPy math")
    positions = np.arange(40_000, dtype=np.int64)
    sequence = 2**53 - 50_000 + positions
    timestamp = positions * 1000
    index = dict(sequence=sequence.astype(float), price=(100 + positions % 14).astype(float),
        quantity=(100 + positions % 12 * 100).astype(float), order_id=positions.astype(float),
        timestamp_ns=timestamp)
    starts = np.random.default_rng(74).permutation(np.arange(1, 3001, dtype=np.int64))
    stops = starts + 28_000
    params = StructuralCalibrationParameters(f40_search_event_gap=23_500.5, f40_search_wall_seconds=.5,
        f40_price_upper_ticks=24., theta_wall_seconds=1., theta_events=11_000.,
        theta_price_ticks=6., theta_qty=.5)
    args = (starts, stops, index, sequence[starts-1], index['price'][starts], index['quantity'][starts-1],
        timestamp[starts-1], 1., params, (np.inf,np.inf,0.))
    group_batches = []
    observe = native.f40_cost_group_heads

    def track(*args):
        rows = observe(*args)
        group_batches.append(len(rows[0]))
        return rows

    def reduce(grouped):
        best = {}
        total = 0
        with f40_execution(F40Execution(grouped_cost=grouped)):
            for ep, op, weight, count in linear_candidate_blocks(*args, max_pairs=250_000, best_only=True):
                total += count
                selected = best_candidate_positions(ep, weight, len(starts))
                for i in selected:
                    row, order, score = int(ep[i]), int(op[i]), weight[i]
                    prior = best.get(row)
                    if prior is None or score > prior[0] or (score == prior[0] and order < prior[1]):
                        best[row] = (score, order)
        return total, {k: (int(w.view(np.uint64)), order) for k, (w, order) in best.items()}

    monkeypatch.setattr(native, 'f40_cost_group_heads', track)
    with calibration_assignment_execution(os.environ['SIRUI_TEST_CALIBRATION_ASSIGNMENT_BUILD']):
        expected = reduce(False)
        actual = reduce(True)
    assert len(group_batches) > 1 and sum(group_batches) > 0
    assert actual == expected


@pytest.mark.parametrize('offset_type,column_type', [(np.int32,np.int32),(np.int64,np.int32),(np.int64,np.int64)])
@pytest.mark.parametrize('workers', [1, 3, 8])
def test_grouped_f40_observation_preserves_degrees_components_and_strict_cutoff(native, offset_type, column_type, workers):
    from algobench.formal_f40_streaming import _count_edges, _roots, _top_two_edges, candidate_margin_arrays
    from algobench.formal_pair_native_batch import VERIFIED_NUMPY_MATH_VERSION, numpy_math_loops

    if np.__version__ != VERIFIED_NUMPY_MATH_VERSION:
        pytest.skip("requires verified NumPy math")
    order_axis = np.arange(8_192, dtype=np.int64)
    sequence = (order_axis * 3 + 19).astype(float)
    time = order_axis * 819
    prices = (100 + order_axis % 3).astype(float)
    quantities = (100 + order_axis % 7 * 100).astype(float)
    starts = np.array([3, 8, 220, 312, 850, 1070, 4501, 4877, 6510, 7111, 7230], np.int64)
    stops = starts + np.array([740, 12, 900, 81, 790, 164, 740, 740, 35, 466, 740], np.int64)
    sequence_end = sequence[starts].astype(np.int64) - 1
    time_end = time[starts] - 25
    episode_prices = prices[starts]
    consumed = quantities[starts].copy()
    consumed[0] /= 2.
    scales = np.array([1., 1., .4, 5000., 2., .45])
    widths = stops-starts
    rows = np.repeat(np.arange(len(starts)), widths)
    columns = np.concatenate([np.arange(first, end) for first, end in zip(starts, stops)])
    distance = abs(prices[columns]-episode_prices[rows])
    score = (-0.5*(((time[columns]-time_end[rows])/1e9)/scales[2])
             -0.5*((sequence[columns]-sequence_end[rows])/scales[3]) - distance/scales[4]
             -np.abs(np.log(quantities[columns]/consumed[rows]))/scales[5])/3.
    weights = np.exp(score)
    cutoff = weights[0]
    eligible = distance<=scales[1]
    positive = eligible & (weights > cutoff)
    left_axis = np.arange(2, len(starts)+2, dtype=np.int64)
    right_axis = order_axis + 1
    counts = np.zeros(len(left_axis)+2, np.int64)
    degrees = np.zeros(len(order_axis)+1, np.int64)
    parents = np.arange(len(counts)+len(degrees), dtype=np.int64)
    expected = counts.copy(), degrees.copy(), parents.copy()
    _count_edges(left_axis[rows[positive]],right_axis[columns[positive]],*expected,len(counts))
    binding = numpy_math_loops()
    queries = np.arange(len(starts),dtype=np.int64)
    windows = (starts,stops,time,time_end,sequence_end)
    features = (sequence,prices,quantities,episode_prices,consumed)
    with native.f40_cost_groups(prices, quantities) as (handle, _):
        assert handle
        tally = native.observe_f40_groups(handle,queries,windows,features,scales,cutoff,binding[0],
            left_axis,right_axis,counts,degrees,parents,workers)
    assert tally[:2] == (int(eligible.sum()), int(positive.sum()))
    assert tally[2] > 0 and tally[3] > 0
    np.testing.assert_array_equal(counts,expected[0])
    np.testing.assert_array_equal(degrees,expected[1])
    np.testing.assert_array_equal(_roots(parents),_roots(expected[2]))

    row_map = np.full(len(counts),-1,np.int64)
    row_map[counts>0] = np.arange(np.count_nonzero(counts))
    column_map = np.full(len(degrees),-1,np.int64)
    column_map[degrees>0] = np.arange(np.count_nonzero(degrees))
    offsets = np.r_[0,np.cumsum(counts[counts>0])].astype(offset_type)
    actual_columns = np.empty(tally[1],column_type)
    actual_weights = np.empty(tally[1])
    margins = candidate_margin_arrays(len(counts),len(degrees))
    with native.f40_cost_groups(prices,quantities) as (handle,_):
        assert handle
        written = native.fill_f40_groups(handle,queries,windows,features,scales,cutoff,binding[0],
            left_axis,right_axis,row_map,column_map,offsets,actual_columns,actual_weights,margins,workers)
    assert written==tally
    positive_rows, positive_columns = left_axis[rows[positive]],right_axis[columns[positive]]
    np.testing.assert_array_equal(actual_columns,column_map[positive_columns])
    np.testing.assert_array_equal(actual_weights.view(np.uint64),weights[positive].view(np.uint64))
    expected_margins = candidate_margin_arrays(len(counts),len(degrees))
    _top_two_edges(positive_rows,positive_columns,weights[positive],*expected_margins)
    for actual, reference in zip(margins,expected_margins,strict=True):
        np.testing.assert_array_equal(actual.view(np.uint64),reference.view(np.uint64))


@pytest.mark.parametrize('finite_columns', [True, False])
def test_ordered_f40_features_preserve_every_tile_and_rounded_boundary(native, monkeypatch, finite_columns):
    from algobench import formal_calibration_assignment_native as assignment
    from algobench import formal_f40_candidates as candidates
    from algobench.formal_structural_calibration import StructuralCalibrationParameters

    if not native.shared_f40:
        pytest.skip("requires the shared F40 assignment build")
    rng = np.random.default_rng(4300)
    size = 503
    offset = 2**53
    sequences = offset + 2. * (np.arange(size) // 2)
    index = dict(sequence=sequences, price=rng.uniform(90., 110., size),
                 quantity=rng.uniform(1., 200., size), order_id=np.arange(size, dtype=float),
                 timestamp_ns=np.arange(size, dtype=np.int64) * 10_043)
    if not finite_columns:
        index["quantity"][70] = np.inf
    starts = np.array([0, 2, 1, 38, 140, 301, 402], np.int64)
    stops = np.array([250, 24, 390, 296, 310, 402, 476], np.int64)
    end_sequences = offset + np.array([133, 1, 256, 297, 80, 380, 480], np.int64)
    parameters = StructuralCalibrationParameters(f40_search_event_gap=24, f40_price_upper_ticks=30.)
    args = (starts, stops, index, end_sequences, np.full(len(starts), 100.), np.full(len(starts), 100.),
            np.zeros(len(starts), np.int64), 1., parameters, (np.inf, np.inf, 0.))
    expected = list(candidates.linear_candidate_blocks(*args, max_pairs=157))
    assert len(expected) > 2 and any(batch[3] for batch in expected)
    monkeypatch.setattr(assignment, "load_calibration_assignment", lambda _: native)
    monkeypatch.setattr(candidates, "_linear_features", lambda *args: pytest.fail("ordered native cursor bypassed"))
    alternate = ('pair_f40_ordered_linear_features' if finite_columns
                 else 'pair_f40_finite_ordered_linear_features')
    monkeypatch.setattr(native.library, alternate, lambda *args: pytest.fail("wrong ordered cursor"))
    with assignment.calibration_assignment_execution("ordered-native-fixture"):
        actual = list(candidates.linear_candidate_blocks(*args, max_pairs=157))
    for candidate, reference in zip(actual, expected, strict=True):
        assert candidate[3] == reference[3]
        for left, right in zip(candidate[:3], reference[:3], strict=True):
            np.testing.assert_array_equal(left.view(np.uint64), right.view(np.uint64))


@pytest.mark.parametrize("source", [np.int32, np.int64])
@pytest.mark.parametrize("offset,column", [(np.int32, np.int32), (np.int64, np.int32), (np.int64, np.int64)])
def test_scatter_replays_row_runs_across_batches_and_index_widths(native, source, offset, column):
    from algobench.formal_f40_streaming import _fill_edges

    rows = np.array([2, 2, 2, 2, 0, 0, 3, 2, 0], dtype=source)
    cols = np.array([1, 3, 0, 5, 1, 3, 5, 1, 0], dtype=source)
    values = np.array([0., -0., np.nextafter(1., 0.), 1., 1.5, 4., 16., .5, 3.])
    row_map = np.array([0, -1, 2, 1], np.int64)
    column_map = np.array([2, 0, -1, 1, -1, 3], np.int64)
    ends = np.array([3, 4, 9], offset)
    def state():
        return np.array([0, 3, 4], offset), np.empty(9, column), np.empty(9, np.float64)
    expected, actual = state(), state()
    for batch in (slice(0, 0), slice(0, 1), slice(1, 7), slice(7, 9)):
        args = (rows[batch], cols[batch], values[batch], row_map, column_map)
        for scatter, (cursors, indices, weights) in ((_fill_edges, expected), (native.fill_edges, actual)):
            scatter(*args, cursors, ends, indices, weights)
    np.testing.assert_array_equal(actual[0], ends)
    np.testing.assert_array_equal(actual[1], expected[1])
    np.testing.assert_array_equal(actual[2].view(np.uint64), expected[2].view(np.uint64))
    with pytest.raises(ValueError, match="row capacity"):
        native.fill_edges(rows, cols, values, row_map, column_map, actual[0], ends, *actual[1:])


@pytest.mark.parametrize("dtype", [np.int32, np.int64])
def test_counted_components_and_second_best_include_ties_across_batches(native, dtype):
    from algobench.formal_f40_streaming import _count_edges, _top_two_edges, _roots, candidate_margin_arrays
    rows = np.array([1, 1, 1, 0, 2, 0, 1, 3], dtype=dtype)
    cols = np.array([3, 2, 0, 0, 3, 4, 4, 1], dtype=dtype)
    values = np.array([.5, .5, .25, .75, .875, .75, 1., .25])

    def state():
        return np.zeros(5, np.int64), np.zeros(6, np.int64), np.arange(11), candidate_margin_arrays(5, 6)

    expected, actual = state(), state()
    for part in (slice(0, 2), slice(2, 2), slice(2, 5), slice(5, None)):
        r, c, w = rows[part], cols[part], values[part]
        _count_edges(r, c, *expected[:3], 5)
        _top_two_edges(r, c, w, *expected[3])
        native.observe_edges(r, c, w, *actual)
    for a, b in zip((*actual[:2], _roots(actual[2]), *actual[3]),
                    (*expected[:2], _roots(expected[2]), *expected[3]), strict=True):
        np.testing.assert_array_equal(a.view(np.uint64), b.view(np.uint64))
    with pytest.raises(ValueError, match="outside its axis"):
        native.observe_edges(rows[:1], np.array([6], dtype=dtype), values[:1], *actual)


@pytest.mark.parametrize('dtype',[np.int32,np.int64])
def test_typed_csr_preserves_assignments_with_ties_sparse_axes_and_empty_rows(native,dtype):
    rng=np.random.default_rng(41239)
    for rows in range(19):
        columns=rows*2+3
        values=rng.integers(-4,5,size=(rows,columns)).astype(float)
        values[rng.random(values.shape)<.6]=0
        # Private dummy columns make every tested sparse graph feasible.
        if rows:
            values[np.arange(rows),columns-rows+np.arange(rows)]=1e-9
        graph=sparse.csr_matrix(values)
        first=graph.indptr.astype(dtype)
        indices=graph.indices.astype(dtype)
        expected=_rectangular_assignment(first,indices,graph.data,*graph.shape)
        actual=native.solve(first,indices,graph.data,*graph.shape)
        np.testing.assert_array_equal(actual,expected)


def test_native_assignment_reports_infeasible_graph(native):
    with pytest.raises(ValueError,match='no full matching'):
        native.solve(np.array([0,1,2],np.int32),np.array([0,0],np.int32),np.ones(2),2,3)


def test_default_assignment_discovery_and_reference_override(tmp_path, monkeypatch):
    from algobench import formal_calibration_assignment_native as module
    monkeypatch.setattr(module,'SOURCE',tmp_path/'因子/algobench/native/calibration_assignment.cpp')
    monkeypatch.delenv('SIRUI_F40_ASSIGNMENT_ENGINE',raising=False)
    assert module.preferred_assignment_build() is None
    installed=tmp_path/'.local-output/native/calibration-assignment/BUILD.json'
    installed.parent.mkdir(parents=True)
    installed.touch()
    assert module.preferred_assignment_build()==installed
    shared = installed.parent.with_name('calibration-assignment-v2')/'BUILD.json'
    shared.parent.mkdir()
    shared.touch()
    assert module.preferred_assignment_build()==shared
    monkeypatch.setenv('SIRUI_F40_ASSIGNMENT_ENGINE','python')
    assert module.preferred_assignment_build() is None
    with pytest.raises(ValueError):
        module.preferred_assignment_build(installed)


@pytest.mark.parametrize("dtype", [np.int32, np.int64])
def test_f40_borrowed_csr_matches_materialized_objective_and_ties(native, dtype):
    from algobench import formal_f40_streaming as stream
    rng = np.random.default_rng(4358)
    for size in (1, 2, 7, 35, 67):
        weights = rng.choice([0., .2, np.nextafter(.2, 1.), .9], size=(size, size+3))
        weights[0] = 0.
        local = sparse.csr_matrix(weights)
        graph = sparse.csr_matrix((local.data.copy(), local.indices+6, local.indptr),
                                  shape=(size, size+9))
        graph.indices = graph.indices.astype(dtype)
        graph.indptr = graph.indptr.astype(dtype)
        before = graph.data.view(np.uint64).copy()
        expected = stream._solve_component(graph, .1, False, 6, size+3)[1]
        np.testing.assert_array_equal(native.solve_f40(graph,.1,6,size+3), expected)
        np.testing.assert_array_equal(graph.data.view(np.uint64), before)


@pytest.mark.parametrize('tied', [False, True])
def test_certified_reverse_accepts_int32_csr_and_keeps_original_tie_order(native, monkeypatch, tied):
    from algobench import formal_f40_streaming as stream
    from algobench.formal_calibration_assignment_native import calibration_assignment_execution
    from algobench.formal_f40_execution import F40Execution, f40_execution

    if not native.certified_reverse:
        pytest.skip('requires the certified F40 solver')
    weights = np.array([[.7, .7], [.7, .7]] if tied else [[.9, .7], [.7, .8]])
    graph = sparse.csr_matrix(weights)
    expected = native.solve_f40(graph, .1, 0, 2)
    observed = []
    solve = native.solve_f40_certified_reverse

    def inspect(proof_graph, penalty, column_offset, right_count):
        assert proof_graph.indptr.dtype == np.int64
        assert np.shares_memory(proof_graph.data, graph.data)
        assert np.shares_memory(proof_graph.indices, graph.indices)
        matched, certified = solve(proof_graph, penalty, column_offset, right_count)
        observed.append(certified)
        return matched, certified

    monkeypatch.setattr(stream, '_CERTIFIED_REVERSE_MIN_EDGES', 1)
    monkeypatch.setattr(native, 'solve_f40_certified_reverse', inspect)
    with calibration_assignment_execution(os.environ['SIRUI_TEST_CALIBRATION_ASSIGNMENT_BUILD']), \
            f40_execution(F40Execution(certified_reverse=True)):
        rows, matches = stream._solve_component(graph, .1, False)
    np.testing.assert_array_equal(rows, [0, 1])
    np.testing.assert_array_equal(matches, expected)
    assert observed == [not tied]


def test_free_endpoint_bound_preserves_large_tied_component(native):
    if not native.shared_f40:
        pytest.skip("requires the shared F40 assignment build")
    size, degree, origin = 4096, 512, 9
    first = np.arange(size+1, dtype=np.int32)*degree
    centers = np.minimum(np.arange(size), size-degree)
    columns = (centers[:,None]+np.arange(degree, dtype=np.int32)+origin).astype(np.int32)
    weights = np.full((size,degree), .25)
    idx = np.arange(size)
    weights[idx,idx-centers] = 1.
    weights[::2,1] = 1.
    graph = sparse.csr_matrix((weights.ravel(),columns.ravel(),first),shape=(size,size+origin))
    reference = native._solve('calibration_f40_assignment', graph.indptr, graph.indices, graph.data,
                              size, size*2, origin, .1)
    np.testing.assert_array_equal(native.solve_f40(graph,.1,origin,size), reference)


def test_mixed_offsets_preserve_matching_weights_and_ties_across_components(native, monkeypatch):
    if not native.shared_f40:
        pytest.skip("requires the shared borrowed CSR solver")
    import algobench.formal_f40_streaming as streaming
    from algobench import formal_f40_stages
    from algobench.formal_calibration_assignment_native import calibration_assignment_execution
    from test_f40_streaming_matching import graph_case
    import pandas as pd
    episodes, orders, params = graph_case(900, tied=True)
    for frame, column in ((episodes, "end_ts"), (orders, "submit_ts")):
        frame[column] += pd.to_timedelta(np.repeat([0, 10, 20], 300), unit="s")
    expected, science = formal_f40_stages.match_f40_sources(episodes, orders, params, raw_units_per_tick=1.)
    monkeypatch.setattr(streaming, "_INT32_MAX", 2048)
    with calibration_assignment_execution(os.environ["SIRUI_TEST_CALIBRATION_ASSIGNMENT_BUILD"]):
        actual, compared = formal_f40_stages.match_f40_sources(episodes, orders, params, raw_units_per_tick=1.)
    pd.testing.assert_frame_equal(actual, expected, check_exact=True)
    assert compared == science


def test_f40_borrowed_csr_preserves_zero_cost_rejection(native):
    graph = sparse.csr_matrix([[.2, .8], [0., .6]])
    with pytest.raises(ValueError, match="nonzero"):
        native.solve_f40(graph, .2, 0, 2)


@pytest.mark.parametrize('tied', [False, True])
def test_priced_f40_adopts_the_unique_solution_and_preserves_canonical_ties(native, tied):
    from algobench.formal_f40_streaming import _CompactF40Graph

    if not native.certified_priced:
        pytest.skip('requires the native priced assignment build')
    weights = np.full(4, .625) if tied else np.array([.875, .375, .75, .625])
    graph = _CompactF40Graph(weights, np.array([5, 6, 5, 6], np.int32),
                            np.array([0, 2, 4], np.int64), (2, 7))
    graph.has_canonical_format = True
    reference = native.solve_f40(graph, .125, 5, 2)
    matching, strategy = native.solve_f40_certified_priced(graph, .125, 5, 2, 4)
    np.testing.assert_array_equal(matching, reference)
    assert strategy == ('original' if tied else 'priced')


def test_shared_wrapper_uses_typed_assignment_and_restores_python_context(native,monkeypatch):
    from algobench import formal_sparse_assignment as assignment
    from algobench.formal_pair_native import current_pair_native_execution
    from algobench.formal_calibration_assignment_native import (
        calibration_assignment_execution,current_calibration_assignment,
    )
    graph=sparse.csr_matrix([[2.,1.,0.],[2.,3.,1.]])
    expected=assignment.rectangular_sparse_assignment(graph,maximize=True)
    def reference(*args):
        raise AssertionError('Python reference selected')
    monkeypatch.setattr(assignment,'_rectangular_assignment',reference)
    with calibration_assignment_execution(os.environ['SIRUI_TEST_CALIBRATION_ASSIGNMENT_BUILD']):
        assert not current_pair_native_execution().enabled
        actual=assignment.rectangular_sparse_assignment(graph,maximize=True)
        for left,right in zip(expected,actual):np.testing.assert_array_equal(left,right)
    assert current_calibration_assignment() is None
    with pytest.raises(AssertionError,match='Python reference selected'):
        assignment.rectangular_sparse_assignment(graph,maximize=True)
