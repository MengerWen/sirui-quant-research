"""在固定合成候选上比较现行数组打分与原生多签名组件。"""
from __future__ import annotations

import argparse
from dataclasses import replace, fields
import json
import statistics
from pathlib import Path
import sys
import time
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
for directory in ('因子/algobench/src', 'lv2_snapshot_workspace/src', '因子/algobench/tests'):
    sys.path.insert(0, str(ROOT/directory))

import numpy as np
import pandas as pd
from algobench.formal_pair_native import PairNativeExecution, pair_native_execution, score_many, current_native_library
from algobench.formal_pair_reducers import PairReductionPlan, PairReducerSink
from algobench.formal_pairing import PairCandidateBatchView
from algobench.formal_tolerance import frame_tolerance_comparison
from snapshot.resource_ledger import ResourceLedger
from test_formal_pair_native import columns, signature, gate_inputs


def bbo_probe(settings, rows):
    from algobench.formal_pair_native import reduce_bbo_support
    from algobench.formal_bbo_matching import _linear_response_features, _reduce_zero_penalty_responses
    events, groups = 2003, 1007
    ts = np.linspace(100_000_000, 3_900_000_000, events).astype(np.int64)
    seq = np.arange(events, dtype=np.int64)+100
    parameters = SimpleNamespace(theta_wall_seconds=2., theta_events=1000., p=1.)
    actions = dict(buy=np.arange(groups)%2==0, old_price=np.where(np.arange(groups)%2==0, 99., 106.),
        submit_seq=np.zeros(groups), submit_ts=np.zeros(groups, dtype=np.int64),
        terminal_ts=np.full(groups, 4_000_000_000, np.int64), terminal_seq=np.full(groups, np.nan),
        action_seq=np.full(groups, events+200, np.int64), action_ts=np.full(groups, 4_000_000_000, np.int64))
    edge, event = np.arange(rows, dtype=np.int64)%groups, np.arange(rows, dtype=np.int64)%events
    values = np.tile([.2, .4, .7], groups)
    offsets = np.arange(groups+1, dtype=np.int64)*3
    amplitude = (values, offsets, np.full(groups, .7), np.full(groups, .2))
    amplitudes = ((amplitude, amplitude), (amplitude, amplitude))
    def collectors():
        return [SimpleNamespace(own=True, best=np.zeros((2, events)), params=parameters,
            bid=np.full(events, 100.), ask=np.full(events, 104.), ts=ts, seq=seq,
            delta=np.where(np.arange(events)%3, 1., -1.), strength=np.full(events, .2),
            bid_changed=np.arange(events)%2==0) for _ in range(2)]
    def reference():
        state = collectors()
        first = state[0]
        selected, selected_events, chase, exponent = _linear_response_features(edge, event,
            first.bid_changed, first.bid, first.ask, ts, seq, first.own, actions['buy'],
            actions['old_price'], actions['submit_seq'], actions['submit_ts'], actions['terminal_ts'],
            actions['terminal_seq'], actions['action_seq'], actions['action_ts'], first.delta,
            parameters.theta_wall_seconds, parameters.theta_events)
        weighted = first.strength[selected_events]*np.exp(exponent)
        counts = [_reduce_zero_penalty_responses(c.best, actions['buy'], selected, selected_events,
            chase, weighted, *a) for c, a in zip(state, amplitudes)]
        return state, counts
    def optimized():
        state = collectors()
        counts, _ = reduce_bbo_support(state, actions, edge, event, amplitudes)
        return state, counts
    reference()
    expected, before = measured(reference)
    with pair_native_execution(settings):
        actual, after = measured(optimized)
        identity = current_native_library().identity
    comparisons = [frame_tolerance_comparison(pd.DataFrame(a.best.T), pd.DataFrame(b.best.T))
                   for a, b in zip(expected[0], actual[0])]
    if not np.array_equal(expected[1], actual[1]) or not all(c['passed'] for c in comparisons):
        raise ValueError('native BBO support comparison failed')
    return dict(schema_version='pair-native-bbo-support-component-v1', synthetic=True,
        rows=rows, variants=2, reference=before, native=after, build_identity=identity,
        positive_counts=list(map(int, actual[1])), comparisons=comparisons, completed=True)


def local_best_probe(settings, rows):
    from algobench.formal_response_engine import _ordered_group_local_best_offsets
    rng = np.random.default_rng(3984)
    anchors = np.arange(rows, dtype=np.int64)//23
    scores, times = rng.uniform(0, 1, (2, rows))
    sequence = np.arange(rows, dtype=np.int64)
    ids = sequence+2**60
    def run():
        return _ordered_group_local_best_offsets(anchors, scores, times, sequence, ids, prefer_last_exact_tie=False)
    expected, before = measured(run)
    with pair_native_execution(settings):
        actual, after = measured(run)
        identity = current_native_library().identity
    if not np.array_equal(actual, expected):
        raise ValueError('native local best selection differs')
    return dict(schema_version='pair-native-local-best-component-v1', synthetic=True,
        rows=rows, winners=len(actual), reference=before, native=after,
        build_identity=identity, discrete_bitwise_equal=True, boundary_flips=[], completed=True)


def gate_probe(settings, rows):
    from algobench.formal_pairing import _evaluate_candidate_gates_vectorized
    orders, cancels, arguments = gate_inputs(rows=rows)
    def run():
        return _evaluate_candidate_gates_vectorized(orders, cancels, **arguments)
    run()
    expected, before = measured(run)
    with pair_native_execution(settings):
        run()
        actual, after = measured(run)
        identity = current_native_library().identity
    comparisons = {}
    for field in fields(expected):
        a, b = getattr(expected, field.name), getattr(actual, field.name)
        if isinstance(a, np.ndarray):
            result = frame_tolerance_comparison(pd.DataFrame({field.name:a}), pd.DataFrame({field.name:b}))
            comparisons[field.name] = dict(passed=result['passed'], columns=result['columns'],
                discrete_differences=result['discrete_differences'], boundary_flips=result['boundary_flips'])
        else:
            comparisons[field.name] = dict(passed=a == b)
    if not all(result['passed'] for result in comparisons.values()):
        raise ValueError('native candidate gates differ from the current Python path')
    return dict(schema_version='pair-native-gates-component-v1', synthetic=True, rows=rows,
        reference=before, native=after, build_identity=identity, comparisons=comparisons,
        accepted_rows=int(actual.accepted.sum()), price_tick_telemetry=actual.price_tick_telemetry, completed=True)


