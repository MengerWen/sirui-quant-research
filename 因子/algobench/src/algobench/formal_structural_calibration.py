"""Raw observations for the nine structural Open5m calibration groups."""

from __future__ import annotations

from dataclasses import dataclass, field
from collections import deque
import math
import time
from types import MappingProxyType
from typing import Mapping

import numpy as np
import pandas as pd

from .formal_calibration_quantiles import WeightedSupportRun, reduce_stock_day


STRUCTURAL_CALIBRATION_SCHEMA_VERSION = "open5m-structural-calibration-observations-v2"
PARAMETER_GROUP_IDS = (
    "f16_priority_scales",
    "f31_bottleneck_threshold",
    "f40_matching_gates",
    "lambda40",
    "lambda42",
    "f85_depth_scale",
    "lambda_RV",
    "z12_depth_scales",
    "p03_depletion_scale",
)
SUPPORT_IDS = (
    "f16.queue_improvement_ratio",
    "f16.price_priority_ticks",
    "f31.bottleneck_quality",
    "f40.episode_gap_seconds",
    "f40.episode_gap_events",
    "f40.search_gap_seconds",
    "f40.search_gap_events",
    "f40.price_distance_ticks",
    "f40.path_transitions",
    "lambda40.best_W",
    "lambda42.best_R",
    "f85.two_sided_best_depth",
    "lambda_RV.v32",
    "z12.bid_top5_depth",
    "z12.ask_top5_depth",
    "p03.depletion",
)
GROUPED_SUPPORT_IDS = (
    "f85.two_sided_best_depth",
    "z12.bid_top5_depth",
    "z12.ask_top5_depth",
)
_DENSE_MATCHING_MAX_NODES = 256


@dataclass(frozen=True)
class CoverageCounts:
    eligible: int = 0
    filtered: int = 0
    missing: int = 0
    fallback: int = 0


@dataclass(frozen=True)
class StockMetadata:
    exchange: str
    board: str
    liquidity: str

    @property
    def full_group(self) -> str:
        return "|".join((self.exchange, self.board, self.liquidity))


@dataclass(frozen=True)
class StructuralCalibrationParameters:
    theta_wall_seconds: float = 1.9476383052001007
    theta_events: float = 24785.500802472394
    theta_qty: float = 0.1069152039165119
    theta_price_ticks: float = 5.7707801635558535
    p: float = 1.0
    f40_episode_wall_seconds: float = 3.11
    f40_episode_event_gap: int = 2**31 - 1
    f40_search_wall_seconds: float = 3.11
    f40_search_event_gap: int = 2**31 - 1
    f40_price_upper_ticks: int = 2**31 - 1
    lambda40: float = 0.0


@dataclass(frozen=True)
class StockDayTelemetry:
    replay_count: int
    collector_seconds: Mapping[str, float]
    input_rows: Mapping[str, int]


@dataclass(frozen=True)
class StockDayCalibrationObservations:
    supports: Mapping[str, WeightedSupportRun]
    grouped_supports: Mapping[str, Mapping[str, WeightedSupportRun]]
    coverage: Mapping[str, CoverageCounts]
    telemetry: StockDayTelemetry
    schema_version: str = STRUCTURAL_CALIBRATION_SCHEMA_VERSION

    def __post_init__(self) -> None:
        unknown = sorted(set(self.supports) - set(SUPPORT_IDS))
        if unknown:
            raise ValueError(f"unknown structural calibration supports: {unknown}")
        if set(self.coverage) != set(SUPPORT_IDS):
            raise ValueError("coverage must contain every structural support id")


@dataclass(frozen=True)
class F16PriorityPrimitives:
    old_ahead: np.ndarray
    new_ahead: np.ndarray
    directed_price_ticks: np.ndarray
    observable: np.ndarray
    queue_improvement_ratio: np.ndarray
    price_priority_ticks: np.ndarray


def positive_values(values: object) -> np.ndarray:
    result = np.asarray(values, dtype=np.float64)
    if result.ndim != 1:
        raise ValueError("calibration primitive must be one-dimensional")
    return result[np.isfinite(result) & (result > 0.0)]


