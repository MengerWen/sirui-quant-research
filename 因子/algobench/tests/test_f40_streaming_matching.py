from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from algobench import formal_f40_stages as stages
from algobench.formal_structural_calibration import StructuralCalibrationParameters, build_f40_candidates


def graph_case(n=300, seed=1, tied=False):
    rng = np.random.default_rng(seed)
    start = pd.Timestamp("2024-11-01 09:30")
    episodes = pd.DataFrame({"episode_id": np.arange(n) + 1000, "order_id": np.arange(n) + 2000,
        "side": "B", "end_ts": start + pd.to_timedelta(np.arange(n), unit="ms"),
        "end_seq": np.arange(n), "price_tick": 100., "consumed_qty": 100.})
    orders = pd.DataFrame({"order_id": np.arange(n) + 3000, "side": "B", "ord_type": "L",
        "submit_ts": start + pd.to_timedelta(n + np.arange(n), unit="ms"),
        "submit_seq": n + np.arange(n), "submit_price_tick": 100.,
        "submit_qty": np.full(n, 100.) if tied else rng.integers(1, 6, n)*100.})
    params = StructuralCalibrationParameters(f40_search_wall_seconds=2., f40_search_event_gap=100000,
        f40_price_upper_ticks=5., theta_wall_seconds=100., theta_events=100000., lambda40=.001)
    return episodes, orders, params


@pytest.mark.parametrize("dense", [False, True])
def test_component_solver_preserves_local_node_order_with_shared_columns(dense):
    from scipy import sparse
    from algobench import formal_f40_streaming as streaming
    local = sparse.csr_matrix(np.array([[.8, .8, 0.], [0., .9, .7], [.6, 0., .95]]))
    shared = sparse.csr_matrix((local.data, local.indices + 4, local.indptr), shape=(3, 9))
    expected = streaming._solve_component(local, .1, dense)
    actual = streaming._solve_component(shared, .1, dense, 4, 3)
    for a, b in zip(actual, expected, strict=True):
        np.testing.assert_array_equal(a, b)


def test_source_matching_keeps_candidate_batches_bounded(monkeypatch):
    episodes, orders, params = graph_case(520)
    builder = stages.build_f40_candidates
    calls = []

    def bounded(*args, **kwargs):
        frame, anchors = builder(*args, **kwargs)
        calls.append(len(frame))
        assert len(frame) <= 250000, "matching materialized the complete candidate table"
        return frame, anchors

    monkeypatch.setattr(stages, "build_f40_candidates", bounded)
    matches, counts = stages.match_f40_sources(episodes, orders, params, raw_units_per_tick=1.)
    assert len(matches) == 520
    assert counts["retained_candidates"] == 520**2
    degree = counts["positive_candidate_degree_by_side"][0]
    assert degree["side"] == "B"
    for axis in ("episode", "replacement_order"):
        assert degree[axis] == {"node_count": 520, "edge_count": 520**2,
            "histogram": [{"degree": 520, "nodes": 520}]}
    assert calls


@pytest.mark.parametrize("seed,tied", [(1, False), (2, False), (3, True)])
def test_streaming_source_matching_equals_complete_graph(seed, tied):
    episodes, orders, params = graph_case(seed=seed, tied=tied)
    complete, _ = build_f40_candidates(episodes, orders, params, minimum_weight=params.lambda40)
    expected = stages.match_f40_candidates(complete, episodes, orders, penalty=params.lambda40)
    actual, counts = stages.match_f40_sources(episodes, orders, params, raw_units_per_tick=1.)
    pd.testing.assert_frame_equal(actual, expected, check_exact=True)
    np.testing.assert_array_equal(actual.W.to_numpy().view(np.uint64), expected.W.to_numpy().view(np.uint64))
    assert {name: counts[name] for name in ("candidates", "retained_candidates")} == {"candidates": complete.attrs["full_candidate_count"], "retained_candidates": len(complete)}
    shuffled, _ = stages.match_f40_sources(episodes.sample(frac=1, random_state=4), orders.sample(frac=1, random_state=5), params, raw_units_per_tick=1.)
    pd.testing.assert_frame_equal(shuffled, expected, check_exact=True)
    for margin in counts["positive_candidate_margin_by_side"]:
        assert margin["matched_edges"] == len(actual)
        for axis, key in (("episode", "episode_id"), ("replacement_order", "replacement_order_id")):
            pairs = [np.sort(row.W.to_numpy())[::-1] for _, row in complete.groupby(key)]
            expected_gaps = np.array([weights[0] - weights[1] for weights in pairs if len(weights) > 1])
            from algobench.formal_raw_consensus_audit import value_summary
            assert margin[axis]["gap"] == value_summary(expected_gaps)
            assert margin[axis]["tied_best_nodes"] == int(np.count_nonzero(expected_gaps == 0))


