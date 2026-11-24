"""Causal side-oriented market-impact stream derived from ``event_prestate_v1``."""

from __future__ import annotations

from .formal_text import normalized_text

import math
from typing import Iterable

import numpy as np
import pandas as pd
from .formal_datetime import to_datetime

from .formal_primitives import sat

MARKET_IMPACT_SCHEMA_VERSION = "market_impact_resting_residual_v2"
QUEUE_RESIDUAL = "resting_residual_v2"
QUEUE_HISTORICAL = "historical_submission_v1"


def reusable_queue_plan(plan, events):
    """仅在保留的后继消息足以认证队列余量时复用本股计划。"""
    if plan is None or events.empty or plan.cutoff_exclusive is None:
        return None
    cutoff = pd.Timestamp(plan.source_day) + pd.Timedelta(hours=9, minutes=35)
    if pd.Timestamp(plan.cutoff_exclusive) != cutoff:
        return None
    projection = events.attrs.get('szse_observable_projection')
    if projection and projection.get('source_identity') != plan.source_identity:
        return None
    orders = getattr(plan.orders, '_columnar_frame', None)
    if orders is None:
        return None
    # 可见投影可能移除末尾的闭合见证；此时原分类入口决定是否公开余量。
    incomplete = ((orders.initial_quantity > 0) & (orders.qty > orders.initial_quantity)
        & orders.initial_end_seq.eq(events.seq.max()))
    return None if incomplete.any() else plan


def queue_evidence(frame, replay_plan):
    """Project verified initial matching evidence at the factor boundary."""
    if replay_plan is None:
        return frame
    orders = getattr(replay_plan.orders, '_columnar_frame', None)
    classes = getattr(replay_plan.classifications, '_columnar_frame', None)
    if orders is not None and (orders.initial_quantity.dtype.kind not in 'iu' or orders.initial_quantity.isna().any()):
        orders = None
    if classes is not None and classes.has_visible_add.dtype != bool:
        classes = None
    initial = (dict(zip(orders.order_id.tolist(), orders.initial_quantity.tolist(), strict=True))
        if orders is not None else {oid: int(row.initial_quantity) for oid, row in replay_plan.orders.items()})
    displayed = (dict(zip(classes.order_id.tolist(), classes.has_visible_add.tolist(), strict=True))
        if classes is not None else {oid: bool(row.has_visible_add) for oid, row in replay_plan.classifications.items()})
    result = frame.copy(deep=False)
    result.attrs = dict(frame.attrs)
    result['queue_initial_quantity'] = frame.action_order_id.map(initial).fillna(0).to_numpy(float)
    result['queue_has_add'] = frame.action_order_id.map(displayed).fillna(False).to_numpy(bool)
    return result

MARKET_IMPACT_STRENGTH_COLUMNS = (
    "own_bbo_aggressive_strength",
    "own_bbo_retreat_strength",
    "opponent_bbo_toward_strength",
    "opponent_bbo_away_strength",
    "queue_dilution_strength",
    "aggressive_trade_pressure_strength",
    "retreat_trade_pressure_strength",
    "spread_narrowing_strength",
    "spread_widening_strength",
    "aggressive_imbalance_flip_strength",
    "retreat_imbalance_flip_strength",
    "volatility_jump_strength",
)

MARKET_IMPACT_COLUMNS = (
    "schema_version",
    "date",
    "code",
    "channel_no",
    "shock_seq",
    "shock_ts",
    "shock_event_pos",
    "shock_etype",
    "trigger_order_ids",
    "response_side",
    *MARKET_IMPACT_STRENGTH_COLUMNS,
    "normal_trade_qty",
    "visible_trade_depth",
    "short_volatility",
    "normal_volatility",
)

F42_BBO_IMPACT_COLUMNS = (
    "shock_ts",
    "shock_seq",
    "response_side",
    "own_bbo_aggressive_strength",
    "own_bbo_retreat_strength",
    "opponent_bbo_away_strength",
    "opponent_bbo_toward_strength",
)

_REQUIRED_COLUMNS = {
    "date",
    "code",
    "channel_no",
    "seq",
    "ts",
    "event_pos",
    "etype",
    "event_leg",
    "action_order_id",
    "action_side",
    "ord_type",
    "price_tick",
    "qty",
    "best_bid_tick_pre",
    "best_ask_tick_pre",
    "best_bid_qty_pre",
    "best_ask_qty_pre",
    "bid_depth_topn_pre",
    "ask_depth_topn_pre",
    "spread_ticks_pre",
    "book_imbalance_pre",
    "microprice_tick_pre",
    "last_trade_direction_pre",
    "recent_trade_count_pre",
    "recent_trade_qty_pre",
}

