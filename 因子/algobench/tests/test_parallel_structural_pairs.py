from dataclasses import fields
import multiprocessing as mp
import os

import numpy as np
import pandas as pd
import pytest

from algobench.formal_bbo_matching import BboMatchingResult
from algobench.formal_pairing import PairCandidateBuildStats
from algobench.formal_parallel_structural_pairs import merge_shards, _freeze_input
from algobench.formal_parallel_structural_pairs import structural_cpu_slot, suspended_structural_cpu_slot
from algobench.formal_parallel_structural_pairs import (
    structural_cpu_capacity, set_structural_cpu_capacity, structural_pair_workers)


def _single_slot_child(root, queue):
    with structural_cpu_slot(root, capacity=1):
        queue.put("admitted")


def _active_capacity_child(root, queue):
    with structural_cpu_slot(root, capacity=16):
        queue.put('admitted')


def _extraction_child(root, queue):
    from algobench.formal_parallel_structural_pairs import structural_extraction_slots
    with structural_extraction_slots(root, capacity=4, parser_threads=2):
        queue.put(structural_cpu_capacity(root))


@pytest.mark.skipif(os.name != 'posix', reason='Linux共享取数与计算槽')
def test_date_extraction_reserves_parser_slots_serializes_and_restores_after_failure(tmp_path):
    import fcntl
    import queue as queues
    from algobench.formal_parallel_structural_pairs import structural_extraction_slots
    context = mp.get_context('fork')
    queue = context.Queue()
    child = None
    try:
        with pytest.raises(RuntimeError, match='source failure'):
            with structural_extraction_slots(tmp_path, capacity=4, parser_threads=2):
                assert structural_cpu_capacity(tmp_path) == 2
                with (tmp_path/'slot-03.lock').open('a+b') as handle:
                    with pytest.raises(BlockingIOError):
                        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                child = context.Process(target=_extraction_child, args=(tmp_path, queue))
                child.start()
                with pytest.raises(queues.Empty):
                    queue.get(timeout=.2)
                raise RuntimeError('source failure')
        assert queue.get(timeout=5) == 2
        child.join(timeout=5)
        assert child.exitcode == 0
        assert structural_cpu_capacity(tmp_path) == 4
    finally:
        if child is not None and child.is_alive():
            child.terminate(); child.join(timeout=5)
        queue.close()


@pytest.mark.skipif('fork' not in mp.get_all_start_methods(), reason='local Linux file locks and fork')
def test_active_capacity_reserves_parser_slots_and_releases_them_after_extraction(tmp_path):
    import queue as queues
    context = mp.get_context('fork')
    queue = context.Queue()
    set_structural_cpu_capacity(tmp_path, 1)
    with structural_cpu_slot(tmp_path, capacity=16):
        child = context.Process(target=_active_capacity_child, args=(tmp_path, queue))
        child.start()
        try:
            with pytest.raises(queues.Empty):
                queue.get(timeout=.2)
            set_structural_cpu_capacity(tmp_path, 2)
            assert queue.get(timeout=5) == 'admitted'
            child.join(timeout=5)
            assert child.exitcode == 0
        finally:
            if child.is_alive():
                child.terminate(); child.join(timeout=5)
    queue.close()


def test_pair_workers_follow_active_extraction_budget_and_long_stock_threshold(tmp_path):
    kwargs = dict(workers=16, min_rows=1_000_000, overlap_min_rows=100_000, cpu_slots=tmp_path)
    set_structural_cpu_capacity(tmp_path, 12)
    assert structural_cpu_capacity(tmp_path) == 12
    assert structural_pair_workers(50_000, **kwargs) == 1
    assert structural_pair_workers(317_434, **kwargs) == 4
    assert structural_pair_workers(1_000_001, **kwargs) == 4
    set_structural_cpu_capacity(tmp_path, 16)
    assert structural_pair_workers(317_434, **kwargs) == 1
    assert structural_pair_workers(1_000_001, **kwargs) == 16
    (tmp_path/'active_capacity').write_text('17')
    with pytest.raises(ValueError, match='sixteen-core'):
        structural_cpu_capacity(tmp_path)


def test_large_stock_can_use_the_remaining_parser_slots(tmp_path, monkeypatch):
    set_structural_cpu_capacity(tmp_path, 12)
    monkeypatch.setenv('SIRUI_STRUCTURAL_LARGE_STOCK_OVERLAP_WORKERS', '16')
    options = dict(workers=16, min_rows=1_000_000, overlap_min_rows=100_000, cpu_slots=tmp_path)
    assert structural_pair_workers(1_252_879, **options) == 12
    assert structural_pair_workers(100_000, **options) == 4
    monkeypatch.setenv('SIRUI_STRUCTURAL_STREAM_F40', '1')
    assert structural_pair_workers(1_252_879, **options) == 11
    monkeypatch.setenv('SIRUI_STRUCTURAL_LARGE_STOCK_OVERLAP_WORKERS', '6')
    assert structural_pair_workers(1_252_879, **options) == 6
    monkeypatch.setenv('SIRUI_STRUCTURAL_LARGE_STOCK_OVERLAP_WORKERS', '17')
    with pytest.raises(ValueError, match='sixteen-core'):
        structural_pair_workers(1_252_879, **options)


