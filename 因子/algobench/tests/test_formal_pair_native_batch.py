"""同生产批次、同剪枝和同数组内核的原生对照。"""
from dataclasses import replace
import os
import ctypes as ct

import numpy as np
import pytest

from algobench.formal_pair_native import PairNativeExecution, pair_native_execution


def test_numpy_math_capsules_preserve_vector_results_and_scalar_power_stride():
    from algobench.formal_pair_native_batch import numpy_math_loops, _NumpyLoop
    loops, capsules = numpy_math_loops()
    prototype = ct.CFUNCTYPE(ct.c_int, ct.c_void_p, ct.POINTER(ct.c_void_p),
        ct.POINTER(ct.c_ssize_t), ct.POINTER(ct.c_ssize_t), ct.c_void_p)
    values = np.linspace(.001, .999, 65537)
    for index, operation in enumerate((np.exp, np.log, np.sqrt, np.power)):
        actual = values.copy()
        power = ct.c_double(.7)
        addresses = [actual.ctypes.data, ct.addressof(power), actual.ctypes.data] if operation.nin == 2 else [actual.ctypes.data]*2
        strides = (ct.c_ssize_t*len(addresses))(*((8, 0, 8) if operation.nin == 2 else (8, 8)))
        info = _NumpyLoop.from_address(loops[index])
        assert prototype(info.loop)(info.context, (ct.c_void_p*len(addresses))(*addresses),
            (ct.c_ssize_t*1)(len(values)), strides, info.auxdata) == 0
        expected = operation(values, .7) if operation.nin == 2 else operation(values)
        np.testing.assert_array_equal(actual.view(np.uint64), expected.view(np.uint64))
    assert len(capsules) == 4


@pytest.mark.parametrize('rows', [0, 1, 17, 1007, 65537])
@pytest.mark.parametrize('power', [.5, 1., 1.3])
def test_production_scores_preserve_cached_component_and_selection_bits(aligned, rows, power):
    from test_formal_pair_native import columns, signature
    from algobench.formal_pair_native import score_many
    from algobench.formal_pair_reducers import PairReducerSink
    data = columns(rows)
    specs = [replace(signature(), sequence=sequence, p=power, include_price=price,
        w_t=.7, w_q=.3, w_p=1.7, quantity_gate_fraction=.1)
        for sequence in ('seq_both', 'seq_cancel_first', 'seq_replace_first') for price in (True, False)]
    specs.extend((replace(specs[0], w_t=1., w_p=1.), replace(specs[0], quantity_gate_fraction=-1.)))
    with pair_native_execution(aligned):
        actual = score_many(data, specs)
    cache = {}
    for spec in specs:
        mask = np.ones(rows, bool) if spec.sequence == 'seq_both' else data['sequence_mode'] == spec.sequence[4:]
        expected = PairReducerSink._score_view_signature_arrays(None, None, spec,
            projected_columns={name: values[mask] for name, values in data.items()}, component_cache=cache)
        for name, values in actual[spec].items():
            np.testing.assert_array_equal(values[mask].view(np.uint64), expected.array(name).view(np.uint64))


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
