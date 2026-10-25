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

from .formal_pairing import match_candidate_edges
from .formal_primitives import sat, stretched_exponential_kernel


CHAIN_SCHEMA_VERSION = "chain_v1"
AGGRESSIVE_CLUSTER_SCHEMA_VERSION = "aggressive_cluster_v1"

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
    referenced = set(pd.to_numeric(matched["cancel_order_id"], errors="raise").astype(int))
    referenced |= set(
        pd.to_numeric(matched["replacement_order_id"], errors="raise").astype(int)
    )
    needed = lifecycle_ids.isin(referenced)
    life = lifecycle.loc[needed, [name for name in lifecycle.columns if name in {
        "date", "code", "order_id", "submit_seq", "submit_ts", "side", "submit_price_tick",
        "submit_qty", "traded_qty", "terminal_ts", "last_cancel_ts",
    }]].copy()
    life["order_id"] = lifecycle_ids.loc[needed]
    by_order = {int(row.order_id): row for row in life.itertuples(index=False)}
    unknown = referenced - set(by_order)
    if unknown:
        raise KeyError(f"chain edges reference unknown order ids: {sorted(unknown)}")

    parent: dict[int, int] = {}

    def find(node: int) -> int:
        parent.setdefault(node, node)
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def union(left: int, right: int) -> None:
        root_left, root_right = find(left), find(right)
        if root_left != root_right:
            parent[max(root_left, root_right)] = min(root_left, root_right)

    for old_id, new_id in zip(matched["cancel_order_id"], matched["replacement_order_id"]):
        union(int(old_id), int(new_id))

    components: dict[int, set[int]] = {}
    for order_id in sorted(referenced):
        components.setdefault(find(order_id), set()).add(order_id)
    ordered_components = sorted(
        components.values(),
        key=lambda ids: min((int(by_order[value].submit_seq), value) for value in ids),
    )
    chain_by_order: dict[int, str] = {}
    for number, order_ids in enumerate(ordered_components, start=1):
        chain_id = f"chain_{number:06d}"
        for order_id in order_ids:
            chain_by_order[order_id] = chain_id
    matched["chain_id"] = pd.to_numeric(
        matched["cancel_order_id"], errors="raise"
    ).astype(int).map(chain_by_order)

    prestate = (
        order_prestate_by_id
        if order_prestate_by_id is not None
        else _order_prestate_map(event_prestate)
    )
    edges_by_chain = _group_edges_by_chain(matched)
    cancel_order_ids = pd.to_numeric(
        matched["cancel_order_id"], errors="raise"
    ).to_numpy(dtype=np.int64)
    replacement_order_ids = pd.to_numeric(
        matched["replacement_order_id"], errors="raise"
    ).to_numpy(dtype=np.int64)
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
    for order_ids_set in ordered_components:
        ordered_ids = tuple(
            sorted(
                order_ids_set,
                key=lambda value: (int(by_order[value].submit_seq), value),
            )
        )
        chain_id = chain_by_order[ordered_ids[0]]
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
                "edge_quality_q20": _quantile(edge_scores, 0.2),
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

    chains = pd.DataFrame(rows, columns=CHAIN_COLUMNS)
    chains.attrs["chain_schema_version"] = CHAIN_SCHEMA_VERSION
    matched.attrs["chain_schema_version"] = CHAIN_SCHEMA_VERSION
    return ChainArtifact(edges=matched.reset_index(drop=True), chains=chains)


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
    for row in node_lifecycle.itertuples(index=False):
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
                "submit_qty": float(row.submit_qty),
                "aggressive_traded_qty": sum(
                    float(event["qty"]) for event in active_trades
                ),
                "aggressive_first_seq": int(active_trades[0]["seq"]),
                "aggressive_first_ts": pd.Timestamp(active_trades[0]["ts"]),
                "aggressive_last_seq": int(active_trades[-1]["seq"]),
                "aggressive_last_ts": pd.Timestamp(active_trades[-1]["ts"]),
                "opponent_depth_topn_pre": depth if depth is not None else math.nan,
                "recent_trade_qty_pre": recent_qty if recent_qty is not None else math.nan,
                "state_response": response,
            }
        )
    return _cluster_aggressive_rows(node_rows, wall_scale=wall_scale, event_scale=event_scale,
        qty_scale=qty_scale, power=power, depth_scale=depth_scale)


def regroup_aggressive_clusters(nodes: pd.DataFrame, *, theta_wall_seconds: float,
        theta_events: float, theta_qty: float, p: float, c_depth_consumption: float,
        c_state_response_ratio: float) -> AggressiveClusterArtifact:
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
        depth_scale=_positive(c_depth_consumption,'c_depth_consumption'))


def _cluster_aggressive_rows(node_rows, *, wall_scale, event_scale, qty_scale, power, depth_scale):
    if not node_rows:
        return AggressiveClusterArtifact(
            nodes=_empty_aggressive_nodes(), clusters=_empty_aggressive_clusters()
        )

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

    cluster_rows: list[dict[str, object]] = []
    for number, indices in enumerate(
        sorted(
            clusters,
            key=lambda values: min(
                int(node_rows[index]["aggressive_first_seq"])
                for index in values
            ),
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
                "schema_version": AGGRESSIVE_CLUSTER_SCHEMA_VERSION,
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
    nodes.attrs["aggressive_cluster_schema_version"] = AGGRESSIVE_CLUSTER_SCHEMA_VERSION
    result.attrs["aggressive_cluster_schema_version"] = AGGRESSIVE_CLUSTER_SCHEMA_VERSION
    return AggressiveClusterArtifact(nodes=nodes, clusters=result)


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


def _quantile(values: list[float], q: float) -> float:
    return float(np.quantile(np.asarray(values, dtype="float64"), q)) if values else math.nan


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
