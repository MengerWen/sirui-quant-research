"""用显式构建的库核对配对原生分量、稳定键、预算和线程确定性。"""
import ctypes
from dataclasses import replace
import json
import os
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from algobench.formal_pair_native import (
    PairNativeExecution, NativePairLibrary, current_pair_native_execution, pair_native_execution,
    score_many, local_best_offsets, _thread_slots, filter_window,
    submit_pair_task, score_workspace_bytes,
)
from algobench.formal_pair_reducers import PairScoreSignature
from algobench.formal_pairing import score_candidate_components, _filter_time_pair_window_chunk
from algobench.formal_tolerance import frame_tolerance_comparison


@pytest.fixture
def native_settings():
    manifest = os.environ.get('PAIR_NATIVE_TEST_BUILD')
    if not manifest:
        pytest.skip('requires an explicitly frozen PAIR_NATIVE_TEST_BUILD')
    return PairNativeExecution(enabled=True, build_manifest=manifest)


@pytest.mark.parametrize("orders,cancels,radius", [
    ([1, 1, 3, 5, 8, 8], [0, 1, 1, 3, 5, 8, 10], 2),
    ([8, 3, 8, 1, 5, 1], [10, 5, 0, 8, 3, 3, 1], 2),
    ([2, 2, 3], [3, 2, 2], 0),
    ([3, 5, 7], [np.iinfo(np.int64).max, 1], 3),
    ([3, 5, 7], [np.iinfo(np.int64).min, 1], 1),
    ([], [1, 2], 1), ([1, 2], [], 1),
])
def test_native_shard_workload_preserves_each_inclusive_clock_window(native_settings, orders, cancels, radius):
    from algobench.formal_parallel_production_pairs import candidate_pair_workload
    prepared = SimpleNamespace(
        orders=np.rec.fromarrays([np.array(orders, dtype=np.int64)], names="submit_ts_ns"),
        cancels=np.rec.fromarrays([np.array(cancels, dtype=np.int64)], names="cancel_ts_ns"))
    horizon = radius / 1_000_000_000
    expected = candidate_pair_workload(prepared, horizon)
    with pair_native_execution(native_settings):
        actual = candidate_pair_workload(prepared, horizon)
    np.testing.assert_array_equal(actual, expected)


class Ledger:
    def __init__(self, grant):
        self.grant, self.active, self.calls = grant, False, []

    def acquire(self, slots, memory, **kwargs):
        self.calls.append((slots, memory, kwargs))
        if not self.grant:
            return None
        self.active = True
        return SimpleNamespace(slots=min(slots, self.grant), release=lambda: setattr(self, 'active', False))


def columns(rows=1007):
    rng = np.random.default_rng(39017)
    data = dict(abs_delta_t_seconds=rng.uniform(0, 3, rows), abs_delta_event_count=rng.integers(0, 400, rows).astype(float),
        abs_log_qty_ratio_cancelled=rng.uniform(0, 2, rows), abs_log_qty_ratio_residual=rng.uniform(0, 2, rows),
        qty_log_distance_best=rng.uniform(0, .2, rows), price_gate_distance_ticks=rng.uniform(0, 20, rows),
        replacement_marketability=np.full(rows, .5), special_marketability_tick_gap=rng.uniform(0, 800, rows),
        price_gate_lane=np.where(np.arange(rows)%2, 'special_or_marketable', 'limit_tick'),
        sequence_mode=np.where(np.arange(rows)%3, 'cancel_first', 'replace_first'))
    if rows:
        data['abs_delta_t_seconds'][0] = np.nan
        data['abs_delta_event_count'][-1] = np.inf
    return data


@pytest.mark.parametrize('points', [0, 1, 17, 257])
def test_native_f42_top_two_matches_exhaustive_stable_interval_order(native_settings, points):
    from algobench.formal_structural_calibration import _range_top_two_edge_indices
    rng = np.random.default_rng(420027)
    starts, stops = rng.integers(0, points+1, (2, 1007), dtype=np.int64)
    priorities = rng.choice([np.nan, -np.inf, np.inf, -1., 0., .1, np.nextafter(.1, 1.), 1.], len(starts))
    expected = np.full((2, points), -1, np.int64)
    for point in range(points):
        active = np.flatnonzero((starts <= point) & (point < stops) & np.isfinite(priorities))
        order = np.lexsort((active, -priorities[active]))
        selected = active[order[:2]]
        expected[:len(selected), point] = selected
    reference = _range_top_two_edge_indices(starts, stops, priorities, points)
    with pair_native_execution(native_settings):
        actual = _range_top_two_edge_indices(starts, stops, priorities, points)
        with pair_native_execution(replace(native_settings, maximum_workspace_bytes=1)):
            with pytest.raises(MemoryError, match='workspace'):
                _range_top_two_edge_indices(starts, stops, priorities, points)
    for a, b, c in zip(expected, reference, actual, strict=True):
        np.testing.assert_array_equal(a, b)
        np.testing.assert_array_equal(a, c)


def test_native_f42_final_responses_match_the_current_ragged_oracle(native_settings):
    from test_formal_structural_calibration import (test_f42_interval_reduction_matches_ragged_oracle,
        test_f42_reduces_repeated_shocks_to_the_best_response)
    with pair_native_execution(native_settings):
        test_f42_interval_reduction_matches_ragged_oracle()
        test_f42_reduces_repeated_shocks_to_the_best_response()


def signature():
    return PairScoreSignature('seq_both', .3, 40., .2, 2., 1., 1., 1., 1., theta_marketability_ticks=2.)


def test_native_default_is_off_and_context_restores_after_exception():
    assert not current_pair_native_execution().enabled
    settings = PairNativeExecution()
    with pytest.raises(RuntimeError):
        with pair_native_execution(settings):
            assert current_pair_native_execution() is settings
            raise RuntimeError('test')
    assert not current_pair_native_execution().enabled
    for kwargs in (dict(enabled=True), dict(threads=17), dict(threads=True), dict(maximum_workspace_bytes=0),
            dict(logical_partitions=2),dict(logical_partitions=True),dict(profile_components=1)):
        with pytest.raises(ValueError):
            PairNativeExecution(**kwargs)


def test_native_threads_only_borrow_available_shared_slots_and_release_on_failure():
    ledger = Ledger(3)
    settings = PairNativeExecution(threads=16, ledger=ledger, minimum_parallel_rows=1)
    with pytest.raises(RuntimeError):
        with _thread_slots(settings, 10, 100) as threads:
            assert threads == 4 and ledger.active
            raise RuntimeError('test')
    assert not ledger.active
    assert ledger.calls[0][:2] == (15, 100)
    for settings in (replace(settings, ledger=None), replace(settings, ledger=Ledger(0))):
        with _thread_slots(settings, 10, 100) as threads:
            assert threads == 1


def test_loader_rejects_changed_build_contract_before_loading_code(tmp_path):
    manifest = tmp_path/'BUILD.json'
    manifest.write_text(json.dumps(dict(schema_version='formal-pair-native-build-v1', abi=1,
        flags=['-ffast-math'], compiler_version='g++')))
    with pytest.raises(ValueError, match='contract'):
        NativePairLibrary(manifest)


def test_thread_tasks_inherit_execution_context_without_leaking_to_later_tasks():
    from concurrent.futures import ThreadPoolExecutor
    settings = PairNativeExecution(enabled=True, build_manifest='explicit-build', ledger=Ledger(1))
    with ThreadPoolExecutor(max_workers=1) as executor:
        with pair_native_execution(settings):
            future = submit_pair_task(executor, current_pair_native_execution)
        assert future.result() is settings
        assert not submit_pair_task(executor, current_pair_native_execution).result().enabled


@pytest.mark.parametrize('arrow', [False, True])
def test_contiguous_view_slice_borrows_arrays_and_preserves_integer_identity(arrow):
    import pyarrow as pa
    from algobench.formal_pairing import PairCandidateBatchView
    ids = np.arange(5, dtype=np.int64)+2**62
    if arrow:
        source = PairCandidateBatchView.create(pa.record_batch({'replacement_order_id': ids}), metadata={'code':'x'})
    else:
        source = PairCandidateBatchView.from_arrays({'replacement_order_id': ids}, metadata={'code':'x'})
    values = source.array('replacement_order_id')
    tile = source.slice(1, 3)
    assert tile.num_rows == 3 and tile.metadata == source.metadata
    np.testing.assert_array_equal(tile.array('replacement_order_id'), ids[1:4])
    assert np.shares_memory(values, tile.array('replacement_order_id'))
    assert not tile.array('replacement_order_id').flags.writeable
    for offset, length in ((-1, 1), (1, 5), (5, 1)):
        with pytest.raises(ValueError, match='outside'):
            source.slice(offset, length)


@pytest.mark.parametrize('power', [.5, 1., 2.])
@pytest.mark.parametrize('quantity', ['cancelled', 'residual', 'best_of_cancelled_or_residual'])
def test_all_signature_components_match_current_python(native_settings, power, quantity):
    data = columns()
    specs = [replace(signature(), sequence=sequence, p=power, quantity_component=quantity,
        include_price=price, w_t=.7, w_q=.3, w_p=1.7, quantity_gate_fraction=.1)
        for sequence in ('seq_both', 'seq_cancel_first', 'seq_replace_first') for price in (True, False)]
    # 包含分量可复用、权重不同的签名。
    specs.append(replace(specs[0], w_t=1., w_p=1.))
    with pair_native_execution(native_settings):
        actual = score_many(data, specs)
    for spec in specs:
        mask = np.ones(len(data['sequence_mode']), bool) if spec.sequence == 'seq_both' else data['sequence_mode'] == spec.sequence[4:]
        source = pd.DataFrame({name: values[mask] for name, values in data.items()})
        expected = score_candidate_components(source, theta_wall_seconds=spec.theta_wall_seconds,
            theta_events=spec.theta_events, theta_qty=spec.theta_qty, theta_price_ticks=spec.theta_price,
            p=spec.p, w_t=spec.w_t, w_q=spec.w_q, w_p=spec.w_p,
            quantity_component=spec.quantity_component, include_price=spec.include_price,
            quantity_gate_fraction=spec.quantity_gate_fraction, theta_marketability_ticks=spec.theta_marketability_ticks)
        names = tuple(actual[spec])
        result = frame_tolerance_comparison(expected[list(names)],
            pd.DataFrame({name: actual[spec][name][mask] for name in names}))
        assert result['passed'], result


def test_score_memory_bound_and_special_lane_validation(native_settings):
    with pair_native_execution(replace(native_settings, maximum_workspace_bytes=1)):
        with pytest.raises(MemoryError):
            score_many(columns(), [signature()])
    with pair_native_execution(native_settings):
        with pytest.raises(ValueError, match='marketability scale'):
            score_many(columns(), [replace(signature(), theta_marketability_ticks=None)])
        assert score_many(columns(0), [signature()])[signature()]['edge_score'].shape == (0,)


@pytest.mark.parametrize("rows", [7, 8, 9, 16_385])
def test_full_sequence_unit_weights_preserve_production_score_bits(native_settings, rows):
    data = columns(rows)
    gate = np.log1p(.1)
    data["abs_log_qty_ratio_residual"][:3] = [np.nextafter(gate, 0.), gate, np.nextafter(gate, 1.)]
    data["abs_log_qty_ratio_cancelled"][:3] = [-0., np.nextafter(0., 1.), np.nan]
    data["special_marketability_tick_gap"][1] = 2_000.
    base = signature()
    residual = replace(base, quantity_component="residual", quantity_gate_fraction=.1)
    full_sequence = [base, residual, replace(residual, include_price=False),
                     replace(base, quantity_component="cancelled", quantity_gate_fraction=.1)]
    mixed_sequences = [*full_sequence, replace(base, sequence="seq_cancel_first")]
    with pair_native_execution(replace(native_settings, production_algorithms=True)):
        dense = score_many(data, full_sequence)
        generic = score_many(data, mixed_sequences)
    for spec in full_sequence:
        for name in dense[spec]:
            np.testing.assert_array_equal(dense[spec][name].view(np.uint64), generic[spec][name].view(np.uint64))


def test_local_best_uses_full_integer_keys_and_stable_ties(native_settings):
    anchors = np.array([9, 3, 9, 3, 9, 3, 9])
    scores = np.array([.5, .8, .5, .9, .5, .9, .5])
    times = np.array([2., 1., 1., 2., 1., 2., 1.])
    sequences = np.array([8, 8, 8, 8, 7, 8, 7], dtype=np.int64)
    ids = np.array([2**62+1]*7, dtype=np.int64)
    with pair_native_execution(native_settings):
        assert local_best_offsets(anchors, scores, times, sequences, ids).tolist() == [3, 4]
        assert local_best_offsets(anchors, scores, times, sequences, ids, prefer_last_exact_tie=True).tolist() == [5, 6]


@pytest.mark.parametrize('threads', [1, 4, 8, 16])
def test_thread_count_preserves_every_output_bit(native_settings, threads):
    data = columns(20003)
    specs = [signature(), replace(signature(), sequence='seq_cancel_first', p=2.)]
    with pair_native_execution(native_settings):
        reference = score_many(data, specs)
    ledger = Ledger(threads-1)
    with pair_native_execution(replace(native_settings, threads=threads, ledger=ledger, minimum_parallel_rows=1)):
        actual = score_many(data, specs)
    for spec in specs:
        for name in reference[spec]:
            np.testing.assert_array_equal(reference[spec][name].view(np.uint64), actual[spec][name].view(np.uint64))
    assert not ledger.active


@pytest.mark.parametrize('limit', [1., 1.1, np.inf, np.nan])
def test_window_resume_and_rejection_counts_match_reference(native_settings, limit):
    starts, stops = np.array([0, 1, 0]), np.array([7, 7, 7])
    axis, positions = np.arange(7), np.arange(3)
    old = np.array([0, 1, 2])
    ids, seq, stamps = np.arange(7)+2**60, np.arange(7), np.arange(7)*100
    qty = np.array([100., 100., 0., np.nan, 110., 111., np.inf])
    cancelled, residual = np.array([100., 100., np.nan]), np.array([110., 0., 100.])
    cursor = offset = 0
    with pair_native_execution(native_settings):
        while cursor < len(starts):
            args = (starts, stops, axis, positions, old, ids, seq, stamps, qty,
                    cancelled, residual, cursor, offset, limit, 2)
            reference = _filter_time_pair_window_chunk(*args)
            actual = filter_window(*args)
            for a, b in zip(reference[:2], actual[:2]):
                np.testing.assert_array_equal(a, b)
            assert reference[2:] == actual[2:]
            cursor, offset = actual[2:4]


@pytest.mark.parametrize('tile_rows', [None, 1, 3])
def test_stream_sink_matches_current_python_winners_and_group_outputs(native_settings, tmp_path, tile_rows):
    from test_formal_pair_reducers import _store, _artifacts
    from algobench.formal_pair_reducers import PairReducerSink
    lifecycle, prestate, store, seed = _store(tmp_path, replacements=9, include_groups=True)
    sinks = [PairReducerSink(seed.plan, response_execution_mode='optimized') for _ in range(2)]
    if tile_rows is not None:
        native_settings = replace(native_settings, maximum_workspace_bytes=score_workspace_bytes(tile_rows, len(seed.plan.signatures)))
    for sink in sinks:
        sink.bind_context(_artifacts(lifecycle, prestate, store))
    for batch in store.iter_record_batches():
        sinks[0].consume(batch)
        with pair_native_execution(native_settings):
            sinks[1].consume(batch)
    for sink in sinks:
        sink.finish(stats=store.stats)
    left, right = [sink.result for sink in sinks]
    for spec in left.local_best:
        result = frame_tolerance_comparison(left.local_best[spec], right.local_best[spec])
        assert result['passed'], result
    for name in ('split_groups', 'merge_groups'):
        a, b = getattr(left, name), getattr(right, name)
        assert a.keys() == b.keys()
        for spec in a:
            assert a[spec].keys() == b[spec].keys()
            for key in a[spec]:
                assert frame_tolerance_comparison(a[spec][key], b[spec][key])['passed']
    assert left.burst_evidence.keys() == right.burst_evidence.keys()
    for spec in left.burst_evidence:
        assert frame_tolerance_comparison(pd.DataFrame(left.burst_evidence[spec]),
            pd.DataFrame(right.burst_evidence[spec]))['passed']
    assert right.telemetry_details['accepted_batch_count'] == store.stats.batch_count
    assert right.telemetry_details['accepted_pair_rows'] == store.stats.accepted_pair_count
    assert right.telemetry_details['native_pair_engine']['score_calls'] >= store.stats.batch_count


@pytest.mark.parametrize('own', [True, False])
@pytest.mark.parametrize('side', ['B', 'S'])
@pytest.mark.parametrize('power', [1., 2.])
@pytest.mark.parametrize('minimum_window_pairs', [0, 100_000])
def test_bbo_shared_variants_match_supports_and_complete_counts(native_settings, monkeypatch, own, side, power, minimum_window_pairs):
    import algobench.formal_bbo_matching as matching
    from test_formal_bbo_matching import _fixture, _pairs, PARAMS
    monkeypatch.setattr(matching, '_PRUNED_MIN_WINDOW_PAIRS', minimum_window_pairs)
    bid_changed = (side == 'B') == own
    artifacts = _fixture(side=side, old_price=99 if side == 'B' else 106,
        bid_after=101 if bid_changed else 100, ask_after=104 if bid_changed else 105)
    params = replace(PARAMS, p=power, lambda42=0., registered_logic=(
        'best_quote_response_own_bbo' if own else 'best_quote_response_opposite_bbo'))
    reference = [matching.BboResponseCollector(artifacts, params, support_only=True) for _ in range(2)]
    actual = [matching.BboResponseCollector(artifacts, params, support_only=True) for _ in range(2)]
    for value in (.9, np.nextafter(0., 1.), .5, 0.):
        batches = [_pairs(edge_score=[value], side=[side]), _pairs(edge_score=[value], side=[side],
            directed_price_change_ticks=[-1.], cancel_remaining_before=[100.], replacement_submit_qty=[50.])]
        matching.consume_zero_penalty_variants(reference, batches)
        with pair_native_execution(native_settings):
            matching.consume_zero_penalty_variants(actual, batches)
        for a, b in zip(reference, actual):
            result = frame_tolerance_comparison(pd.DataFrame(a.best.T), pd.DataFrame(b.best.T))
            assert result['passed'], result
            assert a.positive_count == b.positive_count