_COMMON_PRESTATE_COLUMNS = (
    "best_bid_tick_pre",
    "best_ask_tick_pre",
    "best_bid_qty_pre",
    "best_ask_qty_pre",
    "bid_depth_topn_pre",
    "ask_depth_topn_pre",
    "spread_ticks_pre",
    "book_imbalance_pre",
    "microprice_tick_pre",
    "last_trade_direction_pre",
    "recent_trade_count_pre",
    "recent_trade_qty_pre",
)


def build_market_impacts(
    event_prestate: pd.DataFrame,
    *,
    volatility_short_events: int = 4,
    volatility_normal_events: int = 32,
    liquidity_only: bool = False,
    public_order_behavior: bool = False,
    replay_plan=None,
    queue_definition: str = QUEUE_RESIDUAL,
) -> pd.DataFrame:
    """Flow consecutive causal pre-states into one shock row per response side.

    The pre-state of the next unique event is the post-state of the current
    trigger. The final event is intentionally omitted because no later action
    can respond to a transition that is not observable inside the evidence
    window.
    """

    short_window = _positive_integer(volatility_short_events, "volatility_short_events")
    normal_window = _positive_integer(volatility_normal_events, "volatility_normal_events")
    if short_window >= normal_window:
        raise ValueError("volatility_short_events must be smaller than volatility_normal_events")
    if not isinstance(event_prestate, pd.DataFrame):
        raise TypeError("event_prestate must be a pandas DataFrame")
    missing = sorted(_REQUIRED_COLUMNS - set(event_prestate.columns))
    if missing:
        raise KeyError(f"event_prestate missing market-impact columns: {missing}")
    if event_prestate.empty:
        return _empty_impacts(short_window=short_window, normal_window=normal_window)

    identities = event_prestate.loc[:, ["date", "code", "channel_no"]].drop_duplicates()
    if len(identities) != 1:
        raise ValueError("market impacts require exactly one code and date/channel")

    event_prestate = queue_evidence(event_prestate, replay_plan)
    ordered = (
        event_prestate
        if bool(event_prestate.attrs.get("source_event_order_proven"))
        else event_prestate.sort_values(
            ["event_pos", "seq", "event_leg", "action_order_id"],
            kind="mergesort",
        )
    )
    sse_single_leg = False
    if liquidity_only and public_order_behavior and ordered.attrs.get("sse_calibration_projection") == "structural_v1":
        sequence = ordered["seq"].to_numpy(copy=False)
        sse_single_leg = (sequence.dtype == np.int64 and 0 <= sequence[0] <= sequence[-1] <= 2**53
                          and np.all(sequence[1:] > sequence[:-1]))
    if sse_single_leg:
        unique = ordered
    else:
        if ordered.duplicated(["channel_no", "seq", "event_leg", "action_order_id"]).any():
            raise ValueError("event_prestate contains duplicate action legs")
        _validate_common_state_per_event(ordered)
        unique_mask = ~ordered.duplicated(["channel_no", "seq"], keep="first")
        unique = ordered.loc[unique_mask].reset_index(drop=True)
    event_count = max(len(unique) - 1, 0)
    if event_count == 0:
        return _empty_impacts(short_window=short_window, normal_window=normal_window)

    seq = _numeric_array(unique["seq"])
    if np.any(seq[1:] <= seq[:-1]):
        raise ValueError("market impacts require strictly increasing event seq")
    before = unique.iloc[:-1]
    after = unique.iloc[1:]
    spread_before = _numeric_array(before["spread_ticks_pre"])
    spread_before = np.where(
        np.isfinite(spread_before) & (spread_before > 0.0), spread_before, 1.0
    )
    bid_delta = _difference_array(
        _numeric_array(after["best_bid_tick_pre"]),
        _numeric_array(before["best_bid_tick_pre"]),
    )
    ask_delta = _difference_array(
        _numeric_array(after["best_ask_tick_pre"]),
        _numeric_array(before["best_ask_tick_pre"]),
    )
    spread_delta = _difference_array(
        _numeric_array(after["spread_ticks_pre"]),
        _numeric_array(before["spread_ticks_pre"]),
    )
    bid_down = _scaled_strength_array(np.maximum(-bid_delta, 0.0), spread_before)
    ask_up = _scaled_strength_array(np.maximum(ask_delta, 0.0), spread_before)
    widening = _scaled_strength_array(np.maximum(spread_delta, 0.0), spread_before)

    queue_side, queue_strength = _queue_dilution_arrays(before,
        public_order_behavior=public_order_behavior, queue_definition=queue_definition)
    buy_pressure, sell_pressure, normal_trade_qty, visible_trade_depth = (
        _trade_pressure_arrays(before, after)
    )

    # The certified tick domain keeps squared microprice moves and rolling sums finite.
    sse_liquidity = sse_single_leg and not np.any(np.abs(_numeric_array(unique["microprice_tick_pre"])) > 2**53)
    other_strengths = ()
    if not sse_liquidity:
        bid_up = _scaled_strength_array(np.maximum(bid_delta, 0.0), spread_before)
        ask_down = _scaled_strength_array(np.maximum(-ask_delta, 0.0), spread_before)
        narrowing = _scaled_strength_array(np.maximum(-spread_delta, 0.0), spread_before)
        old_imbalance = _numeric_array(before["book_imbalance_pre"])
        new_imbalance = _numeric_array(after["book_imbalance_pre"])
        valid_flip = (
            np.isfinite(old_imbalance)
            & np.isfinite(new_imbalance)
            & (np.abs(old_imbalance) <= 1.0)
            & (np.abs(new_imbalance) <= 1.0)
            & ((old_imbalance * new_imbalance) < 0.0)
        )
        flip_strength = np.where(
            valid_flip, np.clip(np.abs(new_imbalance - old_imbalance) / 2.0, 0.0, 1.0), 0.0
        )
        buy_flip = np.where(valid_flip & (new_imbalance > 0.0), flip_strength, 0.0)
        sell_flip = np.where(valid_flip & (new_imbalance < 0.0), flip_strength, 0.0)
        old_microprice = _numeric_array(before["microprice_tick_pre"])
        new_microprice = _numeric_array(after["microprice_tick_pre"])
        valid_microprice = np.isfinite(old_microprice) & np.isfinite(new_microprice)
        normalized_moves = np.where(
            valid_microprice,
            np.abs(new_microprice - old_microprice) / np.maximum(spread_before, 1.0),
            0.0,
        )
        normal_volatility = _prior_rolling_rms(normalized_moves, normal_window)
        short_volatility = _inclusive_rolling_rms(normalized_moves, short_window)
        volatility_excess = np.maximum(short_volatility - normal_volatility, 0.0)
        volatility_scale = np.maximum(normal_volatility, 1.0 / float(normal_window))
        volatility_jump = _scaled_strength_array(volatility_excess, volatility_scale)
        other_strengths = (bid_up, ask_down, narrowing, buy_flip, sell_flip, volatility_jump)

    channels = pd.to_numeric(
        ordered["channel_no"], errors="raise"
    ).to_numpy(dtype=np.int64, copy=False)
    sequences = pd.to_numeric(
        ordered["seq"], errors="raise"
    ).to_numpy(dtype=np.int64, copy=False)
    order_ids = pd.to_numeric(
        ordered["action_order_id"], errors="raise"
    ).to_numpy(dtype=np.int64, copy=False)
    if liquidity_only:
        # Recovery consumes queue dilution, trade pressure, quote retreat and spread widening.
        queue_buy = np.where(queue_side == "B", queue_strength, 0.0)
        queue_sell = np.where(queue_side == "S", queue_strength, 0.0)
        for values in (
            bid_down, ask_up, queue_buy, queue_sell,
            buy_pressure, sell_pressure, widening, *other_strengths,
        ):
            if not np.isfinite(values).all():
                raise ValueError("market-impact strengths must be finite")
            if np.any(values < 0.0) or np.any(values > 1.0):
                raise ValueError("market-impact strengths must be inside [0, 1]")
        strengths = np.column_stack((
            np.column_stack((queue_buy, queue_sell)).ravel(),
            np.column_stack((buy_pressure, sell_pressure)).ravel(),
            np.column_stack((bid_down, ask_up)).ravel(),
            np.repeat(widening, 2),
        )).max(axis=1)
        to_datetime(before["ts"], errors="raise")
        return pd.DataFrame({
            "shock_event_pos": np.repeat(pd.to_numeric(before["event_pos"], errors="raise").to_numpy(dtype=np.int64), 2),
            "response_side": np.tile(np.asarray(["B", "S"], dtype=object), event_count),
            "liquidity_shock_strength": strengths,
        })
    group_starts = np.r_[
        0,
        np.flatnonzero(
            (channels[1:] != channels[:-1])
            | (sequences[1:] != sequences[:-1])
        )
        + 1,
    ]
    group_stops = np.r_[group_starts[1:], len(ordered)]
    grouped_ids = _grouped_trigger_order_ids(order_ids,group_starts,group_stops)
    repeat = lambda values: np.repeat(np.asarray(values), 2)
    side = np.tile(np.asarray(["B", "S"], dtype=object), event_count)
    result = pd.DataFrame(
        {
            "schema_version": np.full(
                event_count * 2, MARKET_IMPACT_SCHEMA_VERSION, dtype=object
            ),
            "date": repeat(before["date"].astype(str).to_numpy()),
            "code": repeat(before["code"].astype(str).str.zfill(6).to_numpy()),
            "channel_no": repeat(
                pd.to_numeric(before["channel_no"], errors="raise").to_numpy(dtype="int64")
            ),
            "shock_seq": repeat(
                pd.to_numeric(before["seq"], errors="raise").to_numpy(dtype="int64")
            ),
            "shock_ts": repeat(to_datetime(before["ts"], errors="raise").to_numpy()),
            "shock_event_pos": repeat(
                pd.to_numeric(before["event_pos"], errors="raise").to_numpy(dtype="int64")
            ),
            "shock_etype": repeat(before["etype"].astype(str).to_numpy()),
            "trigger_order_ids": repeat(grouped_ids[:event_count]),
            "response_side": side,
            "own_bbo_aggressive_strength": np.column_stack((bid_up, ask_down)).ravel(),
            "own_bbo_retreat_strength": np.column_stack((bid_down, ask_up)).ravel(),
            "opponent_bbo_toward_strength": np.column_stack((ask_down, bid_up)).ravel(),
            "opponent_bbo_away_strength": np.column_stack((ask_up, bid_down)).ravel(),
            "queue_dilution_strength": np.column_stack(
                (
                    np.where(queue_side == "B", queue_strength, 0.0),
                    np.where(queue_side == "S", queue_strength, 0.0),
                )
            ).ravel(),
            "aggressive_trade_pressure_strength": np.column_stack(
                (buy_pressure, sell_pressure)
            ).ravel(),
            "retreat_trade_pressure_strength": np.column_stack(
                (sell_pressure, buy_pressure)
            ).ravel(),
            "spread_narrowing_strength": repeat(narrowing),
            "spread_widening_strength": repeat(widening),
            "aggressive_imbalance_flip_strength": np.column_stack(
                (buy_flip, sell_flip)
            ).ravel(),
            "retreat_imbalance_flip_strength": np.column_stack(
                (sell_flip, buy_flip)
            ).ravel(),
            "volatility_jump_strength": repeat(volatility_jump),
            "normal_trade_qty": repeat(normal_trade_qty),
            "visible_trade_depth": repeat(visible_trade_depth),
            "short_volatility": repeat(short_volatility),
            "normal_volatility": repeat(normal_volatility),
        },
        columns=MARKET_IMPACT_COLUMNS,
    )
    if result.empty:
        return _empty_impacts(short_window=short_window, normal_window=normal_window)
    if result.duplicated(["channel_no", "shock_seq", "response_side"]).any():
        raise ValueError("market-impact identity rows must be unique")
    if result["response_side"].astype(str).tolist() != ["B", "S"] * event_count:
        raise RuntimeError("market impacts lost B,S source interleave order")
    for response_side in ("B", "S"):
        side_sequences = pd.to_numeric(
            result.loc[
                result["response_side"].astype(str).eq(response_side),
                "shock_seq",
            ],
            errors="raise",
        ).to_numpy(dtype=np.int64)
        if len(side_sequences) > 1 and np.any(
            side_sequences[1:] <= side_sequences[:-1]
        ):
            raise RuntimeError(
                f"market impact {response_side} source order is not strict"
            )
    strengths = result.loc[:, list(MARKET_IMPACT_STRENGTH_COLUMNS)].apply(
        pd.to_numeric, errors="raise"
    )
    strength_values = strengths.to_numpy(dtype=np.float64, copy=False)
    if not np.isfinite(strength_values).all():
        raise ValueError("market-impact strengths must be finite")
    if np.any(strength_values < 0.0) or np.any(strength_values > 1.0):
        raise ValueError("market-impact strengths must be inside [0, 1]")
    result.loc[:, list(MARKET_IMPACT_STRENGTH_COLUMNS)] = strengths.astype("float64")
    result.attrs["market_impact_schema_version"] = MARKET_IMPACT_SCHEMA_VERSION
    result.attrs["source_schema_version"] = str(
        event_prestate.attrs.get("event_prestate_schema_version", "event_prestate_v1")
    )
    result.attrs["volatility_short_events"] = short_window
    result.attrs["volatility_normal_events"] = normal_window
    result.attrs["source_side_order_proven"] = True
    return result


