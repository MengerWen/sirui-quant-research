"""Causal side-oriented market-impact stream derived from ``event_prestate_v1``."""

from __future__ import annotations

import math
from typing import Iterable

import pandas as pd

from .formal_primitives import sat


MARKET_IMPACT_SCHEMA_VERSION = "market_impact_v1"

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

    ordered = event_prestate.sort_values(
        ["event_pos", "seq", "event_leg", "action_order_id"], kind="mergesort"
    ).copy()
    if ordered.duplicated(["channel_no", "seq", "event_leg", "action_order_id"]).any():
        raise ValueError("event_prestate contains duplicate action legs")
    _validate_common_state_per_event(ordered)

    unique = ordered.drop_duplicates(["channel_no", "seq"], keep="first").reset_index(
        drop=True
    )
    trigger_ids = {
        (int(channel), int(seq)): tuple(
            dict.fromkeys(int(value) for value in group["action_order_id"].tolist())
        )
        for (channel, seq), group in ordered.groupby(["channel_no", "seq"], sort=False)
    }
    rows: list[dict[str, object]] = []
    normalized_moves: list[float] = []

    for position in range(max(len(unique) - 1, 0)):
        before = unique.iloc[position]
        after = unique.iloc[position + 1]
        if int(after["seq"]) <= int(before["seq"]):
            raise ValueError("market impacts require strictly increasing event seq")

        spread_before = _positive_or(before.get("spread_ticks_pre"), 1.0)
        bid_delta = _difference(after.get("best_bid_tick_pre"), before.get("best_bid_tick_pre"))
        ask_delta = _difference(after.get("best_ask_tick_pre"), before.get("best_ask_tick_pre"))
        spread_delta = _difference(after.get("spread_ticks_pre"), before.get("spread_ticks_pre"))

        bid_up = _scaled_strength(max(bid_delta, 0.0), spread_before)
        bid_down = _scaled_strength(max(-bid_delta, 0.0), spread_before)
        ask_up = _scaled_strength(max(ask_delta, 0.0), spread_before)
        ask_down = _scaled_strength(max(-ask_delta, 0.0), spread_before)
        narrowing = _scaled_strength(max(-spread_delta, 0.0), spread_before)
        widening = _scaled_strength(max(spread_delta, 0.0), spread_before)

        buy_flip, sell_flip = _imbalance_flip_strengths(
            before.get("book_imbalance_pre"), after.get("book_imbalance_pre")
        )
        queue_side, queue_strength = _queue_dilution(before)
        buy_pressure, sell_pressure, normal_trade_qty, visible_trade_depth = (
            _trade_pressure(before, after)
        )

        move = _normalized_price_move(before, after, spread_before)
        prior_short = _rms(normalized_moves[-short_window:])
        normal_volatility = _rms(normalized_moves[-normal_window:])
        short_volatility = _rms([*normalized_moves[-(short_window - 1) :], move])
        volatility_excess = max(short_volatility - normal_volatility, 0.0)
        volatility_scale = max(normal_volatility, 1.0 / float(normal_window))
        volatility_jump = _scaled_strength(volatility_excess, volatility_scale)
        normalized_moves.append(move)

        identity = {
            "schema_version": MARKET_IMPACT_SCHEMA_VERSION,
            "date": str(before["date"]),
            "code": str(before["code"]).zfill(6),
            "channel_no": int(before["channel_no"]),
            "shock_seq": int(before["seq"]),
            "shock_ts": pd.Timestamp(before["ts"]),
            "shock_event_pos": int(before["event_pos"]),
            "shock_etype": str(before["etype"]),
            "trigger_order_ids": trigger_ids[
                (int(before["channel_no"]), int(before["seq"]))
            ],
            "spread_narrowing_strength": narrowing,
            "spread_widening_strength": widening,
            "volatility_jump_strength": volatility_jump,
            "normal_trade_qty": normal_trade_qty,
            "visible_trade_depth": visible_trade_depth,
            "short_volatility": short_volatility,
            "normal_volatility": normal_volatility,
        }
        rows.append(
            {
                **identity,
                "response_side": "B",
                "own_bbo_aggressive_strength": bid_up,
                "own_bbo_retreat_strength": bid_down,
                "opponent_bbo_toward_strength": ask_down,
                "opponent_bbo_away_strength": ask_up,
                "queue_dilution_strength": queue_strength if queue_side == "B" else 0.0,
                "aggressive_trade_pressure_strength": buy_pressure,
                "retreat_trade_pressure_strength": sell_pressure,
                "aggressive_imbalance_flip_strength": buy_flip,
                "retreat_imbalance_flip_strength": sell_flip,
            }
        )
        rows.append(
            {
                **identity,
                "response_side": "S",
                "own_bbo_aggressive_strength": ask_down,
                "own_bbo_retreat_strength": ask_up,
                "opponent_bbo_toward_strength": bid_up,
                "opponent_bbo_away_strength": bid_down,
                "queue_dilution_strength": queue_strength if queue_side == "S" else 0.0,
                "aggressive_trade_pressure_strength": sell_pressure,
                "retreat_trade_pressure_strength": buy_pressure,
                "aggressive_imbalance_flip_strength": sell_flip,
                "retreat_imbalance_flip_strength": buy_flip,
            }
        )

    result = pd.DataFrame(rows, columns=MARKET_IMPACT_COLUMNS)
    if result.empty:
        return _empty_impacts(short_window=short_window, normal_window=normal_window)
    if result.duplicated(["channel_no", "shock_seq", "response_side"]).any():
        raise ValueError("market-impact identity rows must be unique")
    strengths = result.loc[:, list(MARKET_IMPACT_STRENGTH_COLUMNS)].apply(
        pd.to_numeric, errors="raise"
    )
    if not strengths.map(math.isfinite).all().all():
        raise ValueError("market-impact strengths must be finite")
    if not strengths.ge(0.0).all().all() or not strengths.le(1.0).all().all():
        raise ValueError("market-impact strengths must be inside [0, 1]")
    result.loc[:, list(MARKET_IMPACT_STRENGTH_COLUMNS)] = strengths.astype("float64")
    result.attrs["market_impact_schema_version"] = MARKET_IMPACT_SCHEMA_VERSION
    result.attrs["source_schema_version"] = str(
        event_prestate.attrs.get("event_prestate_schema_version", "event_prestate_v1")
    )
    result.attrs["volatility_short_events"] = short_window
    result.attrs["volatility_normal_events"] = normal_window
    return result


def _validate_common_state_per_event(frame: pd.DataFrame) -> None:
    for keys, group in frame.groupby(["channel_no", "seq"], sort=False):
        for column in _COMMON_PRESTATE_COLUMNS:
            values = group[column].dropna().astype(str).unique().tolist()
            if len(values) > 1:
                raise ValueError(
                    f"event_prestate has conflicting {column} for channel/seq={keys}"
                )


def _queue_dilution(row: pd.Series) -> tuple[str, float]:
    if str(row.get("etype")) != "order" or str(row.get("ord_type", "")).upper() != "L":
        return "", 0.0
    side = str(row.get("action_side", ""))
    price = _optional_number(row.get("price_tick"))
    qty = _non_negative_or(row.get("qty"), 0.0)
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
    return result