@pytest.mark.parametrize('own', [True, False])
def test_bbo_individual_collector_matches_python(native_settings, own):
    import algobench.formal_bbo_matching as matching
    from test_formal_bbo_matching import _fixture, _pairs, PARAMS
    artifacts = _fixture(bid_after=101 if own else 100, ask_after=104 if own else 105)
    params = replace(PARAMS, lambda42=0., registered_logic=(
        'best_quote_response_own_bbo' if own else 'best_quote_response_opposite_bbo'))
    reference = matching.BboResponseCollector(artifacts, params, support_only=True)
    actual = matching.BboResponseCollector(artifacts, params, support_only=True)
    reference.consume(_pairs())
    with pair_native_execution(native_settings):
        actual.consume(_pairs())
    assert frame_tolerance_comparison(pd.DataFrame(reference.best.T), pd.DataFrame(actual.best.T))['passed']
    assert reference.positive_count == actual.positive_count


@pytest.mark.parametrize('edge,event', [([-1], [0]), ([0], [-1]), ([100], [0]), ([0], [100])])
def test_bbo_native_checks_window_positions_before_dereferencing(native_settings, edge, event):
    import algobench.formal_bbo_matching as matching
    from algobench.formal_pair_native import reduce_bbo_support
    from test_formal_bbo_matching import _fixture, _pairs, PARAMS
    collector = matching.BboResponseCollector(_fixture(), replace(PARAMS, lambda42=0.), support_only=True)
    actions, amplitudes = collector.inputs.prepare_zero_penalty_actions(_pairs(), collector.params)
    with pair_native_execution(native_settings), pytest.raises(RuntimeError, match='outside their axes'):
        reduce_bbo_support((collector,), actions, edge, event, (amplitudes,))


def gate_inputs(quantity_fraction=.1, price_limit=None, projected=True, rows=None):
    from algobench.formal_pairing import _prepare_pair_tick_projection, _evaluate_candidate_gates_vectorized
    from algobench.formal_candidate_gates import CandidateGateConfig
    from algobench.formal_price_units import resolve_quote_tick_metadata
    n = 21
    orders = SimpleNamespace(submit_qty=np.resize([50., 100., 110., 200., 0., np.nan], n),
        side_code=np.resize(np.array([1, 2, 0], np.int8), n),
        ord_type_code=np.resize(np.array([1, 2, 3, 4, 0], np.int8), n),
        submit_price_tick=np.arange(100, 100+n, dtype=float)*100,
        pre_best_bid_tick=np.resize([9900., 0., 10000.], n),
        pre_best_ask_tick=np.resize([10500., 10200., np.nan], n),
        effective_price_tick_pre=np.resize([10000., 10200., 0.], n))
    cancels = SimpleNamespace(cancel_event_qty=np.array([100., 50., 0., np.nan]),
        remaining_before=np.array([100., 120., 100., 0.]))
    quote = resolve_quote_tick_metadata(date='2026-06-30', code='600000', exchange='XSHG')
    old_axis = np.flatnonzero(np.isin(orders.ord_type_code, (1, 2, 3)) & (orders.side_code != 0))
    old = np.repeat(old_axis, n) if rows is None else np.resize(old_axis, rows)
    projection = _prepare_pair_tick_projection(orders, np.empty(0), quote) if projected else None
    arguments = dict(cancel_index=np.arange(len(old))%4, old=old,
        replacement=np.tile(np.arange(n), len(old_axis)) if rows is None else np.arange(rows)%n,
        tick_projection=projection,
        config=CandidateGateConfig(quantity_gate_fraction=quantity_fraction, limit_price_gate_ticks=price_limit),
        quote_tick_metadata=quote)
    return orders, cancels, arguments


@pytest.mark.parametrize('quantity_fraction', [None, 0., .1, 1.])
@pytest.mark.parametrize('price_limit', [None, 0, 5])
@pytest.mark.parametrize('projected', [False, True])
def test_native_gates_preserve_all_fields_and_price_telemetry(native_settings, quantity_fraction, price_limit, projected):
    from dataclasses import fields
    from algobench.formal_pairing import _evaluate_candidate_gates_vectorized
    orders, cancels, arguments = gate_inputs(quantity_fraction, price_limit, projected)
    expected = _evaluate_candidate_gates_vectorized(orders, cancels, **arguments)
    with pair_native_execution(native_settings):
        actual = _evaluate_candidate_gates_vectorized(orders, cancels, **arguments)
    for field in fields(expected):
        a, b = getattr(expected, field.name), getattr(actual, field.name)
        if isinstance(a, np.ndarray):
            result = frame_tolerance_comparison(pd.DataFrame({field.name:a}), pd.DataFrame({field.name:b}))
            assert result['passed'], result
        else:
            assert a == b, field.name


@pytest.mark.parametrize('power', [1., .5, 2.])
@pytest.mark.parametrize('best_only', [False, True])
@pytest.mark.parametrize('minimum_weight', [0., .1, .5, 1.])
def test_f40_native_preserves_complete_graph_anchors_and_counts(native_settings, monkeypatch,
        power, best_only, minimum_weight):
    from test_f40_streaming_matching import graph_case
    from algobench import formal_structural_calibration as structural
    episodes, orders, parameters = graph_case(160)
    parameters = replace(parameters, p=power)
    monkeypatch.setattr(structural, '_F40_CANDIDATE_PAIR_BATCH', 97)
    expected, anchors = structural.build_f40_candidates(episodes, orders, parameters,
        minimum_weight=minimum_weight, best_only=best_only)
    with pair_native_execution(native_settings):
        actual, current_anchors = structural.build_f40_candidates(episodes, orders, parameters,
            minimum_weight=minimum_weight, best_only=best_only)
    result = frame_tolerance_comparison(expected, actual)
    assert result['passed'], result
    assert actual.attrs == expected.attrs
    for name in anchors:
        np.testing.assert_array_equal(current_anchors[name], anchors[name])


def test_f40_native_bounds_and_nonfinite_eligibility_match_linear_reference(native_settings):
    from algobench.formal_f40_candidates import native_candidate_blocks, linear_candidate_blocks
    from algobench.formal_structural_calibration import StructuralCalibrationParameters
    rng = np.random.default_rng(38371)
    n, m = 31, 997
    starts = rng.integers(0, m, n, dtype=np.int64)
    stops = starts+rng.integers(0, m-starts+1, n, dtype=np.int64)
    index = dict(sequence=np.arange(m, dtype=float), price=rng.uniform(90, 110, m),
        quantity=rng.uniform(0, 200, m), order_id=np.arange(m, dtype=float),
        timestamp_ns=np.arange(m, dtype=np.int64)*100001)
    for name in ('sequence', 'price', 'quantity', 'order_id'):
        index[name][:3] = [np.nan, np.inf, -np.inf]
    consumed = np.full(n, 100.)
    consumed[:5] = [np.nan, np.inf, -1., 0., np.nextafter(0., 1.)]
    arguments = (starts, stops, index, np.zeros(n, np.int64), np.full(n, 100.), consumed,
        np.zeros(n, np.int64), .1, StructuralCalibrationParameters(), (np.inf, np.inf, 0.))
    with np.errstate(all='ignore'):
        expected = list(linear_candidate_blocks(*arguments, max_pairs=997))
        with pair_native_execution(native_settings):
            actual = list(native_candidate_blocks(*arguments, max_pairs=997))
    for a, b in zip(expected, actual, strict=True):
        assert a[3] == b[3]
        assert frame_tolerance_comparison(pd.DataFrame(dict(episode=a[0], order=a[1], weight=a[2])),
            pd.DataFrame(dict(episode=b[0], order=b[1], weight=b[2])))['passed']
    with pair_native_execution(replace(native_settings, maximum_workspace_bytes=1)):
        with pytest.raises(MemoryError):
            list(native_candidate_blocks(*arguments, max_pairs=997))


@pytest.mark.parametrize('bounded', [False, True])
def test_f40_finite_batches_preserve_scalar_order_counts_and_score_bits(native_settings, bounded):
    rng = np.random.default_rng(344040)
    size = 239
    starts = np.array([9, 17, 3, 80], dtype=np.int64)
    stops = np.array([228, 98, 154, 111], dtype=np.int64)
    sequence = np.array([8, 75, 32, 76], dtype=np.int64)
    timestamps = np.arange(size, dtype=np.int64) * 1000019
    end_times = np.array([0, 350000, 800000, 1100000], dtype=np.int64)
    prices = rng.choice([878., 890., 900., 910., 917., 934., 1030.], size)
    quantities = rng.choice([1., np.nextafter(50., 0.), 50., 100., 200., np.nextafter(200., np.inf)], size)
    position = np.arange(size, dtype=np.float64)
    end_prices = np.array([900., 898., 915., 901.])
    consumed = np.array([100., 100.5, 200., 100.])
    parameters = np.array([100., 97., 2., 1.2 if bounded else np.inf, 2. if bounded else np.inf,
                           .5 if bounded else 0., .12, 85., .5, .4, -1.5])
    pointer = ctypes.c_void_p

    def column_pointers(*columns):
        return (pointer * len(columns))(*(column.ctypes.data for column in columns))

    integers = column_pointers(starts, stops, sequence, timestamps, end_times)
    floats = column_pointers(position, prices, quantities, position, end_prices, consumed)
    library = NativePairLibrary(native_settings.build_manifest).library
    finite = library.pair_f40_finite_linear_features
    finite.argtypes = [ctypes.c_int64] * 3 + [pointer] * 8
    finite.restype = ctypes.c_int
    count = int(np.sum(stops - starts)) - 11

    def scan(kernel, *options):
        results = [np.empty(count, dtype) for dtype in (np.int64, np.int64, np.float64, np.float64)]
        counts = np.zeros(2, dtype=np.int64)
        assert kernel(0, starts[0] + 3, count, integers, floats, parameters.ctypes.data, *options,
                      *(column.ctypes.data for column in (*results, counts))) == 0
        assert 0 < counts[0] <= counts[1] < count
        return counts, *(column[:counts[0]].view(np.uint64) for column in results)

    expected = scan(library.pair_f40_linear_features, 0)
    actual = scan(finite)
    for original, candidate in zip(expected, actual, strict=True):
        np.testing.assert_array_equal(candidate, original)


@pytest.mark.parametrize('maximize', [False, True])
@pytest.mark.parametrize('kind', ['continuous', 'ties', 'adjacent', 'subnormal'])
def test_native_sparse_matching_preserves_scipy_and_current_python_edges(native_settings, maximize, kind):
    from scipy import sparse
    from scipy.sparse.csgraph import min_weight_full_bipartite_matching
    from algobench.formal_sparse_assignment import rectangular_sparse_assignment
    rng = np.random.default_rng(10391)
    adjacent = [.1, np.nextafter(.1, 0.), np.nextafter(.1, 1.)]
    for nr in (1, 7, 18, 101):
        right = nr+37
        values = rng.uniform(.01, 1., (nr, right))
        if kind == 'ties':
            values = np.round(values*4)/4+.25
        elif kind == 'adjacent':
            values = rng.choice(adjacent, (nr, right))
        elif kind == 'subnormal':
            values = rng.choice([np.nextafter(0., 1.), *adjacent, 1.], (nr, right))
        rows, columns = np.nonzero(rng.random((nr, right)) < .6)
        graph = sparse.csr_matrix((np.r_[values[rows, columns], np.full(nr, np.nextafter(0., 1.))],
            (np.r_[rows, np.arange(nr)], np.r_[columns, right+np.arange(nr)])), shape=(nr, right+nr))
        original = graph.data.copy()
        expected = rectangular_sparse_assignment(graph, maximize=maximize)
        scipy_result = min_weight_full_bipartite_matching(graph, maximize=maximize)
        with pair_native_execution(native_settings):
            actual = rectangular_sparse_assignment(graph, maximize=maximize)
        for a, b, c in zip(expected, actual, scipy_result):
            np.testing.assert_array_equal(a, b)
            np.testing.assert_array_equal(a, c)
        np.testing.assert_array_equal(graph.data.view(np.uint64), original.view(np.uint64))


def test_native_sparse_matching_preserves_wide_frontier_ties(native_settings):
    from scipy import sparse
    from scipy.sparse.csgraph import min_weight_full_bipartite_matching
    from algobench.formal_sparse_assignment import rectangular_sparse_assignment

    chain, width = 8, 4200
    rows = np.r_[np.repeat(np.arange(chain), 2), chain - 1, np.full(width + 1, chain)]
    columns = np.r_[np.column_stack((np.arange(chain), np.arange(1, chain + 1))).ravel(),
                    32, 0, np.arange(32, width + 32)]
    costs = np.r_[np.tile([1., 2.], chain), 2., 1., np.full(width, 200.)]
    graph = sparse.csr_matrix((costs, (rows, columns)), shape=(chain + 1, width + 32))
    expected = min_weight_full_bipartite_matching(graph)
    with pair_native_execution(native_settings):
        actual = rectangular_sparse_assignment(graph)
    np.testing.assert_array_equal(actual[0], expected[0])
    np.testing.assert_array_equal(actual[1], expected[1])


