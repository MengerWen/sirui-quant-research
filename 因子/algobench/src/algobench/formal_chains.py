"""Versioned formal order-chain and same-side aggressor-cluster artifacts.

Both artifacts are derived from the shared causal ``lifecycle_v1``,
``event_prestate_v1``, and scale-free pair-candidate tables.  This module never
reads raw events, future-forbidden rows, vendor-side labels, or external data.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from types import MappingProxyType
from typing import Mapping

import numpy as np
import pandas as pd

from .formal_pairing import match_candidate_edges, _ordered_edges
from .formal_primitives import sat, stretched_exponential_kernel, _ragged_window_pairs


CHAIN_SCHEMA_VERSION = "chain_v1"
AGGRESSIVE_CLUSTER_SCHEMA_VERSION_V1 = "aggressive_cluster_v1"
AGGRESSIVE_CLUSTER_SCHEMA_VERSION = "aggressive_cluster_v2"
AGGRESSIVE_CLUSTER_SCHEMA_VERSION_ADJACENT = "aggressive_cluster_v2_adjacent"
AGGRESSIVE_LINK_NANOSECONDS = 3_110_000_000
AGGRESSIVE_CLUSTER_SCHEMA_BY_SPECIFICATION = MappingProxyType({
    **{f'f{number}_default_v1': AGGRESSIVE_CLUSTER_SCHEMA_VERSION_V1 for number in (26, 27)},
    **{f'f{number}_default_v2': AGGRESSIVE_CLUSTER_SCHEMA_VERSION for number in (26, 27)},
    **{f'f{number}_adjacent_v2': AGGRESSIVE_CLUSTER_SCHEMA_VERSION_ADJACENT for number in (26, 27)},
})


def aggressive_cluster_schema(specification_id: str) -> str:
    """Resolve only registered cluster specifications."""
    try:
        return AGGRESSIVE_CLUSTER_SCHEMA_BY_SPECIFICATION[specification_id]
    except (KeyError, TypeError) as exc:
        raise ValueError(f'unknown aggressive cluster specification_id: {specification_id!r}') from exc


def aggressive_observation_spec(logic, params, *, kernel_floor=.01):
    """v2 使用固定、严格的观察期限；历史登记沿用核派生期限。"""
    from .formal_aggregation import HorizonSpec
    current = aggressive_cluster_schema(logic) != AGGRESSIVE_CLUSTER_SCHEMA_VERSION_V1
    return HorizonSpec(logic=logic,anchor_column='cluster_end_ts',
        theta_wall_seconds=params.theta_wall_seconds,p=params.p,kernel_floor=kernel_floor,
        fixed_horizon_seconds=AGGRESSIVE_LINK_NANOSECONDS/1e9 if current else None,
        right_boundary_inclusive=not current)

CHAIN_COLUMNS = (
    "schema_version",
    "chain_id",
    "date",
    "code",
    "side",
    "order_ids",
    "root_order_ids",
    "tail_order_ids",
    "node_count",
    "edge_count",
    "edge_quality_mean",
    "edge_quality_q20",
    "edge_quality_geomean",
    "quantity_log_error_mean",
    "quantity_conservation",
    "directed_price_change_total",
    "aggressive_price_change_total",
    "saving_price_change_total",
    "absolute_price_change_mean",
    "repricing_edge_fraction",
    "price_direction_consistency",
    "bbo_follow_residual_mean",
    "bbo_follow_similarity",
    "target_qty",
    "traded_qty",
    "completion_ratio",
    "chain_start_ts",
    "chain_end_ts",
)

AGGRESSIVE_NODE_COLUMNS = (
    "schema_version",
    "cluster_id",
    "date",
    "code",
    "side",
    "order_id",
    "submit_seq",
    "submit_ts",
    "submit_qty",
    "aggressive_traded_qty",
    "aggressive_first_seq",
    "aggressive_first_ts",
    "aggressive_last_seq",
    "aggressive_last_ts",
    "opponent_depth_topn_pre",
    "recent_trade_qty_pre",
    "state_response",
)

AGGRESSIVE_CLUSTER_COLUMNS = (
    "schema_version",
    "cluster_id",
    "date",
    "code",
    "side",
    "order_ids",
    "node_count",
    "cluster_start_ts",
    "cluster_end_ts",
    "interval_seconds",
    "interval_cv",
    "edge_time_quality_mean",
    "quantity_stability",
    "aggressive_traded_qty",
    "depth_consumption",
    "state_response",
    "market_volume_alignment",
    "completion_ratio",
)


@dataclass(frozen=True)
class ChainArtifact:
    """Matched graph edges and one summary row per connected order chain."""

    edges: pd.DataFrame
    chains: pd.DataFrame
    schema_version: str = CHAIN_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if not isinstance(self.edges, pd.DataFrame) or not isinstance(
            self.chains, pd.DataFrame
        ):
            raise TypeError("chain artifact edges/chains must be pandas DataFrames")
        if tuple(self.chains.columns) != CHAIN_COLUMNS:
            raise ValueError("chain artifact summary schema mismatch")


@dataclass(frozen=True)
class AggressiveClusterArtifact:
    """Formal-aggressor order nodes and same-side soft-time clusters."""

    nodes: pd.DataFrame
    clusters: pd.DataFrame
    schema_version: str = AGGRESSIVE_CLUSTER_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if not isinstance(self.nodes, pd.DataFrame) or not isinstance(
            self.clusters, pd.DataFrame
        ):
            raise TypeError("aggressive cluster nodes/clusters must be pandas DataFrames")
        if tuple(self.nodes.columns) != AGGRESSIVE_NODE_COLUMNS:
            raise ValueError("aggressive node schema mismatch")
        if tuple(self.clusters.columns) != AGGRESSIVE_CLUSTER_COLUMNS:
            raise ValueError("aggressive cluster summary schema mismatch")


def build_order_chains(
    lifecycle: pd.DataFrame,
    event_prestate: pd.DataFrame,
    scored_edges: pd.DataFrame,
    *,
    matching: str,
    order_prestate_by_id: Mapping[int, object] | None = None,
) -> ChainArtifact:
    """Build deterministic connected chains from selected high-quality edges.

    Edge quality and registered sequence filtering are supplied by the caller;
    this builder applies the registered matching rule, then takes undirected
    connected components.  No minimum node count or score threshold is added.
    """

    _require_columns(
        lifecycle,
        {
            "date",
            "code",
            "order_id",
            "submit_seq",
            "submit_ts",
            "side",
            "submit_price_tick",
            "submit_qty",
            "traded_qty",
            "terminal_ts",
        },
        "lifecycle",
    )
    if lifecycle["order_id"].duplicated().any():
        raise ValueError("chain lifecycle requires unique order_id")
    if scored_edges.empty:
        edges = scored_edges.copy()
        edges["chain_id"] = pd.Series(dtype="string")
        return ChainArtifact(edges=edges, chains=_empty_chains())

    _require_columns(
        scored_edges,
        {
            "cancel_order_id",
            "cancel_seq",
            "cancel_ts",
            "replacement_order_id",
            "replacement_submit_seq",
            "abs_delta_t_seconds",
            "side",
            "edge_score",
        },
        "scored_edges",
    )
    matched = (
        scored_edges.copy()
        if scored_edges.attrs.get("formal_matching_mode") == matching
        else match_candidate_edges(scored_edges, mode=matching).copy()
    )
    if matched.empty:
        matched["chain_id"] = pd.Series(dtype="string")
        return ChainArtifact(edges=matched, chains=_empty_chains())

    lifecycle_ids = pd.to_numeric(lifecycle["order_id"], errors="raise").astype("int64")
    cancel_order_ids = pd.to_numeric(
        matched["cancel_order_id"], errors="raise"
    ).astype("int64").to_numpy()
    replacement_order_ids = pd.to_numeric(
        matched["replacement_order_id"], errors="raise"
    ).astype("int64").to_numpy()
    order_ids = np.union1d(cancel_order_ids, replacement_order_ids)
    needed = lifecycle_ids.isin(order_ids)
    life = lifecycle.loc[needed, [name for name in lifecycle.columns if name in {
        "date", "code", "order_id", "submit_seq", "submit_ts", "side", "submit_price_tick",
        "submit_qty", "traded_qty", "terminal_ts", "last_cancel_ts",
    }]].copy()
    life["order_id"] = lifecycle_ids.loc[needed]
    by_order = {int(row.order_id): row for row in life.itertuples(index=False)}
    if len(by_order) != len(order_ids):
        unknown = sorted(set(order_ids.tolist()) - by_order.keys())
        raise KeyError(f"chain edges reference unknown order ids: {unknown}")
    for name in ("cancel_order_id", "replacement_order_id"):
        if matched[name].dtype.kind in "OUS":
            # Coerced object columns still require valid integer order IDs.
            for value in matched[name]:
                int(value)
    sequences = [int(by_order[value].submit_seq) for value in order_ids]
    order_sequences = np.asarray(sequences)
    if order_sequences.dtype.kind == "f":
        order_sequences = np.asarray(sequences, dtype=object)
    ordered_components, chain_numbers = _order_components(
        order_ids, order_sequences, cancel_order_ids, replacement_order_ids
    )
    chain_ids = np.asarray(
        [f"chain_{number:06d}" for number in range(1, len(ordered_components) + 1)],
        dtype=object,
    )
    matched["chain_id"] = chain_ids[chain_numbers]

    prestate = (
        order_prestate_by_id
        if order_prestate_by_id is not None
        else _order_prestate_map(event_prestate)
    )
    edges_by_chain = _group_edges_by_chain(matched)
    edge_score_values = _numeric_array(matched, "edge_score")
    quantity_similarity_values = _numeric_array(
        matched,
        "quantity_similarity",
    )
    quantity_log_error_values = _numeric_array(
        matched,
        "abs_log_qty_ratio_cancelled",
    )
    directed_values = _numeric_array(
        matched,
        "directed_price_change_ticks",
    )
    from .visible_candidate_policy import active_policy
    visibility = active_policy()
    direction_values = directed_values if visibility is None else visibility.price_signs(matched)
    rows: list[dict[str, object]] = []
    quantile_groups: dict[int, list[tuple[int, list[float]]]] = {}
    for chain_id, ordered_ids in zip(chain_ids, ordered_components, strict=True):
        positions = edges_by_chain[chain_id]
        sources = set(int(value) for value in cancel_order_ids[positions])
        targets = set(int(value) for value in replacement_order_ids[positions])
        root_ids = tuple(value for value in ordered_ids if value not in targets)
        tail_ids = tuple(value for value in ordered_ids if value not in sources)
        if not root_ids:
            root_ids = (ordered_ids[0],)
        if not tail_ids:
            tail_ids = (ordered_ids[-1],)

        edge_scores = _finite_values(edge_score_values[positions])
        if edge_scores:
            quantile_groups.setdefault(len(edge_scores), []).append((len(rows), edge_scores))
        quantity_similarity = _finite_values(
            quantity_similarity_values[positions]
        )
        if not quantity_similarity:
            log_error = _finite_values(
                quantity_log_error_values[positions]
            )
            quantity_similarity = [math.exp(-value) for value in log_error]
        else:
            log_error = [-math.log(max(value, 1e-300)) for value in quantity_similarity]
        directed = _finite_values(directed_values[positions])
        absolute = [abs(value) for value in directed]
        signed_changes = _finite_values(direction_values[positions])
        nonzero_directed = [value for value in signed_changes if value != 0.0]
        direction_consistency = (
            abs(sum(math.copysign(1.0, value) for value in nonzero_directed))
            / len(nonzero_directed)
            if nonzero_directed
            else 0.0
        )
        bbo_residual = _bbo_follow_residual(ordered_ids, by_order, prestate)
        target_qty = sum(_non_negative_or_zero(by_order[value].submit_qty) for value in root_ids)
        traded_qty = sum(_non_negative_or_zero(by_order[value].traded_qty) for value in ordered_ids)
        completion = min(traded_qty / target_qty, 1.0) if target_qty > 0.0 else math.nan
        start_ts = min(pd.Timestamp(by_order[value].submit_ts) for value in ordered_ids)
        tail_times = [
            _terminal_anchor(by_order[value])
            for value in tail_ids
            if not pd.isna(_terminal_anchor(by_order[value]))
        ]
        end_ts = max(tail_times) if tail_times else pd.NaT
        sides = {str(by_order[value].side) for value in ordered_ids}
        if len(sides) != 1:
            raise ValueError("one formal chain cannot contain both order sides")

        rows.append(
            {
                "schema_version": CHAIN_SCHEMA_VERSION,
                "chain_id": chain_id,
                "date": str(by_order[ordered_ids[0]].date),
                "code": str(by_order[ordered_ids[0]].code),
                "side": next(iter(sides)),
                "order_ids": ordered_ids,
                "root_order_ids": root_ids,
                "tail_order_ids": tail_ids,
                "node_count": len(ordered_ids),
                "edge_count": len(positions),
                "edge_quality_mean": _mean(edge_scores),
                "edge_quality_q20": math.nan,
                "edge_quality_geomean": _geometric_mean(edge_scores),
                "quantity_log_error_mean": _mean(log_error),
                "quantity_conservation": _geometric_mean(quantity_similarity),
                "directed_price_change_total": sum(directed),
                "aggressive_price_change_total": sum(max(value, 0.0) for value in directed),
                "saving_price_change_total": sum(max(-value, 0.0) for value in directed),
                "absolute_price_change_mean": _mean(absolute),
                "repricing_edge_fraction": (
                    len(nonzero_directed) / len(directed) if directed else math.nan
                ),
                "price_direction_consistency": direction_consistency,
                "bbo_follow_residual_mean": bbo_residual,
                "bbo_follow_similarity": (
                    math.exp(-bbo_residual) if math.isfinite(bbo_residual) else math.nan
                ),
                "target_qty": target_qty,
                "traded_qty": traded_qty,
                "completion_ratio": completion,
                "chain_start_ts": start_ts,
                "chain_end_ts": end_ts,
            }
        )

    for group in quantile_groups.values():
        positions, scores = zip(*group)
        quantiles = np.quantile(np.asarray(scores, dtype=np.float64), 0.2, axis=1)
        for position, quantile in zip(positions, quantiles, strict=True):
            rows[position]["edge_quality_q20"] = float(quantile)
    chains = pd.DataFrame(rows, columns=CHAIN_COLUMNS)
    chains.attrs["chain_schema_version"] = CHAIN_SCHEMA_VERSION
    matched.attrs["chain_schema_version"] = CHAIN_SCHEMA_VERSION
    return ChainArtifact(edges=matched.reset_index(drop=True), chains=chains)


def _order_components(order_ids, order_sequences, cancel_order_ids, replacement_order_ids):
    """Label a shared order axis, then assign IDs in first-submission order."""
    from scipy import sparse

    rows = np.searchsorted(order_ids, cancel_order_ids)
    columns = np.searchsorted(order_ids, replacement_order_ids)
    graph = sparse.csr_matrix(
        (np.ones(len(rows), dtype=bool), (rows, columns)),
        shape=(len(order_ids), len(order_ids)),
    )
    count, labels = sparse.csgraph.connected_components(graph, directed=False)
    order = np.lexsort((order_ids, order_sequences, labels))
    offsets = np.r_[0, np.flatnonzero(np.diff(labels[order])) + 1, len(order)]
    first = order[offsets[:-1]]
    component_order = np.lexsort((order_ids[first], order_sequences[first]))
    number_by_label = np.empty(count, dtype=np.intp)
    number_by_label[labels[first[component_order]]] = np.arange(count)
    ordered_ids = order_ids[order]
    return (
        [tuple(ordered_ids[offsets[index]:offsets[index + 1]].tolist())
         for index in component_order],
        number_by_label[labels[rows]],
    )


def _group_edges_by_chain(
    matched: pd.DataFrame,
) -> Mapping[str, np.ndarray]:
    """Partition matched edges once instead of scanning all edges per chain."""

    grouped: dict[str, list[int]] = {}
    for position, chain_id in enumerate(matched["chain_id"]):
        grouped.setdefault(str(chain_id), []).append(position)
    return MappingProxyType(
        {
            chain_id: np.asarray(positions, dtype=np.int64)
            for chain_id, positions in grouped.items()
        }
    )


def build_aggressive_clusters(
    lifecycle: pd.DataFrame,
    event_prestate: pd.DataFrame,
    *,
    theta_wall_seconds: float,
    theta_events: float,
    theta_qty: float,
    p: float,
    c_depth_consumption: float,
    c_state_response_ratio: float,
    order_prestate_by_id: Mapping[int, object] | None = None,
    schema_version: str = AGGRESSIVE_CLUSTER_SCHEMA_VERSION,
) -> AggressiveClusterArtifact:
    """Cluster consecutive same-side orders with formally aggressive trades."""

    wall_scale = _positive(theta_wall_seconds, "theta_wall_seconds")
    event_scale = _positive(theta_events, "theta_events")
    qty_scale = _positive(theta_qty, "theta_qty")
    power = _positive(p, "p")
    depth_scale = _positive(c_depth_consumption, "c_depth_consumption")
    response_scale = _positive(c_state_response_ratio, "c_state_response_ratio")
    _require_columns(
        lifecycle,
        {
            "date",
            "code",
            "order_id",
            "submit_seq",
            "submit_ts",
            "side",
            "submit_qty",
            "trade_events",
            "traded_qty",
        },
        "lifecycle",
    )
    if lifecycle["order_id"].duplicated().any():
        raise ValueError("aggressive clustering requires unique order_id")
    prestate = (
        order_prestate_by_id
        if order_prestate_by_id is not None
        else _order_prestate_map(event_prestate)
    )

    node_rows: list[dict[str, object]] = []
    node_lifecycle = lifecycle.loc[:, [name for name in lifecycle.columns if name in {
        "date", "code", "order_id", "submit_seq", "submit_ts", "side", "submit_qty", "trade_events",
    }]]
    if isinstance(lifecycle.order_id.dtype, np.dtype) and lifecycle.order_id.dtype.kind in "iu":
        selected = np.fromiter((isinstance(value, list) and bool(value)
            for value in lifecycle.trade_events), dtype=bool, count=len(lifecycle))
        if not selected.all():
            node_lifecycle = node_lifecycle.loc[selected]
    positions,quantities,first,last = _aggressive_trade_summaries(node_lifecycle)
    for row,traded_qty,first_trade,last_trade in zip(
            node_lifecycle.iloc[positions].itertuples(index=False),quantities,first,last,strict=True):
        order_id = int(row.order_id)
        action_prestate = prestate.get(order_id, MappingProxyType({}))
        depth = _optional_non_negative(action_prestate.get("opponent_depth_topn_pre"))
        recent_qty = _optional_non_negative(action_prestate.get("recent_trade_qty_pre"))
        submitted = _optional_non_negative(row.submit_qty)
        response = (
            sat(recent_qty / submitted, c=response_scale)
            if recent_qty is not None and submitted is not None and submitted > 0.0
            else math.nan
        )
        node_rows.append(
            {
                "schema_version": AGGRESSIVE_CLUSTER_SCHEMA_VERSION,
                "cluster_id": "",
                "date": str(row.date),
                "code": str(row.code),
                "side": str(row.side),
                "order_id": order_id,
                "submit_seq": int(row.submit_seq),
                "submit_ts": pd.Timestamp(row.submit_ts),
                "submit_qty": row.submit_qty,
                "aggressive_traded_qty": traded_qty,
                "aggressive_first_seq": int(first_trade["seq"]),
                "aggressive_first_ts": pd.Timestamp(first_trade["ts"]),
                "aggressive_last_seq": int(last_trade["seq"]),
                "aggressive_last_ts": pd.Timestamp(last_trade["ts"]),
                "opponent_depth_topn_pre": depth if depth is not None else math.nan,
                "recent_trade_qty_pre": recent_qty if recent_qty is not None else math.nan,
                "state_response": response,
            }
        )
    return _cluster_aggressive_rows(node_rows, wall_scale=wall_scale, event_scale=event_scale,
        qty_scale=qty_scale, power=power, depth_scale=depth_scale, schema_version=schema_version)


def _aggressive_trade_summaries(frame):
    from .formal_array_native import current_array_native_execution
    settings = current_array_native_execution()
    if settings.enabled and settings.trade_payload_manifest and len(frame) >= settings.trade_aggressive_minimum_orders:
        from .formal_trade_payload_native import load_trade_payload_library
        result = load_trade_payload_library(settings.trade_payload_manifest).aggressive_summaries(frame)
        if result is not None:
            return result
    return _aggressive_trade_summaries_python(frame)


def _aggressive_trade_summaries_python(node_lifecycle):
    positions,quantities,first,last = [],[],[],[]
    for position,row in enumerate(node_lifecycle.itertuples(index=False)):
        order_id = int(row.order_id)
        active_trades = [
            event
            for event in _event_dicts(row.trade_events)
            if bool(event.get("formal_aggressor_determined"))
            and _optional_integer(event.get("formal_aggressor_order_id")) == order_id
            and _optional_non_negative(event.get("qty")) is not None
        ]
        if not active_trades:
            continue
        active_trades.sort(
            key=lambda event: (
                _optional_integer(event.get("seq")) or 0,
                pd.Timestamp(event.get("ts")),
            )
        )
        positions.append(position)
        quantities.append(sum(float(event["qty"]) for event in active_trades))
        first.append(active_trades[0])
        last.append(active_trades[-1])
    return np.asarray(positions,dtype=np.int64),np.asarray(quantities,dtype=np.float64),first,last


def regroup_aggressive_clusters(nodes: pd.DataFrame, *, theta_wall_seconds: float,
        theta_events: float, theta_qty: float, p: float, c_depth_consumption: float,
        c_state_response_ratio: float, schema_version: str = AGGRESSIVE_CLUSTER_SCHEMA_VERSION) -> AggressiveClusterArtifact:
    """复用正式节点和同一归组正文；只重算当前参数所需的统计。"""
    if tuple(nodes.columns) != AGGRESSIVE_NODE_COLUMNS or nodes.order_id.duplicated().any():
        raise ValueError('aggressive regrouping requires unique certified formal nodes')
    response_scale=_positive(c_state_response_ratio,'c_state_response_ratio')
    rows=nodes.to_dict('records')
    for row in rows:
        qty=_optional_non_negative(row['submit_qty'])
        recent=_optional_non_negative(row['recent_trade_qty_pre'])
        row['state_response']=(sat(recent/qty,c=response_scale)
            if qty is not None and qty>0 and recent is not None else math.nan)
    return _cluster_aggressive_rows(rows,
        wall_scale=_positive(theta_wall_seconds,'theta_wall_seconds'),
        event_scale=_positive(theta_events,'theta_events'),
        qty_scale=_positive(theta_qty,'theta_qty'),power=_positive(p,'p'),
        depth_scale=_positive(c_depth_consumption,'c_depth_consumption'),schema_version=schema_version)


def _cluster_aggressive_rows(node_rows, *, wall_scale, event_scale, qty_scale, power, depth_scale,
        schema_version=AGGRESSIVE_CLUSTER_SCHEMA_VERSION):
    if schema_version not in set(AGGRESSIVE_CLUSTER_SCHEMA_BY_SPECIFICATION.values()):
        raise ValueError('unsupported aggressive cluster schema version')
    if schema_version != AGGRESSIVE_CLUSTER_SCHEMA_VERSION_V1 and power != 1.:
        raise ValueError('aggressive cluster v2 requires p=1')
    if not node_rows:
        nodes, clusters = _empty_aggressive_nodes(), _empty_aggressive_clusters()
        for frame in (nodes, clusters):
            frame.attrs['aggressive_cluster_schema_version'] = schema_version
        return AggressiveClusterArtifact(
            nodes=nodes, clusters=clusters, schema_version=schema_version
        )

    if schema_version == AGGRESSIVE_CLUSTER_SCHEMA_VERSION_ADJACENT:
        clusters, link_quality = _adjacent_sized_aggressive_groups(node_rows, wall_scale, event_scale)
    elif schema_version == AGGRESSIVE_CLUSTER_SCHEMA_VERSION:
        clusters, link_quality = _mutual_aggressive_groups(node_rows, wall_scale, event_scale, qty_scale)
    else:
        clusters, link_quality = _adjacent_aggressive_groups(node_rows, wall_scale, event_scale, power)
    return _aggressive_cluster_statistics(node_rows, clusters, link_quality,
        qty_scale=qty_scale,depth_scale=depth_scale,schema_version=schema_version)


def _adjacent_aggressive_groups(node_rows, wall_scale, event_scale, power):

    clusters: list[list[int]] = []
    link_quality: dict[tuple[int, int], float] = {}
    horizon_multiplier = (-math.log(0.01)) ** (1.0 / power)
    indices_by_side: dict[str, list[int]] = {}
    for index, node in enumerate(node_rows):
        indices_by_side.setdefault(str(node["side"]), []).append(index)
    for side in sorted(indices_by_side):
        ordered_indices = sorted(
            indices_by_side[side],
            key=lambda index: (
                int(node_rows[index]["aggressive_first_seq"]),
                int(node_rows[index]["order_id"]),
            ),
        )
        current: list[int] = []
        previous_index: int | None = None
        for index in ordered_indices:
            node = node_rows[index]
            if previous_index is None:
                current = [index]
            else:
                previous = node_rows[previous_index]
                wall = max(
                    (
                        pd.Timestamp(node["aggressive_first_ts"])
                        - pd.Timestamp(previous["aggressive_first_ts"])
                    ).total_seconds(),
                    0.0,
                )
                events = max(
                    int(node["aggressive_first_seq"])
                    - int(previous["aggressive_first_seq"])
                    - 1,
                    0,
                )
                connected = (
                    wall <= wall_scale * horizon_multiplier
                    and events <= event_scale * horizon_multiplier
                )
                if not connected:
                    clusters.append(current)
                    current = [index]
                else:
                    current.append(index)
                    link_quality[(previous_index, index)] = math.sqrt(
                        stretched_exponential_kernel(wall, theta=wall_scale, p=power)
                        * stretched_exponential_kernel(events, theta=event_scale, p=power)
                    )
            previous_index = index
        if current:
            clusters.append(current)

    return clusters, link_quality


def aggressive_quantity_gate(left, right):
    """Exact registered integer gate shared by segmentation and diagnostics."""
    a, b = _positive_integer_quantity(left), _positive_integer_quantity(right)
    return a > 0 and b > 0 and 10 * abs(b - a) <= min(a, b)


def _adjacent_sized_aggressive_groups(node_rows, wall_scale, event_scale):
    groups, quality = [], {}
    by_side = {}
    for index, row in enumerate(node_rows):
        by_side.setdefault(str(row['side']), []).append(index)
    for side in sorted(by_side):
        ordered = sorted(by_side[side], key=lambda i: (
            int(node_rows[i]['aggressive_first_seq']), int(node_rows[i]['order_id'])))
        current = []
        for index in ordered:
            if current:
                previous = current[-1]
                left, right = node_rows[previous], node_rows[index]
                dt = int(pd.Timestamp(right['aggressive_first_ts']).value) - int(pd.Timestamp(left['aggressive_first_ts']).value)
                connected = (0 <= dt <= AGGRESSIVE_LINK_NANOSECONDS
                    and aggressive_quantity_gate(left['submit_qty'], right['submit_qty']))
                if connected:
                    dn = max(int(right['aggressive_first_seq']) - int(left['aggressive_first_seq']) - 1, 0)
                    quality[previous, index] = math.sqrt(math.exp(-dt / 1e9 / wall_scale) * math.exp(-dn / event_scale))
                else:
                    groups.append(current)
                    current = []
            current.append(index)
        if current:
            groups.append(current)
    return groups, quality


def _mutual_aggressive_groups(node_rows, wall_scale, event_scale, qty_scale):
    """分批保留两端最优边，再由公共 mutual_best 匹配；内存不随候选边总数增长。"""
    nodes = pd.DataFrame(node_rows).reset_index(names='_index')
    best_left = best_right = None
    edge_key = ['cancel_order_id', 'cancel_seq', 'replacement_order_id']
    for _, side in nodes.groupby('side', sort=True):
        side = side.sort_values(['aggressive_first_ts','aggressive_first_seq','order_id'],kind='stable')
        indices = side['_index'].to_numpy(np.int64)
        seq = side.aggressive_first_seq.to_numpy(np.int64)
        stamps = pd.to_datetime(side.aggressive_first_ts).to_numpy(dtype='datetime64[ns]').view(np.int64)
        quantities = np.asarray([_positive_integer_quantity(q) for q in side.submit_qty],dtype=np.int64)
        ids = side.order_id.to_numpy(np.int64)
        starts = np.searchsorted(stamps,stamps,side='left')
        stops = np.searchsorted(stamps,stamps+AGGRESSIVE_LINK_NANOSECONDS,side='right')
        for left,right in _ragged_window_pairs(starts,stops):
            # 差值除以 10 的整数比较等价于 10*|Δq|<=min(q)，避免乘法溢出。
            eligible = ((seq[right]>seq[left]) & (quantities[left]>0) & (quantities[right]>0)
                & (np.abs(quantities[right]-quantities[left])<=np.minimum(quantities[left],quantities[right])//10))
            left,right = left[eligible],right[eligible]
            if not len(left):
                continue
            wall = (stamps[right]-stamps[left])/1e9
            events = np.maximum(seq[right]-seq[left]-1,0)
            quality = np.sqrt(np.exp(-wall/wall_scale)*np.exp(-events/event_scale))
            score = quality*np.exp(-np.abs(np.log(quantities[right]/quantities[left]))/qty_scale)
            # 前驱映射为 cancel，后继映射为 replacement；同分沿用公共排序。
            frame = pd.DataFrame(dict(cancel_order_id=ids[left],cancel_seq=seq[left],
                replacement_order_id=ids[right],replacement_submit_seq=seq[right],
                abs_delta_t_seconds=wall,edge_score=score,time_similarity=quality,
                _left_index=indices[left],_right_index=indices[right]))
            ordered = _ordered_edges(frame,'edge_score')
            local_left = ordered.drop_duplicates(['cancel_order_id','cancel_seq'])
            local_right = ordered.drop_duplicates('replacement_order_id')
            best_left = (local_left if best_left is None else _ordered_edges(
                pd.concat([best_left,local_left],ignore_index=True),'edge_score').drop_duplicates(['cancel_order_id','cancel_seq']))
            best_right = (local_right if best_right is None else _ordered_edges(
                pd.concat([best_right,local_right],ignore_index=True),'edge_score').drop_duplicates('replacement_order_id'))
    if best_left is None:
        return [[i] for i in range(len(node_rows))], {}
    # 每端的全局最佳边均保留在并集中；删去其他候选不改变 mutual_best。
    selected = match_candidate_edges(pd.concat([best_left,best_right],ignore_index=True).drop_duplicates(edge_key),mode='mutual_best')
    # to_dict 保持带下划线列名，避免 namedtuple 重命名索引字段。
    successors = {int(row['_left_index']):int(row['_right_index']) for row in selected.to_dict('records')}
    predecessors = set(successors.values())
    quality = {(int(row['_left_index']),int(row['_right_index'])):float(row['time_similarity'])
               for row in selected.to_dict('records')}
    groups = []
    for root in range(len(node_rows)):
        if root in predecessors:
            continue
        path = [root]
        while path[-1] in successors:
            path.append(successors[path[-1]])
        groups.append(path)
    return groups, quality


def _positive_integer_quantity(value):
    if isinstance(value,(bool,np.bool_)):
        return 0
    try:
        integer = int(value)
        return integer if integer>0 and integer<=np.iinfo(np.int64).max and integer==value else 0
    except (TypeError,ValueError,OverflowError):
        return 0


def _aggressive_cluster_statistics(node_rows, clusters, link_quality, *, qty_scale, depth_scale, schema_version):
    def group_key(values):
        first = min(int(node_rows[index]['aggressive_first_seq']) for index in values)
        return ((first,min(int(node_rows[index]['order_id']) for index in values))
                if schema_version == AGGRESSIVE_CLUSTER_SCHEMA_VERSION else first)

    cluster_rows: list[dict[str, object]] = []
    for number, indices in enumerate(
        sorted(
            clusters,
            key=group_key,
        ),
        start=1,
    ):
        cluster_id = f"aggr_{number:06d}"
        group_indices = sorted(
            indices,
            key=lambda index: (
                int(node_rows[index]["aggressive_first_seq"]),
                int(node_rows[index]["order_id"]),
            ),
        )
        group = [node_rows[index] for index in group_indices]
        for node in group:
            node["cluster_id"] = cluster_id
            node["schema_version"] = schema_version
            node["submit_qty"] = float(node["submit_qty"])
        if len(group) == 1:
            node = group[0]
            quantity = node['submit_qty']
            total = 0.0 + float(node['aggressive_traded_qty'])
            submitted = 0.0 if math.isnan(quantity) else 0.0 + quantity
            depth = float(node['opponent_depth_topn_pre'])
            cluster_rows.append(dict(schema_version=schema_version, cluster_id=cluster_id,
                date=str(node['date']), code=str(node['code']), side=str(node['side']),
                order_ids=(int(node['order_id']),), node_count=1,
                cluster_start_ts=pd.Timestamp(node['aggressive_first_ts']),
                cluster_end_ts=pd.Timestamp(node['aggressive_last_ts']), interval_seconds=(),
                interval_cv=math.nan, edge_time_quality_mean=0.0,
                quantity_stability=1.0 if math.isfinite(quantity) and quantity > 0.0 else math.nan,
                aggressive_traded_qty=total,
                depth_consumption=sat(total / depth, c=depth_scale) if math.isfinite(depth) and depth > 0.0 else math.nan,
                state_response=0.0, market_volume_alignment=0.0,
                completion_ratio=min(total / submitted, 1.0) if submitted > 0.0 else math.nan))
            continue
        intervals = [
            max(
                (
                    pd.Timestamp(group[position]["aggressive_first_ts"])
                    - pd.Timestamp(group[position - 1]["aggressive_first_ts"])
                ).total_seconds(),
                0.0,
            )
            for position in range(1, len(group))
        ]
        qualities = [
            link_quality[(int(group_indices[position - 1]), int(group_indices[position]))]
            for position in range(1, len(group_indices))
        ]
        quantities = np.asarray(
            [node["submit_qty"] for node in group],
            dtype="float64",
        )
        valid_quantities = quantities[np.isfinite(quantities) & (quantities > 0.0)]
        quantity_stability = (
            math.exp(-float(np.std(np.log(valid_quantities), ddof=0)) / qty_scale)
            if len(valid_quantities) == len(group) and len(valid_quantities) > 0
            else math.nan
        )
        total_aggressive = float(
            np.sum(
                np.asarray(
                    [node["aggressive_traded_qty"] for node in group],
                    dtype="float64",
                )
            )
        )
        depths = np.asarray(
            [node["opponent_depth_topn_pre"] for node in group],
            dtype="float64",
        )
        valid_depths = depths[np.isfinite(depths)]
        depth_consumption = (
            sat(total_aggressive / float(valid_depths[0]), c=depth_scale)
            if len(valid_depths) and float(valid_depths[0]) > 0.0
            else math.nan
        )
        responses = np.asarray(
            [node["state_response"] for node in group],
            dtype="float64",
        )
        later_responses = responses[1:]
        state_response = (
            float(np.nanmean(later_responses))
            if len(later_responses) and np.isfinite(later_responses).any()
            else 0.0
        )
        volume_alignment = _volume_alignment_rows(group, qty_scale)
        submitted_total = float(np.nansum(quantities))
        completion = (
            min(total_aggressive / submitted_total, 1.0)
            if submitted_total > 0.0
            else math.nan
        )
        cluster_rows.append(
            {
                "schema_version": schema_version,
                "cluster_id": cluster_id,
                "date": str(group[0]["date"]),
                "code": str(group[0]["code"]),
                "side": str(group[0]["side"]),
                "order_ids": tuple(int(node["order_id"]) for node in group),
                "node_count": len(group),
                "cluster_start_ts": min(
                    pd.Timestamp(node["aggressive_first_ts"])
                    for node in group
                ),
                "cluster_end_ts": max(
                    pd.Timestamp(node["aggressive_last_ts"])
                    for node in group
                ),
                "interval_seconds": tuple(float(value) for value in intervals),
                "interval_cv": _coefficient_of_variation(intervals),
                "edge_time_quality_mean": _mean(qualities) if qualities else 0.0,
                "quantity_stability": quantity_stability,
                "aggressive_traded_qty": total_aggressive,
                "depth_consumption": depth_consumption,
                "state_response": state_response,
                "market_volume_alignment": volume_alignment,
                "completion_ratio": completion,
            }
        )

    nodes = pd.DataFrame(node_rows, columns=AGGRESSIVE_NODE_COLUMNS)
    nodes = nodes.sort_values(["aggressive_first_seq", "order_id"], kind="mergesort")
    nodes = nodes.reset_index(drop=True).loc[:, AGGRESSIVE_NODE_COLUMNS]
    result = pd.DataFrame(cluster_rows, columns=AGGRESSIVE_CLUSTER_COLUMNS)
    nodes.attrs["aggressive_cluster_schema_version"] = schema_version
    result.attrs["aggressive_cluster_schema_version"] = schema_version
    return AggressiveClusterArtifact(nodes=nodes, clusters=result, schema_version=schema_version)


def _order_prestate_map(event_prestate: pd.DataFrame) -> Mapping[int, Mapping[str, object]]:
    required = {"event_leg", "action_order_id"}
    if event_prestate.empty or not required.issubset(event_prestate.columns):
        return MappingProxyType({})
    orders = event_prestate.loc[event_prestate["event_leg"].astype(str).eq("order")]
    if orders["action_order_id"].duplicated().any():
        raise ValueError("order prestate contains duplicate action_order_id")
    records = orders.to_dict(orient="records")
    return MappingProxyType(
        {
            int(row["action_order_id"]): MappingProxyType(row)
            for row in records
        }
    )


def _bbo_follow_residual(
    order_ids: tuple[int, ...],
    by_order: Mapping[int, object],
    prestate: Mapping[int, Mapping[str, object]],
) -> float:
    prices: list[float] = []
    bbo: list[float] = []
    for order_id in order_ids:
        row = by_order[order_id]
        state = prestate.get(order_id)
        price = _optional_non_negative(row.submit_price_tick)
        if state is None or price is None or price <= 0.0:
            return math.nan
        column = "best_bid_tick_pre" if str(row.side) == "B" else "best_ask_tick_pre"
        best = _optional_non_negative(state.get(column))
        if best is None or best <= 0.0:
            return math.nan
        prices.append(price)
        bbo.append(best)
    if len(prices) < 2:
        return math.nan
    residuals = [
        abs((prices[index] - prices[index - 1]) - (bbo[index] - bbo[index - 1]))
        for index in range(1, len(prices))
    ]
    return _mean(residuals)


def _terminal_anchor(row: object) -> pd.Timestamp:
    for name in ("terminal_ts", "last_cancel_ts", "submit_ts"):
        value = getattr(row, name, pd.NaT)
        if not pd.isna(value):
            return pd.Timestamp(value)
    return pd.NaT


def _volume_alignment(group: pd.DataFrame, theta_qty: float) -> float:
    similarities: list[float] = []
    for row in group.iloc[1:].itertuples(index=False):
        submitted = _optional_non_negative(row.submit_qty)
        recent = _optional_non_negative(row.recent_trade_qty_pre)
        if submitted is None or recent is None or submitted <= 0.0 or recent <= 0.0:
            continue
        similarities.append(
            math.exp(-abs(math.log(submitted / recent)) / theta_qty)
        )
    return _mean(similarities) if similarities else 0.0


def _volume_alignment_rows(
    rows: list[dict[str, object]],
    theta_qty: float,
) -> float:
    similarities: list[float] = []
    for row in rows[1:]:
        submitted = _optional_non_negative(row["submit_qty"])
        recent = _optional_non_negative(row["recent_trade_qty_pre"])
        if submitted is None or recent is None or submitted <= 0.0 or recent <= 0.0:
            continue
        similarities.append(
            math.exp(-abs(math.log(submitted / recent)) / theta_qty)
        )
    return _mean(similarities) if similarities else 0.0


def _numeric_array(frame: pd.DataFrame, column: str) -> np.ndarray:
    if column not in frame.columns:
        return np.full(len(frame), np.nan, dtype=np.float64)
    return pd.to_numeric(
        frame[column],
        errors="coerce",
    ).to_numpy(dtype=np.float64)


def _finite_values(values: np.ndarray) -> list[float]:
    return [
        float(value)
        for value in values
        if math.isfinite(float(value))
    ]


def _event_dicts(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    return [event for event in value if isinstance(event, dict)]


def _optional_integer(value: object) -> int | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or int(number) != number:
        return None
    return int(number)


def _optional_non_negative(value: object) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number < 0.0:
        return None
    return number


def _non_negative_or_zero(value: object) -> float:
    number = _optional_non_negative(value)
    return number if number is not None else 0.0


def _mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else math.nan


def _geometric_mean(values: list[float]) -> float:
    if not values or any(not math.isfinite(value) or value < 0.0 for value in values):
        return math.nan
    if any(value == 0.0 for value in values):
        return 0.0
    return math.exp(sum(math.log(value) for value in values) / len(values))


def _coefficient_of_variation(values: list[float]) -> float:
    if not values:
        return math.nan
    mean = _mean(values)
    if mean == 0.0:
        return 0.0 if all(value == 0.0 for value in values) else math.inf
    return float(np.std(np.asarray(values, dtype="float64"), ddof=0) / mean)


def _positive(value: object, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be positive") from exc
    if not math.isfinite(number) or number <= 0.0:
        raise ValueError(f"{name} must be positive")
    return number


def _require_columns(frame: pd.DataFrame, required: set[str], name: str) -> None:
    missing = sorted(required - set(frame.columns))
    if missing:
        raise KeyError(f"{name} is missing required columns: {missing}")


def _empty_chains() -> pd.DataFrame:
    result = pd.DataFrame(columns=CHAIN_COLUMNS)
    result.attrs["chain_schema_version"] = CHAIN_SCHEMA_VERSION
    return result


def _empty_aggressive_nodes() -> pd.DataFrame:
    result = pd.DataFrame(columns=AGGRESSIVE_NODE_COLUMNS)
    result.attrs["aggressive_cluster_schema_version"] = AGGRESSIVE_CLUSTER_SCHEMA_VERSION
    return result


def _empty_aggressive_clusters() -> pd.DataFrame:
    result = pd.DataFrame(columns=AGGRESSIVE_CLUSTER_COLUMNS)
    result.attrs["aggressive_cluster_schema_version"] = AGGRESSIVE_CLUSTER_SCHEMA_VERSION
    return result