def _grouped_trigger_order_ids(ids, starts, stops):
    from .formal_array_native import current_array_native_execution
    settings = current_array_native_execution()
    if (settings.enabled and settings.event_identity_manifest
            and len(starts)>=settings.event_identity_minimum_groups):
        from .formal_event_identity_native import load_event_identity_library
        return load_event_identity_library(settings.event_identity_manifest).grouped_order_ids(ids,starts,stops)
    return _grouped_trigger_order_ids_python(ids,starts,stops)


def _grouped_trigger_order_ids_python(ids, starts, stops):
    grouped_ids = np.empty(len(starts), dtype=object)
    for group_position, (start, stop) in enumerate(
        zip(starts, stops, strict=True)
    ):
        grouped_ids[group_position] = tuple(
            dict.fromkeys(int(value) for value in ids[start:stop])
        )
    return grouped_ids


def build_f42_bbo_impacts(event_prestate: pd.DataFrame) -> pd.DataFrame:
    """Build only the four BBO transition strengths consumed by F42."""

    required = {
        "channel_no",
        "seq",
        "ts",
        "event_pos",
        "event_leg",
        "action_order_id",
        "best_bid_tick_pre",
        "best_ask_tick_pre",
        "spread_ticks_pre",
    }
    if not isinstance(event_prestate, pd.DataFrame):
        raise TypeError("event_prestate must be a pandas DataFrame")
    missing = sorted(required - set(event_prestate.columns))
    if missing:
        raise KeyError(f"event_prestate missing F42 BBO columns: {missing}")
    if event_prestate.empty:
        return pd.DataFrame(columns=F42_BBO_IMPACT_COLUMNS)

    ordered = (
        event_prestate
        if bool(event_prestate.attrs.get("source_event_order_proven"))
        else event_prestate.sort_values(
            ["event_pos", "seq", "event_leg", "action_order_id"],
            kind="mergesort",
        )
    )
    if ordered.duplicated(
        ["channel_no", "seq", "event_leg", "action_order_id"]
    ).any():
        raise ValueError("event_prestate contains duplicate action legs")
    unique = ordered.loc[
        ~ordered.duplicated(["channel_no", "seq"], keep="first")
    ].reset_index(drop=True)
    event_count = max(len(unique) - 1, 0)
    if event_count == 0:
        return pd.DataFrame(columns=F42_BBO_IMPACT_COLUMNS)

    sequences = pd.to_numeric(unique["seq"], errors="raise").to_numpy(
        dtype=np.int64
    )
    if np.any(sequences[1:] <= sequences[:-1]):
        raise ValueError(
            "F42 BBO impacts require strictly increasing event seq"
        )
    before = unique.iloc[:-1]
    after = unique.iloc[1:]
    spread = _numeric_array(before["spread_ticks_pre"])
    spread = np.where(
        np.isfinite(spread) & (spread > 0.0),
        spread,
        1.0,
    )
    bid_delta = _difference_array(
        _numeric_array(after["best_bid_tick_pre"]),
        _numeric_array(before["best_bid_tick_pre"]),
    )
    ask_delta = _difference_array(
        _numeric_array(after["best_ask_tick_pre"]),
        _numeric_array(before["best_ask_tick_pre"]),
    )
    bid_up = _scaled_strength_array(np.maximum(bid_delta, 0.0), spread)
    bid_down = _scaled_strength_array(np.maximum(-bid_delta, 0.0), spread)
    ask_up = _scaled_strength_array(np.maximum(ask_delta, 0.0), spread)
    ask_down = _scaled_strength_array(np.maximum(-ask_delta, 0.0), spread)
    repeat = lambda values: np.repeat(np.asarray(values), 2)
    result = pd.DataFrame(
        {
            "shock_ts": repeat(
                to_datetime(before["ts"], errors="raise").to_numpy()
            ),
            "shock_seq": repeat(sequences[:-1]),
            "response_side": np.tile(
                np.asarray(["B", "S"], dtype=object), event_count
            ),
            "own_bbo_aggressive_strength": np.column_stack(
                (bid_up, ask_down)
            ).ravel(),
            "own_bbo_retreat_strength": np.column_stack(
                (bid_down, ask_up)
            ).ravel(),
            "opponent_bbo_away_strength": np.column_stack(
                (ask_up, bid_down)
            ).ravel(),
            "opponent_bbo_toward_strength": np.column_stack(
                (ask_down, bid_up)
            ).ravel(),
        },
        columns=F42_BBO_IMPACT_COLUMNS,
    )
    strengths = result.loc[:, list(F42_BBO_IMPACT_COLUMNS[3:])].to_numpy(
        dtype=np.float64,
        copy=False,
    )
    if not np.isfinite(strengths).all():
        raise ValueError("F42 BBO strengths must be finite")
    if np.any(strengths < 0.0) or np.any(strengths > 1.0):
        raise ValueError("F42 BBO strengths must be inside [0, 1]")
    result.attrs["market_impact_projection"] = "f42_bbo_v1"
    result.attrs["source_side_order_proven"] = True
    return result