def test_packed_sparse_matching_preserves_noncontiguous_rows_dummy_edges_and_ties(native_settings):
    import ctypes as ct

    library = NativePairLibrary(native_settings.build_manifest).library
    solve = library.pair_sparse_assignment_packed
    solve.argtypes = [ct.c_int64, ct.c_int64, ct.c_void_p, ct.c_void_p, ct.c_void_p, ct.c_double, ct.c_void_p]
    solve.restype = ct.c_int
    dtype = np.dtype([("weight", "<f8"), ("right", "<i4")], align=True)
    rng = np.random.default_rng(10391)
    penalty = .125
    for size, real_columns in ((21, 9), (41, 404), (35, 4300)):
        left = np.arange(0, size, 2, dtype=np.int32)
        offsets = [0]
        old_offsets = [0]
        records, columns, costs = [], [], []
        for row in range(size):
            candidates = np.flatnonzero(rng.random(real_columns) < .65)
            weights = rng.choice([np.nextafter(penalty, 1.), .25, .25, .75, 1.], len(candidates))
            records.extend(zip(weights, candidates))
            offsets.append(len(records))
            if row % 2 == 0:
                columns.extend(candidates)
                costs.extend(-(weights - penalty))
                columns.append(real_columns + row // 2)
                costs.append(-np.nextafter(0., 1.))
                old_offsets.append(len(columns))
        packed = np.asarray(records, dtype=dtype)
        offsets = np.asarray(offsets, dtype=np.int64)
        old_offsets = np.asarray(old_offsets, dtype=np.int64)
        columns = np.asarray(columns, dtype=np.int64)
        costs = np.asarray(costs, dtype=np.float64)
        expected, actual = np.empty(len(left), dtype=np.int64), np.empty(len(left), dtype=np.int64)
        assert library.pair_sparse_assignment(len(left), real_columns + len(left), len(columns),
            old_offsets.ctypes.data, columns.ctypes.data, costs.ctypes.data, expected.ctypes.data) == 0
        assert solve(len(left), real_columns, left.ctypes.data, offsets.ctypes.data, packed.ctypes.data,
            penalty, actual.ctypes.data) == 0
        np.testing.assert_array_equal(actual, expected)


def test_native_sparse_matching_infeasibility_and_memory_bound(native_settings):
    from scipy import sparse
    from algobench.formal_sparse_assignment import rectangular_sparse_assignment
    graph = sparse.csr_matrix([[1., 0., 0.], [2., 0., 0.]])
    with pair_native_execution(native_settings), pytest.raises(ValueError, match='no full matching'):
        rectangular_sparse_assignment(graph)
    with pair_native_execution(replace(native_settings, maximum_workspace_bytes=1)), pytest.raises(MemoryError):
        rectangular_sparse_assignment(graph)


@pytest.mark.parametrize('merge', [False, True])
@pytest.mark.parametrize('maximum', [2, 5, 8])
def test_native_bounded_group_state_preserves_order_duplicates_and_nan_keys(native_settings, merge, maximum):
    from algobench.formal_pair_reducers import _bounded_state_update, _bounded_state_update_impl
    from algobench.formal_pair_native import group_update
    rng = np.random.default_rng(559001)
    rows, groups = 5003, 17
    integers = [rng.integers(-1, groups, rows), rng.integers(0, 40, rows)+2**60,
        rng.integers(0, 8, rows), rng.integers(0, 4000, rows),
        rng.integers(0, 40, rows)+2**60, rng.integers(0, 8, rows)]
    floats = [rng.uniform(1, 100, rows) for _ in range(6)]
    floats[2][:20] = np.resize([np.nan, np.inf, -np.inf, 0., -0.], 20)
    floats[3][20:40] = np.nan
    states = [(np.zeros(groups, np.int8), np.zeros((groups, maximum, 6), np.int64),
        np.zeros((groups, maximum, 6))) for _ in range(2)]
    reference = _bounded_state_update if _bounded_state_update is not None else _bounded_state_update_impl
    for begin, end in ((0, 17), (17, 501), (501, rows)):
        args = [v[begin:end] for v in (*integers, *floats)]
        reference(*args, begin, *states[0], maximum, merge)
        with pair_native_execution(native_settings):
            group_update(*args, begin, *states[1], maximum, merge)
        for a, b in zip(*states):
            np.testing.assert_array_equal(a.view(np.uint8), b.view(np.uint8))


def test_native_burst_unions_preserve_merge_order_flags_and_log_sums(native_settings):
    from algobench.formal_pair_reducers import _burst_union_batch
    from algobench.formal_pair_native import burst_union
    rng = np.random.default_rng(31971)
    nodes, rows = 301, 4003
    left, right = rng.integers(0, nodes, (2, rows))
    time_values, price_values = rng.uniform(0, 1, (2, rows))
    time_values[:6] = [0., np.nan, -1., np.inf, np.nextafter(0., 1.), 1.]
    price_values[10:16] = time_values[:6]
    def state():
        return (np.arange(nodes, dtype=np.int64), np.arange(nodes, dtype=np.int64),
            np.zeros(nodes, np.int64), np.zeros(nodes), np.zeros(nodes, bool), np.zeros(nodes, bool),
            np.zeros(nodes, np.int64), np.zeros(nodes), np.zeros(nodes, bool), np.zeros(nodes, bool))
    expected, actual = state(), state()
    for start, stop in ((0, 13), (13, 103), (103, rows)):
        args = (left[start:stop], right[start:stop], time_values[start:stop], price_values[start:stop])
        _burst_union_batch(*expected, *args)
        with pair_native_execution(native_settings):
            burst_union(*actual, *args)
        for a, b in zip(expected, actual):
            if a.dtype.kind == 'f':
                assert frame_tolerance_comparison(pd.DataFrame({'sum':a}), pd.DataFrame({'sum':b}))['passed']
            else:
                np.testing.assert_array_equal(a, b)


def response_query_fixture(events=2053, index_dtype=np.int32):
    from collections import defaultdict
    from algobench.formal_response_engine import ResponseBatchEvaluator, ResponseKernelSignature, StrengthColumn
    rng = np.random.default_rng(47319)
    rules, size = 3, 64
    weights = rng.integers(0, 8, (2, rules, events)).astype(float)/8
    weights[:, 1, :] *= np.arange(events)%97 == 0
    weights[:, 2, :] = 0
    blocks = (events+size-1)//size
    levels = np.full((blocks.bit_length(), 2, rules, blocks), -1, index_dtype)
    # 独立窗口最大值确定各跨度的最晚同分位置，不依赖原生树构造。
    for power in range(len(levels)):
        for block in range(blocks-(1 << power)+1):
            start, stop = block*size, min((block+(1 << power))*size, events)
            part = weights[:, :, start:stop]
            levels[power, :, :, block] = stop-1-np.argmax(part[:, :, ::-1], axis=2)
    strengths = {str(r):StrengthColumn.from_values(weights[:, r, :].reshape(-1)) for r in range(rules)}
    kernel = ResponseKernelSignature(.347, 83., 1.)
    response = SimpleNamespace(event_count=events,
        shock_timestamps=(np.arange(events, dtype=np.int64)*1000).view('datetime64[ns]'),
        shock_sequences=np.arange(events, dtype=np.int64)*2+1,
        trigger_offsets=np.arange(events+1, dtype=np.int64),
        trigger_order_ids=np.arange(events, dtype=np.int64)%7+2**60,
        evidence_start_ts_ns=0, kernel_boundary_start_ts_ns=0, kernel_boundary_end_ts_ns=10**10,
        response_lookback_seconds=.001, strengths=strengths,
        block_index=SimpleNamespace(enabled=True, block_size=size, rule_columns=tuple(str(r) for r in range(rules))))
    evaluator = object.__new__(ResponseBatchEvaluator)
    evaluator.context, evaluator.execution_mode = SimpleNamespace(response=response), 'optimized'
    evaluator.compute_groups = (SimpleNamespace(kernel_signature=kernel,
        rule_specs=tuple(SimpleNamespace(strength_column=str(r)) for r in range(rules))),)
    evaluator._index_rule_positions = {str(r):r for r in range(rules)}
    evaluator._time_weighted_event_values = {kernel:weights}
    evaluator._time_weighted_block_sparse_argmax = {kernel:levels}
    evaluator._native_response_indices = {}
    evaluator._telemetry = defaultdict(int)
    return evaluator, kernel


@pytest.mark.parametrize('index_dtype', [np.int32, np.int64])
@pytest.mark.parametrize('cache_budget', [0, 224, 65536])
def test_native_response_query_matches_current_rmq_exclusions_and_exact_time(native_settings, index_dtype, cache_budget):
    from concurrent.futures import ThreadPoolExecutor
    from algobench.formal_pair_native import NativeResponseIndex
    evaluator, kernel = response_query_fixture(index_dtype=index_dtype)
    rng = np.random.default_rng(79413)
    count = 3017
    actions = rng.integers(0, 70, count, dtype=np.int64)
    query = dict(action_sequences=actions*60, action_timestamps_ns=actions*30000,
        sides=np.where(actions%2, 'B', 'S'), cancel_ids=rng.integers(0, 10, count, dtype=np.int64)+2**60,
        replacement_ids=rng.integers(0, 10, count, dtype=np.int64)+2**60,
        group_positions=(0,), edge_mask=np.arange(count)%11 != 0)
    expected_left, expected_right, expected = evaluator._time_weighted_batch_lookup(**query)
    response = evaluator.context.response
    with pair_native_execution(native_settings):
        index = NativeResponseIndex(response, kernel, evaluator._time_weighted_event_values[kernel],
            evaluator._time_weighted_block_sparse_argmax[kernel], cache_budget=cache_budget)
        assert index.retained_bytes() <= cache_budget+3*40+512
        side = np.where(query['sides'] == 'B', 0, 1).astype(np.int8)
        def run():
            return index.query(query['action_timestamps_ns'], query['action_sequences'], side,
                query['cancel_ids'], query['replacement_ids'], (0, 1, 2), query['edge_mask'])
        first = run()
        with ThreadPoolExecutor(max_workers=4) as executor:
            results = [submit_pair_task(executor, run) for _ in range(4)]
            results = [future.result() for future in results]
        actual_left, actual_right, actual = evaluator._time_weighted_batch_lookup(**query)
        for native_result in [first, *results]:
            np.testing.assert_array_equal(native_result[0], expected_left)
            np.testing.assert_array_equal(native_result[1], expected_right)
            for rule in (0, 1, 2):
                for target, offset in zip(expected[(kernel, rule)], (2, 3, 4)):
                    value = native_result[offset][rule]
                    if target.dtype.kind == 'f':
                        comparison = frame_tolerance_comparison(pd.DataFrame({'v':target}), pd.DataFrame({'v':value}))
                        assert comparison['passed'], comparison
                    else:
                        np.testing.assert_array_equal(target, value)
            for a, b in zip(first[:5], native_result[:5]):
                np.testing.assert_array_equal(a.view(np.uint8), b.view(np.uint8))
        np.testing.assert_array_equal(actual_left, expected_left)
        np.testing.assert_array_equal(actual_right, expected_right)
        for key in expected:
            for a, b in zip(expected[key], actual[key]):
                np.testing.assert_array_equal(a.view(np.uint8), b.view(np.uint8))
        assert first[-1][2] > 0
        if cache_budget >= 65536:
            assert results[-1][-1][0] > 0
        index.close()
        assert index.retained_bytes() == 0
        with pytest.raises(RuntimeError, match='closed'):
            run()


@pytest.mark.parametrize('power', [.5, 1., 2.])
@pytest.mark.parametrize('underflow', [False, True])
def test_native_generic_response_index_preserves_nanoseconds_powers_exclusions_and_zero_ties(native_settings, power, underflow):
    from algobench.formal_pair_native import NativeResponseIndex
    from algobench.formal_response_engine import _response_time_kernel_hybrid_exact
    evaluator, kernel = response_query_fixture(events=131)
    kernel = replace(kernel, p=power, theta_wall_seconds=1e-8 if underflow else .00017,
        theta_events=.1 if underflow else 19.)
    response = evaluator.context.response
    response.shock_timestamps = (response.shock_timestamps.view(np.int64)+251).view('datetime64[ns]')
    count = 97
    actions = np.arange(count, dtype=np.int64)*1777+999
    sequences = np.arange(count, dtype=np.int64)*3+11
    sides = (np.arange(count)%2).astype(np.int8)
    old, new = np.arange(count, dtype=np.int64)%13+2**60, np.arange(count, dtype=np.int64)%17+2**60
    expected_i, expected_f = np.full((3, count), -1, np.int64), np.zeros((3, count))
    for row in range(count):
        for rule in range(3):
            best = -np.inf
            for event in range(response.event_count):
                ts, seq = int(response.shock_timestamps[event].view(np.int64)), int(response.shock_sequences[event])
                strength = response.strengths[str(rule)].value(int(sides[row])*response.event_count+event)
                trigger = int(response.trigger_order_ids[event])
                if ts < max(int(actions[row])-1000000, 0) or ts > actions[row] or seq >= sequences[row]:
                    continue
                if strength <= 0 or trigger in (old[row], new[row]):
                    continue
                value = strength*_response_time_kernel_hybrid_exact(shock_ts_ns=ts, action_ts_ns=int(actions[row]),
                    shock_seq=seq, action_seq=int(sequences[row]), theta_wall_seconds=kernel.theta_wall_seconds,
                    theta_events=kernel.theta_events, p=kernel.p, boundary_start_ts_ns=0, boundary_end_ts_ns=10**10)
                if value > best or (value == best and seq > response.shock_sequences[expected_i[rule, row]]):
                    best = value
                    expected_i[rule, row], expected_f[rule, row] = event, value
    with pair_native_execution(native_settings):
        index = NativeResponseIndex(response, kernel, None, None, cache_budget=65536)
        first = index.query(actions, sequences, sides, old, new, (0, 1, 2))
        second = index.query(actions, sequences, sides, old, new, (0, 1, 2))
        index.close()
    np.testing.assert_array_equal(first[4], expected_i)
    comparison = frame_tolerance_comparison(pd.DataFrame(expected_f.T), pd.DataFrame(first[2].T))
    assert comparison['passed'], comparison
    for a, b in zip(first[:5], second[:5]):
        np.testing.assert_array_equal(a.view(np.uint8), b.view(np.uint8))


def test_native_response_query_memory_and_invalid_axes_are_rejected(native_settings):
    from algobench.formal_pair_native import NativeResponseIndex
    evaluator, kernel = response_query_fixture()
    response = evaluator.context.response
    args = (response, kernel, evaluator._time_weighted_event_values[kernel],
        evaluator._time_weighted_block_sparse_argmax[kernel])
    with pair_native_execution(native_settings):
        index = NativeResponseIndex(*args, cache_budget=0)
        with pytest.raises(ValueError, match='side'):
            index.query([1000], [5], [-1], [9], [10], [0])
        with pytest.raises(RuntimeError, match='rule'):
            index.query([1000], [5], [0], [9], [10], [99])
    with pair_native_execution(replace(native_settings, maximum_workspace_bytes=1)):
        with pytest.raises(MemoryError):
            index.query([1000], [5], [0], [9], [10], [0])
        with pytest.raises(MemoryError):
            NativeResponseIndex(*args, cache_budget=1)


@pytest.mark.parametrize('rules', [1, 2])
def test_native_response_rule_selection_preserves_nan_zero_and_full_integer_ties(native_settings, rules):
    from algobench.formal_response_engine import _response_group_scores_impl, _response_group_scores
    rng = np.random.default_rng(71391)
    count = 4093
    raw = rng.choice([0., -0., .25, .5, 1., np.inf, np.nan], (2, count))
    consistency = rng.choice([0., -0., .5, 1., -1., np.nan], (2, count))
    sequences = rng.integers(0, 7, (2, count), dtype=np.int64)+2**60
    winners = rng.integers(-1, 11, (2, count), dtype=np.int64)
    args = (raw[0], sequences[0], winners[0], consistency[0], 3,
        raw[1], sequences[1], winners[1], consistency[1], 7, rules, 9)
    with np.errstate(invalid='ignore'):
        expected = _response_group_scores_impl(*args)
        with pair_native_execution(native_settings):
            actual = _response_group_scores(*args)
    for a, b in zip(expected, actual):
        result = frame_tolerance_comparison(pd.DataFrame({'v':a}), pd.DataFrame({'v':b}))
        assert result['passed'], result
        if a.dtype.kind != 'f':
            np.testing.assert_array_equal(a, b)


def prepare_bbo_graph_fixture(method, rows=3017, block_size=17, *, graph_factory=None):
    from algobench.formal_bbo_matching import BboEdgeAccumulator
    from algobench.formal_bbo_interval import BboIntervalAccumulator, side_interval_geometry
    rng = np.random.default_rng(3135)
    count, event_count, amplitude_count = 103, 257, 4096
    ids = np.r_[np.arange(128, dtype=np.int64)+2**60, np.iinfo(np.int64).min, np.iinfo(np.int64).max]
    starts = rng.integers(0, 128, len(ids), dtype=np.int64)
    stops = starts+rng.integers(1, 129, len(ids), dtype=np.int64)
    sides = rng.integers(0, 2, event_count, dtype=np.int8)
    if method == 'side_interval':
        order_sides = (np.arange(len(ids)) % 3 - 1).astype(np.int8)
        geometry = side_interval_geometry(starts, stops, sides, order_sides)
        accumulator = BboIntervalAccumulator(ids, starts, stops, sides, order_sides=order_sides, geometry=geometry)
    elif method == 'interval':
        accumulator = BboIntervalAccumulator(ids, starts, stops, sides)
    else:
        accumulator = (graph_factory or BboEdgeAccumulator)()
    windows = (rows+31)//32
    lower = rng.integers(0, amplitude_count-32, windows, dtype=np.int64)
    upper = lower+32
    upper[-1] = lower[-1]+rows-32*(windows-1)
    events = rng.integers(0, event_count, windows, dtype=np.int64)
    kernels = rng.choice([.1, .5, 1.], windows)
    values = rng.choice([.1, .5, 1., np.nextafter(.5, 1.)], amplitude_count)
    sources = rng.integers(0, count, amplitude_count, dtype=np.int64)
    prepared = dict(positions=rng.permutation(count), buy=rng.integers(0, 2, count).astype(bool),
        new_id=rng.choice(ids, count), old_id=rng.integers(0, 17, count, dtype=np.int64))
    for name in ('action_ts', 'action_seq', 'new_ts', 'new_seq'):
        prepared[name] = rng.integers(0, 31, count, dtype=np.int64)
    function = accumulator.append_event_ranges if method == 'event' else accumulator.append_ranges
    def consume():
        for _ in range(2):
            function(lower, upper, events, kernels, values, sources, prepared, block_size=block_size)
    return accumulator, np.arange(event_count)*7, np.arange(event_count)*11, consume


def bbo_graph_fixture(method, rows=3017, block_size=17):
    accumulator, ts, seq, consume = prepare_bbo_graph_fixture(method, rows, block_size)
    consume()
    return accumulator, ts, seq


def test_native_bbo_component_csr_preserves_sparse_objective_and_matching(native_settings):
    from algobench.formal_f40_streaming import _solve_component
    from algobench.formal_pair_native_batch import bbo_component_csr, bbo_connected_components
    from algobench.formal_structural_calibration import _solve_matching_codes

    rng = np.random.default_rng(471)
    rows, columns = np.indices((282, 612), dtype=np.int64)
    local = (rows < 277) & (columns < 609) & (rows % 3 == columns % 3) & (np.abs(rows * 2 - columns) < 30)
    small = (rows >= 277) & (columns >= 609)
    rows, columns = rows[local | small], columns[local | small]
    permutation = rng.permutation(len(rows))
    rows, columns = rows[permutation], columns[permutation]
    weights = rng.integers(1, 31, len(rows)).astype(float) / 32
    canonical_graphs = []

    def reference_solver(graph):
        canonical_graphs.append(graph.copy())
        return _solve_component(graph, 0.0, False)

    def candidate_solver(graph):
        reference = canonical_graphs.pop(0)
        assert graph.has_sorted_indices and graph.shape == reference.shape
        np.testing.assert_array_equal(graph.indptr, reference.indptr)
        np.testing.assert_array_equal(graph.indices, reference.indices)
        np.testing.assert_array_equal(graph.data.view(np.uint64), reference.data.view(np.uint64))
        return _solve_component(graph, 0.0, False)

    with pair_native_execution(native_settings):
        options = dict(left_count=282, right_count=612, component_finder=bbo_connected_components)
        expected = _solve_matching_codes(rows, columns, weights, **options, sparse_solver=reference_solver)
        assert canonical_graphs
        actual = _solve_matching_codes(rows, columns, weights, **options,
            sparse_solver=candidate_solver, unique_csr_builder=bbo_component_csr)
    assert not canonical_graphs
    for a, b in zip(expected, actual, strict=True):
        np.testing.assert_array_equal(a, b)


@pytest.mark.parametrize('block_size', [19, 47, 250000])
def test_native_bbo_interval_tiles_preserve_winners_and_sources(native_settings, block_size):
    from algobench.formal_bbo_interval import BboIntervalAccumulator, side_interval_geometry
    from algobench.formal_bbo_matching import BboEdgeAccumulator
    from algobench.formal_bbo_side_execution import compare_complete_graphs
    from types import SimpleNamespace

    events = np.arange(2, 20, dtype=np.int64)
    orders = np.array([42, 43, 44, 45], dtype=np.int64)
    order_sides = np.zeros(len(orders), dtype=np.int8)
    event_sides = np.zeros(20, dtype=np.int8)
    starts = np.array([2, 2, 4, 1], dtype=np.int64)
    stops = np.array([20, 20, 20, 19], dtype=np.int64)
    geometry = side_interval_geometry(starts, stops, event_sides, order_sides)
    candidate = BboIntervalAccumulator(orders, starts, stops, event_sides, order_sides=order_sides,
        geometry=geometry, prune_incumbents=True)
    reference = BboEdgeAccumulator()
    sources = np.arange(len(orders), dtype=np.int64)
    prepared = dict(positions=sources, buy=np.ones(len(orders), bool), old_id=sources, new_id=orders,
        action_ts=sources, action_seq=sources, new_ts=sources, new_seq=sources)

    def run(graph):
        stops = np.full(len(events), len(sources), dtype=np.int64)
        graph.append_event_ranges(np.zeros(len(events), np.int64), stops, events,
            np.ones(len(events)), np.ones(len(sources)), sources, prepared, block_size=block_size)
        graph.append_event_ranges(np.arange(len(events), dtype=np.int64) % 2, stops, events,
            np.ones(len(events)), np.array([.25, 1., 2., .125]), sources, prepared, block_size=block_size)
        # A non-finite winner invalidates the cached finite lower bound for its tile.
        graph.append(np.array([5]), np.array([0]), orders[:1], np.array([np.nan]),
            np.array([11]), np.array([11]), sources[:1], sources[:1], sources[:1])
        graph.append_event_ranges(np.zeros(len(events), np.int64), stops, events,
            np.ones(len(events)), np.array([.5, .25, .25, .5]), sources, prepared, block_size=block_size)

    run(reference)
    with pair_native_execution(native_settings):
        run(candidate)

    assert candidate.pruned_products > 0 and candidate.grouped_tile_windows > 0
    collector = lambda graph: SimpleNamespace(_accumulator=graph, positive_count=graph.source_count,
        rejected_count=0, best=np.zeros(2))
    assert compare_complete_graphs(collector(candidate), collector(reference))['passed']


@pytest.mark.parametrize('method', ['ranges', 'event', 'interval', 'side_interval'])
@pytest.mark.parametrize('block_size', [1, 17, 250000])
def test_native_bbo_complete_graph_preserves_candidates_sources_and_growth(native_settings, method, block_size):
    expected, ts, seq = bbo_graph_fixture(method, block_size=block_size)
    with pair_native_execution(native_settings):
        actual, _, _ = bbo_graph_fixture(method, block_size=block_size)
        actual_frame = actual.frame(ts, seq)
        if method in ('ranges', 'event'):
            # 原生 rehash 与当前整数混合规则共用相同桶布局。
            np.testing.assert_array_equal(actual.slots, expected.slots)
        else:
            assert actual.direct_candidates == expected.direct_candidates
            assert actual.fallback_candidates == expected.fallback_candidates
            assert actual.fallback_reasons == expected.fallback_reasons
        a, b = ((actual._complete_graph(), expected._complete_graph())
            if method in ('interval', 'side_interval') else (actual, expected))
        np.testing.assert_array_equal(a.data[:, :a.count], b.data[:, :b.count])
        np.testing.assert_array_equal(a.scores[:a.count].view(np.uint64), b.scores[:b.count].view(np.uint64))
        pd.testing.assert_frame_equal(expected.frame(ts, seq), actual_frame, check_exact=True)
        expected_match = expected.match(ts, seq, .001)
        actual_match = actual.match(ts, seq, .001)
    assert expected.source_count == actual.source_count == 6034
    result = frame_tolerance_comparison(expected_match, actual_match)
    assert result['passed'], result


@pytest.mark.parametrize('own', [False, True])
def test_native_indexed_and_interval_bbo_batches_keep_complete_graph(native_settings, monkeypatch, own):
    from test_formal_bbo_interval import test_indexed_and_interval_batches_share_exact_graph_winners_and_source_counts
    with pair_native_execution(native_settings):
        test_indexed_and_interval_batches_share_exact_graph_winners_and_source_counts(own, monkeypatch)


@pytest.mark.parametrize('method', ['append_ranges', 'append_event_ranges'])
@pytest.mark.parametrize('block_size', [1, 5, 32])
def test_native_bbo_covered_ranges_preserve_original_winner_positions(native_settings, method, block_size):
    from algobench.formal_bbo_matching import BboEdgeAccumulator

    lower = np.array([6, 0, 2, 3], np.int64)
    upper = np.array([8, 3, 3, 6], np.int64)
    events = np.array([2, 0, 0, 1], np.int64)
    kernels = np.ones(4)
    values = np.array([.75, .5, .75, .5, .75, .2, .3, .4])
    sources = np.array([0, 0, 0, 1, 1, 1, 2, 2], np.int64)
    ids = np.arange(3, dtype=np.int64)
    order_fields = ('positions', 'new_id', 'old_id', 'action_ts', 'action_seq', 'new_ts', 'new_seq')
    prepared = dict.fromkeys(order_fields, ids)
    prepared['buy'] = np.array([True, False, True])
    live = np.array([True, False, False, False, True, False, True, True])
    ranks = np.r_[0, live.cumsum()]
    skipped = [0]
    args = (lower, upper, events, kernels, values, sources, prepared)
    reference, tested = BboEdgeAccumulator(), BboEdgeAccumulator()
    with pair_native_execution(native_settings):
        for _ in range(2):
            getattr(reference, method)(*args, block_size=block_size)
            getattr(tested, method)(*args, block_size=block_size,
                graph_coverage=(ranks, np.flatnonzero(live), skipped))
    assert reference.source_count == tested.source_count == 18
    assert reference.count == tested.count == 3 and skipped[0] == 10
    np.testing.assert_array_equal(reference.data[:, :reference.count], tested.data[:, :tested.count])
    np.testing.assert_array_equal(reference.scores[:reference.count].view(np.uint64),
                                  tested.scores[:tested.count].view(np.uint64))


@pytest.mark.parametrize('method', ['ranges', 'event'])
@pytest.mark.parametrize('packed', [False, True])
def test_compact_native_bbo_slots_preserve_rows_and_source_order(native_settings, method, packed):
    from algobench.formal_bbo_side_execution import NativeBboEdgeAccumulator, _same_graph_rows

    reference, ts, seq = bbo_graph_fixture(method)
    compact, _, _, consume = prepare_bbo_graph_fixture(method,
        graph_factory=lambda: NativeBboEdgeAccumulator(native_settings.build_manifest, packed_slots=packed))
    consume()
    dtype = np.uint32 if compact.packed_slot_indices else np.int32
    assert compact.slots.dtype == dtype
    assert compact.slots.nbytes * 2 == reference.slots.nbytes
    assert compact.count == reference.count and compact.source_count == reference.source_count
    decoded = compact.slots
    if compact.packed_slot_indices:
        decoded = np.where(decoded == np.iinfo(np.uint32).max, -1,
            (decoded & (len(decoded)-1)).astype(np.int64))
        assert np.any((compact.slots != np.iinfo(np.uint32).max) & (compact.slots >= len(decoded)))
    np.testing.assert_array_equal(decoded, reference.slots)
    assert _same_graph_rows(reference.data, reference.scores.view(np.uint64), reference.count,
        compact.data, compact.scores.view(np.uint64), compact.slots, compact.packed_slot_indices)
    np.testing.assert_array_equal(compact.data[:, :compact.count], reference.data[:, :reference.count])
    np.testing.assert_array_equal(compact.scores[:compact.count].view(np.uint64),
        reference.scores[:reference.count].view(np.uint64))
    pd.testing.assert_frame_equal(compact.match(ts, seq, .001), reference.match(ts, seq, .001), check_exact=True)
    assert compact._slot_dtype(2**31) == dtype
    assert compact._slot_dtype(2**31 + 1) == np.int64


def native_stock_fixture(code='000001', scrambled=False, count=173, two_cancels=False):
    from test_formal_pairing import _order, _cancel, _trade, _ts
    from algobench.formal_pairing import (_prepare_order_columns, _flatten_cancel_columns,
        _build_child_event_csr, _prepare_pair_tick_projection)
    from algobench.formal_price_units import resolve_quote_tick_metadata
    rng = np.random.default_rng(501391)
    base = _ts('09:30:00').value
    times = np.arange(count, dtype=np.int64)*10000
    if scrambled:
        times = times[rng.permutation(count)]
    rows = []
    for i in range(count):
        row = _order(i+2**60, i*3+1, '09:30:00', qty=100, price=100)
        row.update(code=code, submit_ts=pd.Timestamp(base+times[i]),
            side='B' if i%2 else 'S', ord_type=('L','L','M','U','V')[i%5],
            submit_price_tick=(100+i%9)*100., pre_best_bid_tick=9900., pre_best_ask_tick=10500.,
            effective_price_tick_pre=(100+i%9)*100.)
        if i%7 == 0:
            if row['ord_type'] == 'V':
                row['ord_type'] = 'L'
            event = _cancel(i*3+20, '09:30:00', 100, 25)
            event['ts'] = pd.Timestamp(base+times[i]+500000+(i%3))
            row['cancel_events'] = [event]
            if two_cancels:
                second = _cancel(i*3+23,'09:30:00',75,25)
                second['ts'] = pd.Timestamp(base+times[i]+600000+(i%3))
                row['cancel_events'].append(second)
        if i%11 == 0:
            event = _trade(i*3+4, '09:30:00', 25)
            event['ts'] = pd.Timestamp(base+times[i]+1000)
            row['trade_events'] = [event]
        if i%19 == 1:
            row['submit_qty'] = 0.
        if i%23 == 1:
            row['pre_best_ask_tick'] = np.nan
        rows.append(row)
    orders = _prepare_order_columns(pd.DataFrame(rows))
    cancels = _flatten_cancel_columns(orders)
    csr = _build_child_event_csr(orders)
    quote = resolve_quote_tick_metadata(date=orders.date, code=orders.code)
    spread = np.full(len(cancels), 200.)
    projection = _prepare_pair_tick_projection(orders, spread, quote)
    return orders, cancels, csr, quote, spread, projection


def reference_stock_candidates(fixture, config, order_segments, cancel_segments, full_audit, bound=97):
    from algobench.formal_pairing import (PairCandidateBatchConfig, PairCandidateBatchView,
        _iter_candidate_pair_windows, _candidate_record_batch)
    from algobench.formal_pair_native_stock import VALUE_NAMES, COUNT_NAMES
    orders, cancels, csr, quote, spread, projection = fixture
    expected_i, expected_f, audits, gate_counts = [], [], [], []
    wall = round(config.pair_horizon_seconds*1_000_000_000)
    for cancel, new in _iter_candidate_pair_windows(orders, cancels, wall_limit_ns=wall,
            event_limit=config.event_horizon, batch_config=PairCandidateBatchConfig(max_pairs_per_batch=bound),
            cancel_segments=cancel_segments, order_segments=order_segments,
            quantity_gate_fraction=config.quantity_gate_fraction, audit_sink=audits.append,
            full_enumeration_audit=full_audit):
        result = _candidate_record_batch(orders, cancels, csr, cancel_positions=cancel,
            replacement_positions=new, cancel_segments=cancel_segments, order_segments=order_segments,
            cancel_spreads=spread, wall_limit_ns=wall, event_limit=config.event_horizon,
            candidate_gate_config=config, quote_tick_metadata=quote, indices_prefiltered=True,
            encode_arrow=False, tick_projection=projection)
        gate_counts.append(result)
        if result.view_arrays is not None:
            view = PairCandidateBatchView.from_arrays(result.view_arrays, metadata={})
            expected_i.append((result.accepted_cancel_positions, result.accepted_replacement_positions))
            expected_f.append(np.vstack([view.array(name) for name in VALUE_NAMES]))
    integer = np.concatenate(expected_i, axis=1) if expected_i else np.empty((2, 0), np.int64)
    floating = np.concatenate(expected_f, axis=1) if expected_f else np.empty((len(VALUE_NAMES), 0))
    counts = np.zeros(len(COUNT_NAMES), np.int64)
    for i, name in enumerate(COUNT_NAMES[:4]):
        counts[i] = sum(getattr(a, name) for a in audits)
    for i, name in enumerate(COUNT_NAMES[4:13], start=4):
        counts[i] = sum(getattr(a, name) for a in gate_counts)
        if name in ('quantity_unobservable_rejected_count', 'quantity_distance_rejected_count'):
            counts[i] += sum(getattr(a, name) for a in audits)
    counts[13] = integer.shape[1]
    return integer, floating, counts


@pytest.mark.parametrize('code', ['000001', '600584'])
@pytest.mark.parametrize('scrambled', [False, True])
@pytest.mark.parametrize('event_limit', [None, 25])
@pytest.mark.parametrize('full_audit', [False, True])
@pytest.mark.parametrize('quantity_gate,price_gate', [(None, None), (.1, 0), (1., 5)])
def test_native_stock_cursor_fuses_complete_gates_overlap_and_derived_columns(native_settings,
        code, scrambled, event_limit, full_audit, quantity_gate, price_gate):
    from algobench.formal_pairing import CandidateGateConfig
    from algobench.formal_pair_native_stock import NativeCandidateCursor, VALUE_NAMES, COUNT_NAMES
    orders, cancels, csr, quote, spread, projection = native_stock_fixture(code, scrambled)
    config = CandidateGateConfig(pair_horizon_seconds=.003, event_horizon=event_limit,
        quantity_gate_fraction=quantity_gate, limit_price_gate_ticks=price_gate)
    order_segments = np.arange(len(orders), dtype=np.int64)%3
    cancel_segments = np.arange(len(cancels), dtype=np.int64)%3
    order_segments[::37] = -1
    cancel_segments[::11] = -1
    expected_i, expected_f, expected_counts = reference_stock_candidates(
        (orders, cancels, csr, quote, spread, projection), config, order_segments, cancel_segments, full_audit)
    first = None
    for bound in (7, 127, 10000):
        with pair_native_execution(native_settings):
            cursor = NativeCandidateCursor(orders, cancels, csr, order_segments=order_segments,
                cancel_segments=cancel_segments, cancel_spreads=spread, tick_projection=projection,
                config=config, full_enumeration_audit=full_audit)
            integer, floating = [], []
            counts = np.zeros(len(COUNT_NAMES), np.int64)
            while not cursor.finished:
                chunk = cursor.next(bound)
                counts += chunk.counts
                integer.append((chunk.cancel_positions, chunk.replacement_positions))
                floating.append(chunk.values)
            cursor.close()
        actual_i = np.concatenate(integer, axis=1) if integer else np.empty((2, 0), np.int64)
        actual_f = np.concatenate(floating, axis=1) if floating else np.empty((len(VALUE_NAMES), 0))
        np.testing.assert_array_equal(expected_i, actual_i)
        comparison = frame_tolerance_comparison(pd.DataFrame(expected_f.T, columns=VALUE_NAMES),
            pd.DataFrame(actual_f.T, columns=VALUE_NAMES))
        assert comparison['passed'], comparison
        if full_audit:
            np.testing.assert_array_equal(counts[:4], expected_counts[:4])
        np.testing.assert_array_equal(counts[4:14], expected_counts[4:14])
        if first is not None:
            np.testing.assert_array_equal(first[0], actual_i)
            np.testing.assert_array_equal(first[1].view(np.uint8), actual_f.view(np.uint8))
            np.testing.assert_array_equal(first[2][:-1], counts[:-1])
        first = actual_i, actual_f, counts


@pytest.mark.parametrize('code', ['000001', '600584'])
def test_native_ordered_candidate_prefix_preserves_audit_and_resumption(native_settings, code):
    from algobench.formal_pairing import CandidateGateConfig
    from algobench.formal_pair_native_stock import NativeCandidateCursor

    fixture = native_stock_fixture(code, count=250)
    orders, cancels, csr, _, spread, projection = fixture
    order_segments = np.zeros(len(orders), np.int64)
    cancel_segments = np.zeros(len(cancels), np.int64)
    config = CandidateGateConfig(pair_horizon_seconds=3.)
    expected, _, expected_counts = reference_stock_candidates(fixture, config, order_segments, cancel_segments, True)
    previous = None
    for bound in (17, 16_384):
        with pair_native_execution(native_settings):
            cursor = NativeCandidateCursor(orders, cancels, csr, order_segments=order_segments,
                cancel_segments=cancel_segments, cancel_spreads=spread, tick_projection=projection,
                config=config)
            chunks = []
            while not cursor.finished:
                chunks.append(cursor.next(bound))
            assert cursor.identity_prefix_skips > 0
            cursor.close()
        indices = np.concatenate([(chunk.cancel_positions, chunk.replacement_positions) for chunk in chunks], axis=1)
        value_bits = np.concatenate([chunk.values for chunk in chunks], axis=1).view(np.uint64)
        np.testing.assert_array_equal(indices, expected)
        np.testing.assert_array_equal(np.sum([chunk.counts for chunk in chunks], axis=0)[:-1], expected_counts[:-1])
        if previous is not None:
            np.testing.assert_array_equal(value_bits, previous)
        previous = value_bits


def local_stock_signatures():
    return (signature(), replace(signature(), p=.5, quantity_component='cancelled'),
        replace(signature(), p=2., sequence='seq_cancel_first'),
        replace(signature(), sequence='seq_replace_first'), replace(signature(), include_price=False),
        replace(signature(), quantity_component='residual'), replace(signature(), display_only=True),
        replace(signature(), w_t=0., w_q=.5, w_p=2.))


def test_native_selected_pairs_reuse_complete_candidate_visitor(native_settings):
    from algobench.formal_pairing import CandidateGateConfig
    from algobench.formal_pair_native_stock import NativeCandidateCursor
    fixture = native_stock_fixture(count=173)
    orders,cancels,csr,_,spread,projection = fixture
    os,cs = np.zeros(len(orders),np.int64),np.zeros(len(cancels),np.int64)
    config = CandidateGateConfig(pair_horizon_seconds=.003)
    indices,values,_ = reference_stock_candidates(fixture,config,os,cs,True)
    selected = np.arange(0,indices.shape[1],7)
    with pair_native_execution(native_settings):
        arguments = dict(order_segments=os,cancel_segments=cs,cancel_spreads=spread,
            tick_projection=projection,config=config)
        cursor = NativeCandidateCursor(orders,cancels,csr,selected_pairs=indices[:,selected][:,::-1],**arguments)
        chunks = []
        while not cursor.finished: chunks.append(cursor.next(97))
        cursor.close()
        np.testing.assert_array_equal(indices[:,selected],np.concatenate([
            np.array([chunk.cancel_positions,chunk.replacement_positions]) for chunk in chunks],axis=1))
        assert frame_tolerance_comparison(pd.DataFrame(values[:,selected].T),
            pd.DataFrame(np.concatenate([chunk.values for chunk in chunks],axis=1).T))['passed']
        with pytest.raises(ValueError,match='duplicate'):
            NativeCandidateCursor(orders,cancels,csr,selected_pairs=np.repeat(indices[:,:1],2,axis=1),**arguments)


def test_bbo_boundary_evidence_cross_checks_both_matching_objectives():
    from benchmark_pair_native_boundaries import bbo_boundaries
    data = np.zeros((9,4),np.int64)
    data[0],data[2] = [0,0,1,1],[10,11,10,11]
    def graph(scores,positions):
        matches = pd.DataFrame([dict(event_id=int(data[0,i]),side='B',replacement_order_id=int(data[2,i]),
            action_ts=0,action_seq=0,cancel_order_id=1,replacement_submit_ts=0,
            replacement_submit_seq=0,edge_score=scores[i]) for i in positions])
        return dict(data=data,scores=np.array(scores),penalty=0.,matches=matches)
    a = dict(bbo_graphs=[graph([.5,.5,.5,.5],[0,3])])
    b = dict(bbo_graphs=[graph([.5,.5,.5,.5],[1,2])])
    result = bbo_boundaries(a,b)
    assert result['review_required'] and result['all_objective_margins_near_ties']
    assert len(result['boundary_flips'][0]['changed_matches']) == 4
    b['bbo_graphs'][0]['scores'][0] = .9
    assert not bbo_boundaries(a,b)['all_objective_margins_near_ties']


def test_selected_bbo_sources_require_individual_near_ties_when_objective_gaps_cancel(monkeypatch):
    import benchmark_pair_native_boundaries as review
    def graph(cancel,scores):
        rows = [dict(event_id=i,side='B',replacement_order_id=10+i,action_ts=cancel,
            action_seq=cancel,cancel_order_id=cancel,replacement_submit_ts=0,
            replacement_submit_seq=0,edge_score=score) for i,score in enumerate(scores)]
        return dict(data=None,scores=None,penalty=0.,matches=pd.DataFrame(rows),complete_graph_edges=2)
    old,new = graph(1,[.9,.5]),graph(2,[.5,.9])
    values = {1:[.9,.5],2:[.5,.9]}
    def probe(call,number,choices,settings,*,native):
        return {(row['event_id'],0,row['replacement_order_id']):values[row['cancel_order_id']][row['event_id']]
            for row in choices}
    monkeypatch.setattr(review,'bbo_source_probe',probe)
    result = review.bbo_boundaries(dict(bbo_graphs=[old]),dict(bbo_graphs=[new]),settings=object())
    assert not result['all_objective_margins_near_ties'] and len(result['defects']) == 1
    assert result['defects'][0]['reference_margin'] == result['defects'][0]['native_margin'] == 0
    assert all(not row['source_boundary'] for row in result['defects'][0]['changed_matches'])
    values = {1:[.7,.7],2:[.7,.7]}
    old['matches']['edge_score'] = new['matches']['edge_score'] = .7
    result = review.bbo_boundaries(dict(bbo_graphs=[old]),dict(bbo_graphs=[new]),settings=object())
    assert result['all_objective_margins_near_ties'] and result['review_required']
    assert all(row['source_boundary'] and row['reference_source_scores'] == [.7,.7]
        and row['native_source_scores'] == [.7,.7] for row in result['boundary_flips'][0]['changed_matches'])


def test_native_acceptance_proof_copies_preserve_original_references_and_checks(tmp_path):
    import hashlib
    from benchmark_pair_native_sources import local_compatibility_sources
    import algobench.formal_calibration_compatibility as compatibility
    original_path = compatibility.Path
    original = str(tmp_path/'foreign'/'compatibility.json')
    logical,empirical = b'logical proof',b'empirical proof'
    references = dict(logical=dict(path=str(tmp_path/'foreign'/'logical'),sha256=hashlib.sha256(logical).hexdigest()),
        empirical=dict(path=str(tmp_path/'foreign'/'empirical'),sha256=hashlib.sha256(empirical).hexdigest()))
    raw = json.dumps(dict(schema_version=compatibility.SCHEMA,pairs=[dict(source_scientific_code_sha256='a'*64,
        target_scientific_code_sha256='b'*64,proofs=references)])).encode()
    rows = []
    for name,path,value in [('declaration',original,raw),('logical',references['logical']['path'],logical),
            ('empirical',references['empirical']['path'],empirical)]:
        (tmp_path/name).write_bytes(value)
        rows.append(dict(path=path,file=name,sha256=hashlib.sha256(value).hexdigest()))
    (tmp_path/'compatibility-source-map.json').write_text(json.dumps(rows))
    with local_compatibility_sources(tmp_path):
        result = compatibility.load_compatibility_declaration(original,hashlib.sha256(raw).hexdigest())
        assert result['path'] == original and result['sha256'] == rows[0]['sha256']
        (tmp_path/'logical').write_bytes(b'changed')
        with pytest.raises(ValueError,match='SHA'):
            compatibility.load_compatibility_declaration(original,rows[0]['sha256'])
    assert compatibility.Path is original_path


def stock_score_view(fixture, config, order_segments, cancel_segments):
    from algobench.formal_pairing import PairCandidateBatchView
    from algobench.formal_pair_native_stock import VALUE_NAMES
    orders, cancels = fixture[:2]
    integer, floating, counts = reference_stock_candidates(fixture, config, order_segments,
        cancel_segments, True, 250000)
    cancel, new = integer
    data = dict(zip(VALUE_NAMES, floating))
    data.update(cancel_order_id=orders.order_id[cancels.cancel_old_position[cancel]],
        cancel_seq=cancels.cancel_seq[cancel], replacement_order_id=orders.order_id[new],
        replacement_submit_seq=orders.submit_seq[new],
        cancel_ts=cancels.cancel_ts_ns[cancel].view('datetime64[ns]'),
        cancel_event_qty=cancels.cancel_event_qty[cancel], replacement_submit_qty=orders.submit_qty[new],
        cancel_remaining_before=cancels.remaining_before[cancel],
        replacement_submit_ts=orders.submit_ts_ns[new].view('datetime64[ns]'),
        side=np.where(orders.side_code[cancels.cancel_old_position[cancel]] == 1, 'B', 'S'),
        sequence_mode=np.where(orders.submit_seq[new] > cancels.cancel_seq[cancel], 'cancel_first', 'replace_first'),
        price_gate_lane=np.where(np.isfinite(floating[2]), 'limit_tick', 'special_or_marketable'))
    return PairCandidateBatchView.from_arrays(data, metadata={}), counts


def stock_reducer_context(fixture):
    from algobench.formal_response_engine import CancelColumnarLookup, IntColumnarLookup
    orders, cancels = fixture[:2]
    prestate = pd.DataFrame(dict(event_leg='cancel',
        action_order_id=orders.order_id[cancels.cancel_old_position], seq=cancels.cancel_seq))
    return SimpleNamespace(cancel_prestate=CancelColumnarLookup.from_event_prestate(prestate),
        lifecycle=IntColumnarLookup.from_frame(pd.DataFrame({'order_id':orders.order_id}), key_column='order_id'))


def reference_pair_stock(fixture, config, order_segments, cancel_segments, signatures, displayed, group_specs=(), burst_specs=()):
    from algobench.formal_pair_reducers import (PairReducerSink, PairReductionPlan, _BoundedGroupReducer,
        BOUNDED_GROUP_COLUMNS, _ArrayBurstReducer)
    from algobench.formal_response_engine import ArrayLocalBestPairReducer, ScoredPairArrays
    orders = fixture[0]
    view, counts = stock_score_view(fixture, config, order_segments, cancel_segments)
    context = stock_reducer_context(fixture)
    sink, cache, frames = PairReducerSink(PairReductionPlan(tuple(signatures))), {}, []
    groups = {spec:_BoundedGroupReducer(spec.group_max_orders) for spec in group_specs}
    bursts = {spec:_ArrayBurstReducer(spec) for spec in burst_specs}
    for reducer in groups.values():
        reducer.bind_context(context)
    visible_by_id = dict(zip(orders.order_id.tolist(), displayed.tolist()))
    for spec in signatures:
        arrays = sink._score_view_signature_arrays(view, spec, component_cache=cache)
        names = tuple(dict.fromkeys((*BOUNDED_GROUP_COLUMNS, 'quantity_similarity', 'edge_score')))
        arrays = ScoredPairArrays({name:arrays.array(name) for name in names})
        if spec.display_only:
            columns = {name:arrays.array(name) for name in arrays.columns}
            score = columns['edge_score'].copy()
            visible = np.fromiter((visible_by_id[int(k)] for k in arrays.array('replacement_order_id')),
                bool, arrays.num_rows)
            score[~visible] = np.nan
            columns['edge_score'] = score
            arrays = ScoredPairArrays(columns)
        reducer = ArrayLocalBestPairReducer()
        reducer.bind_context(context)
        reducer.consume_arrays(arrays)
        frames.append(reducer.finish(stats=None).loc[:, ['cancel_order_id', 'cancel_seq',
            'replacement_order_id', 'time_similarity', 'quantity_similarity', 'price_similarity', 'edge_score']])
        for group_spec, reducer in groups.items():
            if group_spec.signature == spec:
                reducer.consume(arrays)
        for burst_spec, reducer in bursts.items():
            if burst_spec.signature == spec:
                reducer.consume(arrays)
    return frames, {spec:(r.split, r.merge) for spec, r in groups.items()}, counts, {spec:r.finish() for spec, r in bursts.items()}


def burst_frame(evidence):
    return pd.DataFrame(evidence, columns=('order_ids', 'score', 'timestamp', 'source'))


@pytest.mark.parametrize('scrambled', [False, True])
@pytest.mark.parametrize('code', ['000001', '600584'])
def test_fused_native_burst_components_preserve_evidence_and_continuation_bits(native_settings, scrambled, code):
    from algobench.formal_pairing import CandidateGateConfig
    from algobench.formal_pair_reducers import BurstReductionSpec
    from algobench.formal_pair_native_stock import NativeCandidateCursor, NativePairReducerPlan
    fixture = native_stock_fixture(code=code, scrambled=scrambled)
    orders, cancels, csr, quote, spread, projection = fixture
    config = CandidateGateConfig(pair_horizon_seconds=.003, quantity_gate_fraction=1.)
    os, cs = np.zeros(len(orders), np.int64), np.zeros(len(cancels), np.int64)
    specs, visible = local_stock_signatures(), np.arange(len(orders))%3 != 0
    bursts = tuple(BurstReductionSpec(specs[i]) for i in (0, 2, 3, 4))
    expected = reference_pair_stock(fixture, config, os, cs, specs, visible, burst_specs=bursts)
    first = None
    for bound in (7, 127, 10000):
        with pair_native_execution(native_settings):
            cursor = NativeCandidateCursor(orders, cancels, csr, order_segments=os,
                cancel_segments=cs, cancel_spreads=spread, tick_projection=projection, config=config)
            plan = NativePairReducerPlan(cursor, specs, burst_specs=bursts, order_displayed=visible)
            counts = np.zeros(15, np.int64)
            while not cursor.finished:
                current, _ = plan.advance(bound)
                counts += current
            actual = plan.burst_evidence()
            plan.close()
            cursor.close()
        np.testing.assert_array_equal(counts[:14], expected[2][:14])
        assert any(expected[3].values())
        for spec in bursts:
            comparison = frame_tolerance_comparison(burst_frame(expected[3][spec]), burst_frame(actual[spec]))
            assert comparison['passed'], comparison
            if first is not None:
                pd.testing.assert_frame_equal(burst_frame(first[spec]), burst_frame(actual[spec]), check_exact=True)
        first = actual


def reference_local_stock(fixture, config, order_segments, cancel_segments, signatures, displayed):
    frames, _, counts, _ = reference_pair_stock(fixture, config, order_segments, cancel_segments, signatures, displayed)
    return frames, counts


def stock_transform_artifacts(fixture):
    from algobench.formal_engine import SharedArtifacts
    from algobench.formal_response_engine import PairStockContext, IntColumnarLookup, CancelColumnarLookup
    orders, cancels = fixture[:2]
    life = pd.DataFrame(dict(order_id=orders.order_id, submit_seq=orders.submit_seq,
        submit_ts=orders.submit_ts_ns.view('datetime64[ns]'), submit_qty=orders.submit_qty,
        side=np.where(orders.side_code == 1, 'B', 'S'),
        ord_type=np.asarray(['', 'L', 'M', 'U', 'V'])[orders.ord_type_code],
        submit_price_tick=orders.submit_price_tick, trade_events=orders.trade_events))
    pre = pd.DataFrame(dict(order_id=orders.order_id, qty_ahead_pre=np.resize([np.nan, -1., 0., 13., 31.], len(orders)),
        best_bid_tick_pre=orders.pre_best_bid_tick, best_ask_tick_pre=orders.pre_best_ask_tick))
    cancel_pre = pd.DataFrame(dict(event_leg='cancel', action_order_id=orders.order_id[cancels.cancel_old_position],
        seq=cancels.cancel_seq, qty_ahead_pre=np.resize([np.nan, -1., 0., 7., 43.], len(cancels))))
    response = SimpleNamespace(kernel_boundary_start_ts_ns=np.iinfo(np.int64).min,
        kernel_boundary_end_ts_ns=np.iinfo(np.int64).max)
    context = PairStockContext(orders.code, orders.date, IntColumnarLookup.from_frame(life, key_column='order_id'),
        IntColumnarLookup.from_frame(pre, key_column='order_id'), CancelColumnarLookup.from_event_prestate(cancel_pre), response)
    return SharedArtifacts(code=orders.code, date=orders.date, lifecycle=life, event_prestate=cancel_pre,
        order_prestate=pre, pair_candidates=pd.DataFrame(), pair_stock_context=context, quote_tick_metadata=fixture[3])


def stock_transform_specs():
    from algobench.formal_engine import ScoreParameters
    from algobench.formal_pair_reducers import TransformReductionSpec
    parameters = ScoreParameters(.3, 40., theta_marketability_ticks=2., matching='match_local_best',
        c_price=.7, c_queue_improvement=.3, same_level_theta_ticks=1.3)
    return tuple(TransformReductionSpec((name,), name, signature(), parameters) for name in (
        'same_level_refresh', 'aggressive_repost', 'price_saving_repost', 'queue_improving_repost',
        'cancel_to_marketable', 'urgent_repost'))


def stock_legacy_queue_setup(fixture):
    from algobench.formal_pair_reducers import PairReductionPlan
    from algobench.formal_engine import ScoreParameters
    from algobench.formal_response_engine import IntColumnarLookup, CancelColumnarLookup
    artifacts = stock_transform_artifacts(fixture)
    orders, cancels = fixture[:2]
    pre = artifacts.order_prestate.assign(amount_reference_price_tick_pre=orders.effective_price_tick_pre)
    cancel_rows = artifacts.event_prestate.assign(ts=cancels.cancel_ts_ns.view('datetime64[ns]'))
    order_rows = pd.DataFrame(dict(event_leg='order', action_order_id=orders.order_id,
        action_side=artifacts.lifecycle.side, seq=orders.submit_seq, ts=orders.submit_ts_ns.view('datetime64[ns]'),
        ord_type=artifacts.lifecycle.ord_type, price_tick=orders.submit_price_tick,
        amount_reference_price_tick_pre=orders.effective_price_tick_pre))
    event_prestate = pd.concat((order_rows, cancel_rows), ignore_index=True).sort_values('seq', kind='stable')
    context = replace(artifacts.pair_stock_context, order_prestate=IntColumnarLookup.from_frame(pre, key_column='order_id'),
        cancel_prestate=CancelColumnarLookup.from_event_prestate(cancel_rows))
    artifacts = replace(artifacts, event_prestate=event_prestate, order_prestate=pre, pair_stock_context=context)
    params = ScoreParameters(.0003, 40., theta_marketability_ticks=2., c_queue_improvement=.3,
        matching='match_local_best', sequence='seq_both')
    plan = PairReductionPlan.from_parameter_specs([('queue_dilution_response', params),
        ('queue_dilution_response', replace(params, sequence='seq_replace_first', c_queue_improvement=.7))])
    return artifacts, plan


def stock_response_setup(fixture, *, variant='native', definition='v5', power=1.):
    from algobench.formal_engine import ScoreParameters
    from algobench.formal_pair_reducers import PairReductionPlan
    from algobench.formal_response_engine import (_build_response_stock_context, IntColumnarLookup,
        CancelColumnarLookup)
    from algobench.formal_impacts import MARKET_IMPACT_COLUMNS, MARKET_IMPACT_STRENGTH_COLUMNS
    from algobench.formal_factor_input import FactorInputOptions
    artifacts = stock_transform_artifacts(fixture)
    orders, cancels = fixture[:2]
    options = FactorInputOptions(public_order_behavior=variant != 'native', response_variant=variant,
        public_definition=definition)
    pre = artifacts.order_prestate.assign(visible_has_add=np.arange(len(orders))%3 == 0,
        visible_side_sign=orders.side_code, best_ask_tick_pre=np.nan_to_num(orders.pre_best_ask_tick, nan=10500.))
    cancel_pre = artifacts.event_prestate.assign(qty=cancels.cancel_event_qty)
    rows = []
    base = int(orders.submit_ts_ns.min())
    for i in range(37):
        common = dict(date=orders.date, code=orders.code, channel_no=1, shock_seq=i*3+1,
            shock_ts=pd.Timestamp(base+i*17000), shock_event_pos=i, shock_etype='order',
            trigger_order_ids=(int(orders.order_id[i%len(orders)]),), normal_trade_qty=0., visible_trade_depth=0.,
            short_volatility=0., normal_volatility=0.)
        for side in ('B', 'S'):
            common_values = {column:float((i+j+(side == 'S'))%7)/7 for j, column in enumerate(MARKET_IMPACT_STRENGTH_COLUMNS)}
            rows.append(dict(common, response_side=side, **common_values))
    impacts = pd.DataFrame(rows, columns=MARKET_IMPACT_COLUMNS)
    response = _build_response_stock_context(impacts, code=orders.code, date=orders.date, block_size=16,
        index_budget_bytes=8*1024**2, response_lookback_seconds=.003, evidence_start_ts_ns=base,
        kernel_boundary_start_ts_ns=base-1, kernel_boundary_end_ts_ns=base+10**10)
    context = replace(artifacts.pair_stock_context, response=response, input_options=options,
        quote_tick_metadata=fixture[3], order_prestate=IntColumnarLookup.from_frame(pre, key_column='order_id'),
        cancel_prestate=CancelColumnarLookup.from_event_prestate(cancel_pre))
    artifacts = replace(artifacts, pair_stock_context=context, input_options=options, order_prestate=pre,
        event_prestate=cancel_pre, market_impacts=impacts)
    params = ScoreParameters(.0003, 40., p=power, theta_marketability_ticks=2., c_price=.7,
        c_queue_improvement=.3, c_quantity_reduction=.5, matching='match_local_best', sequence='seq_both')
    plan = PairReductionPlan.from_parameter_specs([(name, replace(params, registered_logic=registered)) for name, registered in (
        ('trade_pressure_response', ''), ('imbalance_flip_response', ''), ('volatility_jump_response', ''),
        ('queue_dilution_response', 'queue_dilution_response_formal'), ('spread_regime_response', 'spread_narrowing_response'),
        ('spread_regime_response', 'spread_widening_response'))])
    return artifacts, plan


def reference_response_stock(fixture, config, os, cs, artifacts, plan):
    from algobench.formal_response_engine import ResponseArrayLocalBestReducer, ResponseBatchEvaluator, ScoredPairArrays
    from algobench.formal_pair_reducers import PairReducerSink
    view, counts = stock_score_view(fixture, config, os, cs)
    sink, cache = PairReducerSink(plan), {}
    scored = {}
    names = ('cancel_order_id', 'cancel_seq', 'replacement_order_id', 'replacement_submit_seq',
        'abs_delta_t_seconds', 'time_similarity', 'quantity_similarity', 'price_similarity', 'edge_score',
        'cancel_ts', 'replacement_submit_ts', 'directed_price_change_ticks', 'cancel_remaining_before',
        'replacement_submit_qty', 'side')
    for spec in plan.signatures:
        arrays = sink._score_view_signature_arrays(view, spec, component_cache=cache)
        scored[spec] = ScoredPairArrays({name:arrays.array(name) for name in names})
    evaluator = ResponseBatchEvaluator(context=artifacts.pair_stock_context, plan=plan.response_plan,
        execution_mode='optimized', enable_edge_pruning=False)
    batches = evaluator.evaluate(None, scored)
    result = {}
    for spec in plan.response_plan.outputs:
        group = spec.compute_group
        signature = next(s for s in plan.signatures if s.cache_key == group.pair_score_signature)
        reducer = ResponseArrayLocalBestReducer()
        reducer.bind_context(artifacts.pair_stock_context)
        reducer.consume_response(scored[signature], batches[spec.output_identity])
        result[group] = reducer.finish(stats=None).loc[:, ['cancel_order_id', 'cancel_seq', 'replacement_order_id',
            'time_similarity', 'quantity_similarity', 'price_similarity', 'edge_score', 'response_action_ts', 'response_source']]
    return result, counts


def stock_bbo_setup(fixture, *, variant='native', power=1., own=True, penalty=0., event_count=47):
    from algobench.formal_pair_reducers import PairReductionPlan
    artifacts, _ = stock_response_setup(fixture, variant=variant)
    orders, cancels = fixture[:2]
    base = int(orders.submit_ts_ns.min())
    life = artifacts.lifecycle.assign(terminal_ts=pd.Timestamp(base+10**8),
        terminal_seq=np.where(np.arange(len(orders))%3, np.nan, 10000.))
    events, bid, ask = [], 9000., 11000.
    for i in range(event_count):
        events.append(dict(event_pos=i, seq=i*6+1, channel_no=1, ts=pd.Timestamp(base+i*20000),
            best_bid_tick_pre=bid, best_ask_tick_pre=ask, event_leg='order', action_order_id=-1))
        if i%2:
            ask += 100. if i%4 == 1 else -100.
        else:
            bid += 100. if i%4 == 0 else -100.
    cancel_rows = artifacts.event_prestate.assign(ts=cancels.cancel_ts_ns.view('datetime64[ns]'),
        channel_no=1, best_bid_tick_pre=9000., best_ask_tick_pre=11000.)
    event_prestate = pd.concat([pd.DataFrame(events), cancel_rows], ignore_index=True).sort_values('ts', kind='stable').reset_index(drop=True)
    event_prestate['event_pos'] = np.arange(len(event_prestate), dtype=np.int64)
    from algobench.formal_response_engine import IntColumnarLookup
    context = replace(artifacts.pair_stock_context, lifecycle=IntColumnarLookup.from_frame(life, key_column='order_id'))
    artifacts = replace(artifacts, lifecycle=life, event_prestate=event_prestate, pair_stock_context=context)
    from algobench.formal_engine import ScoreParameters
    params = ScoreParameters(.0003, 40., p=power, theta_marketability_ticks=2., c_price=.7,
        c_queue_improvement=.3, c_quantity_reduction=.5, matching='match_global1to1', sequence='seq_both',
        registered_logic='best_quote_response_own_bbo' if own else 'best_quote_response_opposite_bbo',
        lambda42=penalty, contract_version=2)
    return artifacts, PairReductionPlan.from_parameter_specs([('best_quote_response', params)])


def reference_bbo_stock(fixture, config, os, cs, artifacts, specs, *, support_only):
    from algobench.formal_pair_reducers import PairReducerSink
    from algobench.formal_bbo_matching import BboResponseCollector
    view, counts = stock_score_view(fixture, config, os, cs)
    sink, cache = PairReducerSink(specs), {}
    scored = {spec:sink._score_view_signature_arrays(view, spec, component_cache=cache) for spec in specs.signatures}
    collectors = [BboResponseCollector(artifacts, spec.params, support_only=support_only) for spec in specs.bbo_specs]
    for spec, collector in zip(specs.bbo_specs, collectors, strict=True):
        collector.consume(scored[spec.signature])
    return tuple(c.finish() for c in collectors), counts


@pytest.mark.parametrize('own', [False, True])
@pytest.mark.parametrize('variant,support,penalty,power', [('native', True, 0., .5), ('native', False, .001, 1.),
    ('px', True, 0., 1.), ('act', True, 0., 2.), ('px', False, .001, 2.), ('act', False, .001, .5),
    ('px', False, 1., 1.)])
def test_fused_native_bbo_preserves_complete_graph_supports_counts_and_final_matching(native_settings, own, variant, support, penalty, power):
    from algobench.formal_pairing import CandidateGateConfig
    from algobench.formal_bbo_matching import BboResponseCollector
    from algobench.formal_pair_native_bbo import NativeBboBundle
    from algobench.formal_pair_native_stock import NativeCandidateCursor, NativePairReducerPlan
    fixture = native_stock_fixture(code='600584' if variant != 'native' else '000001', scrambled=power != 1)
    orders, cancels, csr, quote, spread, projection = fixture
    config = CandidateGateConfig(pair_horizon_seconds=.003, quantity_gate_fraction=1.)
    os, cs = np.zeros(len(orders), np.int64), np.zeros(len(cancels), np.int64)
    artifacts, specs = stock_bbo_setup(fixture, variant=variant, power=power, own=own, penalty=penalty)
    expected, expected_counts = reference_bbo_stock(fixture, config, os, cs, artifacts, specs, support_only=support)
    first = None
    for bound, cache_budget in ((7, 0), (127, None), (10000, None)):
        with pair_native_execution(native_settings):
            collectors = [BboResponseCollector(artifacts, spec.params, support_only=support) for spec in specs.bbo_specs]
            cursor = NativeCandidateCursor(orders, cancels, csr, order_segments=os,
                cancel_segments=cs, cancel_spreads=spread, tick_projection=projection, config=config)
            bundle = NativeBboBundle(cursor, specs.signatures, specs.bbo_specs, collectors, window_cache_bytes=cache_budget)
            plan = NativePairReducerPlan(cursor, specs.signatures, bbos=bundle)
            with pytest.raises(RuntimeError, match='leased'):
                bundle.close()
            counts = np.zeros(15, np.int64)
            while not cursor.finished:
                current, _ = plan.advance(bound)
                counts += current
            actual = plan.bbo_results()
            plan.close()
            bundle.close()
            cursor.close()
        np.testing.assert_array_equal(counts[:14], expected_counts[:14])
        for a, b in zip(expected, actual, strict=True):
            for name in ('positive_response_candidates', 'penalty_rejected_candidates', 'matching_graph_edges', 'matched_edges'):
                assert a.telemetry[name] == b.telemetry[name], (name, a.telemetry, b.telemetry)
            assert a.telemetry['positive_response_candidates'] > 0
            comparison = frame_tolerance_comparison(a.matches, b.matches)
            assert comparison['passed'], comparison
            comparison = frame_tolerance_comparison(pd.DataFrame({'value':a.best_positive}), pd.DataFrame({'value':b.best_positive}))
            assert comparison['passed'], comparison
            if first is not None:
                pd.testing.assert_frame_equal(first.matches, b.matches, check_exact=True)
                np.testing.assert_array_equal(first.best_positive.view(np.uint8), b.best_positive.view(np.uint8))
            first = b


def test_fused_bbo_repeated_order_cancellations_preserve_cache_disabled_bits(native_settings):
    from algobench.formal_pairing import CandidateGateConfig
    from algobench.formal_bbo_matching import BboResponseCollector
    from algobench.formal_pair_native_bbo import NativeBboBundle
    from algobench.formal_pair_native_stock import NativeCandidateCursor,NativePairReducerPlan
    fixture = native_stock_fixture('600584',scrambled=True,two_cancels=True)
    orders,cancels,csr,_,spread,projection = fixture
    artifacts,specs = stock_bbo_setup(fixture,variant='px')
    config = CandidateGateConfig(pair_horizon_seconds=.003,quantity_gate_fraction=1.)
    os,cs = np.zeros(len(orders),np.int64),np.zeros(len(cancels),np.int64)
    first = None
    for cache,profile in ((0,False),(None,False),(0,True),(None,True)):
        with pair_native_execution(replace(native_settings,profile_components=profile)):
            collectors = [BboResponseCollector(artifacts,spec.params,support_only=True) for spec in specs.bbo_specs]
            cursor = NativeCandidateCursor(orders,cancels,csr,order_segments=os,cancel_segments=cs,
                cancel_spreads=spread,tick_projection=projection,config=config)
            bundle = NativeBboBundle(cursor,specs.signatures,specs.bbo_specs,collectors,window_cache_bytes=cache)
            plan = NativePairReducerPlan(cursor,specs.signatures,bbos=bundle)
            plan.native.check(plan.native.library.pair_plan_profile(plan._handle,int(profile)))
            accepted_pairs = 0
            while not cursor.finished:
                counts,_ = plan.advance(127)
                accepted_pairs += int(counts[13])
            result = plan.bbo_results()[0]
            if profile:
                work = result.telemetry['native_fused']['work_counters']
                assert result.telemetry['native_fused']['work_counters_collected']
                assert work['requested_candidate_rows'] == accepted_pairs
                if result.telemetry['positive_response_candidates']:
                    assert work['cached_window_entries_visited']+work['uncached_window_entries_visited'] > 0
            current = result.best_positive.tobytes(),result.telemetry['positive_response_candidates']
            if first is None: first = current
            else: assert current == first
            plan.close();bundle.close();cursor.close()


def test_fused_native_bbo_shares_geometry_between_public_px_and_act(native_settings):
    from algobench.formal_pairing import CandidateGateConfig
    from algobench.formal_factor_input import FactorInputOptions
    from algobench.formal_bbo_matching import BboResponseCollector, consume_zero_penalty_variants
    from algobench.formal_pair_native_bbo import NativeBboBundle
    from algobench.formal_pair_native_stock import NativeCandidateCursor, NativePairReducerPlan
    from algobench.formal_pair_reducers import PairReducerSink
    fixture = native_stock_fixture(code='600584')
    orders, cancels, csr, quote, spread, projection = fixture
    artifacts, specs = stock_bbo_setup(fixture, variant='px')
    options = FactorInputOptions(public_order_behavior=True, response_variant='act')
    act = replace(artifacts, input_options=options, pair_stock_context=replace(artifacts.pair_stock_context, input_options=options))
    spec = specs.bbo_specs[0]
    config = CandidateGateConfig(pair_horizon_seconds=.003, quantity_gate_fraction=1.)
    os, cs = np.zeros(len(orders), np.int64), np.zeros(len(cancels), np.int64)
    view, _ = stock_score_view(fixture, config, os, cs)
    arrays = PairReducerSink(specs)._score_view_signature_arrays(view, spec.signature, component_cache={})
    reference = [BboResponseCollector(a, spec.params, support_only=True) for a in (artifacts, act)]
    consume_zero_penalty_variants(reference, (arrays, arrays))
    expected = [c.finish() for c in reference]
    with pair_native_execution(native_settings):
        collectors = [BboResponseCollector(a, spec.params, support_only=True) for a in (artifacts, act)]
        cursor = NativeCandidateCursor(orders, cancels, csr, order_segments=os, cancel_segments=cs,
            cancel_spreads=spread, tick_projection=projection, config=config)
        bundle = NativeBboBundle(cursor, specs.signatures, (spec, spec), collectors)
        assert bundle._parameters[0].geometry == bundle._parameters[1].geometry
        plan = NativePairReducerPlan(cursor, specs.signatures, bbos=bundle)
        while not cursor.finished:
            plan.advance(7)
        actual = plan.bbo_results()
        assert plan.bbo_info(0)[4] == plan.bbo_info(1)[4]
        plan.close()
        bundle.close()
        cursor.close()
    for a, b in zip(expected, actual, strict=True):
        assert a.telemetry['positive_response_candidates'] == b.telemetry['positive_response_candidates']
        comparison = frame_tolerance_comparison(pd.DataFrame(a.event_best), pd.DataFrame(b.event_best))
        assert comparison['passed'], comparison


def test_fused_native_bbo_complete_graph_grows_across_blocks_without_losing_edges(native_settings):
    from algobench.formal_pairing import CandidateGateConfig
    from algobench.formal_bbo_matching import BboResponseCollector
    from algobench.formal_pair_native_bbo import NativeBboBundle
    from algobench.formal_pair_native_stock import NativeCandidateCursor, NativePairReducerPlan
    fixture = native_stock_fixture(count=1503)
    orders, cancels, csr, quote, spread, projection = fixture
    config = CandidateGateConfig(pair_horizon_seconds=.003, quantity_gate_fraction=1.)
    os, cs = np.zeros(len(orders), np.int64), np.zeros(len(cancels), np.int64)
    artifacts, specs = stock_bbo_setup(fixture, event_count=1003)
    expected, expected_counts = reference_bbo_stock(fixture, config, os, cs, artifacts, specs, support_only=False)
    with pair_native_execution(native_settings):
        collectors = [BboResponseCollector(artifacts, spec.params) for spec in specs.bbo_specs]
        cursor = NativeCandidateCursor(orders, cancels, csr, order_segments=os, cancel_segments=cs,
            cancel_spreads=spread, tick_projection=projection, config=config)
        bundle = NativeBboBundle(cursor, specs.signatures, specs.bbo_specs, collectors)
        plan = NativePairReducerPlan(cursor, specs.signatures, bbos=bundle)
        counts = np.zeros(15, np.int64)
        while not cursor.finished:
            current, _ = plan.advance(10007)
            counts += current
        assert plan.bbo_info(0)[0] > 4096
        from algobench.formal_pair_native import _P
        chunks = list(plan.bbo_graph_chunks(0))
        expected_graph = np.concatenate([value[0] for value in chunks],axis=1)
        expected_scores = np.concatenate([value[1] for value in chunks])
        count = len(expected_scores)
        direct,values = np.full((9,count+5),-7,np.int64),np.full(count+5,-7.)
        for offset in range(0,count,4093):
            plan.native.check(plan.native.library.pair_plan_bbo_graph_into(plan._handle,0,offset,
                min(4093,count-offset),count+5,_P(direct.ctypes.data+offset*8),_P(values.ctypes.data+offset*8)))
        np.testing.assert_array_equal(direct[:,:count],expected_graph)
        np.testing.assert_array_equal(values[:count].view(np.uint64),expected_scores.view(np.uint64))
        assert np.all(direct[:,count:] == -7) and np.all(values[count:] == -7.)
        before = plan.retained_bytes()
        limit = before + count*80 - 1
        with pair_native_execution(replace(native_settings, finalization_state_bytes=limit)):
            actual = plan.bbo_results(release_graphs=True)
        assert plan.retained_bytes() < before - count*48
        assert plan.bbo_info(0)[0] == count
        with pytest.raises(RuntimeError, match='already been transferred'):
            next(plan.bbo_graph_chunks(0))
        plan.close()
        bundle.close()
        cursor.close()
    np.testing.assert_array_equal(counts[:14], expected_counts[:14])
    for a, b in zip(expected, actual, strict=True):
        comparison = frame_tolerance_comparison(a.matches, b.matches)
        assert comparison['passed'], comparison
        for name in ('matching_graph_edges', 'positive_response_candidates', 'penalty_rejected_candidates'):
            assert a.telemetry[name] == b.telemetry[name]


def native_response_frames(fixture, groups, labels, indices, scores):
    orders, cancels = fixture[:2]
    frames = native_local_frames(fixture, groups, indices[:3], scores)
    result = {}
    for position, (group, frame) in enumerate(zip(groups, frames, strict=True)):
        selected = indices[:, indices[0] == position]
        old_ids = orders.order_id[cancels.cancel_old_position[selected[1]]]
        order = np.lexsort((orders.order_id[selected[2]], cancels.cancel_seq[selected[1]], old_ids))
        frame['response_action_ts'] = selected[5, order].view('datetime64[ns]')
        frame['response_source'] = np.asarray([labels[int(code)] for code in selected[3, order]], object)
        result[group] = frame
    return result


@pytest.mark.parametrize('power', [.5, 1., 2.])
@pytest.mark.parametrize('variant,definition', [('native', 'v5'), ('px', 'v3'), ('act', 'v3'), ('px', 'v5'), ('act', 'v5')])
def test_fused_native_response_preserves_profiles_exclusions_sources_and_winners(native_settings, power, variant, definition):
    from algobench.formal_pairing import CandidateGateConfig
    from algobench.formal_response_engine import ResponseBatchEvaluator
    from algobench.formal_pair_native_response import NativeResponseBundle
    from algobench.formal_pair_native_stock import NativeCandidateCursor, NativePairReducerPlan
    fixture = native_stock_fixture(code='600584' if variant != 'native' else '000001', scrambled=power != 1)
    orders, cancels, csr, quote, spread, projection = fixture
    config = CandidateGateConfig(pair_horizon_seconds=.003, quantity_gate_fraction=1.)
    os, cs = np.zeros(len(orders), np.int64), np.zeros(len(cancels), np.int64)
    artifacts, specs = stock_response_setup(fixture, variant=variant, definition=definition, power=power)
    expected, expected_counts = reference_response_stock(fixture, config, os, cs, artifacts, specs)
    first = None
    for bound in (7, 127, 10000):
        with pair_native_execution(native_settings):
            evaluator = ResponseBatchEvaluator(context=artifacts.pair_stock_context, plan=specs.response_plan,
                execution_mode='optimized')
            cursor = NativeCandidateCursor(orders, cancels, csr, order_segments=os,
                cancel_segments=cs, cancel_spreads=spread, tick_projection=projection, config=config)
            bundle = NativeResponseBundle(cursor, specs.signatures, evaluator)
            plan = NativePairReducerPlan(cursor, specs.signatures, responses=bundle)
            with pytest.raises(RuntimeError, match='leased'):
                bundle.close()
            counts = np.zeros(15, np.int64)
            while not cursor.finished:
                current, _ = plan.advance(bound)
                counts += current
            indices, scores, _ = plan.response_snapshot()
            actual = native_response_frames(fixture, plan.response_groups, plan.response_source_labels, indices, scores)
            plan.close()
            bundle.close()
            cursor.close()
        np.testing.assert_array_equal(counts[:14], expected_counts[:14])
        for group, frame in actual.items():
            comparison = frame_tolerance_comparison(expected[group], frame)
            assert comparison['passed'], (group, comparison)
        if first is not None:
            np.testing.assert_array_equal(first[0], indices)
            np.testing.assert_array_equal(first[1].view(np.uint8), scores.view(np.uint8))
        first = indices, scores


def reference_transform_stock(fixture, config, os, cs, artifacts, specs):
    from algobench.formal_scorers import build_pair_stream_array_transform
    from algobench.formal_response_engine import ArrayLocalBestPairReducer, ScoredPairArrays
    from algobench.formal_pair_reducers import PairReducerSink, PairReductionPlan
    view, counts = stock_score_view(fixture, config, os, cs)
    signatures = tuple(dict.fromkeys(s.signature for s in specs))
    sink, cache = PairReducerSink(PairReductionPlan(signatures)), {}
    scored = {spec:sink._score_view_signature_arrays(view, spec, component_cache=cache) for spec in signatures}
    frames = []
    for spec in specs:
        arrays = scored[spec.signature]
        score = build_pair_stream_array_transform(artifacts, spec.params, base_logic=spec.base_logic)(arrays)
        projected = {name:arrays.array(name) for name in ('cancel_order_id', 'cancel_seq', 'replacement_order_id',
            'replacement_submit_seq', 'abs_delta_t_seconds', 'time_similarity', 'quantity_similarity', 'price_similarity')}
        projected['edge_score'] = score
        reducer = ArrayLocalBestPairReducer()
        reducer.bind_context(artifacts.pair_stock_context)
        reducer.consume_arrays(ScoredPairArrays(projected))
        frames.append(reducer.finish(stats=None).loc[:, ['cancel_order_id', 'cancel_seq', 'replacement_order_id',
            'time_similarity', 'quantity_similarity', 'price_similarity', 'edge_score']])
    return frames, counts


@pytest.mark.parametrize('scrambled', [False, True])
def test_fused_native_legacy_queue_preserves_two_choice_exclusion_and_zero_action(native_settings, scrambled):
    from algobench.formal_pairing import CandidateGateConfig
    from algobench.formal_pair_native_transforms import prepare_pair_native_transforms
    from algobench.formal_pair_native_stock import NativeCandidateCursor, NativePairReducerPlan
    fixture = native_stock_fixture(scrambled=scrambled)
    orders, cancels, csr, quote, spread, projection = fixture
    config = CandidateGateConfig(pair_horizon_seconds=.003, quantity_gate_fraction=1.)
    os, cs = np.zeros(len(orders), np.int64), np.zeros(len(cancels), np.int64)
    artifacts, specs = stock_legacy_queue_setup(fixture)
    expected, expected_counts = reference_transform_stock(fixture, config, os, cs, artifacts, specs.transform_specs)
    assert any(np.any(frame.edge_score > 0) for frame in expected)
    first = None
    for bound in (7, 127, 10000):
        with pair_native_execution(native_settings):
            cursor = NativeCandidateCursor(orders, cancels, csr, order_segments=os, cancel_segments=cs,
                cancel_spreads=spread, tick_projection=projection, config=config)
            transforms = prepare_pair_native_transforms(cursor, artifacts, specs.transform_specs)
            plan = NativePairReducerPlan(cursor, specs.signatures, transforms=transforms)
            counts = np.zeros(15, np.int64)
            while not cursor.finished:
                current, _ = plan.advance(bound)
                counts += current
            indices, scores = plan.transform_snapshot()
            plan.close()
            cursor.close()
        np.testing.assert_array_equal(counts[:14], expected_counts[:14])
        for a, b in zip(expected, native_local_frames(fixture, specs.transform_specs, indices, scores), strict=True):
            comparison = frame_tolerance_comparison(a, b)
            assert comparison['passed'], comparison
        if first is not None:
            np.testing.assert_array_equal(first[0], indices)
            np.testing.assert_array_equal(first[1].view(np.uint8), scores.view(np.uint8))
        first = indices, scores


@pytest.mark.parametrize('scrambled', [False, True])
@pytest.mark.parametrize('code', ['000001', '600584'])
def test_fused_native_transforms_reuse_projections_and_preserve_selection(native_settings, scrambled, code):
    from algobench.formal_pairing import CandidateGateConfig
    from algobench.formal_pair_native_transforms import prepare_pair_native_transforms
    from algobench.formal_pair_native_stock import NativeCandidateCursor, NativePairReducerPlan
    fixture = native_stock_fixture(code=code, scrambled=scrambled)
    orders, cancels, csr, quote, spread, projection = fixture
    config = CandidateGateConfig(pair_horizon_seconds=.003, quantity_gate_fraction=1.)
    os, cs = np.zeros(len(orders), np.int64), np.zeros(len(cancels), np.int64)
    artifacts, specs = stock_transform_artifacts(fixture), stock_transform_specs()
    expected, expected_counts = reference_transform_stock(fixture, config, os, cs, artifacts, specs)
    first = None
    for bound in (7, 127, 10000):
        with pair_native_execution(native_settings):
            cursor = NativeCandidateCursor(orders, cancels, csr, order_segments=os,
                cancel_segments=cs, cancel_spreads=spread, tick_projection=projection, config=config)
            transforms = prepare_pair_native_transforms(cursor, artifacts, specs)
            plan = NativePairReducerPlan(cursor, (signature(),), transforms=transforms)
            counts = np.zeros(15, np.int64)
            while not cursor.finished:
                current, _ = plan.advance(bound)
                counts += current
            indices, scores = plan.transform_snapshot()
            plan.close()
            cursor.close()
        np.testing.assert_array_equal(counts[:14], expected_counts[:14])
        for a, b in zip(expected, native_local_frames(fixture, specs, indices, scores), strict=True):
            comparison = frame_tolerance_comparison(a, b)
            assert comparison['passed'], comparison
        if first is not None:
            np.testing.assert_array_equal(first[0], indices)
            np.testing.assert_array_equal(first[1].view(np.uint8), scores.view(np.uint8))
        first = indices, scores


def native_local_frames(fixture, signatures, indices, scores):
    orders, cancels = fixture[:2]
    frames = []
    for position in range(len(signatures)):
        selected = indices[0] == position
        ci, ni = indices[1, selected], indices[2, selected]
        frame = pd.DataFrame(dict(cancel_order_id=orders.order_id[cancels.cancel_old_position[ci]],
            cancel_seq=cancels.cancel_seq[ci], replacement_order_id=orders.order_id[ni],
            **dict(zip(('time_similarity', 'quantity_similarity', 'price_similarity', 'edge_score'), scores[:, selected]))))
        frames.append(frame.sort_values(['cancel_order_id', 'cancel_seq', 'replacement_order_id'], kind='stable').reset_index(drop=True))
    return frames


@pytest.mark.parametrize('scrambled', [False, True])
@pytest.mark.parametrize('code', ['000001', '600584'])
def test_fused_native_local_plan_retains_current_winners_without_candidate_arrays(native_settings, scrambled, code):
    from algobench.formal_pairing import CandidateGateConfig
    from algobench.formal_pair_native_stock import NativeCandidateCursor, NativeLocalReducerPlan
    fixture = native_stock_fixture(code, scrambled)
    orders, cancels, csr, quote, spread, projection = fixture
    config = CandidateGateConfig(pair_horizon_seconds=.003, quantity_gate_fraction=1.)
    order_segments, cancel_segments = np.zeros(len(orders), np.int64), np.zeros(len(cancels), np.int64)
    specs, visible = local_stock_signatures(), np.arange(len(orders))%3 != 0
    expected, expected_counts = reference_local_stock(fixture, config, order_segments, cancel_segments, specs, visible)
    first = None
    for bound in (7, 127, 10000):
        with pair_native_execution(native_settings):
            cursor = NativeCandidateCursor(orders, cancels, csr, order_segments=order_segments,
                cancel_segments=cancel_segments, cancel_spreads=spread, tick_projection=projection, config=config)
            plan = NativeLocalReducerPlan(cursor, specs, order_displayed=visible)
            assert plan.retained_bytes() <= native_settings.maximum_workspace_bytes
            with pytest.raises(RuntimeError, match='leased'):
                cursor.next(1)
            with pytest.raises(RuntimeError, match='leased'):
                cursor.close()
            counts = np.zeros(15, np.int64)
            while not cursor.finished:
                current, _ = plan.advance(bound)
                counts += current
            indices, scores = plan.snapshot()
            plan.close()
            assert plan.retained_bytes() == 0
            cursor.close()
        np.testing.assert_array_equal(counts[:14], expected_counts[:14])
        for position, (frame, result) in enumerate(zip(expected,
                native_local_frames(fixture, specs, indices, scores), strict=True)):
            comparison = frame_tolerance_comparison(frame, result)
            assert comparison['passed'], (position, comparison)
        if first is not None:
            np.testing.assert_array_equal(first[0], indices)
            np.testing.assert_array_equal(first[1].view(np.uint8), scores.view(np.uint8))
        first = indices, scores


@pytest.mark.parametrize('scan_bound', [7, 127, 10000])
def test_frozen_fused_pair_quantity_scores_match_reference_bits(native_settings, scan_bound):
    from algobench.formal_pair_native_batch import VERIFIED_NUMPY_MATH_VERSION
    from algobench.formal_pair_native_stock import NativeCandidateCursor, NativePairReducerPlan, frozen_score_math
    from algobench.formal_pairing import CandidateGateConfig

    if np.__version__ != VERIFIED_NUMPY_MATH_VERSION:
        pytest.skip('requires the frozen NumPy math ABI')
    fixture = native_stock_fixture('600584', count=300)
    orders, cancels, csr, quote, spread, projection = fixture
    quantities = np.random.default_rng(64142).integers(15, 450, len(orders))
    orders = replace(orders, submit_qty=np.where(orders.submit_qty > 0, quantities, 0).astype(np.float64))
    fixture = orders, cancels, csr, quote, spread, projection
    config = CandidateGateConfig(pair_horizon_seconds=.003)
    segments = np.zeros(len(orders), np.int64), np.zeros(len(cancels), np.int64)
    specs = tuple(replace(signature(), include_price=False, quantity_component=component)
                  for component in ('cancelled', 'residual', 'best_of_cancelled_or_residual'))
    expected, expected_counts = reference_local_stock(
        fixture, config, *segments, specs, np.ones(len(orders), dtype=bool))
    with pair_native_execution(native_settings), frozen_score_math(True):
        cursor = NativeCandidateCursor(orders, cancels, csr, order_segments=segments[0],
            cancel_segments=segments[1], cancel_spreads=spread, tick_projection=projection, config=config)
        plan = NativePairReducerPlan(cursor, specs)
        counts = np.zeros(15, np.int64)
        try:
            while not cursor.finished:
                current, _ = plan.advance(scan_bound)
                counts += current
            indices, scores = plan.snapshot()
        finally:
            plan.close()
            cursor.close()
    np.testing.assert_array_equal(counts[:14], expected_counts[:14])
    keys = ['cancel_order_id', 'cancel_seq', 'replacement_order_id']
    for frame, result in zip(expected, native_local_frames(fixture, specs, indices, scores), strict=True):
        assert len(frame) > 10
        frame = frame.sort_values(keys, kind='stable').reset_index(drop=True)
        pd.testing.assert_frame_equal(frame[keys], result[keys], check_exact=True)
        np.testing.assert_array_equal(frame.quantity_similarity.to_numpy().view(np.uint64),
                                      result.quantity_similarity.to_numpy().view(np.uint64))


@pytest.mark.parametrize('scrambled', [False, True])
def test_fused_native_groups_preserve_selected_sequence_ordinals_and_compact_frames(native_settings, scrambled):
    from algobench.formal_pairing import CandidateGateConfig
    from algobench.formal_pair_reducers import GroupReductionSpec
    from algobench.formal_pair_native_stock import NativeCandidateCursor, NativePairReducerPlan
    fixture = native_stock_fixture(scrambled=scrambled)
    orders, cancels, csr, quote, spread, projection = fixture
    config = CandidateGateConfig(pair_horizon_seconds=.003, quantity_gate_fraction=1.)
    order_segments, cancel_segments = np.zeros(len(orders), np.int64), np.zeros(len(cancels), np.int64)
    specs, visible = local_stock_signatures(), np.arange(len(orders))%3 != 0
    groups = (GroupReductionSpec(specs[0], 2), GroupReductionSpec(specs[3], 5), GroupReductionSpec(specs[4], 3))
    expected_local, expected_groups, expected_counts, _ = reference_pair_stock(
        fixture, config, order_segments, cancel_segments, specs, visible, groups)
    first = None
    for bound in (7, 127, 10000):
        with pair_native_execution(native_settings):
            cursor = NativeCandidateCursor(orders, cancels, csr, order_segments=order_segments,
                cancel_segments=cancel_segments, cancel_spreads=spread, tick_projection=projection, config=config)
            plan = NativePairReducerPlan(cursor, specs, group_specs=groups, order_displayed=visible)
            counts = np.zeros(15, np.int64)
            while not cursor.finished:
                current, _ = plan.advance(bound)
                counts += current
            indices, scores = plan.snapshot()
            actual_groups = plan.group_views()
            plan.close()
            cursor.close()
        np.testing.assert_array_equal(counts[:14], expected_counts[:14])
        for a, b in zip(expected_local, native_local_frames(fixture, specs, indices, scores), strict=True):
            comparison = frame_tolerance_comparison(a, b)
            assert comparison['passed'], comparison
        for spec in groups:
            for mode, (a, b) in enumerate(zip(expected_groups[spec], actual_groups[spec], strict=True)):
                assert tuple(a) == tuple(b)
                comparison = frame_tolerance_comparison(a._frame, b._frame)
                assert comparison['passed'], comparison
                for key in a:
                    comparison = frame_tolerance_comparison(a[key], b[key])
                    assert comparison['passed'], comparison
                if first is not None:
                    pd.testing.assert_frame_equal(first[spec][mode]._frame, b._frame, check_exact=True)
        first = actual_groups


@pytest.mark.parametrize('variant', ['native', 'px', 'act'])
@pytest.mark.parametrize('definition', ['v3', 'v5'])
def test_native_encoded_response_actions_preserve_all_arrays_audits_and_reasons(native_settings, variant, definition):
    from test_formal_response_actions import inputs, KWARGS
    from algobench.formal_response_templates import build_response_action_table
    from algobench.formal_factor_input import FactorInputOptions
    lifecycle, prestate, edges = inputs(120)
    lifecycle['visible_has_add'] = np.arange(len(lifecycle))%2 == 0
    lifecycle['visible_initial_quantity'] = np.arange(len(lifecycle), dtype=np.int64)%3
    for column in ('abs_delta_t_seconds', 'replacement_submit_qty', 'directed_price_change_ticks'):
        edges.loc[edges.index[::13], column] = np.nan
    options = FactorInputOptions(public_order_behavior=variant != 'native', response_variant=variant,
        public_definition=definition)
    kwargs = dict(KWARGS, input_options=options)
    expected = build_response_action_table(lifecycle, prestate, edges, **kwargs)
    with pair_native_execution(native_settings):
        actual = build_response_action_table(lifecycle, prestate, edges, **kwargs)
    for a, b in zip(expected.action_arrays, actual.action_arrays, strict=True):
        result = frame_tolerance_comparison(pd.DataFrame({'value':a}), pd.DataFrame({'value':b}))
        assert result['passed'], result
    assert expected.audit_columns.keys() == actual.audit_columns.keys()
    for name in expected.audit_columns:
        result = frame_tolerance_comparison(pd.DataFrame({'value':expected.audit_columns[name]}),
            pd.DataFrame({'value':actual.audit_columns[name]}))
        assert result['passed'], (name, result)


@pytest.mark.parametrize('power', [.5, 1., 2.])
def test_native_response_time_preserves_boundaries_negative_intervals_and_nanosecond_floor(native_settings, power):
    from algobench.formal_response_engine import _response_time_kernel_hybrid_exact_array
    rng = np.random.default_rng(99401)
    shocks = rng.integers(-1, 10**10, 3007, dtype=np.int64)
    actions = rng.integers(-1, 10**10, 3007, dtype=np.int64)
    shocks[:8] = [0, 0, 999, 1000, 1001, 2*10**9+1, 3*10**9, -1]
    actions[:8] = [1, 0, 0, 0, 0, 1, 3*10**9, 0]
    arguments = dict(shock_timestamps_ns=shocks, action_timestamps_ns=actions,
        shock_sequences=rng.integers(0, 100, len(shocks), dtype=np.int64),
        action_sequences=rng.integers(0, 100, len(shocks), dtype=np.int64),
        theta_wall_seconds=.347, theta_events=13.2, p=power,
        boundary_start_ts_ns=0, boundary_end_ts_ns=3*10**9)
    expected = _response_time_kernel_hybrid_exact_array(**arguments)
    with pair_native_execution(native_settings):
        actual = _response_time_kernel_hybrid_exact_array(**arguments)
    result = frame_tolerance_comparison(pd.DataFrame({'kernel':expected}), pd.DataFrame({'kernel':actual}))
    assert result['passed'], result


def test_native_response_profiles_preserve_missing_lookup_and_shared_parameters(native_settings):
    from test_formal_response_engine import _empty_artifacts
    from algobench.formal_response_engine import build_pair_stock_context, ResponseBatchEvaluator, ResponseActionProfileSignature
    rng = np.random.default_rng(38177)
    evaluator = object.__new__(ResponseBatchEvaluator)
    evaluator.context = build_pair_stock_context(_empty_artifacts())
    rows = 1007
    spec = ResponseActionProfileSignature('replacement_action_profile_v1', c_price=.3,
        c_quantity_reduction=.7, c_queue_improvement=.4)
    specs = (spec, replace(spec, c_price=.9), replace(spec, calibration='distinct-output'))
    arguments = dict(signatures=specs, cancel_ids=rng.choice([3, 7, 999], rows),
        cancel_sequences=rng.choice([31, 71, 999], rows), replacement_ids=rng.choice([3, 7, 999], rows),
        directed_changes=rng.choice([np.nan, np.inf, -2., 0., 1.], rows),
        cancel_remaining=rng.choice([np.nan, np.inf, -1., 0., 10.], rows),
        replacement_quantities=rng.choice([np.nan, -1., 0., 5., 12.], rows))
    expected = evaluator._batch_action_profiles(**arguments)
    with pair_native_execution(native_settings):
        actual = evaluator._batch_action_profiles(**arguments)
    for signature in specs:
        assert frame_tolerance_comparison(pd.DataFrame(np.array(expected[signature]).T),
            pd.DataFrame(np.array(actual[signature]).T))['passed']


@pytest.mark.parametrize('code', ['000001', '600584'])
def test_fused_candidate_audit_hashes_and_calibration_histograms(native_settings, code):
    from algobench.formal_pair_native_stock import NativeCandidateCursor, NativePairReducerPlan
    from algobench.formal_pair_native_audit import NativeCandidateAudit
    from algobench.formal_pairing import (CandidateGateConfig, _candidate_record_batch,
        PairCandidateBatchView, PAIR_CANDIDATE_CANONICAL_COLUMNS)
    fixture = native_stock_fixture(code=code, count=173)
    orders, cancels, csr, quote, spread, projection = fixture
    os, cs = np.zeros(len(orders), np.int64), np.zeros(len(cancels), np.int64)
    config = CandidateGateConfig(pair_horizon_seconds=.003, quantity_gate_fraction=.1)
    metadata = dict(schema_version='pair_candidate_v5', date=orders.date, code=orders.code,
        raw_units_per_tick=quote.raw_units_per_tick, candidate_gate_config_hash=config.config_hash,
        candidate_policy_schema_version='fixed_candidate_policy_v1', candidate_policy_hash='policy',
        quantity_gate_fraction=config.quantity_gate_fraction, ordinary_price_hard_gate=False,
        quote_rule_sha256=quote.source_sha256)
    with pair_native_execution(native_settings):
        cursor = NativeCandidateCursor(orders, cancels, csr, order_segments=os, cancel_segments=cs,
            cancel_spreads=spread, tick_projection=projection, config=config)
        audit = NativeCandidateAudit(cursor, metadata, fingerprint=True,
            scale_contract={'theta_qty':('qty_log_distance_best','all_accepted'),
                'theta_events':('abs_delta_event_count','all_accepted')})
        expected, actual, all_values, all_sequences = [], [], [], []
        while not cursor.finished:
            hashes = np.empty(701, np.uint64)
            audit.native.library.pair_audit_hash_output(audit._handle, hashes.ctypes.data)
            chunk = cursor.next(701)
            audit.native.library.pair_audit_hash_output(audit._handle, None)
            if not len(chunk.cancel_positions): continue
            batch = _candidate_record_batch(orders, cancels, csr,
                cancel_positions=chunk.cancel_positions, replacement_positions=chunk.replacement_positions,
                cancel_segments=cs, order_segments=os, cancel_spreads=spread,
                wall_limit_ns=3_000_000, event_limit=None, candidate_gate_config=config,
                quote_tick_metadata=quote, indices_prefiltered=True, encode_arrow=False, tick_projection=projection)
            arrays = dict(batch.view_arrays)
            arrays.update(chunk.columns())
            arrays['quantity_distance_fraction'] = arrays['qty_gate_distance_fraction']
            arrays['ordinary_price_distance_ticks'] = arrays['price_gate_distance_ticks']
            for key in ('candidate_policy_schema_version', 'candidate_policy_hash'):
                arrays[key] = np.broadcast_to(np.asarray(metadata[key]), (len(chunk.cancel_positions),))
            view = PairCandidateBatchView.from_arrays(arrays, metadata=metadata)
            expected.append(np.frombuffer(view.pandas_row_hash_bytes(PAIR_CANDIDATE_CANONICAL_COLUMNS), np.uint64))
            actual.append(hashes[:len(chunk.cancel_positions)].copy())
            all_values.append(chunk.values.copy())
            all_sequences.append(chunk.modes & 1)
        np.testing.assert_array_equal(np.concatenate(actual), np.concatenate(expected))
        replacement, sequences, lanes, price, samples = audit.snapshot()
        assert sequences.sum() == sum(map(len, actual))
        assert price[:,0].sum() == lanes[:2].sum()
        assert np.all(price[:,1]+price[:,2] == price[:,0])
        from dataclasses import make_dataclass
        State = make_dataclass('State', ['candidate_count','sequence_counts','counts','histograms'])
        state = audit.calibration_state(State(0,{}, {}, {}))
        qty = np.log1p(np.concatenate(all_values, axis=1)[0])
        values, counts = np.unique(qty[qty > 0], return_counts=True)
        np.testing.assert_array_equal(state.histograms['theta_qty'][0], values)
        np.testing.assert_array_equal(state.histograms['theta_qty'][1], counts)
        audit.close(); cursor.close()


@pytest.mark.parametrize('score', ['summary', 'transforms', 'response', 'calibration', 'bbo_px', 'bbo_act', 'bbo_dual', 'bbo_full'])
@pytest.mark.parametrize('fingerprint', [False, True])
def test_formal_stream_native_fusion_preserves_counts_summary_and_winner_schema(native_settings, score, fingerprint):
    from algobench.formal_pair_stream import produce_pair_candidate_stream, PreparedPairCandidateInputs, PairStreamSummarySink
    from algobench.formal_pair_reducers import PairReducerSink, PairReductionPlan
    from algobench.formal_pairing import CandidateGateConfig
    fixture = native_stock_fixture(count=173)
    orders, cancels, csr, quote, spread, projection = fixture
    artifacts, response_plan = (stock_bbo_setup(fixture, variant='px' if score in ('bbo_dual', 'bbo_full') else score[4:])
        if score.startswith('bbo_') else stock_response_setup(fixture))
    if score.startswith('bbo_') and score != 'bbo_full':
        response_plan = replace(response_plan, bbo_support_only=True, bbo_whole_day_actions=True,
            bbo_record_action_diagnostics=True)
    event_prestate = artifacts.event_prestate.assign(spread_ticks_pre=200.)
    artifacts = replace(artifacts, event_prestate=event_prestate)
    config = CandidateGateConfig(pair_horizon_seconds=.003, quantity_gate_fraction=1.)
    plan = response_plan if score == 'response' or score.startswith('bbo_') else PairReductionPlan.from_parameter_specs([(spec.base_logic, spec.params) for spec in stock_transform_specs()])
    dual_outputs = []
    def run(settings):
        with pair_native_execution(settings):
            summary = PairStreamSummarySink(compute_logical_fingerprint=fingerprint)
            sink = PairReducerSink(plan, response_execution_mode='optimized') if score in ('transforms', 'response') or score.startswith('bbo_') else None
            calibration, diagnostics = [], []
            if score == 'bbo_dual':
                from algobench.formal_sse_calibration import _PublicDualVariantReducer
                from algobench.formal_bbo_matching import BboWindowFeatureCache
                sink = _PublicDualVariantReducer(plan, window_features=BboWindowFeatureCache(maximum_bytes=64*1024**2))
            if score == 'calibration':
                from run_sse_public340_calibration import SpecialGapSink
                diagnostics = [SpecialGapSink()]
                from run_open5m_kernel_calibration_szse_history import _StreamingCalibrationSummarySink
                contract = {'theta_qty':('qty_log_distance_best','all_accepted'),
                    'theta_events':('abs_delta_event_count','all_accepted'),
                    'theta_wall':('abs_delta_t_seconds','all_accepted'),
                    'theta_price':('price_gate_distance_ticks','ordinary_limit_only'),
                    'theta_marketability':('special_marketability_tick_gap','special_or_marketable_only')}
                calibration = [_StreamingCalibrationSummarySink('.', run_id='unit', date=orders.date, code=orders.code,
                    config=SimpleNamespace(scale_contract=contract, scale_names=tuple(contract)))]
            if sink is not None: sink.bind_context(artifacts)
            result = produce_pair_candidate_stream(artifacts.lifecycle, event_prestate,
                sinks=[summary]+([sink] if sink is not None else [])+calibration+diagnostics, max_wall_seconds=.003,
                candidate_gate_config=config, quote_tick_metadata=quote,
                prepared_inputs=PreparedPairCandidateInputs(orders, cancels, csr))
            if score == 'bbo_dual': dual_outputs.append(sink.act_bbo_results)
            if sink is not None and settings.fused_stock:
                assert sink.telemetry_details()['special_gap_audited_rows'] == result.stats.accepted_pair_count
            return result
    expected = run(PairNativeExecution())
    partitioned = replace(native_settings, fused_stock=True, minimum_parallel_rows=1)
    actual = run(replace(partitioned, direct_stock=True))
    for name in ('order_count','valid_cancel_count','raw_pair_count','basic_rejected_count','overlap_checked_count',
            'accepted_pair_count','replace_first_live_count','replace_first_traded_count','segment_rejected_count',
            'missing_segment_rejected_count','pair_qty_gate_rejected_count','pair_limit_price_gate_rejected_count',
            'pair_special_price_unobservable_rejected_count','pair_gate_accepted_count',
            'pair_quantity_unobservable_rejected_count','pair_quantity_distance_rejected_count'):
        assert getattr(expected.stats,name) == getattr(actual.stats,name), name
    np.testing.assert_array_equal(expected.sink_results[0].replacement_order_ids, actual.sink_results[0].replacement_order_ids)
    for name in ('ordinary','special_or_marketable'):
        for key in ('checked_rows','observable_rows','unobservable_rows','raw_distance_sum','raw_distance_max',
                'raw_price_distance_histogram','normalized_tick_distance_histogram'):
            assert expected.telemetry.price_tick_telemetry[name][key] == actual.telemetry.price_tick_telemetry[name][key], (name,key)
    if score == 'calibration':
        assert expected.sink_results[2] == actual.sink_results[2]
        assert frame_tolerance_comparison(pd.DataFrame([expected.sink_results[1].summary]),
            pd.DataFrame([actual.sink_results[1].summary]))['passed']
    if score in ('transforms', 'response') or score.startswith('bbo_'):
        before, after = expected.sink_results[1], actual.sink_results[1]
        stock = after.telemetry_details['native_pair_engine']['stock_parallel']
        assert stock.get('direct_stock', False) is (not fingerprint)
        for key in before.local_best:
            comparison = frame_tolerance_comparison(before.local_best[key],after.local_best[key])
            assert comparison['passed'], comparison
        for key in before.transformed_local_best:
            comparison = frame_tolerance_comparison(before.transformed_local_best[key],after.transformed_local_best[key])
            assert comparison['passed'], comparison
    if score.startswith('bbo_'):
        before, after = expected.sink_results[1], actual.sink_results[1]
        for identity in before.bbo_results:
            a, b = before.bbo_results[identity], after.bbo_results[identity]
            if score == 'bbo_full':
                assert frame_tolerance_comparison(a.matches, b.matches)['passed']
            else:
                assert frame_tolerance_comparison(pd.DataFrame(a.event_best.T), pd.DataFrame(b.event_best.T))['passed']
            for name in ('positive_response_candidates', 'penalty_rejected_candidates', 'matching_graph_edges'):
                assert a.telemetry[name] == b.telemetry[name]
    if score == 'bbo_dual':
        for identity in dual_outputs[0]:
            a,b = dual_outputs[0][identity], dual_outputs[1][identity]
            assert frame_tolerance_comparison(pd.DataFrame(a.event_best.T),pd.DataFrame(b.event_best.T))['passed']
            assert a.telemetry['positive_response_candidates'] == b.telemetry['positive_response_candidates']
    again = run(partitioned)
    assert actual.sink_results[0].logical_fingerprint == again.sink_results[0].logical_fingerprint
    if score in ('transforms', 'response') or score.startswith('bbo_'):
        direct, merged = actual.sink_results[1], again.sink_results[1]
        for direct_frames, merged_frames in ((direct.local_best, merged.local_best),
                                             (direct.transformed_local_best, merged.transformed_local_best)):
            for key, frame in direct_frames.items():
                pd.testing.assert_frame_equal(frame, merged_frames[key], check_exact=True)
        for key, left in direct.bbo_results.items():
            right = merged.bbo_results[key]
            pd.testing.assert_frame_equal(left.matches, right.matches, check_exact=True)
            np.testing.assert_array_equal(left.best_positive.view(np.uint64), right.best_positive.view(np.uint64))



def test_native_stock_fixed_partitions_preserve_groups_bursts_and_thread_bits(native_settings, tmp_path):
    from algobench.formal_pair_native_stock import NativeCandidateCursor, NativePairReducerPlan
    from algobench.formal_pair_native_parallel import run_native_partitions
    from algobench.formal_pair_native_audit import NativeCandidateAudit
    from algobench.formal_pair_reducers import GroupReductionSpec, BurstReductionSpec
    from algobench.formal_pairing import CandidateGateConfig
    from snapshot.resource_ledger import ResourceLedger
    fixture = native_stock_fixture(count=373)
    orders, cancels, csr, quote, spread, projection = fixture
    os, cs = np.zeros(len(orders), np.int64), np.zeros(len(cancels), np.int64)
    signatures, displayed = local_stock_signatures(), np.arange(len(orders))%3 != 0
    groups = (GroupReductionSpec(signatures[0],2), GroupReductionSpec(signatures[3],5))
    bursts = (BurstReductionSpec(signatures[0]),BurstReductionSpec(signatures[3]))
    config = CandidateGateConfig(pair_horizon_seconds=.003, quantity_gate_fraction=1.)
    expected = reference_pair_stock(fixture, config, os, cs, signatures, displayed, groups, bursts)
    first = None
    ledger = ResourceLedger(str(tmp_path/'ledger'),16,16*1024**3)
    for threads,partition_bytes,profile in ((1,0,False),(4,0,False),(8,0,False),(16,0,False),
            (16,2*1024**3,False),(1,0,True),(16,0,True)):
        with ledger.acquire(1, 2*1024**3, label='stock-parent'):
            with pair_native_execution(replace(native_settings, threads=threads, ledger=ledger, minimum_parallel_rows=1,
                    logical_partitions=16, partition_state_bytes=partition_bytes, profile_components=profile)):
                cursor = NativeCandidateCursor(orders,cancels,csr,order_segments=os,cancel_segments=cs,
                    cancel_spreads=spread,tick_projection=projection,config=config)
                audit = NativeCandidateAudit(cursor, {'raw_units_per_tick':quote.raw_units_per_tick})
                plan = NativePairReducerPlan(cursor,signatures,group_specs=groups,burst_specs=bursts,
                    order_displayed=displayed,state_budget=1024**3)
                counts, _, _, _, telemetry = run_native_partitions(plan,audit,[])
                indices, values = plan.snapshot()
                actual = native_local_frames(fixture,signatures,indices,values), plan.group_views(), plan.burst_evidence()
                assert telemetry['actual_workers'] == (3 if partition_bytes else threads)
                assert telemetry['logical_partitions'] == 16
                if profile:
                    assert all(p['components']['batch_count'] > 0 for p in telemetry['partitions'])
                    assert all(v['cpu_seconds'] >= 0 for p in telemetry['partitions']
                        for v in p['components']['stages'].values())
                np.testing.assert_array_equal(counts[:14],expected[2][:14])
                for a,b in zip(expected[0],actual[0]): assert frame_tolerance_comparison(a,b)['passed']
                for spec in groups:
                    for a,b in zip(expected[1][spec],actual[1][spec]):
                        assert frame_tolerance_comparison(a._frame,b._frame)['passed']
                for spec in bursts:
                    assert frame_tolerance_comparison(burst_frame(expected[3][spec]),burst_frame(actual[2][spec]))['passed']
                import pyarrow as pa
                def bytes_of(frame):
                    table = pa.Table.from_pandas(frame, preserve_index=False)
                    output = pa.BufferOutputStream()
                    with pa.ipc.new_stream(output,table.schema) as writer: writer.write_table(table)
                    return output.getvalue().to_pybytes()
                bits = [bytes_of(frame) for frame in actual[0]]
                bits += [bytes_of(view._frame) for pair in actual[1].values() for view in pair]
                bits += [bytes_of(burst_frame(evidence)) for evidence in actual[2].values()]
                if first is None: first = bits
                else: assert bits == first
                plan.close(); audit.close(); cursor.close()
        assert ledger.snapshot()['active_slots'] == 0


def test_streamed_bbo_partitions_preserve_sources_hashes_groups_and_thread_bits(native_settings,tmp_path):
    import hashlib
    from algobench.formal_pair_native_stock import NativeCandidateCursor,NativePairReducerPlan
    from algobench.formal_pair_native_parallel import run_native_partitions
    from algobench.formal_pair_native_audit import NativeCandidateAudit
    from algobench.formal_pair_native_bbo import NativeBboBundle
    from algobench.formal_bbo_matching import BboResponseCollector
    from algobench.formal_pair_reducers import GroupReductionSpec,BurstReductionSpec
    from algobench.formal_pairing import CandidateGateConfig
    from snapshot.resource_ledger import ResourceLedger
    from benchmark_pair_native_stock import frame_bit_identity
    fixture = native_stock_fixture(count=373,two_cancels=True)
    orders,cancels,csr,quote,spread,projection = fixture
    artifacts,specs = stock_bbo_setup(fixture,event_count=103)
    config = CandidateGateConfig(pair_horizon_seconds=.003,quantity_gate_fraction=1.)
    os,cs = np.zeros(len(orders),np.int64),np.zeros(len(cancels),np.int64)
    metadata = dict(schema_version='pair_candidate_v5',date=orders.date,code=orders.code,
        raw_units_per_tick=quote.raw_units_per_tick,candidate_gate_config_hash=config.config_hash,
        candidate_policy_schema_version='fixed_candidate_policy_v1',candidate_policy_hash='policy',
        quantity_gate_fraction=config.quantity_gate_fraction,ordinary_price_hard_gate=False,quote_rule_sha256=quote.source_sha256)
    ledger = ResourceLedger(str(tmp_path/'ledger'),16,16*1024**3)
    first = None
    for threads,graph_limit,profile in ((1,0,False),(1,4096,False),(4,4096,False),(16,4096,False),
            (1,0,True),(1,4096,True),(16,4096,True)):
        with ledger.acquire(1,2*1024**3,label='stock-parent'),pair_native_execution(replace(native_settings,
                threads=threads,ledger=ledger,minimum_parallel_rows=1,partition_graph_bytes=graph_limit,
                profile_components=profile)):
            cursor = NativeCandidateCursor(orders,cancels,csr,order_segments=os,cancel_segments=cs,
                cancel_spreads=spread,tick_projection=projection,config=config)
            audit = NativeCandidateAudit(cursor,metadata,fingerprint=True)
            collectors = [BboResponseCollector(artifacts,spec.params) for spec in specs.bbo_specs]
            bundle = NativeBboBundle(cursor,specs.signatures,specs.bbo_specs,collectors)
            plan = NativePairReducerPlan(cursor,specs.signatures,bbos=bundle,
                group_specs=(GroupReductionSpec(specs.signatures[0],2),),
                burst_specs=(BurstReductionSpec(specs.signatures[0]),),state_budget=1024**3)
            summary = SimpleNamespace(_fingerprint_hasher=hashlib.sha256())
            counts,calls,_,_,telemetry = run_native_partitions(plan,audit,[summary])
            indices,scores = plan.snapshot()
            chunks = list(plan.bbo_graph_chunks(0))
            data = np.concatenate([value[0] for value in chunks],axis=1)
            values = np.concatenate([value[1] for value in chunks])
            order = np.lexsort(data[:3][::-1])
            result = plan.bbo_results()[0]
            bits = [counts[:14].tobytes(),indices.tobytes(),scores.tobytes(),summary._fingerprint_hasher.hexdigest(),
                data[:,order].tobytes(),values[order].tobytes(),frame_bit_identity(result.matches),result.best_positive.tobytes()]
            bits.append(tuple(result.telemetry[name] for name in ('positive_response_candidates',
                'penalty_rejected_candidates','matching_graph_edges','matched_edges')))
            bits += [frame_bit_identity(view._frame) for pair in plan.group_views().values() for view in pair]
            bits += [frame_bit_identity(burst_frame(rows)) for rows in plan.burst_evidence().values()]
            if first is None: first = bits
            else: assert bits == first
            if graph_limit:
                assert telemetry['streamed_bbo_graphs'] and calls > telemetry['logical_partitions']
            plan.close();audit.close();bundle.close();cursor.close()
        assert ledger.snapshot()['active_slots'] == 0
