"""按原候选公式重放两遍，直接建立精确匹配的 CSR 图。"""

import numpy as np
import pandas as pd
import json
import os
import time
from pathlib import Path
from scipy import sparse, optimize

from .formal_structural_calibration import njit


def _observe(phase, **details):
    destination = os.environ.get("SIRUI_F40_TELEMETRY_DIR")
    if not destination:
        return
    import resource
    row = {"phase": phase, "time": time.time(), "pid": os.getpid(),
        "peak_rss_bytes": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)*1024, **details}
    with (Path(destination) / f"matching-{os.getpid()}.jsonl").open("a") as handle:
        handle.write(json.dumps(row, sort_keys=True)+"\n")


def _compile(function):
    return njit(cache=True)(function) if njit is not None else function


@_compile
def _count_edges(rows, columns, counts, seen, parent, left_count):
    for i in range(len(rows)):
        row, column = rows[i], columns[i]
        counts[row] += 1
        seen[column] = True
        a, b = row, left_count + column
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        while parent[b] != b:
            parent[b] = parent[parent[b]]
            b = parent[b]
        if a != b:
            parent[max(a, b)] = min(a, b)


@_compile
def _roots(parent):
    for i in range(len(parent)):
        a = i
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        parent[i] = a
    return parent


@_compile
def _fill_edges(rows, columns, values, row_map, column_map, cursors, indices, weights):
    for i in range(len(rows)):
        row = row_map[rows[i]]
        position = cursors[row]
        indices[position] = column_map[columns[i]]
        weights[position] = values[i]
        cursors[row] += 1


@_compile
def _objective_data(indptr, indices, weights, right_count, penalty, outptr, outindex, outvalue):
    dummy = np.nextafter(0., 1.)
    for row in range(len(indptr)-1):
        start = outptr[row]
        for position in range(indptr[row], indptr[row+1]):
            outindex[start] = indices[position]
            outvalue[start] = weights[position] - penalty
            start += 1
        outindex[start] = right_count + row
        outvalue[start] = dummy


def _solve_component(graph, penalty, allow_dense):
    left_count, right_count = graph.shape
    if allow_dense:
        objective = np.full((left_count, right_count + left_count), -np.inf)
        for row in range(left_count):
            start, stop = graph.indptr[row:row+2]
            objective[row, graph.indices[start:stop]] = graph.data[start:stop] - penalty
        objective[np.arange(left_count), right_count + np.arange(left_count)] = 0.
        return optimize.linear_sum_assignment(objective, maximize=True)
    size = graph.nnz + left_count
    dtype = np.int32 if max(size, left_count + right_count) <= np.iinfo(np.int32).max else np.int64
    indptr = graph.indptr.astype(dtype) + np.arange(left_count+1, dtype=dtype)
    indices = np.empty(size, dtype=dtype)
    values = np.empty(size, dtype=np.float64)
    _objective_data(graph.indptr, graph.indices, graph.data, right_count, penalty, indptr, indices, values)
    objective = sparse.csr_matrix((values, indices, indptr), shape=(left_count, left_count+right_count), copy=False)
    return sparse.csgraph.min_weight_full_bipartite_matching(objective, maximize=True)


