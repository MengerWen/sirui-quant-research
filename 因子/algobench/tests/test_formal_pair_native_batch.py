"""同生产批次、同剪枝和同数组内核的原生对照。"""
from dataclasses import replace
import os
import ctypes as ct

import numpy as np
import pytest

from algobench.formal_pair_native import PairNativeExecution, pair_native_execution


@pytest.mark.parametrize('backend', ['capsule', 'svml'])
def test_frozen_math_loops_preserve_vector_results_and_scalar_power_stride(backend):
    from algobench.formal_pair_native import current_native_library
    from algobench.formal_pair_native_batch import numpy_math_loops, _NumpyLoop

    if backend == 'svml':
        path = os.environ.get('PAIR_NATIVE_TEST_BUILD')
        if not path:
            pytest.skip('requires a pair build linked to the frozen SVML sources')
        with pair_native_execution(PairNativeExecution(enabled=True, build_manifest=path)):
            native = current_native_library()
            if native.frozen_math_loops is None:
                pytest.skip('requires a pair build linked to the frozen SVML sources')
            loops, keepalive = numpy_math_loops(include_expm1=True)
        assert keepalive == (native,)
    else:
        loops, keepalive = numpy_math_loops(include_expm1=True)
        assert len(keepalive) == 5
    prototype = ct.CFUNCTYPE(ct.c_int, ct.c_void_p, ct.POINTER(ct.c_void_p),
        ct.POINTER(ct.c_ssize_t), ct.POINTER(ct.c_ssize_t), ct.c_void_p)
    values = np.linspace(.001, .999, 65537)
    operations = ((0, np.exp, -730. * values, None), (1, np.log, 200. * values, None),
                  (2, np.sqrt, values, None), (4, np.expm1, -100. * values, None))
    power_values = values.copy()
    power_values[-3:] = [-np.inf, -0., np.inf]
    operations += tuple((3, np.power, power_values, p) for p in (0., .5, .7, 1., 2., -1.))
    for index, operation, source, exponent in operations:
        for size in (1, 3, 65537):
            batch = source[-size:]
            actual = batch.copy()
            power = ct.c_double(exponent) if exponent is not None else None
            addresses = [actual.ctypes.data, ct.addressof(power), actual.ctypes.data] if operation.nin == 2 else [actual.ctypes.data] * 2
            strides = (ct.c_ssize_t * len(addresses))(*((8, 0, 8) if operation.nin == 2 else (8, 8)))
            info = _NumpyLoop.from_address(loops[index])
            with np.errstate(invalid='ignore', divide='ignore'):
                assert prototype(info.loop)(info.context, (ct.c_void_p * len(addresses))(*addresses),
                    (ct.c_ssize_t * 1)(size), strides, info.auxdata) == 0
                expected = operation(batch, exponent) if operation.nin == 2 else operation(batch)
            np.testing.assert_array_equal(actual.view(np.uint64), expected.view(np.uint64))


@pytest.mark.parametrize('rows', [0, 1, 17, 1007, 65537])
@pytest.mark.parametrize('power', [.5, 1., 1.3])
@pytest.mark.parametrize('producer_codes', [False, True])
def test_production_scores_preserve_cached_component_and_selection_bits(aligned, rows, power, producer_codes):
    from test_formal_pair_native import columns, signature
    from algobench.formal_pair_native import score_many
    from algobench.formal_pair_reducers import PairReducerSink
    data = columns(rows)
    specs = [replace(signature(), sequence=sequence, p=power, include_price=price,
        w_t=.7, w_q=.3, w_p=1.7, quantity_gate_fraction=.1)
        for sequence in ('seq_both', 'seq_cancel_first', 'seq_replace_first') for price in (True, False)]
    specs.extend((replace(specs[0], w_t=1., w_p=1.), replace(specs[0], quantity_gate_fraction=-1.)))
    codes = None
    if producer_codes:
        positions = np.arange(rows)
        codes = (np.where(positions % 3, np.int8(1), np.int8(2)),
            np.where(positions % 2, np.int8(2), np.int8(1)))
        for value in codes:
            value.setflags(write=False)
    with pair_native_execution(aligned):
        actual = score_many(data, specs, _producer_codes=codes)
    cache = {}
    for spec in specs:
        mask = np.ones(rows, bool) if spec.sequence == 'seq_both' else data['sequence_mode'] == spec.sequence[4:]
        expected = PairReducerSink._score_view_signature_arrays(None, None, spec,
            projected_columns={name: values[mask] for name, values in data.items()}, component_cache=cache)
        for name, values in actual[spec].items():
            np.testing.assert_array_equal(values[mask].view(np.uint64), expected.array(name).view(np.uint64))
            np.testing.assert_array_equal(values[~mask].view(np.uint64), np.full((~mask).sum(), np.nan).view(np.uint64))
        if not spec.include_price:
            np.testing.assert_array_equal(actual[spec]['price_similarity'].view(np.uint64), np.full(rows, np.nan).view(np.uint64))


