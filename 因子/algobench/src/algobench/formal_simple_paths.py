"""共享边表上的简单路径检查与质量；不删边、不修剪分支。"""

from dataclasses import dataclass
import math

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class SimplePathQuality:
    nodes: tuple[int, ...]
    observed: bool
    valid: bool
    edge_count: int
    minimum: float
    geometric_mean: float


def simple_path_quality(edges: pd.DataFrame) -> tuple[SimplePathQuality, ...]:
    if edges.empty:
        return ()
    required = ("cancel_order_id", "replacement_order_id", "cancel_seq", "replacement_submit_seq", "edge_score")
    missing = set(required)-set(edges)
    if missing:
        raise KeyError(f"path edges are missing columns: {sorted(missing)}")
    ids = edges.loc[:, required[:2]].apply(pd.to_numeric, errors="raise").to_numpy(dtype=np.int64)
    measurements = edges.loc[:, required[2:]].apply(pd.to_numeric, errors="coerce").to_numpy(dtype=float)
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
    result = []
    for positions in groups.values():
        pairs, raw = ids[positions], measurements[positions]
        nodes = tuple(sorted(set(pairs.ravel().tolist())))
        observed = bool(np.isfinite(raw).all() and np.all((raw[:,2] >= 0) & (raw[:,2] <= 1)))
        # 连通性由上面的完整边表保证；度数与边数检查同时排除分支和环。
        valid = (observed and len(pairs) >= 2 and len(pairs) == len(nodes)-1
            and len(np.unique(pairs[:,0])) == len(pairs) and len(np.unique(pairs[:,1])) == len(pairs)
            and bool(np.all(raw[:,1] > raw[:,0])))
        minimum = float(raw[:,2].min()) if observed else math.nan
        geometric = (float(np.exp(np.mean(np.log(raw[:,2])))) if minimum > 0 else 0.) if observed else math.nan
        result.append(SimplePathQuality(nodes, observed, valid, len(pairs), minimum, geometric))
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