def match_streamed_f40(episodes, orders, parameters, *, raw_units_per_tick, builder):
    """节点轴和 CSR 列序与完整图一致；候选权重保留原始 float64。"""
    from . import formal_structural_calibration as structural

    episode_axis = episodes.sort_values(["end_ts", "end_seq", "order_id", "episode_id"], kind="stable")
    order_axis = orders.sort_values(["submit_ts", "submit_seq", "order_id"], kind="stable")
    left_ids = pd.Index(episode_axis.episode_id)
    right_ids = pd.Index(order_axis.order_id)
    left_count, right_count = len(left_ids), len(right_ids)
    counts = np.zeros(left_count, dtype=np.int64)
    seen = np.zeros(right_count, dtype=bool)
    parent = np.arange(left_count+right_count, dtype=np.int64)

    def endpoints(batch):
        rows = left_ids.get_indexer(batch["episode_id"])
        columns = right_ids.get_indexer(batch["replacement_order_id"])
        if (rows < 0).any() or (columns < 0).any():
            raise ValueError("F40 candidate references an absent node")
        return rows, columns

    def count(batch):
        rows, columns = endpoints(batch)
        _count_edges(rows, columns, counts, seen, parent, left_count)

    empty, _ = builder(episodes, orders, parameters, raw_units_per_tick=raw_units_per_tick,
        minimum_weight=parameters.lambda40, candidate_sink=count)
    telemetry = {"candidates": empty.attrs["full_candidate_count"],
        "retained_candidates": empty.attrs["streamed_candidate_count"]}
    edge_count = int(counts.sum())
    if edge_count != telemetry["retained_candidates"]:
        raise ValueError("F40 streaming count mismatch")
    if edge_count >= 1000000:
        _observe("counted", edges=edge_count, left_nodes=left_count, right_nodes=right_count)
    if not edge_count:
        empty.attrs.clear()
        return empty, telemetry
    active_left, active_right = np.flatnonzero(counts), np.flatnonzero(seen)
    parent = _roots(parent)
    left_components = parent[active_left]
    right_components = parent[left_count+active_right]
    left_map = np.full(left_count, -1, dtype=np.int64)
    right_map = np.full(right_count, -1, dtype=np.int64)
    left_map[active_left] = np.arange(len(active_left))
    right_map[active_right] = np.arange(len(active_right))
    dtype = np.int32 if max(edge_count, left_count+right_count) <= np.iinfo(np.int32).max else np.int64
    indptr = np.empty(len(active_left)+1, dtype=dtype)
    indptr[0] = 0
    np.cumsum(counts[active_left], out=indptr[1:])
    indices = np.empty(edge_count, dtype=dtype)
    weights = np.empty(edge_count, dtype=np.float64)
    cursors = indptr[:-1].copy()

    def fill(batch):
        rows, columns = endpoints(batch)
        _fill_edges(rows, columns, batch["W"], left_map, right_map, cursors, indices, weights)

    replay, _ = builder(episodes, orders, parameters, raw_units_per_tick=raw_units_per_tick,
        minimum_weight=parameters.lambda40, candidate_sink=fill)
    if replay.attrs["streamed_candidate_count"] != edge_count or replay.attrs["full_candidate_count"] != telemetry["candidates"] or not np.array_equal(cursors, indptr[1:]):
        raise ValueError("F40 candidate replay differs from counting pass")
    graph = sparse.csr_matrix((weights, indices, indptr), shape=(len(active_left), len(active_right)), copy=False)
    graph.sort_indices()
    if not graph.has_canonical_format:
        raise ValueError("F40 streaming requires unique candidate pairs")
    if edge_count >= 1000000:
        _observe("csr_ready", edges=edge_count, csr_bytes=graph.data.nbytes+graph.indices.nbytes+graph.indptr.nbytes)
    selected_rows, selected_columns, selected_weights = [], [], []
    components = np.unique(left_components)
    for component in components:
        rows = np.flatnonzero(left_components == component)
        columns = np.flatnonzero(right_components == component)
        part = graph if len(components) == 1 else graph[rows][:, columns]
        threshold = structural._DENSE_MATCHING_MAX_NODES if len(components) == 1 else structural._DENSE_COMPONENT_MATCHING_MAX_NODES
        matched_rows, matched_columns = _solve_component(part, parameters.lambda40, max(part.shape) <= threshold)
        actual = matched_columns < len(columns)
        matched_rows, matched_columns = matched_rows[actual], matched_columns[actual]
        selected_rows.append(active_left[rows[matched_rows]])
        selected_columns.append(active_right[columns[matched_columns]])
        selected_weights.append(np.asarray(part[matched_rows, matched_columns]).reshape(-1))
        del part
    rows, columns = np.concatenate(selected_rows), np.concatenate(selected_columns)
    if edge_count >= 1000000:
        _observe("solved", edges=edge_count, components=len(components), matches=len(rows))
    result = pd.DataFrame({"episode_id": left_ids.to_numpy(dtype=np.int64)[rows],
        "replacement_order_id": right_ids.to_numpy(dtype=np.int64)[columns],
        "episode_end_seq": episode_axis.end_seq.to_numpy(dtype=np.int64)[rows],
        "replacement_submit_seq": order_axis.submit_seq.to_numpy(dtype=np.int64)[columns],
        "W": np.concatenate(selected_weights)})
    return result.sort_values(["episode_end_seq", "replacement_submit_seq", "replacement_order_id"], kind="stable").reset_index(drop=True), telemetry