def measured(function):
    wall, cpu = time.perf_counter(), time.process_time()
    value = function()
    wall, cpu = time.perf_counter()-wall, time.process_time()-cpu
    return value, dict(wall_seconds=wall, cpu_seconds=cpu, effective_cores=cpu/wall)


def f40_probe(settings, rows):
    from algobench.formal_f40_candidates import linear_candidate_blocks, native_candidate_blocks
    from algobench.formal_structural_calibration import StructuralCalibrationParameters
    episodes, orders = 20, max(1, rows//20)
    rng = np.random.default_rng(10391)
    arguments = (np.zeros(episodes, np.int64), np.full(episodes, orders, np.int64),
        dict(sequence=np.arange(orders, dtype=float)+1, price=rng.uniform(99, 101, orders),
            quantity=rng.uniform(50, 150, orders), order_id=np.arange(orders, dtype=float),
            timestamp_ns=np.arange(orders, dtype=np.int64)*1000+1),
        np.zeros(episodes, np.int64), np.full(episodes, 100.), np.full(episodes, 100.),
        np.zeros(episodes, np.int64), 1., StructuralCalibrationParameters(f40_search_event_gap=1e9),
        (np.inf, np.inf, 0.))
    def python_run():
        return list(linear_candidate_blocks(*arguments, max_pairs=rows))
    def native_run():
        return list(native_candidate_blocks(*arguments, max_pairs=rows))
    python_run()
    expected, before = measured(python_run)
    with pair_native_execution(settings):
        native_run()
        actual, after = measured(native_run)
        identity = current_native_library().identity
    comparisons = []
    for a, b in zip(expected, actual, strict=True):
        result = frame_tolerance_comparison(pd.DataFrame(dict(episode=a[0], order=a[1], weight=a[2])),
            pd.DataFrame(dict(episode=b[0], order=b[1], weight=b[2])))
        comparisons.append(dict(passed=result['passed'] and a[3] == b[3], columns=result['columns'],
            boundary_flips=result['boundary_flips'], discrete_differences=result['discrete_differences']))
    if not all(c['passed'] for c in comparisons):
        raise ValueError('native F40 candidates differ from the current Python path')
    return dict(schema_version='pair-native-f40-component-v1', synthetic=True,
        rows=orders*episodes, reference=before, native=after, build_identity=identity,
        comparisons=comparisons, full_count=sum(b[3] for b in actual),
        retained=sum(len(b[0]) for b in actual), completed=True)


def matching_probe(settings, rows):
    from scipy import sparse
    from algobench.formal_sparse_assignment import rectangular_sparse_assignment
    rng = np.random.default_rng(33911)
    nr = max(1, min(1000, int(np.sqrt(rows))))
    degree = max(1, rows//nr)
    right = max(2*degree, 4*nr)
    row = np.repeat(np.arange(nr), degree)
    column = rng.integers(0, right, len(row))
    costs = rng.uniform(.01, 1., len(row))
    graph = sparse.csr_matrix((np.r_[costs, np.full(nr, np.nextafter(0., 1.))],
        (np.r_[row, np.arange(nr)], np.r_[column, right+np.arange(nr)])), shape=(nr, right+nr))
    def run():
        return rectangular_sparse_assignment(graph, maximize=True)
    run()
    expected, before = measured(run)
    with pair_native_execution(settings):
        run()
        actual, after = measured(run)
        identity = current_native_library().identity
    if not all(np.array_equal(a, b) for a, b in zip(expected, actual)):
        raise ValueError('native sparse assignment differs from the current Python path')
    return dict(schema_version='pair-native-matching-component-v1', synthetic=True,
        edges=int(graph.nnz), left=nr, right=right, reference=before, native=after,
        build_identity=identity, discrete_bitwise_equal=True, boundary_flips=[], completed=True)


def groups_probe(settings, rows):
    from algobench.formal_pair_reducers import _bounded_state_update
    from algobench.formal_pair_native import group_update
    rng = np.random.default_rng(19937)
    groups, maximum = 2048, 5
    integers = [np.arange(rows, dtype=np.int64)%groups,
        rng.integers(0, 10000, rows, dtype=np.int64), rng.integers(0, 1000, rows, dtype=np.int64),
        np.arange(rows, dtype=np.int64), rng.integers(0, 10000, rows, dtype=np.int64),
        rng.integers(0, 1000, rows, dtype=np.int64)]
    floats = [rng.uniform(0, 1, rows) for _ in range(6)]
    def run(function):
        state = (np.zeros(groups, np.int8), np.zeros((groups, maximum, 6), np.int64),
            np.zeros((groups, maximum, 6)))
        function(*integers, *floats, 0, *state, maximum, False)
        return state
    run(_bounded_state_update)
    expected, before = measured(lambda: run(_bounded_state_update))
    with pair_native_execution(settings):
        run(group_update)
        actual, after = measured(lambda: run(group_update))
        identity = current_native_library().identity
    if not all(np.array_equal(a.view(np.uint8), b.view(np.uint8)) for a, b in zip(expected, actual)):
        raise ValueError('native bounded group state differs from the current Python path')
    return dict(schema_version='pair-native-groups-component-v1', synthetic=True, rows=rows,
        groups=groups, maximum=maximum, reference=before, native=after, build_identity=identity,
        discrete_bitwise_equal=True, float_bitwise_equal=True, boundary_flips=[], completed=True)


def burst_probe(settings, rows):
    from algobench.formal_pair_reducers import _burst_union_batch
    from algobench.formal_pair_native import burst_union
    rng = np.random.default_rng(93311)
    nodes = 8192
    left, right = rng.integers(0, nodes, (2, rows))
    times, prices = rng.uniform(0, 1, (2, rows))
    def run(function):
        state = (np.arange(nodes, dtype=np.int64), np.arange(nodes, dtype=np.int64),
            np.zeros(nodes, np.int64), np.zeros(nodes), np.zeros(nodes, bool), np.zeros(nodes, bool),
            np.zeros(nodes, np.int64), np.zeros(nodes), np.zeros(nodes, bool), np.zeros(nodes, bool))
        function(*state, left, right, times, prices)
        return state
    run(_burst_union_batch)
    expected, before = measured(lambda: run(_burst_union_batch))
    with pair_native_execution(settings):
        run(burst_union)
        actual, after = measured(lambda: run(burst_union))
        identity = current_native_library().identity
    comparisons = []
    for a, b in zip(expected, actual):
        result = frame_tolerance_comparison(pd.DataFrame({'value':a}), pd.DataFrame({'value':b}))
        comparisons.append(dict(passed=result['passed'], columns=result['columns'],
            discrete_differences=result['discrete_differences'], boundary_flips=result['boundary_flips']))
    if not all(c['passed'] for c in comparisons):
        raise ValueError('native burst state differs from the current Python path')
    return dict(schema_version='pair-native-burst-component-v1', synthetic=True, rows=rows,
        nodes=nodes, reference=before, native=after, build_identity=identity, comparisons=comparisons, completed=True)


def response_probe(settings, rows):
    from algobench.formal_response_actions import _replacement_features
    from algobench.formal_pair_native import response_features
    from algobench.formal_response_engine import (ResponseBatchEvaluator, ResponseActionProfileSignature,
        build_pair_stock_context, _response_time_kernel_hybrid_exact_array)
    from test_formal_response_engine import _empty_artifacts
    rng = np.random.default_rng(49711)
    floats = [rng.uniform(0, 1, rows), rng.integers(0, 1000, rows).astype(float),
        rng.uniform(90, 110, rows), np.full(rows, 100.), rng.uniform(-3, 3, rows),
        rng.uniform(98, 102, rows), rng.uniform(98, 102, rows), np.full(rows, 100.)]
    boolean = [rng.integers(0, 2, rows).astype(bool) for _ in range(2)]
    args = (*floats, *boolean, .347, 13.2, .2, 1., 1.)
    def compare_arrays(expected, actual):
        result = frame_tolerance_comparison(pd.DataFrame({str(i):a for i,a in enumerate(expected)}),
            pd.DataFrame({str(i):a for i,a in enumerate(actual)}))
        return dict(passed=result['passed'], columns=result['columns'],
            discrete_differences=result['discrete_differences'], boundary_flips=result['boundary_flips'])
    _replacement_features(*args)
    expected, before = measured(lambda: _replacement_features(*args))
    with pair_native_execution(settings):
        response_features(*args)
        actual, after = measured(lambda: response_features(*args))
    features = dict(reference=before, native=after,
        comparison=compare_arrays([*expected[0], *expected[1]], [*actual[0], *actual[1]]))
    time_args = dict(shock_timestamps_ns=np.arange(rows, dtype=np.int64)*1000,
        action_timestamps_ns=np.arange(rows, dtype=np.int64)*1000+999999,
        shock_sequences=np.arange(rows, dtype=np.int64), action_sequences=np.arange(rows, dtype=np.int64)+17,
        theta_wall_seconds=.347, theta_events=13.2, p=1., boundary_start_ts_ns=0, boundary_end_ts_ns=10**15)
    def run_time():
        return _response_time_kernel_hybrid_exact_array(**time_args)
    run_time()
    expected, before = measured(run_time)
    with pair_native_execution(settings):
        run_time()
        actual, after = measured(run_time)
    time_kernel = dict(reference=before, native=after, comparison=compare_arrays([expected], [actual]))
    evaluator = object.__new__(ResponseBatchEvaluator)
    evaluator.context = build_pair_stock_context(_empty_artifacts())
    signature = ResponseActionProfileSignature('replacement_action_profile_v1', c_price=.3,
        c_quantity_reduction=.7, c_queue_improvement=.4)
    specs = (signature, replace(signature, c_price=.9), replace(signature, c_quantity_reduction=.2))
    profile_args = dict(signatures=specs, cancel_ids=rng.choice([3, 7, 999], rows),
        cancel_sequences=rng.choice([31, 71, 999], rows), replacement_ids=rng.choice([3, 7, 999], rows),
        directed_changes=floats[4], cancel_remaining=floats[3], replacement_quantities=floats[2])
    def run_profile():
        return evaluator._batch_action_profiles(**profile_args)
    run_profile()
    expected, before = measured(run_profile)
    with pair_native_execution(settings):
        run_profile()
        actual, after = measured(run_profile)
        identity = current_native_library().identity
    profiles = dict(reference=before, native=after, comparison=compare_arrays(
        [a for s in specs for a in expected[s]], [a for s in specs for a in actual[s]]))
    components = dict(features=features, time_kernel=time_kernel, profiles=profiles)
    if not all(c['comparison']['passed'] for c in components.values()):
        raise ValueError('native response components differ from the current Python path')
    return dict(schema_version='pair-native-response-components-v1', synthetic=True, rows=rows,
        components=components, build_identity=identity, completed=True)


def response_query_probe(settings, rows):
    from test_formal_pair_native import response_query_fixture
    evaluator, kernel = response_query_fixture()
    action = np.arange(rows, dtype=np.int64)//17%70
    rng = np.random.default_rng(79413)
    query = dict(action_sequences=action*60, action_timestamps_ns=action*30000,
        sides=np.where(action%2, 'B', 'S'), cancel_ids=rng.integers(0, 10, rows, dtype=np.int64)+2**60,
        replacement_ids=rng.integers(0, 10, rows, dtype=np.int64)+2**60,
        group_positions=(0,), edge_mask=np.arange(rows)%11 != 0)
    def run():
        return evaluator._time_weighted_batch_lookup(**query)
    run()
    expected, before = measured(run)
    with pair_native_execution(settings):
        cold, cold_time = measured(run)
        actual, warm_time = measured(run)
        identity = current_native_library().identity
    comparisons = []
    for result in (cold, actual):
        expected_arrays = [*expected[:2], *(a for values in expected[2].values() for a in values)]
        actual_arrays = [*result[:2], *(a for key in expected[2] for a in result[2][key])]
        comparison = frame_tolerance_comparison(pd.DataFrame({str(i):a for i,a in enumerate(expected_arrays)}),
            pd.DataFrame({str(i):a for i,a in enumerate(actual_arrays)}))
        comparisons.append(dict(passed=comparison['passed'], columns=comparison['columns'],
            discrete_differences=comparison['discrete_differences'], boundary_flips=comparison['boundary_flips']))
    if not all(c['passed'] for c in comparisons):
        raise ValueError('native response query differs from the current Python path')
    return dict(schema_version='pair-native-response-query-component-v1', synthetic=True,
        rows=rows, events=evaluator.context.response.event_count, rules=3,
        reference=before, native_cold=cold_time, native_warm=warm_time,
        native_retained_bytes=sum(index.retained_bytes() for index in evaluator._native_response_indices.values()),
        query_telemetry=dict(evaluator._telemetry), comparisons=comparisons, build_identity=identity, completed=True)


def response_group_probe(settings, rows):
    from algobench.formal_response_engine import _response_group_scores_numba, _response_group_scores_impl, _response_group_scores
    rng = np.random.default_rng(71391)
    raw = rng.uniform(0, 1, (2, rows))
    consistencies = rng.uniform(0, 1, (2, rows))
    sequences = rng.integers(0, 70000, (2, rows), dtype=np.int64)+2**60
    winners = rng.integers(-1, 11, (2, rows), dtype=np.int64)
    args = (raw[0], sequences[0], winners[0], consistencies[0], 3,
        raw[1], sequences[1], winners[1], consistencies[1], 7, 2, 9)
    reference = _response_group_scores_numba or _response_group_scores_impl
    reference(*args)
    expected, before = measured(lambda: reference(*args))
    with pair_native_execution(settings):
        _response_group_scores(*args)
        actual, after = measured(lambda: _response_group_scores(*args))
        identity = current_native_library().identity
    result = frame_tolerance_comparison(pd.DataFrame({str(i):a for i,a in enumerate(expected)}),
        pd.DataFrame({str(i):a for i,a in enumerate(actual)}))
    if not result['passed']:
        raise ValueError('native response rule selection differs from the current Python path')
    return dict(schema_version='pair-native-response-group-component-v1', synthetic=True, rows=rows,
        reference=before, native=after, comparison=dict(passed=result['passed'], columns=result['columns'],
        discrete_differences=result['discrete_differences'], boundary_flips=result['boundary_flips']),
        build_identity=identity, completed=True)


def bbo_graph_probe(settings, rows):
    from test_formal_pair_native import bbo_graph_fixture, prepare_bbo_graph_fixture
    components = {}
    for method in ('ranges', 'event', 'interval'):
        bbo_graph_fixture(method, 17, 250000)
        expected, before = measured(lambda: bbo_graph_fixture(method, rows, 250000))
        with pair_native_execution(settings):
            bbo_graph_fixture(method, 17, 250000)
            actual, after = measured(lambda: bbo_graph_fixture(method, rows, 250000))
            identity = current_native_library().identity
        allocation_inclusive = dict(reference=before, native=after)
        samples = {}
        states = {}
        for mode in ('reference', 'native'):
            configuration = settings if mode == 'native' else PairNativeExecution()
            with pair_native_execution(configuration):
                state, ts, seq, consume = prepare_bbo_graph_fixture(method, rows, 250000)
                graph_states = (state.direct, state.fallback) if method == 'interval' else (state,)
                # 单列更新计时使用已分配状态；首次访问和扩容另有完整边界计时。
                for graph in graph_states:
                    graph._reserve(2*rows)
                    graph.data.fill(0)
                    graph.scores.fill(0)
                values = []
                for repeat in range(5):
                    for graph in graph_states:
                        graph.count = graph.source_count = 0
                        graph.slots.fill(-1)
                    state.source_count = 0
                    if method == 'interval':
                        state.slots.fill(-1)
                        state.direct_candidates = state.fallback_candidates = 0
                        state.clear_batch()
                    elif method == 'event' and state._event_workspace is not None:
                        state._event_workspace[-1].fill(False)
                    _, timing = measured(consume)
                    values.append(timing)
                samples[mode] = values
                states[mode] = state, ts, seq
        before = {key:statistics.median(t[key] for t in samples['reference']) for key in samples['reference'][0]}
        after = {key:statistics.median(t[key] for t in samples['native']) for key in samples['native'][0]}
        a, b = states['reference'][0], states['native'][0]
        result = frame_tolerance_comparison(a.frame(*expected[1:]), b.frame(*actual[1:]))
        if a.source_count != b.source_count or not result['passed']:
            raise ValueError('native BBO complete graph differs from the current Python path')
        components[method] = dict(reference=before, native=after, complete_candidates=a.source_count,
            unique_edges=a.count, retained_bytes=b.retained_bytes(),
            timing_boundary='two complete append passes with preallocated and touched graph state; inputs prepared before timing',
            samples=samples, allocation_inclusive=allocation_inclusive,
            comparison=dict(passed=result['passed'], columns=result['columns'],
                discrete_differences=result['discrete_differences'], boundary_flips=result['boundary_flips']))
    return dict(schema_version='pair-native-bbo-graph-component-v2', synthetic=True, rows_per_pass=rows,
        passes=2, components=components, build_identity=identity, completed=True)


def candidate_probe(settings, rows):
    from test_formal_pair_native import native_stock_fixture, reference_stock_candidates
    from algobench.formal_pairing import CandidateGateConfig
    from algobench.formal_pair_native_stock import NativeCandidateCursor, VALUE_NAMES, COUNT_NAMES
    fixture = native_stock_fixture(count=max(173, min(rows//50, 20003)))
    orders, cancels, csr, quote, spread, projection = fixture
    config = CandidateGateConfig(pair_horizon_seconds=.003, quantity_gate_fraction=1., limit_price_gate_ticks=5)
    order_segments = np.arange(len(orders), dtype=np.int64)%3
    cancel_segments = np.arange(len(cancels), dtype=np.int64)%3
    warm = native_stock_fixture()
    reference_stock_candidates(warm, config, np.zeros(len(warm[0]), np.int64),
        np.zeros(len(warm[1]), np.int64), True, rows)
    def reference():
        return reference_stock_candidates(fixture, config, order_segments, cancel_segments, True, rows)
    def optimized():
        cursor = NativeCandidateCursor(orders, cancels, csr, order_segments=order_segments,
            cancel_segments=cancel_segments, cancel_spreads=spread, tick_projection=projection,
            config=config, full_enumeration_audit=True)
        integer, floating, counts = [], [], np.zeros(len(COUNT_NAMES), np.int64)
        try:
            while not cursor.finished:
                chunk = cursor.next(rows)
                counts += chunk.counts
                integer.append((chunk.cancel_positions, chunk.replacement_positions))
                floating.append(chunk.values)
        finally:
            cursor.close()
        return np.concatenate(integer, axis=1), np.concatenate(floating, axis=1), counts
    expected, before = measured(reference)
    with pair_native_execution(settings):
        actual, after = measured(optimized)
        identity = current_native_library().identity
    result = frame_tolerance_comparison(pd.DataFrame({**dict(zip(VALUE_NAMES, expected[1])),
        'cancel_position':expected[0][0], 'replacement_position':expected[0][1]}),
        pd.DataFrame({**dict(zip(VALUE_NAMES, actual[1])),
        'cancel_position':actual[0][0], 'replacement_position':actual[0][1]}))
    if not result['passed'] or not np.array_equal(expected[2][:14], actual[2][:14]):
        raise ValueError('native fused candidate cursor differs from the current Python path')
    return dict(schema_version='pair-native-candidate-component-v1', synthetic=True, orders=len(orders),
        cancels=len(cancels), maximum_scanned=rows, counters=dict(zip(COUNT_NAMES, map(int, actual[2]))),
        reference=before, native=after, comparison=dict(passed=result['passed'], columns=result['columns'],
        discrete_differences=result['discrete_differences'], boundary_flips=result['boundary_flips']),
        build_identity=identity, completed=True)


def fused_local_probe(settings, rows, *, grouped=False, burst=False):
    from test_formal_pair_native import (native_stock_fixture, local_stock_signatures,
        reference_pair_stock, native_local_frames, burst_frame)
    from algobench.formal_pairing import CandidateGateConfig
    from algobench.formal_pair_reducers import GroupReductionSpec, BurstReductionSpec
    from algobench.formal_pair_native_stock import (NativeCandidateCursor, NativeLocalReducerPlan,
        NativePairReducerPlan, COUNT_NAMES)
    fixture = native_stock_fixture(count=max(173, min(rows//50, 20003)))
    orders, cancels, csr, quote, spread, projection = fixture
    config = CandidateGateConfig(pair_horizon_seconds=.003, quantity_gate_fraction=1.)
    order_segments, cancel_segments = np.zeros(len(orders), np.int64), np.zeros(len(cancels), np.int64)
    specs, visible = local_stock_signatures(), np.arange(len(orders))%3 != 0
    group_specs = (GroupReductionSpec(specs[0], 2), GroupReductionSpec(specs[3], 5),
        GroupReductionSpec(specs[4], 3)) if grouped else ()
    burst_specs = tuple(BurstReductionSpec(specs[i]) for i in (0, 2, 3, 4)) if burst else ()
    warm = native_stock_fixture()
    reference_pair_stock(warm, config, np.zeros(len(warm[0]), np.int64),
        np.zeros(len(warm[1]), np.int64), specs, np.arange(len(warm[0]))%3 != 0, group_specs, burst_specs)
    def reference():
        return reference_pair_stock(fixture, config, order_segments, cancel_segments, specs, visible, group_specs, burst_specs)
    def optimized():
        cursor = NativeCandidateCursor(orders, cancels, csr, order_segments=order_segments,
            cancel_segments=cancel_segments, cancel_spreads=spread, tick_projection=projection, config=config)
        plan = None
        try:
            plan = (NativePairReducerPlan(cursor, specs, group_specs=group_specs, burst_specs=burst_specs, order_displayed=visible)
                if grouped or burst else NativeLocalReducerPlan(cursor, specs, order_displayed=visible))
            counts = np.zeros(len(COUNT_NAMES), np.int64)
            while not cursor.finished:
                current, _ = plan.advance(rows)
                counts += current
            indices, scores = plan.snapshot()
            retained = plan.retained_bytes()
            groups = plan.group_views() if grouped else {}
            bursts = plan.burst_evidence() if burst else {}
            return native_local_frames(fixture, specs, indices, scores), groups, counts, bursts, retained
        finally:
            if plan is not None:
                plan.close()
            cursor.close()
    expected, before = measured(reference)
    with pair_native_execution(settings):
        actual, after = measured(optimized)
        identity = current_native_library().identity
    comparisons = []
    for a, b in zip(expected[0], actual[0], strict=True):
        result = frame_tolerance_comparison(a, b)
        comparisons.append(dict(passed=result['passed'], columns=result['columns'],
            discrete_differences=result['discrete_differences'], boundary_flips=result['boundary_flips']))
    for spec in group_specs:
        for a, b in zip(expected[1][spec], actual[1][spec], strict=True):
            result = frame_tolerance_comparison(a._frame, b._frame)
            comparisons.append(dict(passed=result['passed'], columns=result['columns'],
                discrete_differences=result['discrete_differences'], boundary_flips=result['boundary_flips']))
    for spec in burst_specs:
        result = frame_tolerance_comparison(burst_frame(expected[3][spec]), burst_frame(actual[3][spec]))
        comparisons.append(dict(passed=result['passed'], columns=result['columns'],
            discrete_differences=result['discrete_differences'], boundary_flips=result['boundary_flips']))
    if not all(c['passed'] for c in comparisons) or not np.array_equal(expected[2][:14], actual[2][:14]):
        raise ValueError('fused native local reducers differ from the current Python path')
    return dict(schema_version='pair-native-fused-burst-component-v1' if burst else (
        'pair-native-fused-group-component-v1' if grouped else 'pair-native-fused-local-component-v1'), synthetic=True,
        orders=len(orders), cancels=len(cancels), signatures=len(specs),
        group_specs=len(group_specs), burst_specs=len(burst_specs), counters=dict(zip(COUNT_NAMES, map(int, actual[2]))), reference=before, native=after,
        native_retained_bytes=actual[4], candidate_output_arrays=0,
        comparisons=comparisons, build_identity=identity, completed=True)


def fused_transform_probe(settings, rows, *, legacy_queue=False):
    from test_formal_pair_native import (native_stock_fixture, stock_transform_artifacts, stock_transform_specs,
        reference_transform_stock, native_local_frames, stock_legacy_queue_setup)
    from algobench.formal_pairing import CandidateGateConfig
    from algobench.formal_pair_native_stock import NativeCandidateCursor, NativePairReducerPlan, COUNT_NAMES
    from algobench.formal_pair_native_transforms import prepare_pair_native_transforms
    fixture = native_stock_fixture(count=max(173, min(rows//50, 20003)))
    orders, cancels, csr, quote, spread, projection = fixture
    os, cs = np.zeros(len(orders), np.int64), np.zeros(len(cancels), np.int64)
    artifacts, specs = stock_transform_artifacts(fixture), stock_transform_specs()
    if legacy_queue:
        artifacts, reduction = stock_legacy_queue_setup(fixture)
        specs = reduction.transform_specs
    config = CandidateGateConfig(pair_horizon_seconds=.003, quantity_gate_fraction=1.)
    def reference():
        return reference_transform_stock(fixture, config, os, cs, artifacts, specs)
    def optimized():
        cursor = NativeCandidateCursor(orders, cancels, csr, order_segments=os, cancel_segments=cs,
            cancel_spreads=spread, tick_projection=projection, config=config)
        plan = None
        try:
            transforms = prepare_pair_native_transforms(cursor, artifacts, specs)
            plan = NativePairReducerPlan(cursor, tuple(dict.fromkeys(s.signature for s in specs)), transforms=transforms)
            counts = np.zeros(len(COUNT_NAMES), np.int64)
            while not cursor.finished:
                current, _ = plan.advance(rows)
                counts += current
            indices, values = plan.transform_snapshot()
            return native_local_frames(fixture, specs, indices, values), counts, plan.retained_bytes()
        finally:
            if plan is not None:
                plan.close()
            cursor.close()
    expected, before = measured(reference)
    with pair_native_execution(settings):
        actual, after = measured(optimized)
        identity = current_native_library().identity
    comparisons = [frame_tolerance_comparison(a, b) for a, b in zip(expected[0], actual[0], strict=True)]
    if not all(c['passed'] for c in comparisons) or not np.array_equal(expected[1][:14], actual[1][:14]):
        raise ValueError('native transforms differ from the current Python path')
    return dict(schema_version='pair-native-fused-transform-component-v1', synthetic=True, legacy_queue=legacy_queue, orders=len(orders),
        cancels=len(cancels), transforms=len(specs), counters=dict(zip(COUNT_NAMES, map(int, actual[1]))),
        reference=before, native=after, native_retained_bytes=actual[2], candidate_output_arrays=0,
        comparisons=[dict(passed=c['passed'], columns=c['columns'], discrete_differences=c['discrete_differences'],
            boundary_flips=c['boundary_flips']) for c in comparisons], build_identity=identity, completed=True)


def fused_response_probe(settings, rows):
    from test_formal_pair_native import (native_stock_fixture, stock_response_setup,
        reference_response_stock, native_response_frames)
    from algobench.formal_pairing import CandidateGateConfig
    from algobench.formal_response_engine import ResponseBatchEvaluator
    from algobench.formal_pair_native_response import NativeResponseBundle
    from algobench.formal_pair_native_stock import NativeCandidateCursor, NativePairReducerPlan, COUNT_NAMES
    fixture = native_stock_fixture(code='600584', count=max(173, min(rows//250, 1000)))
    orders, cancels, csr, quote, spread, projection = fixture
    os, cs = np.zeros(len(orders), np.int64), np.zeros(len(cancels), np.int64)
    artifacts, specs = stock_response_setup(fixture, variant='act')
    config = CandidateGateConfig(pair_horizon_seconds=.003, quantity_gate_fraction=1.)
    warm = native_stock_fixture(code='600584')
    wa, wp = stock_response_setup(warm, variant='act')
    reference_response_stock(warm, config, np.zeros(len(warm[0]), np.int64), np.zeros(len(warm[1]), np.int64), wa, wp)
    def reference():
        return reference_response_stock(fixture, config, os, cs, artifacts, specs)
    def optimized():
        evaluator = ResponseBatchEvaluator(context=artifacts.pair_stock_context, plan=specs.response_plan,
            execution_mode='optimized')
        cursor = NativeCandidateCursor(orders, cancels, csr, order_segments=os, cancel_segments=cs,
            cancel_spreads=spread, tick_projection=projection, config=config)
        plan = bundle = None
        try:
            bundle = NativeResponseBundle(cursor, specs.signatures, evaluator)
            plan = NativePairReducerPlan(cursor, specs.signatures, responses=bundle)
            counts = np.zeros(len(COUNT_NAMES), np.int64)
            while not cursor.finished:
                current, _ = plan.advance(rows)
                counts += current
            indices, values, telemetry = plan.response_snapshot()
            return (native_response_frames(fixture, plan.response_groups, plan.response_source_labels, indices, values),
                counts, plan.retained_bytes(), telemetry)
        finally:
            if plan is not None:
                plan.close()
            if bundle is not None:
                bundle.close()
            cursor.close()
    expected, before = measured(reference)
    with pair_native_execution(settings):
        actual, after = measured(optimized)
        identity = current_native_library().identity
    comparisons = [frame_tolerance_comparison(frame, actual[0][group]) for group, frame in expected[0].items()]
    if not all(c['passed'] for c in comparisons) or not np.array_equal(expected[1][:14], actual[1][:14]):
        raise ValueError('native fused responses differ from the current Python path')
    return dict(schema_version='pair-native-fused-response-component-v1', synthetic=True, orders=len(orders),
        cancels=len(cancels), response_groups=len(expected[0]), counters=dict(zip(COUNT_NAMES, map(int, actual[1]))),
        reference=before, native=after, candidate_output_arrays=0, native_retained_bytes=actual[2],
        query_counters=actual[3].tolist(), comparisons=[dict(passed=c['passed'], columns=c['columns'], discrete_differences=c['discrete_differences'],
            boundary_flips=c['boundary_flips']) for c in comparisons], build_identity=identity, completed=True)


def fused_bbo_probe(settings, rows, *, support_only=True):
    from test_formal_pair_native import native_stock_fixture, stock_bbo_setup, reference_bbo_stock
    from algobench.formal_pairing import CandidateGateConfig
    from algobench.formal_bbo_matching import BboResponseCollector
    from algobench.formal_pair_native_bbo import NativeBboBundle
    from algobench.formal_pair_native_stock import NativeCandidateCursor, NativePairReducerPlan, COUNT_NAMES
    fixture = native_stock_fixture(code='600584', count=max(173, min(rows//250, 1000)))
    orders, cancels, csr, quote, spread, projection = fixture
    os, cs = np.zeros(len(orders), np.int64), np.zeros(len(cancels), np.int64)
    artifacts, specs = stock_bbo_setup(fixture, variant='act', penalty=0. if support_only else .001, event_count=257)
    config = CandidateGateConfig(pair_horizon_seconds=.003, quantity_gate_fraction=1.)
    warm = native_stock_fixture(code='600584')
    wa, wp = stock_bbo_setup(warm, variant='act', penalty=0. if support_only else .001)
    reference_bbo_stock(warm, config, np.zeros(len(warm[0]), np.int64), np.zeros(len(warm[1]), np.int64),
        wa, wp, support_only=support_only)
    def reference():
        return reference_bbo_stock(fixture, config, os, cs, artifacts, specs, support_only=support_only)
    def optimized():
        collectors = [BboResponseCollector(artifacts, spec.params, support_only=support_only) for spec in specs.bbo_specs]
        cursor = NativeCandidateCursor(orders, cancels, csr, order_segments=os, cancel_segments=cs,
            cancel_spreads=spread, tick_projection=projection, config=config)
        plan = bundle = None
        try:
            bundle = NativeBboBundle(cursor, specs.signatures, specs.bbo_specs, collectors)
            plan = NativePairReducerPlan(cursor, specs.signatures, bbos=bundle)
            counts = np.zeros(len(COUNT_NAMES), np.int64)
            while not cursor.finished:
                current, _ = plan.advance(rows)
                counts += current
            retained, telemetry = plan.retained_bytes(), plan.bbo_info(0).tolist()
            return plan.bbo_results(), counts, retained, telemetry
        finally:
            if plan is not None:
                plan.close()
            if bundle is not None:
                bundle.close()
            cursor.close()
    expected, before = measured(reference)
    with pair_native_execution(settings):
        actual, after = measured(optimized)
        identity = current_native_library().identity
    comparisons = []
    for a, b in zip(expected[0], actual[0], strict=True):
        for left, right in ((a.matches, b.matches),
                (pd.DataFrame({'value':a.best_positive}), pd.DataFrame({'value':b.best_positive}))):
            comparisons.append(frame_tolerance_comparison(left, right))
        for name in ('positive_response_candidates', 'penalty_rejected_candidates', 'matching_graph_edges', 'matched_edges'):
            if a.telemetry[name] != b.telemetry[name]:
                raise ValueError('native BBO counts differ: '+name)
    if not all(c['passed'] for c in comparisons) or not np.array_equal(expected[1][:14], actual[1][:14]):
        raise ValueError('native fused BBO differs from the current Python path')
    return dict(schema_version='pair-native-fused-bbo-component-v1', synthetic=True, orders=len(orders),
        cancels=len(cancels), support_only=support_only, counters=dict(zip(COUNT_NAMES, map(int, actual[1]))),
        reference=before, native=after, candidate_output_arrays=0, native_retained_bytes=actual[2], bbo_info=actual[3],
        comparisons=[dict(passed=c['passed'], columns=c['columns'], discrete_differences=c['discrete_differences'],
            boundary_flips=c['boundary_flips']) for c in comparisons], build_identity=identity, completed=True)


def f42_interval_probe(settings, rows):
    from algobench.formal_structural_calibration import _range_top_two_edge_indices
    rng = np.random.default_rng(420027)
    points = min(rows, 65536)
    starts = rng.integers(0, points+1, rows, dtype=np.int64)
    stops = np.minimum(starts+rng.integers(0, 1000, rows, dtype=np.int64), points)
    priorities = rng.choice([np.nan, -np.inf, np.inf, -1., 0., .1, np.nextafter(.1, 1.), 1.], rows)
    _range_top_two_edge_indices(starts[:17], stops[:17], priorities[:17], points)
    expected, before = measured(lambda:_range_top_two_edge_indices(starts, stops, priorities, points))
    with pair_native_execution(settings):
        actual, after = measured(lambda:_range_top_two_edge_indices(starts, stops, priorities, points))
        identity = current_native_library().identity
    comparison = frame_tolerance_comparison(pd.DataFrame(dict(first=expected[0], second=expected[1])),
        pd.DataFrame(dict(first=actual[0], second=actual[1])))
    if not comparison['passed']:
        raise ValueError('native F42 interval winners differ')
    return dict(schema_version='pair-native-f42-interval-component-v1', synthetic=True, rows=rows, points=points,
        reference=before, native=after, comparison=comparison, build_identity=identity, completed=True)


def reference_score(data, specs):
    view = PairCandidateBatchView.from_arrays(data, metadata={})
    sink, cache = PairReducerSink(PairReductionPlan(tuple(specs))), {}
    return {spec: {name: arrays.array(name) for name in
            ('time_similarity', 'quantity_similarity', 'price_similarity', 'edge_score')}
        for spec in specs for arrays in [sink._score_view_signature_arrays(view, spec, component_cache=cache)]}


def main():
    probes = {'bbo':bbo_probe, 'local-best':local_best_probe, 'gates':gate_probe, 'f40':f40_probe,
        'matching':matching_probe, 'groups':groups_probe, 'burst':burst_probe, 'response':response_probe,
        'response-query':response_query_probe, 'response-group':response_group_probe,
        'bbo-graph':bbo_graph_probe, 'candidate':candidate_probe, 'fused-local':fused_local_probe,
        'fused-groups':lambda settings, rows:fused_local_probe(settings, rows, grouped=True),
        'fused-burst':lambda settings, rows:fused_local_probe(settings, rows, burst=True),
        'fused-transforms':fused_transform_probe, 'fused-response':fused_response_probe,
        'fused-legacy-queue':lambda settings, rows:fused_transform_probe(settings, rows, legacy_queue=True),
        'fused-bbo':fused_bbo_probe, 'fused-bbo-matching':lambda settings, rows:fused_bbo_probe(settings, rows, support_only=False),
        'f42-interval':f42_interval_probe}
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build-manifest', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--rows', type=int, default=250_000)
    for name in probes:
        parser.add_argument('--'+name+'-only', action='store_true')
    args = parser.parse_args()
    if not 1 <= args.rows <= 1_000_000:
        raise ValueError('component probe requires one to one million synthetic rows')
    if args.output.exists():
        raise FileExistsError(args.output)
    settings = PairNativeExecution(True, args.build_manifest, maximum_workspace_bytes=512*1024**2)
    selected = [name for name in probes if getattr(args, name.replace('-', '_')+'_only')]
    if len(selected) > 1:
        raise ValueError('select one component per bounded probe')
    if selected:
        payload = probes[selected[0]](settings, args.rows)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)+'\n', encoding='utf-8')
        print(json.dumps({k:v for k,v in payload.items() if k not in ('comparisons', 'build_identity', 'price_tick_telemetry')}))
        return
    specs = [replace(signature(), p=power, include_price=price, sequence=sequence)
        for power in (1., 2.) for price in (True, False) for sequence in ('seq_both', 'seq_cancel_first')]
    data = columns(args.rows)
    reference_score(columns(17), specs)
    with pair_native_execution(settings):
        score_many(columns(17), specs)
        identity = current_native_library().identity
    reference, baseline = measured(lambda: reference_score(data, specs))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    ledger = ResourceLedger(str(args.output.parent/'component-ledger'), 16, 4*1024**3)
    stages, first = [], None
    for threads in (1, 4, 8, 16):
        with ledger.acquire(1, 512*1024**2, label='component-parent'):
            with pair_native_execution(replace(settings, threads=threads, ledger=ledger, minimum_parallel_rows=1)):
                actual, timing = measured(lambda: score_many(data, specs))
        comparisons = []
        for spec in specs:
            mask = np.ones(args.rows, bool) if spec.sequence == 'seq_both' else data['sequence_mode'] == spec.sequence[4:]
            comparison = frame_tolerance_comparison(pd.DataFrame(reference[spec]),
                pd.DataFrame({name: value[mask] for name, value in actual[spec].items()}))
            comparisons.append(dict(signature=list(spec.cache_key), passed=comparison['passed'], columns=comparison['columns'],
                discrete_differences=comparison['discrete_differences'], boundary_flips=comparison['boundary_flips']))
        deterministic = first is None or all(np.array_equal(first[spec][name].view(np.uint64), actual[spec][name].view(np.uint64))
            for spec in specs for name in actual[spec])
        if first is None:
            first = actual
        stages.append(dict(threads=threads, measurements=timing, comparisons=comparisons,
            bitwise_equal_to_one_thread=deterministic, rows_per_second=args.rows/timing['wall_seconds']))
        if not deterministic or not all(row['passed'] for row in comparisons):
            raise ValueError('native component comparison failed')
    payload = dict(schema_version='pair-native-synthetic-component-v1', synthetic=True, raw_data_persisted=False,
        rows=args.rows, signatures=len(specs), build_identity=identity, reference=baseline, native=stages,
        ledger=ledger.snapshot(), completed=True)
    args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)+'\n', encoding='utf-8')
    print(json.dumps(dict(completed=True, rows=args.rows, reference=baseline,
        native=[dict(threads=s['threads'], **s['measurements']) for s in stages])))


if __name__ == '__main__':
    main()