def test_streaming_disconnected_components_and_empty_positive_graph():
    episodes, orders, params = graph_case(300)
    episodes.loc[150:, "end_ts"] += pd.Timedelta(seconds=10)
    orders.loc[150:, "submit_ts"] += pd.Timedelta(seconds=10)
    complete, _ = build_f40_candidates(episodes, orders, params, minimum_weight=params.lambda40)
    expected = stages.match_f40_candidates(complete, episodes, orders, penalty=params.lambda40)
    actual, _ = stages.match_f40_sources(episodes, orders, params, raw_units_per_tick=1.)
    pd.testing.assert_frame_equal(actual, expected, check_exact=True)
    empty, counts = stages.match_f40_sources(episodes, orders, replace(params, lambda40=1.), raw_units_per_tick=1.)
    assert empty.empty and counts["retained_candidates"] == 0
    for axis in ("episode", "replacement_order"):
        assert counts["positive_candidate_degree_by_side"][0][axis] == {
            "node_count": 300, "edge_count": 0, "histogram": [{"degree": 0, "nodes": 300}]}


def test_component_timing_preserves_scientific_result_and_counts(monkeypatch):
    from algobench import formal_f40_streaming as streaming
    episodes, orders, params = graph_case(300, tied=True)
    expected, expected_counts = stages.match_f40_sources(episodes, orders, params, raw_units_per_tick=1.)
    observed = []
    monkeypatch.setattr(streaming, "_OBSERVATION_MIN_EDGES", 1)
    monkeypatch.setattr(streaming, "_observe", lambda phase, **details: observed.append({"phase": phase, **details}))
    actual, counts = stages.match_f40_sources(episodes, orders, params, raw_units_per_tick=1.)
    pd.testing.assert_frame_equal(actual, expected, check_exact=True)
    assert counts == expected_counts
    components = [row for row in observed if row["phase"] == "components_ready"]
    assert components[0]["largest_component_edges"] == 300**2
    assert sum(components[0]["component_edges"]) == counts["retained_candidates"]
    for phase, key in (("lock_acquired", "lock_wait_seconds"), ("csr_ready", "graph_build_seconds"),
                       ("component_solver", "solver_seconds"), ("component_solver", "objective_build_seconds")):
        rows = [row for row in observed if row["phase"] == phase]
        assert rows and all(row[key] >= 0 for row in rows)


@pytest.mark.parametrize("tied", [False, True])
def test_parallel_independent_components_preserve_exact_matching(monkeypatch, tied):
    from threading import Barrier, current_thread
    from algobench import formal_f40_streaming as streaming
    from algobench.formal_f40_execution import F40Execution, f40_execution
    episodes, orders, params = graph_case(900, tied=tied)
    for frame, column in ((episodes, "end_ts"), (orders, "submit_ts")):
        frame[column] += pd.to_timedelta(np.repeat([0, 10, 20], 300), unit="s")
    expected, expected_counts = stages.match_f40_sources(episodes, orders, params, raw_units_per_tick=1.)
    solve = streaming._solve_component
    barrier = Barrier(3)
    threads = set()

    def concurrent_solve(*args):
        from algobench.formal_f40_execution import current_f40_execution
        assert current_f40_execution().matching_component_workers == 3
        threads.add(current_thread().name)
        barrier.wait(timeout=10)
        return solve(*args)

    monkeypatch.setattr(streaming, "_solve_component", concurrent_solve)
    with f40_execution(F40Execution(matching_component_workers=3)):
        actual, counts = stages.match_f40_sources(episodes, orders, params, raw_units_per_tick=1.)
    assert len(threads) == 3
    pd.testing.assert_frame_equal(actual, expected, check_exact=True)
    np.testing.assert_array_equal(actual.W.to_numpy().view(np.uint64), expected.W.to_numpy().view(np.uint64))
    assert counts == expected_counts


def test_component_worker_budget_is_positive(monkeypatch):
    from algobench.formal_f40_execution import current_f40_execution
    monkeypatch.setenv("SIRUI_F40_COMPONENT_WORKERS", "0")
    with pytest.raises(ValueError, match="component workers must be positive"):
        current_f40_execution()