def build_f16_priority_primitives(
    edges: pd.DataFrame,
    cancel_prestate: pd.DataFrame,
    order_prestate: pd.DataFrame,
) -> F16PriorityPrimitives:
    """Build the raw price-time priority arrays shared by scorer and calibration."""

    count = len(edges)
    queue = np.full(count, np.nan, dtype=np.float64)
    price = np.full(count, np.nan, dtype=np.float64)
    if count == 0:
        empty = np.empty(0, dtype=np.float64)
        return F16PriorityPrimitives(empty, empty, empty, np.zeros(0, dtype=bool), empty, empty)
    cancel = cancel_prestate.copy()
    cancel["_key"] = list(
        zip(
            pd.to_numeric(cancel["action_order_id"], errors="coerce"),
            pd.to_numeric(cancel["seq"], errors="coerce"),
            strict=True,
        )
    )
    old_lookup = dict(
        zip(cancel["_key"], pd.to_numeric(cancel["qty_ahead_pre"], errors="coerce"), strict=True)
    )
    orders = order_prestate.drop_duplicates("action_order_id", keep="first")
    new_lookup = dict(
        zip(
            pd.to_numeric(orders["action_order_id"], errors="coerce"),
            pd.to_numeric(orders["qty_ahead_pre"], errors="coerce"),
            strict=True,
        )
    )
    old_raw: list[object] = []
    new_raw: list[object] = []
    for row in edges.itertuples(index=False):
        old_id = pd.to_numeric(row.cancel_order_id, errors="coerce")
        old_seq = pd.to_numeric(row.cancel_seq, errors="coerce")
        new_id = pd.to_numeric(row.replacement_order_id, errors="coerce")
        old_key = (
            (float(old_id), float(old_seq))
            if pd.notna(old_id) and pd.notna(old_seq)
            else None
        )
        old_raw.append(old_lookup.get(old_key, np.nan))
        new_raw.append(
            new_lookup.get(float(new_id), np.nan) if pd.notna(new_id) else np.nan
        )
    old = pd.to_numeric(pd.Series(old_raw), errors="coerce").to_numpy(dtype=np.float64)
    new = pd.to_numeric(pd.Series(new_raw), errors="coerce").to_numpy(dtype=np.float64)
    directed = pd.to_numeric(edges["directed_price_change_ticks"], errors="coerce").to_numpy(
        dtype=np.float64
    )
    observable = np.isfinite(old) & (old >= 0.0) & np.isfinite(new) & (new >= 0.0) & np.isfinite(directed)
    same_better = observable & (directed == 0.0) & (old > 0.0) & (new < old)
    queue[same_better] = (old[same_better] - new[same_better]) / old[same_better]
    better_price = observable & (directed > 0.0)
    price[better_price] = directed[better_price]
    return F16PriorityPrimitives(old, new, directed, observable, queue, price)