def test_production_auxiliary_codes_follow_view_selection_without_entering_the_schema():
    from algobench.formal_pairing import PairCandidateBatchView
    ids = np.arange(7, dtype=np.int64) + 2**62
    codes = (np.array([1, 2, 2, 1, 1, 2, 1], np.int8), np.array([2, 2, 1, 1, 2, 1, 1], np.int8))
    view = PairCandidateBatchView.from_arrays({'replacement_order_id': ids}, metadata={}, _native_score_codes=codes)
    plain = PairCandidateBatchView.from_arrays({'replacement_order_id': ids}, metadata={})
    assert view.column_names == plain.column_names == ('replacement_order_id',)
    assert view.pandas_row_hash_bytes(view.column_names) == plain.pandas_row_hash_bytes(plain.column_names)
    mask = np.array([True, False, True, False, False, True, False])
    for child, positions in ((view.slice(1, 4), np.arange(1, 5)), (view.select(mask), np.flatnonzero(mask))):
        np.testing.assert_array_equal(child.array('replacement_order_id'), ids[positions])
        for actual, source in zip(child._native_score_codes, codes, strict=True):
            np.testing.assert_array_equal(actual, source[positions])
            assert not actual.flags.writeable
    assert np.shares_memory(view.slice(1, 4)._native_score_codes[0], codes[0])
    assert plain._native_score_codes is None


def test_auxiliary_score_codes_cover_a_full_production_batch(aligned):
    test_production_scores_preserve_cached_component_and_selection_bits(
        replace(aligned, maximum_workspace_bytes=1024**3), 1_000_003, 1., True)


@pytest.mark.parametrize('codes', [(np.ones(2, np.int8),), (np.ones(1, np.int8),)*2, (np.ones(2, np.int64),)*2])
def test_auxiliary_codes_require_the_same_typed_row_axis(codes):
    from algobench.formal_pairing import PairCandidateBatchView
    with pytest.raises(ValueError, match='native score codes'):
        PairCandidateBatchView.from_arrays({'replacement_order_id': np.arange(2)}, metadata={}, _native_score_codes=codes)


@pytest.mark.parametrize('invalid', ['dtype', 'shape', 'value', 'mutable'])
def test_producer_score_inputs_reject_invalid_auxiliary_lanes(aligned, invalid):
    from test_formal_pair_native import columns, signature
    from algobench.formal_pair_native import score_many
    first = np.ones(17, np.int64 if invalid == 'dtype' else np.int8)
    if invalid == 'shape':
        first = first[:, None]
    if invalid == 'value':
        first[0] = 0
    if invalid != 'mutable':
        first.setflags(write=False)
    second = np.ones(17, np.int8)
    second.setflags(write=False)
    with pair_native_execution(aligned), pytest.raises(ValueError, match='producer score codes'):
        score_many(columns(17), [signature()], _producer_codes=(first, second))


@pytest.mark.parametrize('column', ['sequence_mode', 'price_gate_lane'])
def test_generic_score_inputs_keep_label_validation(aligned, column):
    from test_formal_pair_native import columns, signature
    from algobench.formal_pair_native import score_many
    data = columns(17)
    data[column][0] = 'unknown'
    with pair_native_execution(aligned), pytest.raises(ValueError, match='invalid .* lane'):
        score_many(data, [signature()])


@pytest.mark.parametrize('invalid', ['later_sequence', 'later_scale', 'next_batch'])
def test_price_validation_covers_each_sequence_signature_and_batch(aligned, invalid):
    from test_formal_pair_native import columns, signature
    from algobench.formal_pair_native import score_many
    data = columns(17)
    first = replace(signature(), sequence='seq_cancel_first', include_price=True)
    specs = [first, first, replace(first, sequence='seq_replace_first')]
    with pair_native_execution(aligned):
        if invalid == 'later_sequence':
            data['price_gate_distance_ticks'][0] = -1.
            with pytest.raises(ValueError, match='limit distance'):
                score_many(data, specs)
        elif invalid == 'later_scale':
            specs.append(replace(first, theta_marketability_ticks=None))
            with pytest.raises(ValueError, match='marketability scale'):
                score_many(data, specs)
        else:
            score_many(data, specs)
            data['price_gate_distance_ticks'][2] = -1.
            with pytest.raises(ValueError, match='limit distance'):
                score_many(data, specs)


