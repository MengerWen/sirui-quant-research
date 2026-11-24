"""共享边表上的简单路径检查与质量；不删边、不修剪分支。"""

from dataclasses import dataclass
import math

import numpy as np
import pandas as pd
try:
    from numba import njit
except ImportError:
    njit = None


@dataclass(frozen=True)
class SimplePathQuality:
    nodes: tuple[int, ...]
    observed: bool
    valid: bool
    edge_count: int
    minimum: float
    geometric_mean: float


def _bottleneck_support(sources, targets, measurements, node_count):
    parent = np.arange(node_count)
    incoming, outgoing = np.zeros(node_count, np.int64), np.zeros(node_count, np.int64)
    for pos in range(len(sources)):
        left, right = sources[pos], targets[pos]
        outgoing[left] += 1
        incoming[right] += 1
        while parent[left] != left:
            parent[left] = parent[parent[left]]
            left = parent[left]
        while parent[right] != right:
            parent[right] = parent[parent[right]]
            right = parent[right]
        parent[max(left, right)] = min(left, right)
    nodes, edges = np.zeros(node_count, np.int64), np.zeros(node_count, np.int64)
    valid, minimum = np.ones(node_count, np.bool_), np.full(node_count, np.inf)
    for node in range(node_count):
        root = node
        while parent[root] != root:
            root = parent[root]
        parent[node] = root
        nodes[root] += 1
    ordered, seen = np.empty(node_count, np.int64), np.zeros(node_count, np.bool_)
    count = 0
    for pos in range(len(sources)):
        root = parent[sources[pos]]
        if not seen[root]:
            ordered[count] = root
            count += 1
            seen[root] = True
        edges[root] += 1
        old, new, score = measurements[pos]
        valid[root] &= (np.isfinite(old) and np.isfinite(new) and np.isfinite(score)
            and 0 <= score <= 1 and new > old
            and outgoing[sources[pos]] == 1 and incoming[targets[pos]] == 1)
        minimum[root] = min(minimum[root], score)
    result = np.empty(count)
    used = 0
    for index in range(count):
        root = ordered[index]
        if valid[root] and edges[root] >= 2 and edges[root] == nodes[root] - 1 and minimum[root] > 0:
            result[used] = minimum[root]
            used += 1
    return result[:used]


if njit is not None:
    _bottleneck_support = njit(cache=True, nogil=True)(_bottleneck_support)


def prepare_simple_path_support_kernel():
    if njit is None:
        return
    from numba import types
    integer = types.Array(types.int64, 1, "A", readonly=True)
    signature = (integer, integer, types.Array(types.float64, 2, "A", readonly=True), types.int64)
    if signature not in _bottleneck_support.overloads:
        _bottleneck_support.compile(signature)
    _bottleneck_support.disable_compile()


def simple_path_positive_bottlenecks(edges):
    """保留完整分量的度数、因果及可观察性验收，仅输出定参所需瓶颈。"""
    if edges.empty:
        return np.empty(0)
    required = ("cancel_order_id", "replacement_order_id", "cancel_seq", "replacement_submit_seq", "edge_score")
    missing = set(required) - set(edges)
    if missing:
        raise KeyError(f"path edges are missing columns: {sorted(missing)}")
    ids = edges.loc[:, required[:2]].apply(pd.to_numeric, errors="raise").to_numpy(dtype=np.int64)
    raw = edges.loc[:, required[2:]].apply(pd.to_numeric, errors="coerce").to_numpy(dtype=float)
    nodes, codes = np.unique(ids, return_inverse=True)
    codes = codes.reshape(ids.shape)
    return _bottleneck_support(codes[:, 0], codes[:, 1], raw, len(nodes))


def _edge_components(ids):
    parent = {}

    def find(node):
        parent.setdefault(node, node)
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node
    for left, right in ids:
        a, b = find(int(left)), find(int(right))
        if a != b:
            parent[max(a,b)] = min(a,b)
    groups = {}
    for index, (left, _) in enumerate(ids):
        groups.setdefault(find(int(left)), []).append(index)
    return groups.values()


def simple_path_quality(edges: pd.DataFrame, *, components=None) -> tuple[SimplePathQuality, ...]:
    """Compute quality using the edge rows of the already resolved components when supplied."""
    if edges.empty:
        return ()
    required = ("cancel_order_id", "replacement_order_id", "cancel_seq", "replacement_submit_seq", "edge_score")
    missing = set(required)-set(edges)
    if missing:
        raise KeyError(f"path edges are missing columns: {sorted(missing)}")
    ids = edges.loc[:, required[:2]].apply(pd.to_numeric, errors="raise").to_numpy(dtype=np.int64)
    measurements = edges.loc[:, required[2:]].apply(pd.to_numeric, errors="coerce").to_numpy(dtype=float)
    scores = measurements[:, 2]
    observed_edges = np.isfinite(measurements).all(axis=1) & (scores >= 0) & (scores <= 1)
    unbranched = ~(pd.Index(ids[:, 0]).duplicated(keep=False) | pd.Index(ids[:, 1]).duplicated(keep=False))
    valid_edges = unbranched & (measurements[:, 1] > measurements[:, 0])
    result = []
    for positions in _edge_components(ids) if components is None else components:
        nodes = tuple(sorted(set(ids[positions].ravel().tolist())))
        observed = bool(observed_edges[positions].all())
        # 连通性由上面的完整边表保证；度数与边数检查同时排除分支和环。
        valid = (observed and len(positions) >= 2 and len(positions) == len(nodes)-1
            and bool(valid_edges[positions].all()))
        values = measurements[positions][:, 2]
        minimum = float(values.min()) if observed else math.nan
        geometric = (float(np.exp(np.mean(np.log(values)))) if minimum > 0 else 0.) if observed else math.nan
        result.append(SimplePathQuality(nodes, observed, valid, len(positions), minimum, geometric))
    return tuple(result)


def path_strength(quality: SimplePathQuality, *, theta_length: float, tau_hc: float | None = None) -> float:
    if not math.isfinite(theta_length) or theta_length <= 0:
        raise ValueError("theta_length must be positive and finite")
    if tau_hc is not None and not 0 < tau_hc < 1:
        raise ValueError("tau_hc must lie in (0, 1)")
    if not quality.observed:
        return math.nan
    if not quality.valid:
        return 0.
    quality_score = quality.geometric_mean if tau_hc is None else max(quality.minimum-tau_hc, 0.)/(1-tau_hc)
    return quality_score * (-math.expm1(-quality.edge_count/theta_length))