@pytest.mark.parametrize("penalty", [0., .001])
def test_source_matching_preserves_small_active_graph_in_large_node_axes(penalty):
    episodes, orders, params = graph_case(300, tied=True)
    episodes.loc[10:, "consumed_qty"] = 0.
    orders.loc[10:, "submit_qty"] = 0.
    params = replace(params, lambda40=penalty)
    complete, _ = build_f40_candidates(episodes, orders, params, minimum_weight=params.lambda40)
    expected = stages.match_f40_candidates(complete, episodes, orders, penalty=params.lambda40)
    actual, _ = stages.match_f40_sources(episodes, orders, params, raw_units_per_tick=1.)
    pd.testing.assert_frame_equal(actual, expected, check_exact=True)


def test_compact_csr_shares_large_edge_storage_across_sorted_blocks_and_components(monkeypatch):
    from algobench import formal_f40_streaming as streaming
    monkeypatch.setattr(streaming, "_INT32_MAX", 4)
    cols = np.array([2, 0, 1, 2, 0, 1, 2], dtype=np.int32)
    values = np.array([.2, .5, .75, .5, .25, .375, 1.])
    offsets = np.array([0, 3, 3, 5, 7], dtype=np.int64)
    graph = streaming._CompactF40Graph(values.copy(), cols.copy(), offsets, (4, 3))
    graph.canonicalize()
    np.testing.assert_array_equal(graph.indices, [0, 1, 2, 0, 2, 1, 2])
    np.testing.assert_array_equal(graph.weights_at(np.array([3, 0, 2]), np.array([2, 0, 2])), [1., .5, .5])
    part = graph.row_slice(2, 4)
    assert np.shares_memory(part.data, graph.data) and np.shares_memory(part.indices, graph.indices)
    np.testing.assert_array_equal(part.weights_at(np.array([0, 1]), np.array([0, 1])), [.25, .375])
    graph.indices[0] = graph.indices[1]
    with pytest.raises(ValueError, match="unique candidate"):
        graph.canonicalize()


def test_compact_component_solver_records_numpy_row_bounds_as_json(tmp_path, monkeypatch):
    import json
    import sys
    from types import SimpleNamespace
    from algobench import formal_calibration_assignment_native as assignment
    from algobench import formal_f40_streaming as streaming

    graph = streaming._CompactF40Graph(np.array([.7, .9]), np.array([0, 1], np.int32),
                                      np.array([0, 1, 2], np.int64), (2, 2))
    component = graph.row_slice(np.int64(0), np.int64(2))
    monkeypatch.setattr(streaming, "_OBSERVATION_MIN_EDGES", 1)
    monkeypatch.setenv("SIRUI_F40_TELEMETRY_DIR", str(tmp_path))
    monkeypatch.setitem(sys.modules, "resource", SimpleNamespace(RUSAGE_SELF=0,
        getrusage=lambda _: SimpleNamespace(ru_maxrss=4)))
    native = SimpleNamespace(solve_f40=lambda *args: np.array([0, 1], np.int64))
    monkeypatch.setattr(assignment, "current_calibration_assignment", lambda: native)

    rows, columns = streaming._solve_component(component, .1, False, 0, 2)
    np.testing.assert_array_equal(rows, [0, 1])
    np.testing.assert_array_equal(columns, [0, 1])
    trace = json.loads(next(tmp_path.glob("matching-*.jsonl")).read_text(encoding="utf-8"))
    assert trace["phase"] == "component_solver" and trace["left_nodes"] == trace["right_nodes"] == 2


def test_streaming_fill_rejects_inconsistent_replay_capacity():
    from algobench.formal_f40_streaming import _fill_edges
    indices, values = np.empty(1, dtype=np.int32), np.empty(1)
    with pytest.raises(ValueError, match="exceeds counted row capacity"):
        _fill_edges(np.array([0, 0]), np.array([0, 0]), np.array([.5, .5]), np.array([0]),
            np.array([0]), np.array([0]), np.array([1]), indices, values)


@pytest.mark.parametrize("tied,active", [(False, 300), (True, 300), (True, 10), (False, 0)])
def test_disk_candidate_replay_preserves_matching_and_releases_temporary_files(tmp_path, monkeypatch, tied, active):
    from algobench.formal_f40_execution import F40Execution, f40_execution
    from algobench import formal_f40_streaming as streaming
    episodes, orders, params = graph_case(300, tied=tied)
    episodes.loc[active:, "consumed_qty"] = 0.
    expected, expected_counts = stages.match_f40_sources(episodes, orders, params, raw_units_per_tick=1.)
    from algobench import formal_structural_calibration as structural
    ragged = structural._ragged_window_pairs
    monkeypatch.setattr(structural, "_ragged_window_pairs", lambda starts, stops: ragged(starts, stops, max_pairs=4096))
    monkeypatch.setattr(structural, "_F40_CANDIDATE_PAIR_BATCH", 4096)
    original = stages.build_f40_candidates
    calls = []
    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)
    monkeypatch.setattr(stages, "build_f40_candidates", counted)
    monkeypatch.setattr(streaming, "_CANDIDATE_REPLAY_MIN_ORDERS", 1)
    with f40_execution(F40Execution(candidate_spool_root=str(tmp_path))):
        actual, counts = stages.match_f40_sources(episodes, orders, params, raw_units_per_tick=1.)
    pd.testing.assert_frame_equal(actual, expected, check_exact=True)
    assert counts == expected_counts
    assert len(calls) == 1
    assert list(tmp_path.iterdir()) == []