@pytest.mark.parametrize('scoring', [False, True])
def test_production_labels_follow_scoring_consumers_and_preserve_generic_entry_bits(aligned, monkeypatch, scoring):
    from test_formal_pair_native import native_stock_fixture, stock_response_setup
    from algobench import formal_pairing as pairing
    from algobench.formal_pair_stream import produce_pair_candidate_stream, PreparedPairCandidateInputs, PairStreamSummarySink
    from algobench.formal_pair_reducers import PairReducerSink
    from benchmark_pair_native_stock import compare_streams, stream_bit_identity
    fixture = native_stock_fixture(count=173)
    orders, cancels, csr, quote = fixture[:4]
    artifacts, plan = stock_response_setup(fixture)
    prestate = artifacts.event_prestate.assign(spread_ticks_pre=200.)
    artifacts = replace(artifacts, event_prestate=prestate)
    original = pairing._candidate_record_batch

    class Capture:
        result = None
        def __init__(self):
            self.present = []
        def begin(self, **kwargs):
            pass
        def consume_view(self, view):
            codes = view._native_score_codes
            self.present.append(codes is not None)
            if codes is not None:
                np.testing.assert_array_equal(codes[0], np.where(view.array('sequence_mode') == 'cancel_first', 1, 2))
                np.testing.assert_array_equal(codes[1], np.where(view.array('price_gate_lane') == 'limit_tick', 1, 2))
                assert all(not value.flags.writeable for value in codes)
        def finish(self, **kwargs):
            pass

    def run(settings, *, generic=False):
        def build(*args, **kwargs):
            kwargs['prepare_native_score_codes'] = False
            return original(*args, **kwargs)
        with pair_native_execution(settings), monkeypatch.context() as patch:
            if generic:
                patch.setattr(pairing, '_candidate_record_batch', build)
            capture = Capture()
            sinks = [PairStreamSummarySink(), capture]
            sink = PairReducerSink(plan, response_execution_mode='optimized') if scoring else None
            if sink is not None:
                sink.bind_context(artifacts)
                sinks.append(sink)
            result = produce_pair_candidate_stream(artifacts.lifecycle, prestate, sinks=sinks,
                max_wall_seconds=.003, candidate_gate_config=pairing.CandidateGateConfig(
                    pair_horizon_seconds=.003, quantity_gate_fraction=1.), quote_tick_metadata=quote,
                prepared_inputs=PreparedPairCandidateInputs(orders, cancels, csr))
            assert result.stats.accepted_pair_count > 0 and capture.present
            assert all(value == bool(settings.enabled and scoring and not generic) for value in capture.present)
            if sink is not None and settings.enabled:
                telemetry = sink.telemetry_details()['native_pair_engine']
                assert telemetry['producer_code_calls'] == (0 if generic else telemetry['score_calls'])
            return result

    expected, actual, generic = run(PairNativeExecution()), run(aligned), run(aligned, generic=True)
    assert all(value['passed'] for value in compare_streams(expected, actual))
    assert stream_bit_identity(actual) == stream_bit_identity(generic)


@pytest.mark.parametrize('quantity_fraction', [None, 0., .1, 1.])
@pytest.mark.parametrize('projected', [False, True])
def test_production_gates_preserve_observable_math_bits(aligned, quantity_fraction, projected):
    from dataclasses import fields
    from test_formal_pair_native import gate_inputs
    from algobench.formal_pairing import _evaluate_candidate_gates_vectorized
    orders, cancels, arguments = gate_inputs(quantity_fraction, 5, projected, rows=65537)
    expected = _evaluate_candidate_gates_vectorized(orders, cancels, **arguments)
    with pair_native_execution(aligned):
        actual = _evaluate_candidate_gates_vectorized(orders, cancels, **arguments)
    for field in fields(expected):
        a, b = getattr(expected, field.name), getattr(actual, field.name)
        if isinstance(a, np.ndarray) and a.dtype == np.float64:
            np.testing.assert_array_equal(a.view(np.uint64), b.view(np.uint64), err_msg=field.name)
        else:
            np.testing.assert_array_equal(a, b, err_msg=field.name)


@pytest.fixture
def aligned():
    manifest = os.environ.get('PAIR_NATIVE_TEST_BUILD')
    if not manifest:
        pytest.skip('requires an explicitly frozen PAIR_NATIVE_TEST_BUILD')
    return PairNativeExecution(enabled=True, build_manifest=manifest, production_algorithms=True)


@pytest.mark.parametrize('changes', [dict(fused_stock=True), dict(threads=2), dict(logical_partitions=16)])
def test_production_algorithm_mode_requires_one_production_stream(changes):
    with pytest.raises(ValueError, match='one unpartitioned production stream'):
        PairNativeExecution(production_algorithms=True, **changes)