def f16_priority_raw_observations(
    edges: pd.DataFrame,
    cancel_prestate: pd.DataFrame,
    order_prestate: pd.DataFrame,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    primitives = build_f16_priority_primitives(edges, cancel_prestate, order_prestate)
    return (
        primitives.queue_improvement_ratio,
        primitives.price_priority_ticks,
        primitives.observable,
    )


def simple_path_bottlenecks(edges: pd.DataFrame) -> np.ndarray:
    """Collect minimum edge quality only from causal directed simple paths."""

    if edges.empty:
        return np.empty(0, dtype=np.float64)
    required = {
        "cancel_order_id",
        "cancel_seq",
        "replacement_order_id",
        "replacement_submit_seq",
        "edge_score",
    }
    missing = required.difference(edges.columns)
    if missing:
        raise KeyError(f"path edges are missing columns: {sorted(missing)}")
    work = edges.loc[:, sorted(required)].copy()
    work["edge_score"] = pd.to_numeric(work["edge_score"], errors="coerce")
    work = work[np.isfinite(work["edge_score"]) & work["edge_score"].between(0.0, 1.0)]
    parent: dict[int, int] = {}

    def find(value: int) -> int:
        parent.setdefault(value, value)
        while parent[value] != value:
            parent[value] = parent[parent[value]]
            value = parent[value]
        return value

    def union(left: int, right: int) -> None:
        a, b = find(left), find(right)
        if a != b:
            parent[max(a, b)] = min(a, b)

    for row in work.itertuples(index=False):
        union(int(row.cancel_order_id), int(row.replacement_order_id))
    groups: dict[int, list[object]] = {}
    for row in work.itertuples(index=False):
        groups.setdefault(find(int(row.cancel_order_id)), []).append(row)
    result: list[float] = []
    for rows in groups.values():
        nodes = {int(row.cancel_order_id) for row in rows} | {
            int(row.replacement_order_id) for row in rows
        }
        if len(rows) < 2 or len(rows) != len(nodes) - 1:
            continue
        incoming = {node: 0 for node in nodes}
        outgoing = {node: 0 for node in nodes}
        successor: dict[int, int] = {}
        causal = True
        for row in rows:
            left, right = int(row.cancel_order_id), int(row.replacement_order_id)
            outgoing[left] += 1
            incoming[right] += 1
            successor[left] = right
            causal &= int(row.replacement_submit_seq) > int(row.cancel_seq)
        roots = [node for node in nodes if incoming[node] == 0]
        tails = [node for node in nodes if outgoing[node] == 0]
        if (
            not causal
            or any(value > 1 for value in incoming.values())
            or any(value > 1 for value in outgoing.values())
            or len(roots) != 1
            or len(tails) != 1
        ):
            continue
        visited: set[int] = set()
        node = roots[0]
        while node not in visited:
            visited.add(node)
            if node not in successor:
                break
            node = successor[node]
        if visited == nodes:
            result.append(min(float(row.edge_score) for row in rows))
    return positive_values(result)


def build_f40_trade_episodes(
    lifecycle: pd.DataFrame,
    *,
    episode_wall_seconds: float,
    episode_event_gap: int,
) -> tuple[pd.DataFrame, np.ndarray, np.ndarray]:
    trades: list[dict[str, object]] = []
    for order in lifecycle.itertuples(index=False):
        if str(order.ord_type).strip().upper() != "L":
            continue
        for position, event in enumerate(order.trade_events if isinstance(order.trade_events, list) else []):
            aggressor = event.get("formal_aggressor_order_id")
            if event.get("formal_aggressor_determined") is True and aggressor == int(order.order_id):
                continue
            timestamp = pd.Timestamp(event.get("ts"))
            price = float(event.get("price_tick", order.submit_price_tick))
            quantity = float(event.get("qty", 0.0))
            sequence = int(event.get("seq"))
            if pd.isna(timestamp) or not np.isfinite(price) or price <= 0.0 or quantity <= 0.0:
                continue
            trades.append(
                {
                    "order_id": int(order.order_id),
                    "side": str(order.side),
                    "price_tick": price,
                    "trade_ts": timestamp,
                    "trade_seq": sequence,
                    "trade_identity": str(event.get("trade_id", f"{order.order_id}:{sequence}:{position}")),
                    "qty": quantity,
                }
            )
    columns = (
        "episode_id",
        "order_id",
        "side",
        "price_tick",
        "end_ts",
        "end_seq",
        "consumed_qty",
    )
    if not trades:
        return pd.DataFrame(columns=columns), np.empty(0), np.empty(0)
    frame = pd.DataFrame(trades).drop_duplicates("trade_identity", keep="first").sort_values(
        ["order_id", "price_tick", "trade_ts", "trade_seq", "trade_identity"], kind="mergesort"
    )
    wall_samples: list[float] = []
    event_samples: list[float] = []
    episodes: list[dict[str, object]] = []
    episode_id = 0
    for (_, _), group in frame.groupby(["order_id", "price_tick"], sort=True):
        current: dict[str, object] | None = None
        for row in group.itertuples(index=False):
            if current is None:
                current = {
                    "episode_id": episode_id,
                    "order_id": int(row.order_id),
                    "side": str(row.side),
                    "price_tick": float(row.price_tick),
                    "end_ts": pd.Timestamp(row.trade_ts),
                    "end_seq": int(row.trade_seq),
                    "consumed_qty": float(row.qty),
                }
                episode_id += 1
                continue
            wall = (pd.Timestamp(row.trade_ts) - pd.Timestamp(current["end_ts"])).total_seconds()
            event_gap = int(row.trade_seq) - int(current["end_seq"])
            if wall > 0.0:
                wall_samples.append(wall)
            if event_gap > 0:
                event_samples.append(float(event_gap))
            if 0.0 <= wall <= episode_wall_seconds and 0 <= event_gap <= episode_event_gap:
                current["end_ts"] = pd.Timestamp(row.trade_ts)
                current["end_seq"] = int(row.trade_seq)
                current["consumed_qty"] = float(current["consumed_qty"]) + float(row.qty)
            else:
                episodes.append(current)
                current = {
                    "episode_id": episode_id,
                    "order_id": int(row.order_id),
                    "side": str(row.side),
                    "price_tick": float(row.price_tick),
                    "end_ts": pd.Timestamp(row.trade_ts),
                    "end_seq": int(row.trade_seq),
                    "consumed_qty": float(row.qty),
                }
                episode_id += 1
        if current is not None:
            episodes.append(current)
    return pd.DataFrame(episodes, columns=columns), positive_values(wall_samples), positive_values(event_samples)


def build_f40_candidates(
    episodes: pd.DataFrame,
    lifecycle: pd.DataFrame,
    parameters: StructuralCalibrationParameters,
) -> tuple[pd.DataFrame, Mapping[str, np.ndarray]]:
    columns = (
        "episode_id",
        "episode_end_seq",
        "replacement_order_id",
        "replacement_submit_seq",
        "episode_end_ts",
        "replacement_submit_ts",
        "side",
        "wall_gap_seconds",
        "event_gap",
        "price_distance_ticks",
        "W",
    )
    anchors = {name: [] for name in ("wall", "event", "price")}
    chunks: dict[str, list[np.ndarray]] = {column: [] for column in columns}
    orders = lifecycle.copy()
    orders = orders[
        orders["ord_type"].astype(str).str.strip().str.upper().eq("L")
        & pd.to_numeric(orders["submit_price_tick"], errors="coerce").gt(0.0)
        & pd.to_numeric(orders["submit_qty"], errors="coerce").gt(0.0)
    ].sort_values(["submit_ts", "submit_seq", "order_id"], kind="mergesort")
    indexed: dict[str, tuple[pd.DataFrame, np.ndarray]] = {}
    for side, side_orders in orders.groupby(orders["side"].astype(str), sort=False):
        timestamps = pd.to_datetime(side_orders["submit_ts"]).to_numpy(dtype="datetime64[ns]")
        indexed[str(side)] = (side_orders.reset_index(drop=True), timestamps)
    for episode in episodes.itertuples(index=False):
        side_index = indexed.get(str(episode.side))
        if side_index is None:
            continue
        side_orders, timestamps = side_index
        end_ts = np.datetime64(pd.Timestamp(episode.end_ts), "ns")
        start = int(np.searchsorted(timestamps, end_ts, side="right"))
        stop = int(
            np.searchsorted(
                timestamps,
                end_ts + np.timedelta64(
                    int(parameters.f40_search_wall_seconds * 1_000_000_000), "ns"
                ),
                side="right",
            )
        )
        later = side_orders.iloc[start:stop]
        later = later[
            pd.to_numeric(later["submit_seq"], errors="coerce").gt(int(episode.end_seq))
        ]
        if later.empty:
            continue
        first = later.iloc[0]
        first_wall = (pd.Timestamp(first["submit_ts"]) - pd.Timestamp(episode.end_ts)).total_seconds()
        first_event = int(first["submit_seq"]) - int(episode.end_seq)
        first_price = abs(float(first["submit_price_tick"]) - float(episode.price_tick))
        if first_wall > 0.0:
            anchors["wall"].append(first_wall)
        if first_event > 0:
            anchors["event"].append(float(first_event))
        if first_price > 0.0:
            anchors["price"].append(first_price)
        submit_seq = pd.to_numeric(later["submit_seq"], errors="coerce").to_numpy(dtype=np.int64)
        submit_price = pd.to_numeric(
            later["submit_price_tick"], errors="coerce"
        ).to_numpy(dtype=np.float64)
        submit_qty = pd.to_numeric(later["submit_qty"], errors="coerce").to_numpy(
            dtype=np.float64
        )
        submit_ts = pd.to_datetime(later["submit_ts"]).to_numpy(dtype="datetime64[ns]")
        wall = (submit_ts - end_ts).astype("timedelta64[ns]").astype(np.int64) / 1e9
        event_gap = submit_seq - int(episode.end_seq)
        price_gap = np.abs(submit_price - float(episode.price_tick))
        keep = (
            (event_gap <= parameters.f40_search_event_gap)
            & (price_gap <= parameters.f40_price_upper_ticks)
        )
        if not np.any(keep):
            continue
        submit_seq = submit_seq[keep]
        submit_price = submit_price[keep]
        submit_qty = submit_qty[keep]
        submit_ts = submit_ts[keep]
        wall = wall[keep]
        event_gap = event_gap[keep]
        price_gap = price_gap[keep]
        weight = np.exp(
            (
                -0.5 * (wall / parameters.theta_wall_seconds) ** parameters.p
                -0.5 * (event_gap / parameters.theta_events) ** parameters.p
                -price_gap / parameters.theta_price_ticks
                -np.abs(np.log(submit_qty / float(episode.consumed_qty)))
                / parameters.theta_qty
            )
            / 3.0
        )
        length = len(weight)
        chunks["episode_id"].append(np.full(length, int(episode.episode_id), dtype=np.int64))
        chunks["episode_end_seq"].append(np.full(length, int(episode.end_seq), dtype=np.int64))
        chunks["replacement_order_id"].append(
            pd.to_numeric(later.loc[keep, "order_id"], errors="raise").to_numpy(dtype=np.int64)
        )
        chunks["replacement_submit_seq"].append(submit_seq)
        chunks["episode_end_ts"].append(np.full(length, end_ts, dtype="datetime64[ns]"))
        chunks["replacement_submit_ts"].append(submit_ts)
        chunks["side"].append(np.full(length, str(episode.side), dtype=object))
        chunks["wall_gap_seconds"].append(wall)
        chunks["event_gap"].append(event_gap)
        chunks["price_distance_ticks"].append(price_gap)
        chunks["W"].append(weight)
    candidate_frame = pd.DataFrame(
        {
            column: np.concatenate(values) if values else np.empty(0)
            for column, values in chunks.items()
        },
        columns=columns,
    )
    return candidate_frame, MappingProxyType(
        {
            "wall": positive_values(anchors["wall"]),
            "event": positive_values(anchors["event"]),
            "price": positive_values(anchors["price"]),
        }
    )


def best_positive_per_anchor(frame: pd.DataFrame, *, anchor: str, value: str) -> np.ndarray:
    if frame.empty:
        return np.empty(0, dtype=np.float64)
    values = pd.to_numeric(frame[value], errors="coerce")
    valid = frame.loc[np.isfinite(values) & values.gt(0.0), [anchor]].copy()
    valid[value] = values[np.isfinite(values) & values.gt(0.0)].to_numpy()
    return positive_values(valid.groupby(anchor, sort=True)[value].max().to_numpy())


def global_positive_matching(
    frame: pd.DataFrame,
    *,
    left: str,
    right: str,
    value: str,
    penalty: float,
) -> pd.DataFrame:
    """Exact deterministic maximum-weight one-to-one matching with an unmatched option."""

    if frame.empty:
        return frame.copy()
    work = frame.copy()
    work["_adjusted"] = pd.to_numeric(work[value], errors="coerce") - float(penalty)
    work = work[np.isfinite(work["_adjusted"]) & work["_adjusted"].gt(0.0)].copy()
    if work.empty:
        return work.drop(columns="_adjusted")
    left_ids = sorted(work[left].unique().tolist())
    right_ids = sorted(work[right].unique().tolist())
    left_pos = {key: index for index, key in enumerate(left_ids)}
    right_pos = {key: index for index, key in enumerate(right_ids)}
    chosen: dict[tuple[int, int], int] = {}
    tie_columns = [column for column in ("episode_end_ts", "episode_end_seq", "replacement_submit_ts", "replacement_submit_seq", right) if column in work]
    ordered = work.sort_values([value, *tie_columns], ascending=[False, *([True] * len(tie_columns))], kind="mergesort")
    for index, row in ordered.iterrows():
        cell = (left_pos[row[left]], right_pos[row[right]])
        if cell not in chosen:
            chosen[cell] = int(index)
    parent = np.arange(len(left_ids) + len(right_ids), dtype=np.int64)

    def find(node: int) -> int:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = int(parent[node])
        return node

    def union(a: int, b: int) -> None:
        root_a, root_b = find(a), find(b)
        if root_a != root_b:
            parent[root_b] = root_a

    for left_cell, right_cell in chosen:
        union(left_cell, len(left_ids) + right_cell)
    components: dict[int, list[tuple[int, int]]] = {}
    for cell in chosen:
        components.setdefault(find(cell[0]), []).append(cell)

    selected: list[int] = []
    for cells in components.values():
        component_left = sorted({cell[0] for cell in cells})
        component_right = sorted({cell[1] for cell in cells})
        local_left = {value: index for index, value in enumerate(component_left)}
        local_right = {value: index for index, value in enumerate(component_right)}
        if max(len(component_left), len(component_right)) <= _DENSE_MATCHING_MAX_NODES:
            from scipy.optimize import linear_sum_assignment

            size = max(len(component_left), len(component_right))
            objective = np.zeros((size, size), dtype=np.float64)
            for cell in cells:
                objective[local_left[cell[0]], local_right[cell[1]]] = float(
                    work.loc[chosen[cell], "_adjusted"]
                )
            rows, columns = linear_sum_assignment(objective, maximize=True)
            reverse_left = {value: key for key, value in local_left.items()}
            reverse_right = {value: key for key, value in local_right.items()}
            selected.extend(
                chosen[(reverse_left[int(row)], reverse_right[int(column)])]
                for row, column in zip(rows, columns, strict=True)
                if int(row) in reverse_left
                and int(column) in reverse_right
                and objective[int(row), int(column)] > 0.0
            )
            continue
        from scipy.sparse import coo_matrix
        from scipy.sparse.csgraph import min_weight_full_bipartite_matching

        row_index = [local_left[cell[0]] for cell in cells]
        column_index = [local_right[cell[1]] for cell in cells]
        adjusted = [float(work.loc[chosen[cell], "_adjusted"]) for cell in cells]
        dummy = np.nextafter(0.0, 1.0)
        row_index.extend(range(len(component_left)))
        column_index.extend(
            len(component_right) + row for row in range(len(component_left))
        )
        adjusted.extend([dummy] * len(component_left))
        objective = coo_matrix(
            (adjusted, (row_index, column_index)),
            shape=(
                len(component_left),
                len(component_right) + len(component_left),
            ),
        ).tocsr()
        rows, columns = min_weight_full_bipartite_matching(objective, maximize=True)
        selected.extend(
            chosen[(component_left[int(row)], component_right[int(column)])]
            for row, column in zip(rows, columns, strict=True)
            if int(column) < len(component_right)
            and (component_left[int(row)], component_right[int(column)]) in chosen
        )
    return work.loc[selected].drop(columns="_adjusted").sort_values(tie_columns, kind="mergesort").reset_index(drop=True)


def matching_path_lengths(matches: pd.DataFrame) -> np.ndarray:
    if matches.empty:
        return np.empty(0, dtype=np.float64)
    episode_by_order = dict(zip(matches["replacement_order_id"], matches["episode_id"], strict=False))
    successor = dict(zip(matches["episode_id"], matches["replacement_order_id"], strict=False))
    predecessor = {episode_by_order[order]: episode for episode, order in successor.items() if order in episode_by_order}
    roots = [episode for episode in successor if episode not in predecessor]
    lengths: list[float] = []
    for root in sorted(roots):
        length = 0
        current = root
        seen: set[int] = set()
        while current in successor and current not in seen:
            seen.add(current)
            length += 1
            order = successor[current]
            if order not in episode_by_order:
                break
            current = episode_by_order[order]
        if length:
            lengths.append(float(length))
    return positive_values(lengths)


def two_sided_best_depth(order_prestate: pd.DataFrame) -> np.ndarray:
    bid = pd.to_numeric(order_prestate["best_bid_qty_pre"], errors="coerce").to_numpy(dtype=np.float64)
    ask = pd.to_numeric(order_prestate["best_ask_qty_pre"], errors="coerce").to_numpy(dtype=np.float64)
    valid = np.isfinite(bid) & (bid >= 0.0) & np.isfinite(ask) & (ask >= 0.0) & ((bid + ask) > 0.0)
    return bid[valid] + ask[valid]


def complete_v32(event_prestate: pd.DataFrame) -> np.ndarray:
    if event_prestate.empty:
        return np.empty(0, dtype=np.float64)
    rows = event_prestate.sort_values(["ts", "event_pos"], kind="mergesort").drop_duplicates("event_pos", keep="first")
    timestamps = pd.DatetimeIndex(pd.to_datetime(rows["ts"], errors="coerce"))
    values = pd.to_numeric(rows["microprice_tick_pre"], errors="coerce").to_numpy(dtype=np.float64)
    valid = ~timestamps.isna() & np.isfinite(values)
    if not np.any(valid):
        return np.empty(0, dtype=np.float64)
    series = pd.Series(values[valid], index=timestamps[valid]).sort_index()
    series = series.groupby(level=0, sort=True).last()
    start = series.index[0].ceil("1s")
    end = series.index[-1].floor("1s")
    if end <= start:
        return np.empty(0, dtype=np.float64)
    grid = series.reindex(series.index.union(pd.date_range(start, end, freq="1s"))).sort_index().ffill().reindex(pd.date_range(start, end, freq="1s"))
    changes = grid.diff().to_numpy(dtype=np.float64)[1:]
    if len(changes) < 32:
        return np.empty(0, dtype=np.float64)
    squares = changes * changes
    prefix = np.concatenate(([0.0], np.cumsum(squares, dtype=np.float64)))
    return positive_values((prefix[32:] - prefix[:-32]) / 32.0)


def p03_depletions(event_prestate: pd.DataFrame, *, max_latency_seconds: float = 3.11) -> np.ndarray:
    if event_prestate.empty:
        return np.empty(0, dtype=np.float64)
    events = event_prestate.sort_values("event_pos", kind="mergesort").drop_duplicates("event_pos", keep="first").reset_index(drop=True)
    ts = pd.to_datetime(events["ts"], errors="coerce")
    seq = pd.to_numeric(events["seq"], errors="coerce").to_numpy(dtype=np.float64)
    bid = pd.to_numeric(events["bid_depth_topn_pre"], errors="coerce").to_numpy(dtype=np.float64)
    ask = pd.to_numeric(events["ask_depth_topn_pre"], errors="coerce").to_numpy(dtype=np.float64)
    timestamps = ts.to_numpy(dtype="datetime64[ns]").astype(np.int64)
    if np.any(np.diff(timestamps) < 0) or np.any(np.diff(seq[np.isfinite(seq)]) < 0):
        raise ValueError("p03 requires causal event order")

    def range_min_tree(depth: np.ndarray) -> tuple[np.ndarray, int]:
        size = 1 << max(0, (len(depth) - 1).bit_length())
        tree = np.full(size * 2, np.inf, dtype=np.float64)
        tree[size : size + len(depth)] = np.where(np.isfinite(depth), depth, np.inf)
        for start in range(size - 1, 0, -1):
            tree[start] = min(tree[start * 2], tree[start * 2 + 1])
        return tree, size

    def range_min(tree: np.ndarray, size: int, left: int, right: int) -> float:
        answer = np.inf
        left += size
        right += size
        while left < right:
            if left & 1:
                answer = min(answer, tree[left])
                left += 1
            if right & 1:
                right -= 1
                answer = min(answer, tree[right])
            left //= 2
            right //= 2
        return float(answer)

    depths = {"B": bid, "S": ask}
    drops = {
        side: depth[:-1] - depth[1:]
        for side, depth in depths.items()
    }
    queues: dict[str, deque[int]] = {"B": deque(), "S": deque()}
    trees = {side: range_min_tree(depth) for side, depth in depths.items()}
    result: list[float] = []
    order_mask = events["event_leg"].astype(str).eq("order").to_numpy()
    action_sides = events["action_side"].astype(str).to_numpy()
    add_position = 0
    for position in range(len(events)):
        while add_position < position and timestamps[add_position] < timestamps[position]:
            for side in ("B", "S"):
                drop = drops[side][add_position]
                if np.isfinite(drop) and drop > 0.0:
                    queue = queues[side]
                    while queue and drops[side][queue[-1]] < drop:
                        queue.pop()
                    queue.append(add_position)
            add_position += 1
        cutoff = timestamps[position] - int(max_latency_seconds * 1_000_000_000)
        for queue in queues.values():
            while queue and timestamps[queue[0]] < cutoff:
                queue.popleft()
        if not order_mask[position]:
            continue
        side = action_sides[position]
        depth = depths.get(side)
        if depth is None or position + 1 >= len(events) or not np.isfinite(depth[position + 1]):
            continue
        queue = queues[side]
        while queue and seq[queue[0]] >= seq[position]:
            queue.popleft()
        if not queue:
            continue
        shock = queue[0]
        tree, size = trees[side]
        minimum = range_min(tree, size, shock + 1, position + 1)
        depletion = float(depth[shock] - minimum)
        added = max(float(depth[position + 1] - depth[position]), 0.0)
        if depletion > 0.0 and added > 0.0:
            result.append(depletion)
    return positive_values(result)


def _scored_local_best_edges(replay: object, parameters: StructuralCalibrationParameters) -> pd.DataFrame:
    source = getattr(replay, "pair_candidates", None)
    if source is None:
        return pd.DataFrame()
    if isinstance(source, pd.DataFrame):
        return source.copy()
    reduction = getattr(source, "_pair_reduction_result", None)
    local = getattr(reduction, "local_best", None)
    if isinstance(local, Mapping) and local:
        return pd.concat(tuple(local.values()), ignore_index=True)
    from .formal_pairing import PairCandidateStore, iter_scored_pair_frames, reduce_local_best

    if not isinstance(source, PairCandidateStore):
        raise TypeError("unsupported pair candidate source for structural calibration")
    best: pd.DataFrame | None = None
    for batch in iter_scored_pair_frames(
        source,
        sequence="both",
        theta_wall_seconds=parameters.theta_wall_seconds,
        theta_events=parameters.theta_events,
        theta_qty=parameters.theta_qty,
        theta_price_ticks=parameters.theta_price_ticks,
        p=parameters.p,
        include_price=True,
    ):
        best = reduce_local_best(best, batch)
    return pd.DataFrame() if best is None else best


def _f42_best_responses(replay: object, edges: pd.DataFrame, parameters: StructuralCalibrationParameters) -> np.ndarray:
    impacts = getattr(replay, "market_impacts", pd.DataFrame())
    lifecycle = getattr(replay, "lifecycle", pd.DataFrame())
    if impacts.empty or edges.empty or lifecycle.empty:
        return np.empty(0, dtype=np.float64)
    old_by_id = {int(row.order_id): row for row in lifecycle.itertuples(index=False)}
    impact_index: dict[str, tuple[pd.DataFrame, np.ndarray]] = {}
    for side, rows in impacts.groupby(impacts["response_side"].astype(str), sort=False):
        ordered = rows.sort_values(["shock_ts", "shock_seq"], kind="mergesort").reset_index(drop=True)
        impact_index[str(side)] = (
            ordered,
            pd.to_datetime(ordered["shock_ts"]).to_numpy(dtype="datetime64[ns]"),
        )
    responses: dict[tuple[int, str], float] = {}
    for edge in edges.itertuples(index=False):
        old = old_by_id.get(int(edge.cancel_order_id))
        if old is None or str(old.ord_type).strip().upper() != "L":
            continue
        old_bid, old_ask = float(old.pre_best_bid_tick), float(old.pre_best_ask_tick)
        price = float(old.submit_price_tick)
        passive = (str(old.side) == "B" and price < old_ask) or (str(old.side) == "S" and price > old_bid)
        if not passive:
            continue
        side_index = impact_index.get(str(old.side))
        if side_index is None:
            continue
        action_ts = pd.Timestamp(edge.replacement_submit_ts)
        ordered, timestamps = side_index
        action_ns = np.datetime64(action_ts, "ns")
        start = int(
            np.searchsorted(
                timestamps, action_ns - np.timedelta64(3_110_000_000, "ns"), side="left"
            )
        )
        stop = int(np.searchsorted(timestamps, action_ns, side="left"))
        eligible = ordered.iloc[start:stop]
        shock_seq = pd.to_numeric(eligible["shock_seq"], errors="coerce").to_numpy(dtype=np.float64)
        mask = (
            (shock_seq > int(old.submit_seq))
            & (shock_seq < int(edge.replacement_submit_seq))
        )
        if not np.any(mask):
            continue
        eligible = eligible.loc[mask]
        shock_seq = shock_seq[mask]
        shock_ts = pd.to_datetime(eligible["shock_ts"]).to_numpy(dtype="datetime64[ns]")
        wall = (action_ns - shock_ts).astype("timedelta64[ns]").astype(np.int64) / 1e9
        event_gap = int(edge.replacement_submit_seq) - shock_seq
        strength = np.nanmax(
            np.column_stack(
                [
                    pd.to_numeric(eligible.get(name, 0.0), errors="coerce").to_numpy(dtype=np.float64)
                    for name in (
                        "own_bbo_aggressive_strength",
                        "own_bbo_retreat_strength",
                        "opponent_bbo_away_strength",
                        "opponent_bbo_toward_strength",
                    )
                ]
            ),
            axis=1,
        )
        kernel = np.exp(
            -0.5 * (wall / parameters.theta_wall_seconds) ** parameters.p
            -0.5 * (event_gap / parameters.theta_events) ** parameters.p
        )
        values = strength * kernel * min(max(float(edge.edge_score), 0.0), 1.0)
        response_sides = eligible["response_side"].astype(str).to_numpy()
        for sequence, response_side, value in zip(shock_seq, response_sides, values, strict=True):
            if np.isfinite(value) and value > 0.0:
                key = (int(sequence), str(response_side))
                responses[key] = max(responses.get(key, 0.0), float(value))
    return positive_values(list(responses.values()))


def collect_structural_calibration_observations(
    normalized_events: pd.DataFrame,
    replay: object,
    metadata: StockMetadata,
    *,
    parameters: StructuralCalibrationParameters = StructuralCalibrationParameters(),
) -> StockDayCalibrationObservations:
    """Collect and reduce all nine groups from one causal replay."""

    started = time.perf_counter()
    phase: dict[str, float] = {}
    lifecycle = getattr(replay, "lifecycle")
    event_prestate = getattr(replay, "event_prestate")
    order_prestate = getattr(replay, "order_prestate")
    mark = time.perf_counter()
    edges = _scored_local_best_edges(replay, parameters)
    phase["edge_reduction"] = time.perf_counter() - mark
    cancel_prestate = event_prestate[event_prestate["event_leg"].astype(str).eq("cancel")]
    mark = time.perf_counter()
    queue, price, _ = f16_priority_raw_observations(edges, cancel_prestate, order_prestate)
    phase["f16"] = time.perf_counter() - mark
    mark = time.perf_counter()
    episodes, episode_wall, episode_events = build_f40_trade_episodes(
        lifecycle,
        episode_wall_seconds=parameters.f40_episode_wall_seconds,
        episode_event_gap=parameters.f40_episode_event_gap,
    )
    phase["f40_episodes"] = time.perf_counter() - mark
    mark = time.perf_counter()
    f40_candidates, anchors = build_f40_candidates(episodes, lifecycle, parameters)
    phase["f40_candidates"] = time.perf_counter() - mark
    mark = time.perf_counter()
    best_w = best_positive_per_anchor(f40_candidates, anchor="episode_id", value="W")
    matches = global_positive_matching(
        f40_candidates,
        left="episode_id",
        right="replacement_order_id",
        value="W",
        penalty=parameters.lambda40,
    )
    phase["f40_matching"] = time.perf_counter() - mark
    rows = event_prestate.sort_values("event_pos", kind="mergesort").drop_duplicates("event_pos", keep="first")
    bid_depth = positive_values(pd.to_numeric(rows["bid_depth_topn_pre"], errors="coerce"))
    ask_depth = positive_values(pd.to_numeric(rows["ask_depth_topn_pre"], errors="coerce"))
    mark = time.perf_counter()
    f42 = _f42_best_responses(replay, edges, parameters)
    phase["f42"] = time.perf_counter() - mark
    mark = time.perf_counter()
    depletion = p03_depletions(event_prestate)
    phase["p03"] = time.perf_counter() - mark
    raw: dict[str, np.ndarray] = {
        "f16.queue_improvement_ratio": positive_values(queue),
        "f16.price_priority_ticks": positive_values(price),
        "f31.bottleneck_quality": simple_path_bottlenecks(edges),
        "f40.episode_gap_seconds": episode_wall,
        "f40.episode_gap_events": episode_events,
        "f40.search_gap_seconds": anchors["wall"],
        "f40.search_gap_events": anchors["event"],
        "f40.price_distance_ticks": anchors["price"],
        "f40.path_transitions": matching_path_lengths(matches),
        "lambda40.best_W": best_w,
        "lambda42.best_R": f42,
        "f85.two_sided_best_depth": two_sided_best_depth(order_prestate),
        "lambda_RV.v32": complete_v32(event_prestate),
        "z12.bid_top5_depth": bid_depth,
        "z12.ask_top5_depth": ask_depth,
        "p03.depletion": depletion,
    }
    mark = time.perf_counter()
    supports = {name: reduce_stock_day(values) for name, values in raw.items()}
    phase["support_reduction"] = time.perf_counter() - mark
    group = metadata.full_group
    grouped = {
        name: MappingProxyType({group: run})
        for name, run in supports.items()
        if name in {"f85.two_sided_best_depth", "z12.bid_top5_depth", "z12.ask_top5_depth"}
    }
    coverage = {
        name: CoverageCounts(
            eligible=run.eligible_observations,
            filtered=0,
            missing=1 if run.eligible_observations == 0 else 0,
        )
        for name, run in supports.items()
    }
    return StockDayCalibrationObservations(
        supports=MappingProxyType(supports),
        grouped_supports=MappingProxyType(grouped),
        coverage=MappingProxyType(coverage),
        telemetry=StockDayTelemetry(
            replay_count=1,
            collector_seconds=MappingProxyType(
                {**phase, "total": time.perf_counter() - started}
            ),
            input_rows=MappingProxyType(
                {
                    "normalized_events": int(len(normalized_events)),
                    "lifecycle": int(len(lifecycle)),
                    "event_prestate": int(len(event_prestate)),
                    "pair_edges": int(len(edges)),
                }
            ),
        ),
    )