def test_candidate_replay_rejects_file_corruption_and_changed_parameters(tmp_path):
    from algobench.formal_f40_streaming import _CandidateReplay
    episodes, orders, params = graph_case(10)
    replay = _CandidateReplay(build_f40_candidates, tmp_path/'edges.arrow')
    kwargs = dict(raw_units_per_tick=1., minimum_weight=params.lambda40, candidate_sink=lambda batch: None)
    replay(episodes, orders, params, **kwargs)
    with pytest.raises(ValueError, match="input identity changed"):
        replay(episodes, orders, replace(params, theta_qty=params.theta_qty*2), **kwargs)
    with replay.path.open('ab') as handle:
        handle.write(b'changed')
    with pytest.raises(ValueError, match="file hash mismatch"):
        replay(episodes, orders, params, **kwargs)


def test_candidate_margins_preserve_ties_zero_degree_and_batch_order():
    from algobench.formal_f40_streaming import candidate_margin_arrays, candidate_margin_summary, _top_two_edges
    rows = np.array([0, 0, 0, 1, 2, 2])
    columns = np.array([0, 1, 2, 0, 0, 2])
    values = np.array([.9, .9, .2, .5, .6, .4])
    observed = []
    for order in (np.arange(6), np.array([5, 3, 1, 4, 2, 0])):
        arrays = candidate_margin_arrays(4, 4)
        for batch in np.array_split(order, 3):
            _top_two_edges(rows[batch], columns[batch], values[batch], *arrays)
        observed.append(candidate_margin_summary(arrays))
    assert observed[0] == observed[1]
    assert observed[0]["episode"]["best"]["count"] == 3
    assert observed[0]["episode"]["gap"]["count"] == 2
    assert observed[0]["episode"]["tied_best_nodes"] == 1
    assert observed[0]["episode"]["gap"]["total"] == .6 - .4


def test_indexed_candidate_replay_preserves_every_edge_and_weight_bit(tmp_path):
    import pyarrow as pa
    from algobench.formal_f40_streaming import _CandidateReplay
    episodes, orders, params = graph_case(100)
    episodes = episodes.sample(frac=1, random_state=11)
    orders = orders.sample(frac=1, random_state=12)
    expected, anchors = build_f40_candidates(episodes, orders, params, minimum_weight=params.lambda40)
    left = episodes.sort_values(["end_ts", "end_seq", "order_id", "episode_id"], kind="stable")
    right = orders.sort_values(["submit_ts", "submit_seq", "order_id"], kind="stable")
    replay = _CandidateReplay(build_f40_candidates, tmp_path / "compact.arrow")
    replay.bind_node_axes(left, right)
    first, second = [], []
    options = dict(raw_units_per_tick=1., minimum_weight=params.lambda40)
    replay(episodes, orders, params, candidate_sink=lambda batch: first.append({name: value.copy() for name, value in batch.items()}), **options)
    replay(episodes, orders, params, candidate_sink=lambda batch: second.append({name: value.copy() for name, value in batch.items()}), **options)
    assert len(first) == len(second)
    for a, b in zip(first, second):
        assert set(a) == set(b) == {"_left", "_right", "W"}
        assert a["_left"].dtype == a["_right"].dtype == np.dtype("int32")
        for name in a:
            np.testing.assert_array_equal(a[name].view(np.uint64) if name == "W" else a[name],
                b[name].view(np.uint64) if name == "W" else b[name])
    actual, actual_anchors = replay(episodes, orders, params, **options)
    pd.testing.assert_frame_equal(actual, expected, check_exact=True)
    for name in anchors:
        np.testing.assert_array_equal(anchors[name], actual_anchors[name])
    with pa.ipc.open_stream(replay.path) as reader:
        assert reader.schema.names == ["_left", "_right", "W"]
        assert sum(batch.num_rows for batch in reader) == len(expected)
    assert replay.path.stat().st_size < len(expected) * 17