@pytest.mark.parametrize('dtype', [np.int32, np.int64])
def test_production_range_and_exclusion_kernels_match_current_batch_loops(aligned, dtype):
    from algobench.formal_pair_native_batch import response_range_winners, response_excluding_winners
    from algobench.formal_response_engine import (
        _time_weighted_range_winners_numba, _time_weighted_excluding_winners_numba,
    )
    rng = np.random.default_rng(291026)
    events, rules, size, blocks = 173, 2, 8, 22
    weighted = rng.choice([0., .25, .5, 1.], (2, rules, events))
    levels = np.full((5, 2, rules, blocks), -1, dtype=dtype)
    for level in range(len(levels)):
        for block in range(blocks):
            start, end = block*size, min(events, (block+(1 << level))*size)
            if start >= end:
                continue
            for side in range(2):
                for rule in range(rules):
                    values = weighted[side, rule, start:end]
                    levels[level, side, rule, block] = start + np.flatnonzero(values == values.max())[-1]
    ends = rng.integers(0, events+1, (2, 1001), dtype=np.int64)
    left, right = np.minimum(*ends), np.maximum(*ends)
    sides = rng.integers(0, 2, len(left), dtype=np.int8)
    offsets = np.arange(events+1, dtype=np.int64)
    triggers = rng.integers(0, 13, events, dtype=np.int64)
    cancel, replacement = rng.integers(0, 13, (2, len(left)), dtype=np.int64)
    for rule in range(rules):
        expected = _time_weighted_range_winners_numba(weighted, levels, left, right, sides, rule, size, events)
        excluded = _time_weighted_excluding_winners_numba(weighted, left, right, sides, cancel, replacement, offsets, triggers, rule)
        with pair_native_execution(aligned):
            actual = response_range_winners(weighted, levels, left, right, sides, rule, size, events)
            actual_excluded = response_excluding_winners(weighted, left, right, sides, cancel, replacement, offsets, triggers, rule)
        np.testing.assert_array_equal(expected, actual)
        np.testing.assert_array_equal(excluded, actual_excluded)


@pytest.mark.parametrize('own', [True, False])
@pytest.mark.parametrize('side', ['B', 'S'])
@pytest.mark.parametrize('power', [1., 2.])
@pytest.mark.parametrize('threshold', [0, 100_000])
def test_production_shared_bbo_preserves_counted_pruned_and_underflow_branches(aligned, monkeypatch, own, side, power, threshold):
    from test_formal_pair_native import test_bbo_shared_variants_match_supports_and_complete_counts
    test_bbo_shared_variants_match_supports_and_complete_counts(aligned, monkeypatch, own, side, power, threshold)


@pytest.mark.parametrize('seed', [0, 4, 11])
@pytest.mark.parametrize('penalty', [0., .125, np.nextafter(.125, 1.)])
def test_production_bbo_range_index_preserves_complete_float64_winners(aligned, seed, penalty):
    from test_formal_bbo_range_index import test_indexed_winners_equal_complete_float64_candidate_comparison
    with pair_native_execution(aligned):
        test_indexed_winners_equal_complete_float64_candidate_comparison(seed, penalty)


@pytest.mark.parametrize('own', [True, False])
def test_production_bbo_accumulator_branches_share_complete_graph_and_source_ordinals(aligned, monkeypatch, own):
    from test_formal_bbo_interval import test_indexed_and_interval_batches_share_exact_graph_winners_and_source_counts
    with pair_native_execution(aligned):
        test_indexed_and_interval_batches_share_exact_graph_winners_and_source_counts(own, monkeypatch)


@pytest.mark.parametrize('limit', [1, 7, 250000])
def test_production_f40_blocks_preserve_weight_bits_and_batch_counts(aligned, limit):
    from test_formal_f40_candidates import test_linear_features_preserve_order_counts_and_weight_bits
    with pair_native_execution(aligned):
        test_linear_features_preserve_order_counts_and_weight_bits(limit, (.019, 71.19, .101))


def test_production_stream_preserves_local_group_and_burst_outputs(aligned, tmp_path):
    from test_formal_pair_native import test_stream_sink_matches_current_python_winners_and_group_outputs
    test_stream_sink_matches_current_python_winners_and_group_outputs(aligned, tmp_path, None)


def test_production_stream_rejects_workspace_that_changes_batch_boundaries(aligned, tmp_path):
    from test_formal_pair_native import test_stream_sink_matches_current_python_winners_and_group_outputs
    with pytest.raises(MemoryError, match='production pair batch boundary'):
        test_stream_sink_matches_current_python_winners_and_group_outputs(aligned, tmp_path, 1)