def _validate_common_state_per_event(frame: pd.DataFrame) -> None:
    if len(frame) < 2:
        return
    channels = pd.to_numeric(
        frame["channel_no"], errors="raise"
    ).to_numpy(dtype=np.int64, copy=False)
    sequences = pd.to_numeric(
        frame["seq"], errors="raise"
    ).to_numpy(dtype=np.int64, copy=False)
    same_event = (channels[1:] == channels[:-1]) & (
        sequences[1:] == sequences[:-1]
    )
    if not np.any(same_event):
        return
    if np.any(same_event[1:] & same_event[:-1]):
        cardinality = frame.groupby(["channel_no", "seq"], sort=False)[
            list(_COMMON_PRESTATE_COLUMNS)
        ].nunique(dropna=True)
        conflict = cardinality.gt(1)
        if conflict.to_numpy().any():
            group_position, column_position = np.argwhere(
                conflict.to_numpy()
            )[0]
            keys = cardinality.index[int(group_position)]
            column = cardinality.columns[int(column_position)]
            raise ValueError(
                f"event_prestate has conflicting {column} "
                f"for channel/seq={keys}"
            )
        return
    positions = np.flatnonzero(same_event)
    next_positions = positions + 1
    for column in _COMMON_PRESTATE_COLUMNS:
        values = frame[column].to_numpy(copy=False)
        left = values[positions]
        right = values[next_positions]
        if values.dtype.kind in "biu":
            conflicting = left != right
        elif values.dtype.kind == "f":
            conflicting = (left != right) & ~np.isnan(left) & ~np.isnan(right)
        else:
            comparable = ~pd.isna(left) & ~pd.isna(right)
            conflicting = np.zeros(len(left), dtype=bool)
            conflicting[comparable] = left[comparable] != right[comparable]
        if np.any(conflicting):
            position = int(positions[np.flatnonzero(conflicting)[0]])
            keys = (int(channels[position]), int(sequences[position]))
            raise ValueError(
                f"event_prestate has conflicting {column} for channel/seq={keys}"
            )


