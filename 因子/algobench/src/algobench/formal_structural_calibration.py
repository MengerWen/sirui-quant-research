"""Raw observations for the nine structural Open5m calibration groups."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, replace, field
from collections import deque
import math
import time
from types import MappingProxyType
from typing import Mapping

import numpy as np
import pandas as pd
from .formal_datetime import to_datetime
from .formal_text import normalized_text
from scipy import optimize as scipy_optimize
from scipy import sparse as scipy_sparse

try:
    from numba import njit
except ImportError:  # pragma: no cover - production environment has Numba
    njit = None

from .formal_calibration_quantiles import WeightedSupportRun, reduce_stock_day
from .formal_open5m_observation import build_open5m_grid, complete_rolling_energy
from .formal_primitives import DEFAULT_RAGGED_PAIR_BATCH, _ragged_window_pairs


STRUCTURAL_CALIBRATION_SCHEMA_VERSION = "open5m-structural-calibration-observations-v3"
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
F40_STAGED_SUPPORT_IDS = tuple(name for name in SUPPORT_IDS if name.startswith("f40.") or name == "lambda40.best_W")
_DENSE_MATCHING_MAX_NODES = 256
_DENSE_COMPONENT_MATCHING_MAX_NODES = 128
_F40_CANDIDATE_PAIR_BATCH = DEFAULT_RAGGED_PAIR_BATCH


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
    theta_bbo_ticks: float = 2.8853900817779268
    theta_marketability_ticks: float = 2.8853900817779268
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
        if set(self.coverage) != set(self.supports):
            raise ValueError("coverage must contain every collected structural support id")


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
    from .formal_calibration_priority_native import current_calibration_priority
    native=current_calibration_priority()
    if native is not None:
        result=native.primitives(edges,cancel_prestate,order_prestate)
        if result is not None:
            return result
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
    key_columns=("cancel_order_id","cancel_seq","replacement_order_id")
    numeric_keys=all(edges[name].dtype.kind in 'iuf' for name in key_columns)
    keys=[edges[name].to_numpy(dtype=float,na_value=np.nan) for name in key_columns] if numeric_keys else []
    if numeric_keys and all(np.all(~np.isfinite(values) | (np.abs(values)<=2**53-1)) for values in keys):
        old_ids,old_sequences,new_ids=keys
        valid_old=~np.isnan(old_ids)&~np.isnan(old_sequences)
        valid_new=~np.isnan(new_ids)
        old_raw=[old_lookup.get((oid,seq),np.nan) if valid else np.nan
            for oid,seq,valid in zip(old_ids,old_sequences,valid_old)]
        new_raw=[new_lookup.get(oid,np.nan) if valid else np.nan for oid,valid in zip(new_ids,valid_new)]
    else:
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
    """仅从完整可观察的因果简单路径收集正瓶颈值。"""
    from .formal_simple_paths import simple_path_positive_bottlenecks
    return simple_path_positive_bottlenecks(edges)


def _f40_sort_generated_passive_trades(frame):
    columns = ["order_id", "price_tick", "trade_ts", "trade_seq"]
    ordered = frame.sort_values(columns, kind="mergesort")
    equal = np.ones(len(ordered) - 1, dtype=bool)
    for name in columns:
        axis = ordered[name].to_numpy(copy=False)
        equal &= axis[1:] == axis[:-1]
    if not equal.any():
        return ordered
    tied = np.flatnonzero(np.r_[equal, False] | np.r_[False, equal])
    # 并列项的原身份只差十进制位置后缀，保持字符串顺序。
    groups = np.cumsum(np.r_[False, ~equal])[tied]
    identity_tail = ordered.index.to_numpy()[tied].astype(str)
    selection = np.arange(len(ordered))
    selection[tied] = tied[np.lexsort((identity_tail, groups))]
    return ordered.iloc[selection]


def build_f40_trade_episodes(
    lifecycle: pd.DataFrame,
    *,
    episode_wall_seconds: float,
    episode_event_gap: int,
    canonical_events: pd.DataFrame | None = None,
    passive_trades: pd.DataFrame | None = None,
    emit_episodes: bool = True,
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
    generated_from_events = passive_trades is None and canonical_events is not None
    if passive_trades is not None:
        frame = passive_trades
    elif canonical_events is not None:
        frame = _f40_passive_trade_frame(lifecycle, canonical_events, identify_trades=False)
    else:
        frame = _f40_passive_trade_frame_from_lifecycle(lifecycle)
    if frame.empty:
        return pd.DataFrame(columns=columns), np.empty(0), np.empty(0)
    if generated_from_events:
        frame = _f40_sort_generated_passive_trades(frame)
    else:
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
    wall[1:] = (timestamp_array[1:] - timestamp_array[:-1]) / 1e9
    event_gap = np.zeros(len(frame), dtype=np.int64)
    event_gap[1:] = sequence_array[1:] - sequence_array[:-1]
    adjacent = same_group
    wall_samples = positive_values(wall[adjacent])
    event_samples = positive_values(event_gap[adjacent].astype(np.float64))
    if not emit_episodes:
        return pd.DataFrame(columns=columns), wall_samples, event_samples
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
        normalized_text(lifecycle["ord_type"].astype(str), strip=True).eq("L"),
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
    timestamps = to_datetime(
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


def _f40_passive_inputs(lifecycle, canonical_events):
    def project(frame, columns):
        if not isinstance(frame, pd.DataFrame):
            return frame
        source = pd.DataFrame(frame, copy=False)
        return source.loc[:, [name for name in columns if name in source]]
    return (project(lifecycle, ("ord_type", "order_id", "submit_seq", "side",
        "submit_price_tick", "pre_best_bid_tick", "pre_best_ask_tick")),
        project(canonical_events, ("formal_view", "etype", "event_pos", "seq", "ts",
            "qty", "price_tick", "order_id", "bid_id", "ask_id")))


def _f40_passive_trade_frame(
    lifecycle: pd.DataFrame,
    canonical_events: pd.DataFrame,
    *,
    identify_trades: bool = True,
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
    lifecycle, canonical_events = _f40_passive_inputs(lifecycle, canonical_events)
    events = canonical_events.loc[
        ~canonical_events["formal_view"].astype(str).eq("future_forbidden")
    ]
    if events.empty:
        return pd.DataFrame(columns=columns)

    limit_orders = lifecycle.loc[
        normalized_text(lifecycle["ord_type"].astype(str), strip=True).eq("L")
    ]
    if limit_orders.empty:
        return pd.DataFrame(columns=columns)
    target_ids = pd.to_numeric(
        limit_orders["order_id"], errors="raise"
    ).to_numpy(dtype=np.int64)
    target_sort = np.argsort(target_ids, kind="stable")
    sorted_target_ids = target_ids[target_sort]
    if np.any(sorted_target_ids[1:] == sorted_target_ids[:-1]):
        raise ValueError("f40 lifecycle order_id must be unique")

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
    submitted_sort = np.argsort(submitted_ids, kind="stable")
    sorted_submitted_ids = submitted_ids[submitted_sort]
    if np.any(sorted_submitted_ids[1:] == sorted_submitted_ids[:-1]):
        raise ValueError("f40 canonical order_id must be unique")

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
    trade_count = len(trade_event_positions)
    trade_position = event_positions[trade_event_positions]
    complete_axis = len(submitted_ids) + trade_count + len(cancel_ids) == len(events)
    if complete_axis and event_positions[0] >= 0 and np.all(event_positions[1:] > event_positions[:-1]):
        # 绝对事件坐标相邻时，只需核对前一条可见消息的订单引用。
        first_ref = np.empty(len(events), dtype=np.int64)
        first_ref[order_event_positions] = submitted_ids
        first_ref[trade_event_positions] = bid_ids
        first_ref[cancel_event_positions] = cancel_ids
        second_ref = np.zeros(len(events), dtype=np.int64)
        second_ref[trade_event_positions] = ask_ids
        previous = np.maximum(trade_event_positions - 1, 0)
        adjacent = (trade_event_positions > 0) & (trade_position - event_positions[previous] == 1)
        first = first_ref[previous]
        second = second_ref[previous]
        previous_trade = trade_mask[previous]
        bid_immediate = adjacent & ((first == bid_ids) | (previous_trade & (second == bid_ids)))
        ask_immediate = adjacent & ((first == ask_ids) | (previous_trade & (second == ask_ids)))
    else:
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

        bid_relation_offset = len(submitted_ids)
        ask_relation_offset = bid_relation_offset + trade_count
        bid_previous = previous_relation_position[
            bid_relation_offset : bid_relation_offset + trade_count
        ]
        ask_previous = previous_relation_position[
            ask_relation_offset : ask_relation_offset + trade_count
        ]
        bid_immediate = trade_position == bid_previous + 1
        ask_immediate = trade_position == ask_previous + 1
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
        immediate: np.ndarray,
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
            & immediate
            & np.isfinite(opponent_best)
            & (opponent_best > 0.0)
            & np.isfinite(target_price[clipped_target])
            & (target_price[clipped_target] > 0.0)
            & marketable
        )
        return np.flatnonzero(present & ~active), clipped_target

    bid_keep, bid_target_clipped = passive_target_legs(
        bid_target, bid_submitted, ask_submitted, bid_immediate, "B"
    )
    ask_keep, ask_target_clipped = passive_target_legs(
        ask_target, ask_submitted, bid_submitted, ask_immediate, "S"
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
    timestamps = to_datetime(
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
    payload = {
        "order_id": selected_ids[valid],
        "side": target_side[source_target][valid],
        "price_tick": prices[valid],
        "trade_ts": timestamps[valid],
        "trade_seq": selected_seq[valid],
        "qty": quantities[valid],
    }
    if identify_trades:
        payload["trade_identity"] = np.asarray([
            f"{order_id}:{sequence}:{position}"
            for position, (order_id, sequence) in enumerate(
                zip(payload["order_id"], payload["trade_seq"], strict=True)
            )
        ], dtype=object)
        return pd.DataFrame(payload, columns=columns)
    return pd.DataFrame(payload)


def _f40_eligible_pairs_impl(episode_positions, order_positions, sequence, price, quantity,
        order_id, end_sequence, episode_price, consumed_quantity, raw_units_per_tick,
        event_limit, price_limit, envelope_price=math.inf, ratio_upper=math.inf, ratio_lower=0.):
    keep = np.empty(len(episode_positions), dtype=np.bool_)
    full_count = 0
    bounded = np.isfinite(envelope_price) or np.isfinite(ratio_upper)
    for position in range(len(keep)):
        episode, order = episode_positions[position], order_positions[position]
        gap = sequence[order] - float(end_sequence[episode])
        eligible = (np.isfinite(gap) and gap > 0 and gap <= event_limit
            and np.isfinite(price[order]) and np.isfinite(quantity[order])
            and np.isfinite(order_id[order]) and np.isfinite(episode_price[episode])
            and np.isfinite(consumed_quantity[episode]) and consumed_quantity[episode] > 0
            and abs(price[order] - episode_price[episode]) / raw_units_per_tick <= price_limit)
        if eligible:
            full_count += 1
            if bounded:
                ratio = quantity[order] / consumed_quantity[episode]
                eligible = (abs(price[order] - episode_price[episode]) / raw_units_per_tick <= envelope_price
                    and ratio >= ratio_lower and ratio <= ratio_upper)
        keep[position] = eligible
    return keep, full_count


_f40_eligible_pairs = (njit(cache=True, nogil=True)(_f40_eligible_pairs_impl)
    if njit is not None else _f40_eligible_pairs_impl)


def _f40_weighted_blocks(starts, stops, index, end_sequence, episode_price, consumed,
        end_timestamp, raw_units, parameters, envelope, *, best_only=False, score_floor=-np.inf):
    from .formal_pair_native import current_pair_native_execution
    if current_pair_native_execution().enabled and not current_pair_native_execution().production_algorithms:
        from .formal_f40_candidates import native_candidate_blocks
        yield from native_candidate_blocks(starts, stops, index, end_sequence, episode_price, consumed,
            end_timestamp, raw_units, parameters, envelope, max_pairs=_F40_CANDIDATE_PAIR_BATCH,
            best_only=best_only, score_floor=score_floor, linear_pruning=(njit is not None and parameters.p == 1
                and all(math.isfinite(v) and v > 0 for v in (parameters.theta_wall_seconds,
                    parameters.theta_events, parameters.theta_price_ticks, parameters.theta_qty))))
        return
    if njit is not None and parameters.p == 1 and all(math.isfinite(value) and value > 0 for value in (
            parameters.theta_wall_seconds, parameters.theta_events, parameters.theta_price_ticks, parameters.theta_qty)):
        from .formal_f40_candidates import linear_candidate_blocks
        yield from linear_candidate_blocks(starts, stops, index, end_sequence, episode_price, consumed,
            end_timestamp, raw_units, parameters, envelope, max_pairs=_F40_CANDIDATE_PAIR_BATCH,
            best_only=best_only, score_floor=score_floor)
        return
    for ep, op in _ragged_window_pairs(starts, stops):
        keep, full_count = _f40_eligible_pairs(ep, op, index["sequence"], index["price"],
            index["quantity"], index["order_id"], end_sequence, episode_price, consumed,
            float(raw_units), float(parameters.f40_search_event_gap), float(parameters.f40_price_upper_ticks), *envelope)
        ep, op = ep[keep], op[keep]
        gap = index["sequence"][op] - end_sequence[ep]
        wall = (index["timestamp_ns"][op] - end_timestamp[ep]) / 1e9
        distance = np.abs(index["price"][op] - episode_price[ep]) / raw_units
        weight = np.exp((-0.5 * (wall / parameters.theta_wall_seconds) ** parameters.p
            -0.5 * (gap / parameters.theta_events) ** parameters.p
            -distance / parameters.theta_price_ticks
            -np.abs(np.log(index["quantity"][op] / consumed[ep])) / parameters.theta_qty) / 3.0)
        yield ep, op, weight, full_count


def build_f40_candidates(
    episodes: pd.DataFrame,
    lifecycle: pd.DataFrame,
    parameters: StructuralCalibrationParameters,
    *,
    raw_units_per_tick: float = 1.0,
    minimum_weight: float = 0.0,
    best_only: bool = False,
    candidate_sink=None,
    candidate_axes=None,
    group_observation=None,
    group_fill=None,
) -> tuple[pd.DataFrame | None, Mapping[str, np.ndarray]]:
    if not math.isfinite(raw_units_per_tick) or raw_units_per_tick <= 0:
        raise ValueError("raw_units_per_tick must be positive and finite")
    if not math.isfinite(minimum_weight) or minimum_weight < 0:
        raise ValueError("minimum_weight must be nonnegative and finite")
    if candidate_sink is not None and best_only:
        raise ValueError("candidate streaming requires complete positive edges")
    grouped = group_observation is not None or group_fill is not None
    if grouped and (candidate_axes is None or candidate_sink is not None or best_only
                    or group_observation is not None and group_fill is not None):
        raise ValueError("F40 grouped execution requires candidate node axes and one output")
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
    full_candidate_count = 0
    # Project before filtering or sorting: nested child ledgers and unrelated
    # pair-workspace metadata are not dependencies of candidate generation.
    orders = pd.DataFrame(lifecycle, copy=False).loc[:, ["order_id", "side", "ord_type",
        "submit_ts", "submit_seq", "submit_price_tick", "submit_qty"]]
    orders = orders[
        normalized_text(orders["ord_type"].astype(str), strip=True).eq("L")
        & pd.to_numeric(orders["submit_price_tick"], errors="coerce").gt(0.0)
        & pd.to_numeric(orders["submit_qty"], errors="coerce").gt(0.0)
    ].copy()
    orders["_submit_ts"] = to_datetime(orders["submit_ts"], errors="coerce")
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
    episode_frame = pd.DataFrame(episodes, copy=False).loc[:, ["episode_id", "side",
        "end_ts", "end_seq", "price_tick", "consumed_qty"]].copy()
    episode_frame["_end_ts"] = to_datetime(episode_frame["end_ts"], errors="coerce")
    episode_frame = episode_frame[episode_frame["_end_ts"].notna()].reset_index(
        drop=True
    )
    if grouped and (len(indexed) != 1 or episode_frame["side"].nunique() != 1
            or str(episode_frame["side"].iloc[0]) not in indexed):
        return None, {}
    anchors = {
        name: np.full(len(episode_frame), np.nan, dtype=np.float64)
        for name in ("wall", "event", "price")
    }
    search_wall_ns = int(parameters.f40_search_wall_seconds * 1_000_000_000)
    weight_envelope = (math.inf, math.inf, 0.)
    if 0 < minimum_weight < 1 and all(math.isfinite(value) and value > 0 for value in (
            parameters.theta_wall_seconds, parameters.theta_events, parameters.theta_price_ticks,
            parameters.theta_qty, parameters.p)):
        # 其余惩罚项非负；各单项超过此界时 W < minimum_weight / e。
        # 一整个对数单位的余量避开浮点阈值边界，最终仍使用原权重筛选。
        limit = 3.0 * (1.0 - math.log(minimum_weight))
        log_ratio_limit = limit * parameters.theta_qty
        weight_envelope = (limit * parameters.theta_price_ticks,
            math.exp(log_ratio_limit) if log_ratio_limit < 709.0 else math.inf,
            math.exp(-log_ratio_limit) if log_ratio_limit < 709.0 else 0.0)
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
        # 首个合法后继用于估计搜索界，不能先被这个待估搜索界截断。
        anchor_orders = starts.copy()
        eligible = np.isfinite(consumed_qty) & (consumed_qty > 0) & np.isfinite(episode_price)
        while True:
            existing = np.flatnonzero(eligible & (anchor_orders < len(order_timestamp_ns)))
            if not len(existing):
                break
            sequences_at_anchor = side_index["sequence"][anchor_orders[existing]]
            bad = existing[(~np.isfinite(sequences_at_anchor)) | (sequences_at_anchor <= episode_end_seq[existing])]
            if not len(bad):
                break
            anchor_orders[bad] += 1
        existing = np.flatnonzero(eligible & (anchor_orders < len(order_timestamp_ns)))
        if len(existing):
            output_positions = side_episode_positions[existing]
            found = anchor_orders[existing]
            anchors["wall"][output_positions] = (order_timestamp_ns[found] - end_timestamp_ns[existing]) / 1e9
            anchors["event"][output_positions] = side_index["sequence"][found] - episode_end_seq[existing]
            anchors["price"][output_positions] = np.abs(side_index["price"][found] - episode_price[existing]) / raw_units_per_tick
        encoded = candidate_axes is not None and (candidate_sink is not None or grouped)
        if encoded:
            from .formal_f40_candidates import candidate_axis_positions
            left, right, end_seq, submit_seq = candidate_axes
            left_positions = candidate_axis_positions(left, end_seq, episode_id, episode_end_seq)
            right_positions = candidate_axis_positions(right, submit_seq, side_index["order_id"], side_index["sequence"])
        if grouped:
            from .formal_f40_candidates import grouped_linear_candidates
            observed = grouped_linear_candidates(starts, stops, side_index, episode_end_seq, episode_price,
                consumed_qty, end_timestamp_ns, raw_units_per_tick, parameters, minimum_weight, left_positions,
                right_positions, group_observation, group_fill)
            if observed is None:
                return None, {}
            full_candidate_count, candidate_count = observed
            continue
        score_floor = -weight_envelope[0] / parameters.theta_price_ticks if minimum_weight > 0 and math.isfinite(weight_envelope[0]) else -math.inf
        for episode_positions, order_positions, weight, full_count in _f40_weighted_blocks(
                starts, stops, side_index, episode_end_seq, episode_price, consumed_qty,
                end_timestamp_ns, raw_units_per_tick, parameters, weight_envelope,
                best_only=best_only, score_floor=score_floor):
            full_candidate_count += full_count
            if minimum_weight > 0:
                retained = weight > minimum_weight
                episode_positions, order_positions = episode_positions[retained], order_positions[retained]
                weight = weight[retained]
            if not len(weight):
                continue
            if best_only:
                from .formal_f40_candidates import best_candidate_positions
                selected = best_candidate_positions(episode_positions, weight, len(episode_id))
                episode_positions, order_positions = episode_positions[selected], order_positions[selected]
                weight = weight[selected]
            if encoded:
                rows, columns_in_axis = left_positions[episode_positions], right_positions[order_positions]
                if rows.min() < 0 or columns_in_axis.min() < 0:
                    raise ValueError("F40 replay candidates differ from the bound node axes")
                candidate_sink({"_left": rows, "_right": columns_in_axis, "W": weight})
                candidate_count += len(weight)
                continue
            replacement_order_id = side_index["order_id"][order_positions]
            submit_sequence = side_index["sequence"][order_positions]
            batch = {"episode_id": episode_id[episode_positions],
                "episode_end_seq": episode_end_seq[episode_positions],
                "replacement_order_id": replacement_order_id.astype(np.int64),
                "replacement_submit_seq": submit_sequence.astype(np.int64), "W": weight}
            if candidate_sink is None:
                for name, values in batch.items():
                    chunks[name].append(values)
            else:
                candidate_sink(batch)
            candidate_count += len(weight)
        if candidate_count > side_candidate_start:
            independent_matching_slices.append(
                (side_candidate_start, candidate_count)
            )
    candidate_arrays = {}
    for column in columns:
        values = chunks.pop(column)
        candidate_arrays[column] = np.concatenate(values) if values else np.empty(0)
        del values
    chunks.clear()
    candidate_frame = pd.DataFrame(candidate_arrays, columns=columns, copy=False)
    if best_only and len(candidate_frame):
        candidate_frame = candidate_frame.sort_values(["episode_id", "W", "replacement_submit_seq", "replacement_order_id"], ascending=[True, False, True, True], kind="stable").drop_duplicates("episode_id").reset_index(drop=True)
        independent_matching_slices = []
    candidate_frame.attrs["unique_pairs"] = not orders["order_id"].duplicated().any()
    candidate_frame.attrs["full_candidate_count"] = full_candidate_count
    if candidate_sink is not None or grouped:
        candidate_frame.attrs["streamed_candidate_count"] = candidate_count
        independent_matching_slices = []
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
    sparse_solver=None,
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
    if sparse_solver is not None:
        graph = scipy_sparse.coo_matrix(
            (adjusted, (row_index, column_index)), shape=(left_count, right_count)
        ).tocsr()
        return sparse_solver(graph)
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
    component_finder=None,
    sparse_solver=None,
    unique_csr_builder=None,
) -> tuple[np.ndarray, np.ndarray]:
    size = max(left_count, right_count)
    if size <= _DENSE_MATCHING_MAX_NODES:
        return _solve_matching_component_codes(
            row_index,
            column_index,
            adjusted,
            left_count=left_count,
            right_count=right_count,
            sparse_solver=sparse_solver,
        )
    if component_finder is None:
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
    else:
        component_count, node_components = component_finder(
            row_index, column_index, left_count, right_count
        )
    if unique_csr_builder is not None and sparse_solver is not None and len(row_index) < np.iinfo(np.int32).max:
        return _solve_unique_matching_components(
            row_index, column_index, adjusted, node_components, component_count,
            left_count, unique_csr_builder, sparse_solver,
        )
    if component_count == 1:
        return _solve_matching_component_codes(
            row_index,
            column_index,
            adjusted,
            left_count=left_count,
            right_count=right_count,
            sparse_solver=sparse_solver,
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
            sparse_solver=sparse_solver,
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


def _solve_unique_matching_components(rows, columns, weights, labels, component_count,
                                      left_count, build_csr, sparse_solver):
    # Within each component, preserve the ascending global ranks used by the solver.
    left_labels, right_labels = labels[:left_count], labels[left_count:]
    left_order = np.argsort(left_labels, kind="stable")
    right_order = np.argsort(right_labels, kind="stable")
    left_offsets = np.r_[0, np.cumsum(np.bincount(left_labels, minlength=component_count))]
    right_offsets = np.r_[0, np.cumsum(np.bincount(right_labels, minlength=component_count))]
    row_ranks = np.empty(len(left_order), dtype=np.int64)
    row_ranks[left_order] = np.arange(len(left_order))
    column_ranks = np.empty(len(right_order), dtype=np.int64)
    column_ranks[right_order] = np.arange(len(right_order)) - right_offsets[right_labels[right_order]]
    indptr, indices, data = build_csr(rows, columns, weights, row_ranks, column_ranks)
    matched_left, matched_right = [], []
    dense_limit = _DENSE_MATCHING_MAX_NODES if component_count == 1 else _DENSE_COMPONENT_MATCHING_MAX_NODES
    for component in np.flatnonzero(np.diff(left_offsets)):
        left_start, left_stop = left_offsets[component:component + 2]
        right_start, right_stop = right_offsets[component:component + 2]
        height, width = left_stop - left_start, right_stop - right_start
        if width == 0:
            continue
        start, stop = indptr[left_start], indptr[left_stop]
        offsets = indptr[left_start:left_stop + 1] - start
        if max(height, width) <= dense_limit:
            local_rows = np.repeat(np.arange(height), np.diff(offsets))
            selected_rows, selected_columns = _solve_matching_component_codes(
                local_rows, indices[start:stop], data[start:stop],
                left_count=height, right_count=width,
            )
        else:
            graph = scipy_sparse.csr_matrix((data[start:stop], indices[start:stop], offsets),
                shape=(height, width), copy=False)
            graph.sort_indices()
            selected_rows, selected_columns = sparse_solver(graph)
        real = (selected_rows < height) & (selected_columns < width)
        matched_left.append(left_order[left_start + selected_rows[real]])
        matched_right.append(right_order[right_start + selected_columns[real]])
    if not matched_left:
        return np.empty(0, dtype=np.int64), np.empty(0, dtype=np.int64)
    return np.concatenate(matched_left), np.concatenate(matched_right)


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


def unique_matching_edge_positions(left_codes, right_codes, matched_left, matched_right, *, left_count):
    """Locate unique selected edges in bounded blocks on a nonnegative node axis."""
    right_by_left = np.full(left_count, -1, dtype=np.int64)
    right_by_left[matched_left] = matched_right
    selected = []
    for start in range(0, len(left_codes), 1_000_000):
        stop = min(start + 1_000_000, len(left_codes))
        positions = np.flatnonzero(right_by_left[left_codes[start:stop]] == right_codes[start:stop])
        if len(positions):
            selected.append(positions + start)
    positions = np.concatenate(selected) if selected else np.empty(0, dtype=np.int64)
    if len(positions) != len(matched_left):
        raise ValueError("unique matching edges are incomplete or duplicated")
    return positions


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


def complete_v32(event_prestate: pd.DataFrame, *, raw_units_per_tick: float = 1.0) -> np.ndarray:
    columns=('ts','event_pos','seq','best_bid_tick_pre','best_ask_tick_pre',
        'best_bid_qty_pre','best_ask_qty_pre')
    quotes=event_prestate.loc[:,[name for name in columns if name in event_prestate]]
    grid = build_open5m_grid(quotes, raw_units_per_tick=raw_units_per_tick)
    return positive_values(complete_rolling_energy(grid.changes))


def _p03_depletions_python(
    event_prestate: pd.DataFrame,
    *,
    market_impacts: pd.DataFrame | None = None,
    max_latency_seconds: float = 3.11,
    theta_wall: float = 1.9476383052001007,
    theta_events: float = 24785.500802472394,
) -> np.ndarray:
    return p03_depletions(event_prestate, market_impacts=market_impacts,
                          max_latency_seconds=max_latency_seconds,
                          theta_wall=theta_wall, theta_events=theta_events, reference=True)


def p03_depletions(
    event_prestate: pd.DataFrame,
    *,
    market_impacts: pd.DataFrame | None = None,
    max_latency_seconds: float = 3.11,
    theta_wall: float = 1.9476383052001007,
    theta_events: float = 24785.500802472394,
    reference: bool = False,
) -> np.ndarray:
    from .formal_recovery import build_recovery_primitives
    if event_prestate.empty:
        return np.empty(0, dtype=float)
    if market_impacts is None:
        from .formal_impacts import build_market_impacts
        market_impacts = build_market_impacts(event_prestate)
    columns={'ts','seq','event_pos','event_leg','action_order_id','action_side','ord_type','qty',
        'price_tick','amount_reference_price_tick_pre','bid_depth_topn_pre','ask_depth_topn_pre'}
    for side in ('bid','ask'):
        boundary={side+'_topn_count_pre',side+'_topn_boundary_pre'}
        columns.update(boundary if boundary<=set(event_prestate) else {side+'_prices_topn_pre'})
    recovery_input=event_prestate.loc[:,[name for name in event_prestate if name in columns]]
    recovery = build_recovery_primitives(
        recovery_input, market_impacts, max_latency_seconds=max_latency_seconds,
        theta_wall=theta_wall, theta_events=theta_events, reference=reference,
    )
    return positive_values(recovery.depletion[recovery.observed])


def _scored_local_best_edges(replay: object, parameters: StructuralCalibrationParameters, *, residual_no_price: bool = False) -> pd.DataFrame:
    source = getattr(replay, "pair_candidates", None)
    if source is None:
        return pd.DataFrame()
    if isinstance(source, pd.DataFrame):
        return source.copy()
    reduction = getattr(source, "_pair_reduction_result", None)
    local = getattr(reduction, "local_best", None)
    if isinstance(local, Mapping) and local:
        selected = [value for key, value in local.items()
            if key.include_price == (not residual_no_price)
            and key.quantity_component == ("residual" if residual_no_price else "best_of_cancelled_or_residual")
            and key.quantity_gate_fraction == (.1 if residual_no_price else -1.)]
        if len(selected) != 1:
            raise ValueError("structural calibration requires exactly one compatible local-best stream")
        return selected[0].copy(deep=False)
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
        theta_marketability_ticks=parameters.theta_marketability_ticks,
        p=parameters.p,
        include_price=not residual_no_price,
        quantity_component="residual" if residual_no_price else "best_of_cancelled_or_residual",
        quantity_gate_fraction=.1 if residual_no_price else -1.,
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


_range_top_two_edge_indices_reference = (
    njit(cache=True, nogil=True)(_range_top_two_edge_indices_impl)
    if njit is not None
    else _range_top_two_edge_indices_impl
)


def _range_top_two_edge_indices(starts, stops, priorities, point_count):
    from .formal_pair_native import current_pair_native_execution, range_top_two_edges
    if current_pair_native_execution().enabled:
        return range_top_two_edges(starts, stops, priorities, point_count)
    return _range_top_two_edge_indices_reference(starts, stops, priorities, point_count)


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
    order_type = normalized_text(orders["ord_type"].astype(str), strip=True).to_numpy()[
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
    action_ts = to_datetime(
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
            to_datetime(impacts["shock_ts"], errors="coerce")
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
            impact_rows["_shock_ts"] = to_datetime(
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
    staged_f40: bool = False,
    reuse_depth: bool = False,
    skip_r19_only_supports: bool = False,
    active_groups: tuple[str, ...] | None = None,
) -> StockDayCalibrationObservations:
    """Collect and reduce all nine groups from one causal replay."""

    from .formal_calibration_scope import validated_parameter_groups, PARAMETER_SUPPORTS
    groups = validated_parameter_groups(active_groups)
    if active_groups is not None and (reuse_depth or skip_r19_only_supports):
        raise ValueError("active groups cannot use legacy support reuse flags")
    collect_z12 = "z12_depth_scales" in groups and not (reuse_depth or skip_r19_only_supports)
    collect_rv = "lambda_RV" in groups and not skip_r19_only_supports
    collect_f40 = bool({"f40_matching_gates", "lambda40"}.intersection(groups))
    started = time.perf_counter()
    phase: dict[str, float] = {}
    lifecycle = getattr(replay, "lifecycle")
    event_prestate = getattr(replay, "event_prestate")
    order_prestate = getattr(replay, "order_prestate")
    mark = time.perf_counter()
    edges = _scored_local_best_edges(replay, parameters)
    priority_edges = (_scored_local_best_edges(replay, parameters, residual_no_price=True)
                      if "f16_priority_scales" in groups else None)
    phase["edge_reduction"] = time.perf_counter() - mark
    cancel_prestate = event_prestate[event_prestate["event_leg"].astype(str).eq("cancel")]
    mark = time.perf_counter()
    queue, price, _ = (f16_priority_raw_observations(priority_edges, cancel_prestate, order_prestate)
                       if "f16_priority_scales" in groups else (np.empty(0), np.empty(0), None))
    phase["f16"] = time.perf_counter() - mark
    mark = time.perf_counter()
    if collect_f40 and not staged_f40:
        episodes, episode_wall, episode_events = build_f40_trade_episodes(
            lifecycle,
            episode_wall_seconds=parameters.f40_episode_wall_seconds,
            episode_event_gap=parameters.f40_episode_event_gap,
            canonical_events=getattr(replay, "canonical_events", None),
        )
        phase["f40_episodes"] = time.perf_counter() - mark
        mark = time.perf_counter()
        f40_candidates, anchors = build_f40_candidates(
            episodes, lifecycle, parameters,
            raw_units_per_tick=float(getattr(getattr(replay, "quote_tick_metadata", None), "raw_units_per_tick", 1.0)),
        )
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
    if collect_z12:
        rows = _causal_event_rows(event_prestate)
        bid_depth = positive_values(pd.to_numeric(rows["bid_depth_topn_pre"], errors="coerce"))
        ask_depth = positive_values(pd.to_numeric(rows["ask_depth_topn_pre"], errors="coerce"))
    mark = time.perf_counter()
    reduction = getattr(getattr(replay, "pair_candidates", None), "_pair_reduction_result", None)
    if reduction is not None and reduction.bbo_results:
        f42 = np.concatenate([result.best_positive for result in reduction.bbo_results.values()])
    else:
        if not isinstance(getattr(replay, "pair_candidates", None), pd.DataFrame):
            raise ValueError("F42 calibration requires the complete response candidate stream")
        from .formal_pairing import score_candidate_components
        all_edges = score_candidate_components(replay.pair_candidates, theta_wall_seconds=parameters.theta_wall_seconds,
            theta_events=parameters.theta_events, theta_qty=parameters.theta_qty, theta_price_ticks=parameters.theta_price_ticks,
            p=parameters.p, include_price=False, quantity_component="residual", quantity_gate_fraction=.1)
        from .formal_bbo_matching import BboResponseCollector
        from .formal_engine import ScoreParameters
        from .formal_response_engine import ScoredPairArrays
        base = ScoreParameters(theta_wall_seconds=parameters.theta_wall_seconds, theta_events=parameters.theta_events,
            theta_qty=parameters.theta_qty, theta_price=parameters.theta_price_ticks, c_price=parameters.theta_price_ticks,
            theta_bbo_ticks=parameters.theta_bbo_ticks, theta_marketability_ticks=parameters.theta_marketability_ticks,
            p=parameters.p, contract_version=2)
        supports = []
        for logic in ("best_quote_response_own_bbo", "best_quote_response_opposite_bbo"):
            collector = BboResponseCollector(replay, replace(base, registered_logic=logic), support_only=True)
            collector.consume(ScoredPairArrays({name: all_edges[name].to_numpy() for name in all_edges}))
            supports.append(collector.finish().best_positive)
        f42 = np.concatenate(supports)
    phase["f42"] = time.perf_counter() - mark
    mark = time.perf_counter()
    depletion = (p03_depletions(event_prestate, market_impacts=getattr(replay, "market_impacts", None), theta_wall=parameters.theta_wall_seconds, theta_events=parameters.theta_events)
                 if "p03_depletion_scale" in groups else np.empty(0))
    phase["p03"] = time.perf_counter() - mark
    mark = time.perf_counter()
    bottlenecks = simple_path_bottlenecks(edges)
    phase["f31"] = time.perf_counter() - mark
    raw: dict[str, np.ndarray] = {
        "f16.queue_improvement_ratio": positive_values(queue),
        "f16.price_priority_ticks": positive_values(price),
        "f31.bottleneck_quality": bottlenecks,
        "lambda42.best_R": f42,
        "p03.depletion": depletion,
        "f85.two_sided_best_depth": (two_sided_best_depth(order_prestate)
                                     if "f85_depth_scale" in groups else np.empty(0)),
    }
    if collect_rv:
        raw["lambda_RV.v32"] = complete_v32(
            event_prestate,
            raw_units_per_tick=float(getattr(getattr(replay, "quote_tick_metadata", None), "raw_units_per_tick", 1.0)),
        )
    if collect_z12:
        raw.update({
            "z12.bid_top5_depth": bid_depth,
            "z12.ask_top5_depth": ask_depth,
        })
    if collect_f40 and not staged_f40:
        raw.update({
            "f40.episode_gap_seconds": episode_wall,
            "f40.episode_gap_events": episode_events,
            "f40.search_gap_seconds": anchors["wall"],
            "f40.search_gap_events": anchors["event"],
            "f40.price_distance_ticks": anchors["price"],
            "f40.path_transitions": matching_path_lengths(matches, episodes),
            "lambda40.best_W": best_w,
        })
    mark = time.perf_counter()
    active_supports = {name for group in groups for name in PARAMETER_SUPPORTS[group]}
    supports = {name: reduce_stock_day(values) for name, values in raw.items() if name in active_supports}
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