def test_streaming_archive_has_a_reserved_slot_inside_the_long_stock_budget(tmp_path, monkeypatch):
    monkeypatch.setenv('SIRUI_STRUCTURAL_STREAM_F40','1')
    monkeypatch.setenv('SIRUI_STRUCTURAL_CPU_SLOT_CAPACITY','16')
    assert structural_pair_workers(2_000_000,workers=16,min_rows=1_000_000,
        overlap_min_rows=100_000,cpu_slots=tmp_path) == 15


@pytest.mark.skipif("fork" not in mp.get_all_start_methods(), reason="local Linux file locks and fork")
def test_waiting_parent_releases_its_slot_before_fork_and_reacquires_before_reduce(tmp_path):
    context = mp.get_context("fork")
    queue = context.Queue()
    root = tmp_path/"cpu_slots"
    with structural_cpu_slot(root, capacity=1):
        with suspended_structural_cpu_slot():
            child = context.Process(target=_single_slot_child, args=(root, queue))
            child.start()
            try:
                assert queue.get(timeout=5) == "admitted"
                child.join(timeout=5)
                assert child.exitcode == 0
            finally:
                if child.is_alive():
                    child.terminate(); child.join(timeout=5)
        assert root.is_dir()
    queue.close()


def _stats(count):
    values = {field.name: 0 for field in fields(PairCandidateBuildStats)}
    values.update(order_count=3, valid_cancel_count=2, raw_pair_count=count,
        overlap_checked_count=count, accepted_pair_count=count, candidate_row_count=count,
        pair_gate_accepted_count=count, max_raw_pair_count=count)
    return PairCandidateBuildStats(**values)


@pytest.mark.parametrize('count', [2, 4, 8, 15, 16])
def test_shards_merge_event_maxima_and_exact_candidate_counts_before_weighting(count):
    patterns = [np.array([[.1, .7], [.3, .1]]), np.array([[.4, .2], [.2, .8]])]
    maxima = [patterns[index % 2] for index in range(count)]
    shards = []
    for i, best in enumerate(maxima):
        telemetry = dict(registered_logic="own", observable_transition_candidates=11,
            positive_response_candidates=7, penalty_rejected_candidates=0, matching_graph_edges=0,
            matched_edges=0, response_seconds=1., matching_seconds=0., action_diagnostics={})
        frame = pd.DataFrame(dict(cancel_order_id=[i + 1], cancel_seq=[10 + i],
            replacement_order_id=[4], replacement_submit_seq=[30], edge_score=[.5], abs_delta_t_seconds=[.1]))
        shards.append(dict(index=i, stats=_stats(1), local_best={"signature": frame},
            bbo_results={"own": BboMatchingResult(pd.DataFrame(), best[best > 0], telemetry, best)}, telemetry_counts={},
            telemetry_details=dict(special_gap_audited_rows=1, special_positive_gap_edges=i % 2)))
    stats, result = merge_shards(shards[::-1])
    assert stats.order_count == 3 and stats.valid_cancel_count == 2 and stats.accepted_pair_count == count
    expected = np.maximum.reduce(maxima)
    np.testing.assert_array_equal(result.bbo_results["own"].best_positive.view(np.uint64), expected[expected > 0].view(np.uint64))
    assert result.bbo_results["own"].telemetry["positive_response_candidates"] == count * 7
    assert result.bbo_results["own"].telemetry["observable_transition_candidates"] == 11
    assert result.local_best["signature"].cancel_order_id.tolist() == list(range(1, count+1))
    assert result.telemetry_details["special_positive_gap_edges"] == count // 2
    assert result.telemetry_details["special_gap_audited_rows"] == count
    del shards[0]["telemetry_details"]
    assert merge_shards(shards)[1].telemetry_details["special_positive_gap_edges"] is None
    assert not result.bbo_results["own"].event_best.flags.writeable
    with pytest.raises(ValueError, match="inventory"):
        merge_shards(shards[:1] + shards[:1])


def test_fork_inputs_are_read_only_and_private_response_state_stays_writable():
    source = np.array([1., 2.])
    frame = pd.DataFrame({"value": [3., 4.]})
    _freeze_input({"source": source, "frame": frame})
    assert not source.flags.writeable and not frame.value.to_numpy().flags.writeable
    private = np.zeros_like(source)
    private[0] = 7.
    assert private.flags.writeable


def test_structural_shard_has_private_progress_context():
    from snapshot.scheduler import _ACTIVE_WORKER_PROGRESS
    from algobench.formal_parallel_structural_pairs import _initialize_structural_shard
    parent = object()
    token = _ACTIVE_WORKER_PROGRESS.set(parent)
    try:
        _initialize_structural_shard()
        assert _ACTIVE_WORKER_PROGRESS.get() is None
    finally:
        _ACTIVE_WORKER_PROGRESS.reset(token)