def _numeric_array(values: pd.Series) -> np.ndarray:
    return pd.to_numeric(values, errors="coerce").to_numpy(
        dtype="float64", na_value=np.nan
    )


def _difference_array(after: np.ndarray, before: np.ndarray) -> np.ndarray:
    valid = np.isfinite(after) & np.isfinite(before)
    return np.where(valid, after - before, 0.0)


def _scaled_strength_array(value: np.ndarray, scale: np.ndarray) -> np.ndarray:
    evidence = np.maximum(np.asarray(value, dtype="float64"), 0.0)
    denominator = np.maximum(np.asarray(scale, dtype="float64"), 1e-12)
    return np.clip(1.0 - np.exp(-evidence / denominator), 0.0, 1.0)


def _prior_rolling_rms(values: np.ndarray, window: int) -> np.ndarray:
    squares = np.square(np.asarray(values, dtype="float64"))
    prefix = np.concatenate(([0.0], np.cumsum(squares)))
    stop = np.arange(len(squares), dtype="int64")
    start = np.maximum(stop - int(window), 0)
    count = stop - start
    mean = np.divide(
        prefix[stop] - prefix[start],
        count,
        out=np.zeros(len(squares), dtype="float64"),
        where=count > 0,
    )
    return np.sqrt(mean)


