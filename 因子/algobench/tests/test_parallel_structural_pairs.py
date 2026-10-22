from dataclasses import fields
import multiprocessing as mp

import numpy as np
import pandas as pd
import pytest

from algobench.formal_bbo_matching import BboMatchingResult
from algobench.formal_pairing import PairCandidateBuildStats
from algobench.formal_parallel_structural_pairs import merge_shards, _freeze_input
from algobench.formal_parallel_structural_pairs import structural_cpu_slot, suspended_structural_cpu_slot


def _single_slot_child(root, queue):
    with structural_cpu_slot(root, capacity=1):
        queue.put("admitted")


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


@pytest.mark.parametrize('count', [2, 4, 8, 16])
def test_shards_merge_event_maxima_and_exact_candidate_counts_before_weighting(count):
    maxima = [np.array([[.1, .7], [.3, .1]]), np.array([[.4, .2], [.2, .8]])] * (count // 2)
    shards = []
    for i, best in enumerate(maxima):
        telemetry = dict(registered_logic="own", observable_transition_candidates=11,
            positive_response_candidates=7, penalty_rejected_candidates=0, matching_graph_edges=0,
            matched_edges=0, response_seconds=1., matching_seconds=0., action_diagnostics={})
        frame = pd.DataFrame(dict(cancel_order_id=[i + 1], cancel_seq=[10 + i],
            replacement_order_id=[4], replacement_submit_seq=[30], edge_score=[.5], abs_delta_t_seconds=[.1]))
        shards.append(dict(index=i, stats=_stats(1), local_best={"signature": frame},
            bbo_results={"own": BboMatchingResult(pd.DataFrame(), best[best > 0], telemetry, best)}, telemetry_counts={}))
    stats, result = merge_shards(shards[::-1])
    assert stats.order_count == 3 and stats.valid_cancel_count == 2 and stats.accepted_pair_count == count
    expected = np.maximum.reduce(maxima)
    np.testing.assert_array_equal(result.bbo_results["own"].best_positive.view(np.uint64), expected[expected > 0].view(np.uint64))
    assert result.bbo_results["own"].telemetry["positive_response_candidates"] == count * 7
    assert result.bbo_results["own"].telemetry["observable_transition_candidates"] == 11
    assert result.local_best["signature"].cancel_order_id.tolist() == list(range(1, count+1))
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
