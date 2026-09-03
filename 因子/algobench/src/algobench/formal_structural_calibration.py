"""Raw observations for the nine structural Open5m calibration groups."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from collections import deque
import math
import time
from types import MappingProxyType
from typing import Mapping

import numpy as np
import pandas as pd
from scipy import optimize as scipy_optimize
from scipy import sparse as scipy_sparse

try:
    from numba import njit
except ImportError:  # pragma: no cover - production environment has Numba
    njit = None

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
_DENSE_COMPONENT_MATCHING_MAX_NODES = 128
_F40_CANDIDATE_PAIR_BATCH = 250_000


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
    canonical_events: pd.DataFrame | None = None,
) -> tuple[pd.DataFrame, np.ndarray, np.ndarray]:
    columns = (
        "episode_id",
        "order_id",
        "side",
        "price_tick",
        "end_ts",
        "end_seq",
        "consumed_qty",
    )
    if canonical_events is not None:
        frame = _f40_passive_trade_frame(lifecycle, canonical_events)
    else:
        frame = _f40_passive_trade_frame_from_lifecycle(lifecycle)
    if frame.empty:
        return pd.DataFrame(columns=columns), np.empty(0), np.empty(0)
    frame = frame.drop_duplicates("trade_identity", keep="first").sort_values(
        ["order_id", "price_tick", "trade_ts", "trade_seq", "trade_identity"], kind="mergesort"
    ).reset_index(drop=True)
    order_array = frame["order_id"].to_numpy(dtype=np.int64, copy=False)
    price_array = frame["price_tick"].to_numpy(dtype=np.float64, copy=False)
    timestamp_array = frame["trade_ts"].to_numpy(
        dtype="datetime64[ns]", copy=False
    ).astype(np.int64)
    sequence_array = frame["trade_seq"].to_numpy(dtype=np.int64, copy=False)
    same_group = np.zeros(len(frame), dtype=bool)
    same_group[1:] = (
        (order_array[1:] == order_array[:-1])
        & (price_array[1:] == price_array[:-1])
    )
    wall = np.zeros(len(frame), dtype=np.float64)
    wall_microseconds = (
        timestamp_array[1:] - timestamp_array[:-1]
    ) // 1_000
    wall[1:] = (
        (wall_microseconds // 1_000_000).astype(np.float64)
        + (wall_microseconds % 1_000_000).astype(np.float64) / 1e6
    )
    event_gap = np.zeros(len(frame), dtype=np.int64)
    event_gap[1:] = sequence_array[1:] - sequence_array[:-1]
    adjacent = same_group
    wall_samples = positive_values(wall[adjacent])
    event_samples = positive_values(event_gap[adjacent].astype(np.float64))
    continues = (
        adjacent
        & (wall >= 0.0)
        & (wall <= episode_wall_seconds)
        & (event_gap >= 0)
        & (event_gap <= episode_event_gap)
    )
    starts = np.flatnonzero(~continues)
    ends = np.concatenate((starts[1:] - 1, np.asarray([len(frame) - 1])))
    consumed = np.add.reduceat(
        frame["qty"].to_numpy(dtype=np.float64, copy=False), starts
    )
    episodes = pd.DataFrame(
        {
            "episode_id": np.arange(len(starts), dtype=np.int64),
            "order_id": order_array[starts],
            "side": frame["side"].to_numpy(copy=False)[starts],
            "price_tick": price_array[starts],
            "end_ts": frame["trade_ts"].to_numpy(copy=False)[ends],
            "end_seq": sequence_array[ends],
            "consumed_qty": consumed,
        },
        columns=columns,
    )
    return episodes, wall_samples, event_samples


def _f40_passive_trade_frame_from_lifecycle(
    lifecycle: pd.DataFrame,
) -> pd.DataFrame:
    columns = (
        "order_id",
        "side",
        "price_tick",
        "trade_ts",
        "trade_seq",
        "trade_identity",
        "qty",
    )
    limit_orders = lifecycle.loc[
        lifecycle["ord_type"].astype(str).str.strip().str.upper().eq("L"),
        ["order_id", "side", "submit_price_tick", "trade_events"],
    ]
    trade_lists = [
        value if isinstance(value, list) else []
        for value in limit_orders["trade_events"].to_numpy(
            dtype=object, copy=False
        )
    ]
    lengths = np.fromiter((len(value) for value in trade_lists), dtype=np.int64)
    if not np.any(lengths):
        return pd.DataFrame(columns=columns)
    events = [event for values in trade_lists for event in values]
    parent_positions = np.repeat(
        np.arange(len(limit_orders), dtype=np.int64), lengths
    )
    local_positions = np.arange(len(events), dtype=np.int64) - np.repeat(
        np.cumsum(lengths, dtype=np.int64) - lengths, lengths
    )
    order_ids = pd.to_numeric(
        limit_orders["order_id"], errors="raise"
    ).to_numpy(dtype=np.int64)[parent_positions]
    sides = limit_orders["side"].astype(str).to_numpy(copy=False)[
        parent_positions
    ]
    submit_prices = pd.to_numeric(
        limit_orders["submit_price_tick"], errors="coerce"
    ).to_numpy(dtype=np.float64, na_value=np.nan)[parent_positions]
    passive = np.fromiter(
        (
            not (
                event.get("formal_aggressor_determined") is True
                and event.get("formal_aggressor_order_id") == int(order_id)
            )
            for event, order_id in zip(events, order_ids, strict=True)
        ),
        dtype=bool,
        count=len(events),
    )
    timestamps = pd.to_datetime(
        [event.get("ts") for event in events], errors="coerce"
    )
    prices = np.fromiter(
        (
            float(event.get("price_tick", submit_price))
            for event, submit_price in zip(events, submit_prices, strict=True)
        ),
        dtype=np.float64,
        count=len(events),
    )
    quantities = np.fromiter(
        (float(event.get("qty", 0.0)) for event in events),
        dtype=np.float64,
        count=len(events),
    )
    sequences = np.fromiter(
        (int(event.get("seq")) for event in events),
        dtype=np.int64,
        count=len(events),
    )
    identities = np.asarray(
        [
            str(
                event.get(
                    "trade_id",
                    f"{order_id}:{sequence}:{position}",
                )
            )
            for event, order_id, sequence, position in zip(
                events, order_ids, sequences, local_positions, strict=True
            )
        ],
        dtype=object,
    )
    valid = (
        passive
        & ~timestamps.isna()
        & np.isfinite(prices)
        & (prices > 0.0)
        & np.isfinite(quantities)
        & (quantities > 0.0)
    )
    return pd.DataFrame(
        {
            "order_id": order_ids[valid],
            "side": sides[valid],
            "price_tick": prices[valid],
            "trade_ts": timestamps[valid],
            "trade_seq": sequences[valid],
            "trade_identity": identities[valid],
            "qty": quantities[valid],
        },
        columns=columns,
    )


def _f40_passive_trade_frame(
    lifecycle: pd.DataFrame,
    canonical_events: pd.DataFrame,
) -> pd.DataFrame:
    columns = (
        "order_id",
        "side",
        "price_tick",
        "trade_ts",
        "trade_seq",
        "trade_identity",
        "qty",
    )
    required_events = {
        "formal_view",
        "etype",
        "event_pos",
        "seq",
        "ts",
        "qty",
        "price_tick",
        "order_id",
        "bid_id",
        "ask_id",
    }
    missing = sorted(required_events.difference(canonical_events.columns))
    if missing:
        raise KeyError(f"canonical events missing f40 columns: {missing}")
    events = canonical_events.loc[
        ~canonical_events["formal_view"].astype(str).eq("future_forbidden")
    ]
    if events.empty:
        return pd.DataFrame(columns=columns)

    limit_orders = lifecycle.loc[
        lifecycle["ord_type"].astype(str).str.strip().str.upper().eq("L")
    ]
    if limit_orders.empty:
        return pd.DataFrame(columns=columns)
    target_ids = pd.to_numeric(
        limit_orders["order_id"], errors="raise"
    ).to_numpy(dtype=np.int64)
    if len(np.unique(target_ids)) != len(target_ids):
        raise ValueError("f40 lifecycle order_id must be unique")
    target_sort = np.argsort(target_ids, kind="stable")
    sorted_target_ids = target_ids[target_sort]

    def target_positions(values: np.ndarray) -> np.ndarray:
        query = np.asarray(values, dtype=np.int64)
        positions = np.searchsorted(sorted_target_ids, query)
        valid = positions < len(sorted_target_ids)
        clipped = np.minimum(positions, len(sorted_target_ids) - 1)
        valid &= sorted_target_ids[clipped] == query
        result = np.full(query.shape, -1, dtype=np.int64)
        result[valid] = target_sort[clipped[valid]]
        return result

    kinds = events["etype"].astype(str).to_numpy(copy=False)
    event_positions = pd.to_numeric(
        events["event_pos"], errors="raise"
    ).to_numpy(dtype=np.int64)
    sequences = pd.to_numeric(events["seq"], errors="raise").to_numpy(
        dtype=np.int64
    )
    order_mask = kinds == "order"
    trade_mask = kinds == "trade"
    cancel_mask = kinds == "cancel"
    order_event_positions = np.flatnonzero(order_mask)
    trade_event_positions = np.flatnonzero(trade_mask)
    cancel_event_positions = np.flatnonzero(cancel_mask)
    submitted_ids = pd.to_numeric(
        events.iloc[order_event_positions]["order_id"], errors="raise"
    ).to_numpy(dtype=np.int64)
    if len(np.unique(submitted_ids)) != len(submitted_ids):
        raise ValueError("f40 canonical order_id must be unique")
    submitted_sort = np.argsort(submitted_ids, kind="stable")
    sorted_submitted_ids = submitted_ids[submitted_sort]

    def submitted_positions(values: np.ndarray) -> np.ndarray:
        query = np.asarray(values, dtype=np.int64)
        positions = np.searchsorted(sorted_submitted_ids, query)
        valid = positions < len(sorted_submitted_ids)
        clipped = np.minimum(positions, len(sorted_submitted_ids) - 1)
        valid &= sorted_submitted_ids[clipped] == query
        result = np.full(query.shape, -1, dtype=np.int64)
        result[valid] = submitted_sort[clipped[valid]]
        return result

    bid_ids = pd.to_numeric(
        events.iloc[trade_event_positions]["bid_id"], errors="raise"
    ).to_numpy(dtype=np.int64)
    ask_ids = pd.to_numeric(
        events.iloc[trade_event_positions]["ask_id"], errors="raise"
    ).to_numpy(dtype=np.int64)
    cancel_ids = pd.to_numeric(
        events.iloc[cancel_event_positions]["order_id"], errors="raise"
    ).to_numpy(dtype=np.int64)
    relation_ids = np.concatenate(
        [submitted_ids, bid_ids, ask_ids, cancel_ids]
    )
    relation_event_rows = np.concatenate(
        [
            order_event_positions,
            trade_event_positions,
            trade_event_positions,
            cancel_event_positions,
        ]
    )
    relation_positions = event_positions[relation_event_rows]
    relation_order = np.lexsort((relation_event_rows, relation_ids))
    ordered_ids = relation_ids[relation_order]
    ordered_rows = relation_event_rows[relation_order]
    ordered_event_positions = relation_positions[relation_order]
    run_start = np.r_[
        True,
        (ordered_ids[1:] != ordered_ids[:-1])
        | (ordered_rows[1:] != ordered_rows[:-1]),
    ]
    starts = np.flatnonzero(run_start)
    stops = np.r_[starts[1:], len(relation_order)]
    previous_by_run = np.full(len(starts), -1, dtype=np.int64)
    if len(starts) > 1:
        same_order = ordered_ids[starts[1:]] == ordered_ids[starts[:-1]]
        previous_by_run[1:][same_order] = ordered_event_positions[
            starts[:-1][same_order]
        ]
    previous_ordered = np.repeat(previous_by_run, stops - starts)
    previous_relation_position = np.empty(len(relation_ids), dtype=np.int64)
    previous_relation_position[relation_order] = previous_ordered

    trade_count = len(trade_event_positions)
    bid_relation_offset = len(submitted_ids)
    ask_relation_offset = bid_relation_offset + trade_count
    bid_previous = previous_relation_position[
        bid_relation_offset : bid_relation_offset + trade_count
    ]
    ask_previous = previous_relation_position[
        ask_relation_offset : ask_relation_offset + trade_count
    ]
    bid_submitted = submitted_positions(bid_ids)
    ask_submitted = submitted_positions(ask_ids)
    bid_target = target_positions(bid_ids)
    ask_target = target_positions(ask_ids)
    all_refs = (bid_submitted >= 0) & (ask_submitted >= 0)
    clipped_bid = np.maximum(bid_submitted, 0)
    clipped_ask = np.maximum(ask_submitted, 0)
    all_refs &= (
        order_event_positions[clipped_bid] < trade_event_positions
    ) & (order_event_positions[clipped_ask] < trade_event_positions)
    submitted_seq = sequences[order_event_positions]
    trade_seq = sequences[trade_event_positions]
    trade_position = event_positions[trade_event_positions]
    target_submit_seq = pd.to_numeric(
        limit_orders["submit_seq"], errors="raise"
    ).to_numpy(dtype=np.int64)
    target_side = limit_orders["side"].astype(str).to_numpy(copy=False)
    target_price = pd.to_numeric(
        limit_orders["submit_price_tick"], errors="coerce"
    ).to_numpy(dtype=np.float64, na_value=np.nan)
    target_bid = pd.to_numeric(
        limit_orders["pre_best_bid_tick"], errors="coerce"
    ).to_numpy(dtype=np.float64, na_value=np.nan)
    target_ask = pd.to_numeric(
        limit_orders["pre_best_ask_tick"], errors="coerce"
    ).to_numpy(dtype=np.float64, na_value=np.nan)

    def passive_target_legs(
        target: np.ndarray,
        own_submitted: np.ndarray,
        other_submitted: np.ndarray,
        previous: np.ndarray,
        expected_side: str,
    ) -> tuple[np.ndarray, np.ndarray]:
        present = target >= 0
        clipped_target = np.maximum(target, 0)
        own_seq = submitted_seq[np.maximum(own_submitted, 0)]
        other_seq = submitted_seq[np.maximum(other_submitted, 0)]
        opponent_best = (
            target_ask[clipped_target]
            if expected_side == "B"
            else target_bid[clipped_target]
        )
        marketable = (
            target_price[clipped_target] >= opponent_best
            if expected_side == "B"
            else target_price[clipped_target] <= opponent_best
        )
        active = (
            present
            & all_refs
            & (target_side[clipped_target] == expected_side)
            & (own_seq > other_seq)
            & (trade_seq > target_submit_seq[clipped_target])
            & (trade_position == previous + 1)
            & np.isfinite(opponent_best)
            & (opponent_best > 0.0)
            & np.isfinite(target_price[clipped_target])
            & (target_price[clipped_target] > 0.0)
            & marketable
        )
        return np.flatnonzero(present & ~active), clipped_target

    bid_keep, bid_target_clipped = passive_target_legs(
        bid_target, bid_submitted, ask_submitted, bid_previous, "B"
    )
    ask_keep, ask_target_clipped = passive_target_legs(
        ask_target, ask_submitted, bid_submitted, ask_previous, "S"
    )
    source_trade = np.concatenate([bid_keep, ask_keep])
    source_target = np.concatenate(
        [bid_target_clipped[bid_keep], ask_target_clipped[ask_keep]]
    )
    if not len(source_trade):
        return pd.DataFrame(columns=columns)
    trade_rows = events.iloc[trade_event_positions]
    prices = pd.to_numeric(
        trade_rows["price_tick"], errors="coerce"
    ).to_numpy(dtype=np.float64, na_value=np.nan)[source_trade]
    quantities = pd.to_numeric(
        trade_rows["qty"], errors="coerce"
    ).to_numpy(dtype=np.float64, na_value=np.nan)[source_trade]
    timestamps = pd.to_datetime(
        trade_rows["ts"], errors="coerce"
    ).to_numpy()[source_trade]
    selected_seq = trade_seq[source_trade]
    selected_ids = target_ids[source_target]
    valid = (
        (
            timestamps.astype("datetime64[ns]").astype(np.int64)
            != np.iinfo(np.int64).min
        )
        & np.isfinite(prices)
        & (prices > 0.0)
        & np.isfinite(quantities)
        & (quantities > 0.0)
    )
    return pd.DataFrame(
        {
            "order_id": selected_ids[valid],
            "side": target_side[source_target][valid],
            "price_tick": prices[valid],
            "trade_ts": timestamps[valid],
            "trade_seq": selected_seq[valid],
            "trade_identity": np.asarray(
                [
                    f"{order_id}:{sequence}:{position}"
                    for position, (order_id, sequence) in enumerate(
                        zip(selected_ids[valid], selected_seq[valid], strict=True)
                    )
                ],
                dtype=object,
            ),
            "qty": quantities[valid],
        },
        columns=columns,
    )


def _ragged_window_pairs(
    starts: np.ndarray,
    stops: np.ndarray,
    *,
    max_pairs: int = _F40_CANDIDATE_PAIR_BATCH,
) -> Iterator[tuple[np.ndarray, np.ndarray]]:
    if max_pairs <= 0:
        raise ValueError("max_pairs must be positive")
    starts = np.asarray(starts, dtype=np.int64)
    stops = np.asarray(stops, dtype=np.int64)
    if starts.shape != stops.shape or starts.ndim != 1:
        raise ValueError("starts and stops must be one-dimensional arrays of equal length")
    counts = stops - starts
    if np.any(counts < 0):
        raise ValueError("window stop cannot precede its start")
    cumulative = np.cumsum(counts, dtype=np.int64)
    total = int(cumulative[-1]) if len(cumulative) else 0
    for begin in range(0, total, max_pairs):
        end = min(begin + max_pairs, total)
        flat_positions = np.arange(begin, end, dtype=np.int64)
        episode_positions = np.searchsorted(
            cumulative, flat_positions, side="right"
        ).astype(np.int64, copy=False)
        preceding = np.zeros(len(flat_positions), dtype=np.int64)
        has_preceding = episode_positions > 0
        preceding[has_preceding] = cumulative[episode_positions[has_preceding] - 1]
        order_positions = (
            starts[episode_positions] + flat_positions - preceding
        )
        yield episode_positions, order_positions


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
        "W",
    )
    chunks: dict[str, list[np.ndarray]] = {column: [] for column in columns}
    independent_matching_slices: list[tuple[int, int]] = []
    candidate_count = 0
    orders = lifecycle[
        lifecycle["ord_type"].astype(str).str.strip().str.upper().eq("L")
        & pd.to_numeric(lifecycle["submit_price_tick"], errors="coerce").gt(0.0)
        & pd.to_numeric(lifecycle["submit_qty"], errors="coerce").gt(0.0)
    ].copy()
    # Direct pair preparation keeps large NumPy-backed candidate inputs in
    # lifecycle attrs.  Pandas propagates those attrs to a grouping Series and
    # may compare the arrays while formatting an internal lookup error.
    orders.attrs.clear()
    orders["_submit_ts"] = pd.to_datetime(orders["submit_ts"], errors="coerce")
    orders = orders[orders["_submit_ts"].notna()].sort_values(
        ["_submit_ts", "submit_seq", "order_id"], kind="mergesort"
    )
    indexed: dict[str, Mapping[str, np.ndarray]] = {}
    for side, side_orders in orders.groupby(orders["side"].astype(str), sort=False):
        indexed[str(side)] = MappingProxyType(
            {
                "timestamp_ns": side_orders["_submit_ts"].to_numpy(
                    dtype="datetime64[ns]"
                ).astype(np.int64),
                "sequence": pd.to_numeric(
                    side_orders["submit_seq"], errors="coerce"
                ).to_numpy(dtype=np.float64, na_value=np.nan),
                "price": pd.to_numeric(
                    side_orders["submit_price_tick"], errors="coerce"
                ).to_numpy(dtype=np.float64, na_value=np.nan),
                "quantity": pd.to_numeric(
                    side_orders["submit_qty"], errors="coerce"
                ).to_numpy(dtype=np.float64, na_value=np.nan),
                "order_id": pd.to_numeric(
                    side_orders["order_id"], errors="coerce"
                ).to_numpy(dtype=np.float64, na_value=np.nan),
            }
        )
    episode_frame = episodes.copy()
    episode_frame["_end_ts"] = pd.to_datetime(episode_frame["end_ts"], errors="coerce")
    episode_frame = episode_frame[episode_frame["_end_ts"].notna()].reset_index(
        drop=True
    )
    anchors = {
        name: np.full(len(episode_frame), np.nan, dtype=np.float64)
        for name in ("wall", "event", "price")
    }
    search_wall_ns = int(parameters.f40_search_wall_seconds * 1_000_000_000)
    for side, side_episodes in episode_frame.groupby(
        episode_frame["side"].astype(str), sort=False
    ):
        side_candidate_start = candidate_count
        side_index = indexed.get(str(side))
        if side_index is None:
            continue
        order_timestamp_ns = side_index["timestamp_ns"]
        end_timestamp_ns = side_episodes["_end_ts"].to_numpy(
            dtype="datetime64[ns]"
        ).astype(np.int64)
        starts = np.searchsorted(order_timestamp_ns, end_timestamp_ns, side="right")
        stops = np.searchsorted(
            order_timestamp_ns, end_timestamp_ns + search_wall_ns, side="right"
        )
        episode_id = pd.to_numeric(
            side_episodes["episode_id"], errors="raise"
        ).to_numpy(dtype=np.int64)
        episode_end_seq = pd.to_numeric(
            side_episodes["end_seq"], errors="raise"
        ).to_numpy(dtype=np.int64)
        episode_price = pd.to_numeric(
            side_episodes["price_tick"], errors="coerce"
        ).to_numpy(dtype=np.float64, na_value=np.nan)
        consumed_qty = pd.to_numeric(
            side_episodes["consumed_qty"], errors="coerce"
        ).to_numpy(dtype=np.float64, na_value=np.nan)
        side_episode_positions = side_episodes.index.to_numpy(dtype=np.int64)
        for episode_positions, order_positions in _ragged_window_pairs(starts, stops):
            submit_sequence = side_index["sequence"][order_positions]
            submit_price = side_index["price"][order_positions]
            submit_qty = side_index["quantity"][order_positions]
            replacement_order_id = side_index["order_id"][order_positions]
            event_gap = submit_sequence - episode_end_seq[episode_positions]
            valid = (
                np.isfinite(event_gap)
                & (event_gap > 0.0)
                & np.isfinite(submit_price)
                & np.isfinite(submit_qty)
                & np.isfinite(replacement_order_id)
                & np.isfinite(episode_price[episode_positions])
                & np.isfinite(consumed_qty[episode_positions])
                & (consumed_qty[episode_positions] > 0.0)
            )
            if not np.any(valid):
                continue
            episode_positions = episode_positions[valid]
            order_positions = order_positions[valid]
            submit_sequence = submit_sequence[valid]
            submit_price = submit_price[valid]
            submit_qty = submit_qty[valid]
            replacement_order_id = replacement_order_id[valid]
            event_gap = event_gap[valid]
            wall_nanoseconds = (
                order_timestamp_ns[order_positions]
                - end_timestamp_ns[episode_positions]
            )
            wall = wall_nanoseconds / 1e9
            wall_microseconds = wall_nanoseconds // 1_000
            anchor_wall = (
                (wall_microseconds // 1_000_000).astype(np.float64)
                + (wall_microseconds % 1_000_000).astype(np.float64) / 1e6
            )
            price_gap = np.abs(submit_price - episode_price[episode_positions])
            first = np.empty(len(episode_positions), dtype=bool)
            first[0] = True
            first[1:] = episode_positions[1:] != episode_positions[:-1]
            anchor_positions = side_episode_positions[episode_positions[first]]
            anchors["wall"][anchor_positions] = anchor_wall[first]
            anchors["event"][anchor_positions] = event_gap[first]
            anchors["price"][anchor_positions] = price_gap[first]
            keep = (
                (event_gap <= parameters.f40_search_event_gap)
                & (price_gap <= parameters.f40_price_upper_ticks)
            )
            if not np.any(keep):
                continue
            episode_positions = episode_positions[keep]
            order_positions = order_positions[keep]
            submit_sequence = submit_sequence[keep]
            submit_qty = submit_qty[keep]
            replacement_order_id = replacement_order_id[keep]
            wall = wall[keep]
            event_gap = event_gap[keep]
            price_gap = price_gap[keep]
            weight = np.exp(
                (
                    -0.5 * (wall / parameters.theta_wall_seconds) ** parameters.p
                    -0.5 * (event_gap / parameters.theta_events) ** parameters.p
                    -price_gap / parameters.theta_price_ticks
                    -np.abs(np.log(submit_qty / consumed_qty[episode_positions]))
                    / parameters.theta_qty
                )
                / 3.0
            )
            chunks["episode_id"].append(episode_id[episode_positions])
            chunks["episode_end_seq"].append(episode_end_seq[episode_positions])
            chunks["replacement_order_id"].append(replacement_order_id.astype(np.int64))
            chunks["replacement_submit_seq"].append(submit_sequence.astype(np.int64))
            chunks["W"].append(weight)
            candidate_count += len(weight)
        if candidate_count > side_candidate_start:
            independent_matching_slices.append(
                (side_candidate_start, candidate_count)
            )
    candidate_arrays = {
        column: np.concatenate(values) if values else np.empty(0)
        for column, values in chunks.items()
    }
    chunks.clear()
    candidate_frame = pd.DataFrame(candidate_arrays, columns=columns, copy=False)
    candidate_frame.attrs["unique_pairs"] = not orders["order_id"].duplicated().any()
    candidate_frame.attrs["independent_matching_slices"] = tuple(
        independent_matching_slices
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
    anchors = pd.to_numeric(frame[anchor], errors="coerce").to_numpy(
        dtype=np.float64, na_value=np.nan
    )
    values = pd.to_numeric(frame[value], errors="coerce").to_numpy(
        dtype=np.float64, na_value=np.nan
    )
    valid = np.isfinite(anchors) & np.isfinite(values) & (values > 0.0)
    if not np.any(valid):
        return np.empty(0, dtype=np.float64)
    _, inverse = np.unique(anchors[valid], return_inverse=True)
    maxima = np.full(int(inverse.max()) + 1, -np.inf, dtype=np.float64)
    np.maximum.at(maxima, inverse, values[valid])
    return positive_values(maxima)


def _solve_matching_component_codes(
    row_index: np.ndarray,
    column_index: np.ndarray,
    adjusted: np.ndarray,
    *,
    left_count: int,
    right_count: int,
    allow_dense: bool = True,
) -> tuple[np.ndarray, np.ndarray]:
    size = max(left_count, right_count)
    if allow_dense and size <= _DENSE_MATCHING_MAX_NODES:
        objective = np.full(
            (left_count, right_count + left_count),
            -math.inf,
            dtype=np.float64,
        )
        objective[row_index, column_index] = adjusted
        objective[
            np.arange(left_count, dtype=np.int64),
            right_count + np.arange(left_count, dtype=np.int64),
        ] = 0.0
        return scipy_optimize.linear_sum_assignment(objective, maximize=True)
    dummy = np.nextafter(0.0, 1.0)
    objective = scipy_sparse.coo_matrix(
        (
            np.concatenate((adjusted, np.full(left_count, dummy))),
            (
                np.concatenate((row_index, np.arange(left_count, dtype=np.int64))),
                np.concatenate(
                    (
                        column_index,
                        right_count + np.arange(left_count, dtype=np.int64),
                    )
                ),
            ),
        ),
        shape=(left_count, right_count + left_count),
    ).tocsr()
    return scipy_sparse.csgraph.min_weight_full_bipartite_matching(
        objective, maximize=True
    )


def _solve_matching_codes(
    row_index: np.ndarray,
    column_index: np.ndarray,
    adjusted: np.ndarray,
    *,
    left_count: int,
    right_count: int,
) -> tuple[np.ndarray, np.ndarray]:
    size = max(left_count, right_count)
    if size <= _DENSE_MATCHING_MAX_NODES:
        return _solve_matching_component_codes(
            row_index,
            column_index,
            adjusted,
            left_count=left_count,
            right_count=right_count,
        )
    node_count = left_count + right_count
    graph = scipy_sparse.coo_matrix(
        (
            np.ones(len(row_index), dtype=np.int8),
            (row_index, left_count + column_index),
        ),
        shape=(node_count, node_count),
    ).tocsr()
    component_count, node_components = scipy_sparse.csgraph.connected_components(
        graph, directed=False, return_labels=True
    )
    if component_count == 1:
        return _solve_matching_component_codes(
            row_index,
            column_index,
            adjusted,
            left_count=left_count,
            right_count=right_count,
        )

    edge_components = node_components[row_index]
    order = np.argsort(edge_components, kind="stable")
    ordered_components = edge_components[order]
    stops = np.r_[
        np.flatnonzero(ordered_components[1:] != ordered_components[:-1]) + 1,
        len(order),
    ]
    starts = np.r_[0, stops[:-1]]
    matched_rows: list[np.ndarray] = []
    matched_columns: list[np.ndarray] = []
    for start, stop in zip(starts, stops, strict=True):
        positions = order[start:stop]
        global_rows, local_rows = np.unique(
            row_index[positions], return_inverse=True
        )
        global_columns, local_columns = np.unique(
            column_index[positions], return_inverse=True
        )
        rows, columns = _solve_matching_component_codes(
            local_rows.astype(np.int64, copy=False),
            local_columns.astype(np.int64, copy=False),
            adjusted[positions],
            left_count=len(global_rows),
            right_count=len(global_columns),
            allow_dense=(
                max(len(global_rows), len(global_columns))
                <= _DENSE_COMPONENT_MATCHING_MAX_NODES
            ),
        )
        actual = (rows < len(global_rows)) & (columns < len(global_columns))
        if np.any(actual):
            matched_rows.append(global_rows[rows[actual]])
            matched_columns.append(global_columns[columns[actual]])
    if not matched_rows:
        return np.empty(0, dtype=np.int64), np.empty(0, dtype=np.int64)
    return np.concatenate(matched_rows), np.concatenate(matched_columns)


def _global_positive_matching_pairs(
    frame: pd.DataFrame,
    *,
    left: str,
    right: str,
    value: str,
    penalty: float,
) -> pd.DataFrame:
    """Solve a deterministic unique-edge graph and return only matched node IDs."""

    if frame.empty:
        return frame.loc[:, [left, right]].copy()
    if not frame.attrs.get("unique_pairs"):
        return global_positive_matching(
            frame, left=left, right=right, value=value, penalty=penalty
        ).loc[:, [left, right]]
    independent_slices = tuple(
        frame.attrs.get("independent_matching_slices", ())
    )
    if len(independent_slices) > 1:
        cursor = 0
        results: list[pd.DataFrame] = []
        for start, stop in independent_slices:
            start = int(start)
            stop = int(stop)
            if start != cursor or stop <= start or stop > len(frame):
                raise ValueError("invalid independent matching slices")
            component = frame.iloc[start:stop]
            component.attrs = {"unique_pairs": True}
            results.append(
                _global_positive_matching_pairs(
                    component,
                    left=left,
                    right=right,
                    value=value,
                    penalty=penalty,
                )
            )
            cursor = stop
        if cursor != len(frame):
            raise ValueError("independent matching slices do not cover candidates")
        return pd.concat(results, ignore_index=True).sort_values(
            [left, right], kind="mergesort"
        ).reset_index(drop=True)
    values = pd.to_numeric(frame[value], errors="coerce").to_numpy(
        dtype=np.float64, na_value=np.nan
    )
    left_values = pd.to_numeric(frame[left], errors="coerce").to_numpy(
        dtype=np.float64, na_value=np.nan
    )
    right_values = pd.to_numeric(frame[right], errors="coerce").to_numpy(
        dtype=np.float64, na_value=np.nan
    )
    adjusted = values - float(penalty)
    valid = (
        np.isfinite(adjusted)
        & (adjusted > 0.0)
        & np.isfinite(left_values)
        & np.isfinite(right_values)
    )
    if not np.any(valid):
        return frame.iloc[0:0].loc[:, [left, right]].copy()
    left_ids = left_values[valid].astype(np.int64)
    right_ids = right_values[valid].astype(np.int64)
    row_index, unique_left_ids = pd.factorize(left_ids, sort=True)
    column_index, unique_right_ids = pd.factorize(right_ids, sort=True)
    left_count = len(unique_left_ids)
    right_count = len(unique_right_ids)
    if max(left_count, right_count) <= _DENSE_MATCHING_MAX_NODES:
        return global_positive_matching(
            frame, left=left, right=right, value=value, penalty=penalty
        ).loc[:, [left, right]]
    rows, columns = _solve_matching_codes(
        row_index.astype(np.int64, copy=False),
        column_index.astype(np.int64, copy=False),
        adjusted[valid],
        left_count=left_count,
        right_count=right_count,
    )
    actual = (rows < left_count) & (columns < right_count)
    return pd.DataFrame(
        {
            left: np.asarray(unique_left_ids, dtype=np.int64)[rows[actual]],
            right: np.asarray(unique_right_ids, dtype=np.int64)[columns[actual]],
        }
    ).sort_values([left, right], kind="mergesort").reset_index(drop=True)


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
    values = pd.to_numeric(frame[value], errors="coerce").to_numpy(
        dtype=np.float64, na_value=np.nan
    )
    adjusted_all = values - float(penalty)
    source_positions = np.flatnonzero(
        np.isfinite(adjusted_all) & (adjusted_all > 0.0)
    )
    if not len(source_positions):
        return frame.iloc[0:0].copy()
    tie_columns = [
        column
        for column in (
            "episode_end_ts",
            "episode_end_seq",
            "replacement_submit_ts",
            "replacement_submit_seq",
            right,
        )
        if column in frame
    ]
    tie_keys = [
        pd.to_numeric(frame[column], errors="coerce").to_numpy(
            dtype=np.float64, na_value=np.nan
        )[source_positions]
        for column in reversed(tie_columns)
    ]
    local_order = np.lexsort((*tie_keys, -values[source_positions]))
    ordered_positions = source_positions[local_order]
    left_all = frame[left].to_numpy()
    right_all = frame[right].to_numpy()
    ordered_left = left_all[ordered_positions]
    ordered_right = right_all[ordered_positions]
    left_ids, row_index = np.unique(ordered_left, return_inverse=True)
    right_ids, column_index = np.unique(ordered_right, return_inverse=True)
    pair_codes = row_index.astype(np.int64) * len(right_ids) + column_index
    _, first = np.unique(pair_codes, return_index=True)
    first.sort()
    row_index = row_index[first].astype(np.int64, copy=False)
    column_index = column_index[first].astype(np.int64, copy=False)
    source_positions = ordered_positions[first]
    adjusted = adjusted_all[source_positions]
    rows, columns = _solve_matching_codes(
        row_index,
        column_index,
        adjusted,
        left_count=len(left_ids),
        right_count=len(right_ids),
    )
    actual = (rows < len(left_ids)) & (columns < len(right_ids))
    matched_codes = rows[actual] * len(right_ids) + columns[actual]
    edge_codes = row_index * len(right_ids) + column_index
    edge_order = np.argsort(edge_codes, kind="stable")
    sorted_codes = edge_codes[edge_order]
    locations = np.searchsorted(sorted_codes, matched_codes)
    present = locations < len(sorted_codes)
    present[present] &= sorted_codes[locations[present]] == matched_codes[present]
    selected = source_positions[edge_order[locations[present]]]
    return frame.iloc[selected].sort_values(tie_columns, kind="mergesort").reset_index(drop=True)


def matching_path_lengths(
    matches: pd.DataFrame,
    episodes: pd.DataFrame,
) -> np.ndarray:
    if matches.empty or episodes.empty:
        return np.empty(0, dtype=np.float64)
    episode_orders = dict(
        zip(
            pd.to_numeric(episodes["episode_id"], errors="raise").astype(np.int64),
            pd.to_numeric(episodes["order_id"], errors="raise").astype(np.int64),
            strict=True,
        )
    )
    matched_episodes = pd.to_numeric(
        matches["episode_id"], errors="raise"
    ).to_numpy(dtype=np.int64)
    if any(int(episode) not in episode_orders for episode in matched_episodes):
        raise ValueError("matched F40 episode is absent from the episode table")
    sources = np.fromiter(
        (episode_orders[int(episode)] for episode in matched_episodes),
        dtype=np.int64,
        count=len(matched_episodes),
    )
    targets = pd.to_numeric(
        matches["replacement_order_id"], errors="raise"
    ).to_numpy(dtype=np.int64)
    parent: dict[int, int] = {}

    def find(value: int) -> int:
        parent.setdefault(value, value)
        while parent[value] != value:
            parent[value] = parent[parent[value]]
            value = parent[value]
        return value

    for source, target in zip(sources, targets, strict=True):
        left = find(int(source))
        right = find(int(target))
        if left != right:
            parent[max(left, right)] = min(left, right)
    components: dict[int, list[int]] = {}
    for position, source in enumerate(sources):
        components.setdefault(find(int(source)), []).append(position)
    lengths: list[float] = []
    for positions in components.values():
        incoming: dict[int, int] = {}
        outgoing: dict[int, int] = {}
        successor: dict[int, int] = {}
        nodes: set[int] = set()
        for position in positions:
            source = int(sources[position])
            target = int(targets[position])
            nodes.update((source, target))
            outgoing[source] = outgoing.get(source, 0) + 1
            incoming[target] = incoming.get(target, 0) + 1
            successor[source] = target
        if (
            len(positions) != len(nodes) - 1
            or any(count > 1 for count in incoming.values())
            or any(count > 1 for count in outgoing.values())
        ):
            continue
        roots = [node for node in nodes if incoming.get(node, 0) == 0]
        tails = [node for node in nodes if outgoing.get(node, 0) == 0]
        if len(roots) != 1 or len(tails) != 1:
            continue
        current = roots[0]
        visited: set[int] = set()
        transitions = 0
        while current in successor and current not in visited:
            visited.add(current)
            current = successor[current]
            transitions += 1
        visited.add(current)
        if visited == nodes and transitions > 0:
            lengths.append(float(transitions))
    return positive_values(lengths)


def two_sided_best_depth(order_prestate: pd.DataFrame) -> np.ndarray:
    bid = pd.to_numeric(order_prestate["best_bid_qty_pre"], errors="coerce").to_numpy(dtype=np.float64)
    ask = pd.to_numeric(order_prestate["best_ask_qty_pre"], errors="coerce").to_numpy(dtype=np.float64)
    valid = np.isfinite(bid) & (bid >= 0.0) & np.isfinite(ask) & (ask >= 0.0) & ((bid + ask) > 0.0)
    return bid[valid] + ask[valid]


def _causal_event_rows(
    event_prestate: pd.DataFrame,
    *,
    sort_columns: tuple[str, ...] = ("event_pos",),
) -> pd.DataFrame:
    if bool(event_prestate.attrs.get("source_event_order_proven")) and (
        event_prestate["event_pos"].is_unique
    ):
        return event_prestate
    return (
        event_prestate.sort_values(list(sort_columns), kind="mergesort")
        .drop_duplicates("event_pos", keep="first")
        .reset_index(drop=True)
    )


def complete_v32(event_prestate: pd.DataFrame) -> np.ndarray:
    if event_prestate.empty:
        return np.empty(0, dtype=np.float64)
    rows = _causal_event_rows(event_prestate, sort_columns=("ts", "event_pos"))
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


def _p03_depletions_python(
    event_prestate: pd.DataFrame,
    *,
    max_latency_seconds: float = 3.11,
) -> np.ndarray:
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


def _p03_depletions_kernel_impl(
    timestamps: np.ndarray,
    sequences: np.ndarray,
    bid: np.ndarray,
    ask: np.ndarray,
    order_mask: np.ndarray,
    side_codes: np.ndarray,
    max_latency_ns: int,
) -> np.ndarray:
    count = len(timestamps)
    output = np.empty(count, dtype=np.float64)
    output_count = 0
    tree_size = 1
    while tree_size < count:
        tree_size *= 2
    trees = np.full((2, tree_size * 2), np.inf, dtype=np.float64)
    depths = np.empty((2, count), dtype=np.float64)
    depths[0] = bid
    depths[1] = ask
    for side_position in range(2):
        for position in range(count):
            value = depths[side_position, position]
            if np.isfinite(value):
                trees[side_position, tree_size + position] = value
        for position in range(tree_size - 1, 0, -1):
            trees[side_position, position] = min(
                trees[side_position, position * 2],
                trees[side_position, position * 2 + 1],
            )

    queues = np.empty((2, count), dtype=np.int64)
    queue_heads = np.zeros(2, dtype=np.int64)
    queue_stops = np.zeros(2, dtype=np.int64)
    add_position = 0
    for position in range(count):
        while (
            add_position < position
            and timestamps[add_position] < timestamps[position]
        ):
            for side_position in range(2):
                depth = depths[side_position]
                drop = depth[add_position] - depth[add_position + 1]
                if np.isfinite(drop) and drop > 0.0:
                    while (
                        queue_stops[side_position]
                        > queue_heads[side_position]
                        and depth[
                            queues[
                                side_position,
                                queue_stops[side_position] - 1,
                            ]
                        ]
                        - depth[
                            queues[
                                side_position,
                                queue_stops[side_position] - 1,
                            ]
                            + 1
                        ]
                        < drop
                    ):
                        queue_stops[side_position] -= 1
                    queues[
                        side_position, queue_stops[side_position]
                    ] = add_position
                    queue_stops[side_position] += 1
            add_position += 1

        cutoff = timestamps[position] - max_latency_ns
        for side_position in range(2):
            while (
                queue_heads[side_position] < queue_stops[side_position]
                and timestamps[
                    queues[side_position, queue_heads[side_position]]
                ]
                < cutoff
            ):
                queue_heads[side_position] += 1
        if not order_mask[position]:
            continue
        if side_codes[position] != 1 and side_codes[position] != -1:
            continue
        side_position = 0 if side_codes[position] == 1 else 1
        depth = depths[side_position]
        if position + 1 >= count or not np.isfinite(depth[position + 1]):
            continue
        while (
            queue_heads[side_position] < queue_stops[side_position]
            and sequences[
                queues[side_position, queue_heads[side_position]]
            ]
            >= sequences[position]
        ):
            queue_heads[side_position] += 1
        if queue_heads[side_position] >= queue_stops[side_position]:
            continue
        shock = queues[side_position, queue_heads[side_position]]
        left = shock + 1 + tree_size
        right = position + 1 + tree_size
        minimum = np.inf
        while left < right:
            if left & 1:
                minimum = min(minimum, trees[side_position, left])
                left += 1
            if right & 1:
                right -= 1
                minimum = min(minimum, trees[side_position, right])
            left //= 2
            right //= 2
        depletion = depth[shock] - minimum
        added = max(depth[position + 1] - depth[position], 0.0)
        if depletion > 0.0 and added > 0.0:
            output[output_count] = depletion
            output_count += 1
    return output[:output_count]


_p03_depletions_kernel = (
    njit(cache=True, nogil=True)(_p03_depletions_kernel_impl)
    if njit is not None
    else _p03_depletions_kernel_impl
)


def p03_depletions(
    event_prestate: pd.DataFrame,
    *,
    max_latency_seconds: float = 3.11,
) -> np.ndarray:
    if event_prestate.empty:
        return np.empty(0, dtype=np.float64)
    events = _causal_event_rows(event_prestate)
    timestamps = (
        pd.to_datetime(events["ts"], errors="coerce")
        .to_numpy(dtype="datetime64[ns]")
        .astype(np.int64)
    )
    sequences = pd.to_numeric(events["seq"], errors="coerce").to_numpy(
        dtype=np.float64
    )
    if np.any(np.diff(timestamps) < 0) or np.any(
        np.diff(sequences[np.isfinite(sequences)]) < 0
    ):
        raise ValueError("p03 requires causal event order")
    side_codes = (
        events["action_side"]
        .astype(str)
        .map({"B": 1, "S": -1})
        .fillna(0)
        .to_numpy(dtype=np.int8)
    )
    return positive_values(
        _p03_depletions_kernel(
            timestamps,
            sequences,
            pd.to_numeric(
                events["bid_depth_topn_pre"], errors="coerce"
            ).to_numpy(dtype=np.float64),
            pd.to_numeric(
                events["ask_depth_topn_pre"], errors="coerce"
            ).to_numpy(dtype=np.float64),
            events["event_leg"].astype(str).eq("order").to_numpy(),
            side_codes,
            int(max_latency_seconds * 1_000_000_000),
        )
    )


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


def _insert_top_two(
    first_priority: np.ndarray,
    first_edge: np.ndarray,
    second_priority: np.ndarray,
    second_edge: np.ndarray,
    node: int,
    priority: float,
    edge: int,
) -> None:
    if edge < 0 or not np.isfinite(priority) or edge == first_edge[node]:
        return
    if priority > first_priority[node] or (
        priority == first_priority[node]
        and (first_edge[node] < 0 or edge < first_edge[node])
    ):
        second_priority[node] = first_priority[node]
        second_edge[node] = first_edge[node]
        first_priority[node] = priority
        first_edge[node] = edge
    elif edge != second_edge[node] and (
        priority > second_priority[node]
        or (
            priority == second_priority[node]
            and (second_edge[node] < 0 or edge < second_edge[node])
        )
    ):
        second_priority[node] = priority
        second_edge[node] = edge


_insert_top_two = (
    njit(cache=True, nogil=True, inline="always")(_insert_top_two)
    if njit is not None
    else _insert_top_two
)


def _range_top_two_edge_indices_impl(
    starts: np.ndarray,
    stops: np.ndarray,
    priorities: np.ndarray,
    point_count: int,
) -> tuple[np.ndarray, np.ndarray]:
    tree_size = 1
    while tree_size < point_count:
        tree_size *= 2
    first_priority = np.full(tree_size * 2, -np.inf, dtype=np.float64)
    second_priority = np.full(tree_size * 2, -np.inf, dtype=np.float64)
    first_edge = np.full(tree_size * 2, -1, dtype=np.int64)
    second_edge = np.full(tree_size * 2, -1, dtype=np.int64)
    for edge in range(len(starts)):
        priority = priorities[edge]
        if not np.isfinite(priority) or starts[edge] >= stops[edge]:
            continue
        left = starts[edge] + tree_size
        right = stops[edge] + tree_size
        while left < right:
            if left & 1:
                _insert_top_two(
                    first_priority,
                    first_edge,
                    second_priority,
                    second_edge,
                    left,
                    priority,
                    edge,
                )
                left += 1
            if right & 1:
                right -= 1
                _insert_top_two(
                    first_priority,
                    first_edge,
                    second_priority,
                    second_edge,
                    right,
                    priority,
                    edge,
                )
            left //= 2
            right //= 2
    for node in range(1, tree_size):
        for child in (node * 2, node * 2 + 1):
            _insert_top_two(
                first_priority,
                first_edge,
                second_priority,
                second_edge,
                child,
                first_priority[node],
                first_edge[node],
            )
            _insert_top_two(
                first_priority,
                first_edge,
                second_priority,
                second_edge,
                child,
                second_priority[node],
                second_edge[node],
            )
    leaf_slice = slice(tree_size, tree_size + point_count)
    return first_edge[leaf_slice], second_edge[leaf_slice]


_range_top_two_edge_indices = (
    njit(cache=True, nogil=True)(_range_top_two_edge_indices_impl)
    if njit is not None
    else _range_top_two_edge_indices_impl
)


def _f42_best_responses(
    replay: object,
    edges: pd.DataFrame,
    parameters: StructuralCalibrationParameters,
    *,
    _use_interval_reduction: bool = True,
) -> np.ndarray:
    impacts = getattr(replay, "market_impacts", pd.DataFrame())
    lifecycle = getattr(replay, "lifecycle", pd.DataFrame())
    if impacts.empty or edges.empty or lifecycle.empty:
        return np.empty(0, dtype=np.float64)
    orders = lifecycle[
        [
            "order_id",
            "ord_type",
            "side",
            "submit_seq",
            "submit_price_tick",
            "pre_best_bid_tick",
            "pre_best_ask_tick",
        ]
    ].copy()
    orders["_order_id"] = pd.to_numeric(orders["order_id"], errors="coerce")
    orders = orders[orders["_order_id"].notna()].drop_duplicates(
        "_order_id", keep="last"
    )
    order_ids = orders["_order_id"].to_numpy(dtype=np.int64)
    edge_cancel_ids = pd.to_numeric(
        edges["cancel_order_id"], errors="coerce"
    ).to_numpy(dtype=np.float64, na_value=np.nan)
    order_positions = np.full(len(edges), -1, dtype=np.int64)
    valid_cancel = np.isfinite(edge_cancel_ids)
    order_positions[valid_cancel] = pd.Index(order_ids).get_indexer(
        edge_cancel_ids[valid_cancel].astype(np.int64)
    )
    valid_edge = order_positions >= 0
    if not np.any(valid_edge):
        return np.empty(0, dtype=np.float64)

    edge_positions = np.flatnonzero(valid_edge)
    order_positions = order_positions[edge_positions]
    order_type = orders["ord_type"].astype(str).str.strip().str.upper().to_numpy()[
        order_positions
    ]
    order_side = orders["side"].astype(str).to_numpy()[order_positions]
    order_submit_seq = pd.to_numeric(
        orders["submit_seq"], errors="coerce"
    ).to_numpy(dtype=np.float64, na_value=np.nan)[order_positions]
    order_price = pd.to_numeric(
        orders["submit_price_tick"], errors="coerce"
    ).to_numpy(dtype=np.float64, na_value=np.nan)[order_positions]
    order_bid = pd.to_numeric(
        orders["pre_best_bid_tick"], errors="coerce"
    ).to_numpy(dtype=np.float64, na_value=np.nan)[order_positions]
    order_ask = pd.to_numeric(
        orders["pre_best_ask_tick"], errors="coerce"
    ).to_numpy(dtype=np.float64, na_value=np.nan)[order_positions]
    action_ts = pd.to_datetime(
        edges["replacement_submit_ts"], errors="coerce"
    ).to_numpy(dtype="datetime64[ns]").astype(np.int64)[edge_positions]
    action_seq = pd.to_numeric(
        edges["replacement_submit_seq"], errors="coerce"
    ).to_numpy(dtype=np.float64, na_value=np.nan)[edge_positions]
    edge_score = pd.to_numeric(
        edges["edge_score"], errors="coerce"
    ).to_numpy(dtype=np.float64, na_value=np.nan)[edge_positions]
    passive = ((order_side == "B") & (order_price < order_ask)) | (
        (order_side == "S") & (order_price > order_bid)
    )
    keep = (
        (order_type == "L")
        & np.isfinite(order_submit_seq)
        & np.isfinite(order_price)
        & np.isfinite(order_bid)
        & np.isfinite(order_ask)
        & (action_ts != np.iinfo(np.int64).min)
        & np.isfinite(action_seq)
        & np.isfinite(edge_score)
        & passive
    )
    if not np.any(keep):
        return np.empty(0, dtype=np.float64)

    order_side = order_side[keep]
    order_submit_seq = order_submit_seq[keep].astype(np.int64)
    action_ts = action_ts[keep]
    action_seq = action_seq[keep].astype(np.int64)
    edge_score = np.clip(edge_score[keep], 0.0, 1.0)
    responses: list[np.ndarray] = []
    impact_sides = impacts["response_side"].astype(str)
    strength_columns = (
        "own_bbo_aggressive_strength",
        "own_bbo_retreat_strength",
        "opponent_bbo_away_strength",
        "opponent_bbo_toward_strength",
    )
    preordered_impacts = bool(impacts.attrs.get("source_side_order_proven"))
    if preordered_impacts:
        impact_side_values = impact_sides.to_numpy(copy=False)
        impact_ts_values = (
            pd.to_datetime(impacts["shock_ts"], errors="coerce")
            .to_numpy(dtype="datetime64[ns]")
            .astype(np.int64)
        )
        impact_seq_values = pd.to_numeric(
            impacts["shock_seq"], errors="coerce"
        ).to_numpy(dtype=np.float64, na_value=np.nan)
        strength_parts = [
            (
                pd.to_numeric(impacts[name], errors="coerce").to_numpy(
                    dtype=np.float64, na_value=np.nan
                )
                if name in impacts
                else np.zeros(len(impacts), dtype=np.float64)
            )
            for name in strength_columns
        ]
        impact_strength_matrix = np.column_stack(strength_parts)
    for side in np.unique(order_side):
        if preordered_impacts:
            impact_mask = (impact_side_values == str(side)) & (
                impact_ts_values != np.iinfo(np.int64).min
            )
            if not np.any(impact_mask):
                continue
            shock_ts = impact_ts_values[impact_mask]
            shock_seq = impact_seq_values[impact_mask]
            strength_matrix = impact_strength_matrix[impact_mask]
        else:
            selected_columns = [
                "shock_ts",
                "shock_seq",
                *(name for name in strength_columns if name in impacts),
            ]
            impact_rows = impacts.loc[
                impact_sides.eq(str(side)), selected_columns
            ].copy()
            if impact_rows.empty:
                continue
            impact_rows["_shock_ts"] = pd.to_datetime(
                impact_rows["shock_ts"], errors="coerce"
            )
            impact_rows = impact_rows[impact_rows["_shock_ts"].notna()]
            if impact_rows.empty:
                continue
            impact_rows = impact_rows.sort_values(
                ["_shock_ts", "shock_seq"], kind="mergesort"
            )
            shock_ts = impact_rows["_shock_ts"].to_numpy(
                dtype="datetime64[ns]"
            ).astype(np.int64)
            shock_seq = pd.to_numeric(
                impact_rows["shock_seq"], errors="coerce"
            ).to_numpy(dtype=np.float64, na_value=np.nan)
            strength_parts = []
            for name in strength_columns:
                if name in impact_rows:
                    strength_parts.append(
                        pd.to_numeric(impact_rows[name], errors="coerce").to_numpy(
                            dtype=np.float64, na_value=np.nan
                        )
                    )
                else:
                    strength_parts.append(
                        np.zeros(len(impact_rows), dtype=np.float64)
                    )
            strength_matrix = np.column_stack(strength_parts)
        finite_strength = np.any(np.isfinite(strength_matrix), axis=1)
        strength = np.max(
            np.where(np.isfinite(strength_matrix), strength_matrix, -np.inf), axis=1
        )
        strength[~finite_strength] = np.nan

        side_edges = np.flatnonzero(order_side == side)
        side_action_ts = action_ts[side_edges]
        starts = np.searchsorted(
            shock_ts, side_action_ts - 3_110_000_000, side="left"
        )
        stops = np.searchsorted(shock_ts, side_action_ts, side="left")
        finite_shock = np.isfinite(shock_seq)
        shock_keys = shock_seq[finite_shock].astype(np.int64)
        unique_shocks = np.unique(shock_keys)
        best = np.zeros(len(unique_shocks), dtype=np.float64)
        interval_path = (
            _use_interval_reduction
            and parameters.p == 1.0
            and np.all(finite_shock)
            and (
                len(shock_keys) < 2
                or np.all(shock_keys[1:] >= shock_keys[:-1])
            )
        )
        if interval_path:
            edge_starts = np.maximum(
                starts,
                np.searchsorted(
                    shock_keys,
                    order_submit_seq[side_edges],
                    side="right",
                ),
            )
            edge_stops = np.minimum(
                stops,
                np.searchsorted(
                    shock_keys,
                    action_seq[side_edges],
                    side="left",
                ),
            )
            reference_ts = int(shock_ts[0]) if len(shock_ts) else 0
            reference_seq = int(shock_keys[0]) if len(shock_keys) else 0
            side_edge_score = edge_score[side_edges]
            log_edge_score = np.full(len(side_edge_score), -np.inf)
            positive_edge_score = side_edge_score > 0.0
            log_edge_score[positive_edge_score] = np.log(
                side_edge_score[positive_edge_score]
            )
            priorities = (
                log_edge_score
                - 0.5
                * (
                    (action_ts[side_edges] - reference_ts)
                    / 1e9
                    / parameters.theta_wall_seconds
                )
                - 0.5
                * (
                    (action_seq[side_edges] - reference_seq)
                    / parameters.theta_events
                )
            )
            winners, runners_up = _range_top_two_edge_indices(
                edge_starts.astype(np.int64, copy=False),
                edge_stops.astype(np.int64, copy=False),
                priorities,
                len(shock_ts),
            )
            observed = winners >= 0
            ambiguous = observed & (runners_up >= 0)
            ambiguous[ambiguous] &= (
                priorities[winners[ambiguous]]
                - priorities[runners_up[ambiguous]]
                <= 1e-10
            )
            direct = observed & ~ambiguous
            if np.any(direct):
                source_edges = side_edges[winners[direct]]
                sequences = shock_seq[direct]
                wall = (action_ts[source_edges] - shock_ts[direct]) / 1e9
                event_gap = action_seq[source_edges] - sequences
                kernel = np.exp(
                    -0.5
                    * (wall / parameters.theta_wall_seconds) ** parameters.p
                    -0.5
                    * (event_gap / parameters.theta_events) ** parameters.p
                )
                values = strength[direct] * kernel * edge_score[source_edges]
                positive = np.isfinite(values) & (values > 0.0)
                if np.any(positive):
                    shock_positions = np.searchsorted(
                        unique_shocks,
                        sequences[positive].astype(np.int64),
                    )
                    np.maximum.at(best, shock_positions, values[positive])
            for impact_position in np.flatnonzero(ambiguous):
                local_edges = np.flatnonzero(
                    (edge_starts <= impact_position)
                    & (edge_stops > impact_position)
                )
                source_edges = side_edges[local_edges]
                sequence = shock_seq[impact_position]
                wall = (
                    action_ts[source_edges] - shock_ts[impact_position]
                ) / 1e9
                event_gap = action_seq[source_edges] - sequence
                kernel = np.exp(
                    -0.5
                    * (wall / parameters.theta_wall_seconds) ** parameters.p
                    -0.5
                    * (event_gap / parameters.theta_events) ** parameters.p
                )
                values = (
                    strength[impact_position]
                    * kernel
                    * edge_score[source_edges]
                )
                positive = np.isfinite(values) & (values > 0.0)
                if np.any(positive):
                    shock_position = np.searchsorted(
                        unique_shocks, int(sequence)
                    )
                    best[shock_position] = max(
                        best[shock_position], np.max(values[positive])
                    )
            responses.append(positive_values(best))
            continue
        for local_edges, impact_positions in _ragged_window_pairs(starts, stops):
            source_edges = side_edges[local_edges]
            sequences = shock_seq[impact_positions]
            eligible = (
                np.isfinite(sequences)
                & (sequences > order_submit_seq[source_edges])
                & (sequences < action_seq[source_edges])
            )
            if not np.any(eligible):
                continue
            source_edges = source_edges[eligible]
            impact_positions = impact_positions[eligible]
            sequences = sequences[eligible]
            wall = (action_ts[source_edges] - shock_ts[impact_positions]) / 1e9
            event_gap = action_seq[source_edges] - sequences
            kernel = np.exp(
                -0.5 * (wall / parameters.theta_wall_seconds) ** parameters.p
                -0.5 * (event_gap / parameters.theta_events) ** parameters.p
            )
            values = (
                strength[impact_positions] * kernel * edge_score[source_edges]
            )
            positive = np.isfinite(values) & (values > 0.0)
            if np.any(positive):
                shock_positions = np.searchsorted(
                    unique_shocks, sequences[positive].astype(np.int64)
                )
                np.maximum.at(best, shock_positions, values[positive])
        responses.append(positive_values(best))
    return (
        np.concatenate(responses)
        if responses
        else np.empty(0, dtype=np.float64)
    )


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
        canonical_events=getattr(replay, "canonical_events", None),
    )
    phase["f40_episodes"] = time.perf_counter() - mark
    mark = time.perf_counter()
    f40_candidates, anchors = build_f40_candidates(episodes, lifecycle, parameters)
    phase["f40_candidates"] = time.perf_counter() - mark
    mark = time.perf_counter()
    best_w = best_positive_per_anchor(f40_candidates, anchor="episode_id", value="W")
    matches = _global_positive_matching_pairs(
        f40_candidates,
        left="episode_id",
        right="replacement_order_id",
        value="W",
        penalty=parameters.lambda40,
    )
    phase["f40_matching"] = time.perf_counter() - mark
    rows = _causal_event_rows(event_prestate)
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
        "f40.path_transitions": matching_path_lengths(matches, episodes),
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