def _inclusive_rolling_rms(values: np.ndarray, window: int) -> np.ndarray:
    squares = np.square(np.asarray(values, dtype="float64"))
    prefix = np.concatenate(([0.0], np.cumsum(squares)))
    stop = np.arange(1, len(squares) + 1, dtype="int64")
    start = np.maximum(stop - int(window), 0)
    return np.sqrt((prefix[stop] - prefix[start]) / (stop - start))


def _queue_dilution_arrays(frame: pd.DataFrame, *, public_order_behavior=False,
                           queue_definition=QUEUE_RESIDUAL) -> tuple[np.ndarray, np.ndarray]:
    if queue_definition not in (QUEUE_RESIDUAL, QUEUE_HISTORICAL):
        raise ValueError('unknown queue definition')
    side = frame["action_side"].astype(str).to_numpy()
    price = _numeric_array(frame["price_tick"])
    qty = _numeric_array(frame["qty"])
    qty = np.where(np.isfinite(qty) & (qty >= 0.0), qty, 0.0)
    if queue_definition == QUEUE_RESIDUAL:
        initial_column = 'visible_initial_quantity' if public_order_behavior else 'queue_initial_quantity'
        if initial_column in frame:
            qty = np.maximum(qty - _numeric_array(frame[initial_column]), 0.)
        elif frame.attrs.get('replay_options', {}).get('version', '').endswith('v6'):
            raise ValueError('native queue residual requires initial matching evidence')
    bid = _numeric_array(frame["best_bid_tick_pre"])
    ask = _numeric_array(frame["best_ask_tick_pre"])
    best = np.where(side == "B", bid, ask)
    visible = np.where(
        side == "B",
        _numeric_array(frame["bid_depth_topn_pre"]),
        _numeric_array(frame["ask_depth_topn_pre"]),
    )
    visible = np.where(np.isfinite(visible) & (visible >= 0.0), visible, 0.0)
    moves_ahead = ((side == "B") & (price > best)) | (
        (side == "S") & (price < best)
    )
    valid = (
        frame["etype"].astype(str).to_numpy() == "order"
    ) & (
        normalized_text(frame["ord_type"].astype(str)).to_numpy() == "L"
    ) & np.isin(
        side, ("B", "S")
    ) & np.isfinite(
        price
    ) & (
        price > 0.0
    ) & (
        qty > 0.0
    ) & np.isfinite(
        best
    ) & (
        best > 0.0
    ) & moves_ahead
    if queue_definition == QUEUE_RESIDUAL:
        display_column = 'visible_has_add' if public_order_behavior else 'queue_has_add'
        if display_column in frame:
            valid &= frame[display_column].to_numpy(bool)
    strength = np.where(
        valid, np.clip(qty / np.maximum(visible + qty, 1.0), 0.0, 1.0), 0.0
    )
    return np.where(valid, side, ""), strength


