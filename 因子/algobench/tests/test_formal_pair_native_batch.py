"""同生产批次、同剪枝和同数组内核的原生对照。"""
from dataclasses import replace
import os

import numpy as np
import pytest

from algobench.formal_pair_native import PairNativeExecution, pair_native_execution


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