def test_indexed_candidate_replay_rejects_inconsistent_source_sequence(tmp_path):
    from algobench.formal_f40_streaming import _CandidateReplay
    episodes, orders, params = graph_case(10)
    def altered(*args, candidate_sink, **kwargs):
        def change(batch):
            batch["episode_end_seq"] = batch["episode_end_seq"] + 1
            candidate_sink(batch)
        return build_f40_candidates(*args, candidate_sink=change, **kwargs)
    replay = _CandidateReplay(altered, tmp_path / "invalid.arrow")
    replay.bind_node_axes(episodes, orders)
    with pytest.raises(ValueError, match="bound node axes"):
        replay(episodes, orders, params, minimum_weight=params.lambda40, candidate_sink=lambda batch: None)


@pytest.mark.parametrize("budget", [1, 16 * 1024 * 1024, 1024**3, 3 * 1024**3])
@pytest.mark.parametrize("tied,active", [(False, 300), (True, 300), (True, 10), (False, 0)])
def test_memory_candidate_replay_preserves_full_matching_and_fallback(budget, tied, active):
    from algobench.formal_f40_execution import F40Execution, f40_execution
    episodes, orders, params = graph_case(300, tied=tied)
    episodes.loc[active:, "consumed_qty"] = 0.
    orders.loc[active:, "submit_qty"] = 0.
    with f40_execution(F40Execution(candidate_memory_bytes=0)):
        expected, expected_counts = stages.match_f40_sources(episodes, orders, params, raw_units_per_tick=1.)
    reservation = budget if budget > 1024**3 else 0
    with f40_execution(F40Execution(candidate_memory_bytes=budget, candidate_memory_reservation_bytes=reservation)):
        actual, counts = stages.match_f40_sources(episodes, orders, params, raw_units_per_tick=1.)
    pd.testing.assert_frame_equal(actual, expected, check_exact=True)
    assert counts == expected_counts


def test_memory_candidate_replay_has_owned_immutable_buffers_and_exact_graph():
    from algobench.formal_f40_streaming import _CandidateMemoryReplay
    episodes, orders, params = graph_case(300)
    expected, anchors = build_f40_candidates(episodes, orders, params, minimum_weight=params.lambda40)
    calls = []
    def builder(*args, candidate_sink, **kwargs):
        calls.append(True)
        def collect(batch):
            candidate_sink(batch)
            batch["W"][:] = -1.
        return build_f40_candidates(*args, candidate_sink=collect, **kwargs)
    replay = _CandidateMemoryReplay(builder, 16 * 1024 * 1024)
    replay.bind_node_axes(episodes, orders)
    options = dict(raw_units_per_tick=1., minimum_weight=params.lambda40)
    replay(episodes, orders, params, candidate_sink=lambda batch: None, **options)
    assert 0 < replay.retained_bytes <= replay.max_bytes
    for batch in replay.batches:
        for value in batch.values():
            assert not value.flags.writeable
            with pytest.raises(ValueError):
                value.setflags(write=True)
    actual, actual_anchors = replay(episodes, orders, params, **options)
    assert len(calls) == 1
    pd.testing.assert_frame_equal(actual, expected, check_exact=True)
    for key in anchors:
        np.testing.assert_array_equal(actual_anchors[key], anchors[key])
    with pytest.raises(ValueError, match="input identity changed"):
        replay(episodes, orders, replace(params, theta_qty=params.theta_qty * 2), **options)
    replay.batches.clear()
    with pytest.raises(ValueError, match="row count changed"):
        replay(episodes, orders, params, **options)


def test_memory_replay_releases_candidate_buffers_before_sparse_solve(monkeypatch):
    from algobench import formal_f40_streaming as streaming
    from algobench.formal_f40_execution import F40Execution, f40_execution

    episodes, orders, params = graph_case(300)
    released = []
    release = streaming._CandidateMemoryReplay.release_batches
    solve = streaming._solve_component

    def record_release(replay):
        assert replay.batches and replay.retained_bytes > 0
        release(replay)
        released.append(replay)

    def inspect_solve(*args, **kwargs):
        assert released and all(not replay.batches for replay in released)
        return solve(*args, **kwargs)

    monkeypatch.setattr(streaming._CandidateMemoryReplay, "release_batches", record_release)
    monkeypatch.setattr(streaming, "_solve_component", inspect_solve)
    with f40_execution(F40Execution(candidate_memory_bytes=16 * 1024 * 1024)):
        matches, counts = stages.match_f40_sources(episodes, orders, params, raw_units_per_tick=1.)
    assert len(matches) > 0 and released[0].replayed_rows == counts["retained_candidates"]