def _trade_pressure_arrays(
    before: pd.DataFrame, after: pd.DataFrame
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    signed_direction = _numeric_array(after["last_trade_direction_pre"])
    signed_direction = np.where(np.isfinite(signed_direction), signed_direction, 0.0)
    is_trade = before["etype"].astype(str).to_numpy() == "trade"
    valid = is_trade & np.isin(signed_direction, (-1.0, 1.0))
    qty = _numeric_array(before["qty"])
    qty = np.where(np.isfinite(qty) & (qty >= 0.0), qty, 0.0)
    count = _numeric_array(before["recent_trade_count_pre"])
    count = np.where(np.isfinite(count) & (count >= 0.0), count, 0.0)
    recent_qty = _numeric_array(before["recent_trade_qty_pre"])
    recent_qty = np.where(
        np.isfinite(recent_qty) & (recent_qty >= 0.0), recent_qty, 0.0
    )
    bid_before = _numeric_array(before["bid_depth_topn_pre"])
    ask_before = _numeric_array(before["ask_depth_topn_pre"])
    bid_after = _numeric_array(after["bid_depth_topn_pre"])
    ask_after = _numeric_array(after["ask_depth_topn_pre"])
    bid_best = _numeric_array(before["best_bid_qty_pre"])
    ask_best = _numeric_array(before["best_ask_qty_pre"])
    depth_before = np.where(signed_direction > 0.0, ask_before, bid_before)
    depth_after = np.where(signed_direction > 0.0, ask_after, bid_after)
    best_visible = np.where(signed_direction > 0.0, ask_best, bid_best)
    depth_before = np.where(
        np.isfinite(depth_before) & (depth_before >= 0.0), depth_before, 0.0
    )
    depth_after = np.where(
        np.isfinite(depth_after) & (depth_after >= 0.0), depth_after, 0.0
    )
    best_visible = np.where(
        np.isfinite(best_visible) & (best_visible >= 0.0), best_visible, 0.0
    )
    normal_qty = np.where(
        (count > 0.0) & (recent_qty > 0.0),
        recent_qty / np.maximum(count, 1.0),
        np.maximum(best_visible, 1.0),
    )
    depth_fraction = np.divide(
        depth_before - depth_after,
        depth_before,
        out=np.zeros(len(before), dtype="float64"),
        where=depth_before > 0.0,
    )
    depth_fraction = np.clip(depth_fraction, 0.0, 1.0)
    large_trade = _scaled_strength_array(qty, np.maximum(normal_qty, 1.0))
    strength = np.where(valid, np.maximum(depth_fraction, large_trade), 0.0)
    normal_qty = np.where(valid, normal_qty, 0.0)
    depth_before = np.where(valid, depth_before, 0.0)
    return (
        np.where(valid & (signed_direction > 0.0), strength, 0.0),
        np.where(valid & (signed_direction < 0.0), strength, 0.0),
        normal_qty,
        depth_before,
    )


def _queue_dilution(row: pd.Series, *, public_order_behavior=False,
                    queue_definition=QUEUE_RESIDUAL) -> tuple[str, float]:
    if queue_definition not in (QUEUE_RESIDUAL, QUEUE_HISTORICAL):
        raise ValueError('unknown queue definition')
    if str(row.get("etype")) != "order" or str(row.get("ord_type", "")).upper() != "L":
        return "", 0.0
    side = str(row.get("action_side", ""))
    price = _optional_number(row.get("price_tick"))
    qty = _non_negative_or(row.get("qty"), 0.0)
    if queue_definition == QUEUE_RESIDUAL:
        prefix = 'visible' if public_order_behavior else 'queue'
        qty = max(qty - _non_negative_or(row.get(prefix+'_initial_quantity'), 0.), 0.)
        if not bool(row.get(prefix+'_has_add', True)):
            return '', 0.
    if price is None or price <= 0.0 or qty <= 0.0 or side not in {"B", "S"}:
        return "", 0.0
    best = _optional_number(
        row.get("best_bid_tick_pre") if side == "B" else row.get("best_ask_tick_pre")
    )
    if best is None or best <= 0.0:
        return "", 0.0
    moves_ahead = price > best if side == "B" else price < best
    if not moves_ahead:
        return "", 0.0
    visible = _non_negative_or(
        row.get("bid_depth_topn_pre") if side == "B" else row.get("ask_depth_topn_pre"),
        0.0,
    )
    return side, min(max(qty / max(visible + qty, 1.0), 0.0), 1.0)


def _trade_pressure(
    before: pd.Series, after: pd.Series
) -> tuple[float, float, float, float]:
    if str(before.get("etype")) != "trade":
        return 0.0, 0.0, 0.0, 0.0
    direction = int(_non_negative_or(abs(_number_or(after.get("last_trade_direction_pre"), 0.0)), 0.0))
    signed_direction = int(_number_or(after.get("last_trade_direction_pre"), 0.0))
    if direction != 1 or signed_direction not in {-1, 1}:
        return 0.0, 0.0, 0.0, 0.0
    qty = _non_negative_or(before.get("qty"), 0.0)
    recent_count = _non_negative_or(before.get("recent_trade_count_pre"), 0.0)
    recent_qty = _non_negative_or(before.get("recent_trade_qty_pre"), 0.0)
    consumed_side = "ask" if signed_direction > 0 else "bid"
    depth_before = _non_negative_or(before.get(f"{consumed_side}_depth_topn_pre"), 0.0)
    depth_after = _non_negative_or(after.get(f"{consumed_side}_depth_topn_pre"), 0.0)
    best_visible = _non_negative_or(before.get(f"best_{consumed_side}_qty_pre"), 0.0)
    normal_qty = recent_qty / recent_count if recent_count > 0.0 and recent_qty > 0.0 else max(best_visible, 1.0)
    depth_fraction = (
        min(max((depth_before - depth_after) / depth_before, 0.0), 1.0)
        if depth_before > 0.0
        else 0.0
    )
    large_trade = _scaled_strength(qty, max(normal_qty, 1.0))
    strength = max(depth_fraction, large_trade)
    return (
        strength if signed_direction > 0 else 0.0,
        strength if signed_direction < 0 else 0.0,
        float(normal_qty),
        float(depth_before),
    )


def _imbalance_flip_strengths(before: object, after: object) -> tuple[float, float]:
    old = _optional_number(before)
    new = _optional_number(after)
    if old is None or new is None or not (-1.0 <= old <= 1.0 and -1.0 <= new <= 1.0):
        return 0.0, 0.0
    if old * new >= 0.0:
        return 0.0, 0.0
    strength = min(max(abs(new - old) / 2.0, 0.0), 1.0)
    return (strength, 0.0) if new > 0.0 else (0.0, strength)


def _normalized_price_move(
    before: pd.Series, after: pd.Series, spread_before: float
) -> float:
    old = _optional_number(before.get("microprice_tick_pre"))
    new = _optional_number(after.get("microprice_tick_pre"))
    if old is None or new is None:
        return 0.0
    return abs(new - old) / max(spread_before, 1.0)


def _difference(after: object, before: object) -> float:
    new = _optional_number(after)
    old = _optional_number(before)
    return new - old if new is not None and old is not None else 0.0


def _scaled_strength(value: float, scale: float) -> float:
    evidence = max(float(value), 0.0)
    denominator = max(float(scale), 1e-12)
    return min(max(sat(evidence, c=denominator), 0.0), 1.0)


def _rms(values: Iterable[float]) -> float:
    numeric = [float(value) for value in values]
    return math.sqrt(sum(value * value for value in numeric) / len(numeric)) if numeric else 0.0


def _optional_number(value: object) -> float | None:
    if value is None or pd.isna(value):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _number_or(value: object, default: float) -> float:
    number = _optional_number(value)
    return float(default) if number is None else number


def _non_negative_or(value: object, default: float) -> float:
    number = _optional_number(value)
    return float(default) if number is None or number < 0.0 else number


def _positive_or(value: object, default: float) -> float:
    number = _optional_number(value)
    return float(default) if number is None or number <= 0.0 else number


def _positive_integer(value: object, name: str) -> int:
    number = int(value)
    if number <= 0 or float(number) != float(value):
        raise ValueError(f"{name} must be a positive integer")
    return number


def _empty_impacts(*, short_window: int, normal_window: int) -> pd.DataFrame:
    result = pd.DataFrame(columns=MARKET_IMPACT_COLUMNS)
    result.attrs["market_impact_schema_version"] = MARKET_IMPACT_SCHEMA_VERSION
    result.attrs["source_schema_version"] = "event_prestate_v1"
    result.attrs["volatility_short_events"] = short_window
    result.attrs["volatility_normal_events"] = normal_window
    result.attrs["source_side_order_proven"] = True
    return result
