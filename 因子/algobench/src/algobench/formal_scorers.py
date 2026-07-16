"""First-batch PLAN order scorers over shared formal artifacts only."""

from __future__ import annotations

import math
from typing import Callable

import pandas as pd

from .formal_engine import (
    ScoreParameters,
    ScorerRegistration,
    ScorerRegistry,
    SharedArtifacts,
)
from .formal_primitives import (
    bbo_proximity,
    marketability,
    sat,
    stretched_exponential_kernel,
    time_kernels,
    wall_time_distance,
)


FORMAL_SCORER_LOGICS = (
    "cancel_presence",
    "cancel_fraction",
    "cancel_urgency",
    "subhuman_latency_cancel",
    "fleeting_unfilled",
    "near_touch_fleeting",
    "partial_fill_exit",
    "marketable_fill",
    "instant_fill_fraction",
    "depth_consuming",
    "multi_level_sweep",
    "ctrl_one_shot_taker",
    "ctrl_random_cancel",
)


def score_cancel_presence(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> pd.Series:
    del params
    return _row_scores(
        artifacts,
        "cancel_presence",
        lambda row: _indicator_positive(row.cancelled_qty),
    )


def score_cancel_fraction(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> pd.Series:
    del params
    return _row_scores(
        artifacts,
        "cancel_fraction",
        lambda row: _fraction(row.cancel_ratio),
    )


def score_cancel_urgency(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> pd.Series:
    def score(row: object) -> float:
        cancel_fraction = _fraction(row.cancel_ratio)
        if math.isnan(cancel_fraction):
            return math.nan
        if cancel_fraction == 0.0:
            return 0.0
        kernel = _hybrid_kernel(
            row.submit_ts,
            row.first_cancel_ts,
            row.submit_seq,
            row.first_cancel_seq,
            params,
        )
        return cancel_fraction * kernel

    return _row_scores(artifacts, "cancel_urgency", score)


def score_subhuman_latency_cancel(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> pd.Series:
    def score(row: object) -> float:
        cancel_fraction = _fraction(row.cancel_ratio)
        if math.isnan(cancel_fraction):
            return math.nan
        if cancel_fraction == 0.0:
            return 0.0
        distance = wall_time_distance(row.submit_ts, row.first_cancel_ts)
        kernel = stretched_exponential_kernel(
            distance,
            theta=params.theta_wall_seconds,
            p=params.p,
        )
        return cancel_fraction * kernel

    return _row_scores(artifacts, "subhuman_latency_cancel", score)


def score_fleeting_unfilled(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> pd.Series:
    return _row_scores(
        artifacts,
        "fleeting_unfilled",
        lambda row: _fleeting_score(row, params),
    )


def score_near_touch_fleeting(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> pd.Series:
    def score(row: object) -> float:
        prestate = _prestate_for_order(artifacts, int(row.order_id))
        if prestate is None:
            return math.nan
        distance = _same_side_bbo_distance(row, prestate)
        if math.isnan(distance):
            return math.nan
        fleeting = _fleeting_score(row, params)
        if math.isnan(fleeting):
            return math.nan
        return fleeting * bbo_proximity(distance, theta_bbo=params.theta_bbo_ticks)

    return _row_scores(artifacts, "near_touch_fleeting", score)


def score_partial_fill_exit(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> pd.Series:
    def score(row: object) -> float:
        execution_fraction = _fraction(row.fill_ratio)
        cancel_fraction = _fraction(row.cancel_ratio)
        if math.isnan(execution_fraction) or math.isnan(cancel_fraction):
            return math.nan
        if not 0.0 < execution_fraction < 1.0 or cancel_fraction == 0.0:
            return 0.0
        cancel = _first_cancel_after_last_fill(row)
        if cancel is None:
            return 0.0
        kernel = _hybrid_kernel(
            row.last_trade_ts,
            cancel.get("ts"),
            row.last_trade_seq,
            cancel.get("seq"),
            params,
        )
        return cancel_fraction * kernel

    return _row_scores(artifacts, "partial_fill_exit", score)


def score_marketable_fill(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> pd.Series:
    def score(row: object) -> float:
        marketable = _marketability_for_order(artifacts, row, params)
        speed = _execution_speed(row, params)
        if math.isnan(marketable) or math.isnan(speed):
            return math.nan
        return marketable * min(1.0, speed)

    return _row_scores(artifacts, "marketable_fill", score)


def score_instant_fill_fraction(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> pd.Series:
    return _row_scores(
        artifacts,
        "instant_fill_fraction",
        lambda row: _execution_speed(row, params),
    )


def score_depth_consuming(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> pd.Series:
    def score(row: object) -> float:
        marketable = _marketability_for_order(artifacts, row, params)
        speed = _execution_speed(row, params)
        prestate = _prestate_for_order(artifacts, int(row.order_id))
        if math.isnan(marketable) or math.isnan(speed) or prestate is None:
            return math.nan
        depth = _optional_positive(prestate.get("opponent_depth_topn_pre"))
        submitted = _optional_positive(row.submit_qty)
        if depth is None or submitted is None:
            return math.nan
        fast_fill_qty = submitted * speed
        return marketable * sat(fast_fill_qty / (depth + 1e-12), c=params.c_depth)

    return _row_scores(artifacts, "depth_consuming", score)


def score_multi_level_sweep(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> pd.Series:
    def score(row: object) -> float:
        marketable = _marketability_for_order(artifacts, row, params)
        speed = _execution_speed(row, params)
        if math.isnan(marketable) or math.isnan(speed):
            return math.nan
        trades = _event_dicts(row.trade_events)
        levels = {
            int(event["price_tick"])
            for event in trades
            if _optional_positive(event.get("price_tick")) is not None
        }
        level_evidence = sat(max(len(levels) - 1, 0), c=params.c_levels)
        return marketable * min(1.0, speed) * level_evidence

    return _row_scores(artifacts, "multi_level_sweep", score)


def score_ctrl_one_shot_taker(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> pd.Series:
    side_counts = artifacts.lifecycle["side"].astype(str).value_counts().to_dict()

    def score(row: object) -> float:
        marketable = _marketability_for_order(artifacts, row, params)
        speed = _execution_speed(row, params)
        execution_fraction = _fraction(row.fill_ratio)
        cancel_fraction = _fraction(row.cancel_ratio)
        if any(
            math.isnan(value)
            for value in (marketable, speed, execution_fraction, cancel_fraction)
        ):
            return math.nan
        one_submission = int(side_counts.get(str(row.side), 0)) == 1
        completed_without_cancel = execution_fraction == 1.0 and cancel_fraction == 0.0
        return marketable * min(1.0, speed) if one_submission and completed_without_cancel else 0.0

    return _row_scores(artifacts, "ctrl_one_shot_taker", score)


def score_ctrl_random_cancel(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> pd.Series:
    """Simplified v1: C_i if no later same-side submit exists before 10:30."""

    del params
    lifecycle = artifacts.lifecycle

    def score(row: object) -> float:
        cancel_fraction = _fraction(row.cancel_ratio)
        if math.isnan(cancel_fraction):
            return math.nan
        if cancel_fraction == 0.0:
            return 0.0
        if pd.isna(row.last_cancel_seq):
            return math.nan
        later_same_side = lifecycle["side"].astype(str).eq(str(row.side)) & pd.to_numeric(
            lifecycle["submit_seq"], errors="coerce"
        ).gt(int(row.last_cancel_seq))
        return 0.0 if bool(later_same_side.any()) else cancel_fraction

    return _row_scores(artifacts, "ctrl_random_cancel", score)


def build_formal_scorer_registry() -> ScorerRegistry:
    """Return the first-batch immutable scorer/H_k registry."""

    registrations = (
        ScorerRegistration("cancel_presence", score_cancel_presence, clocks=("clock_na",)),
        ScorerRegistration("cancel_fraction", score_cancel_fraction, clocks=("clock_na",)),
        ScorerRegistration("cancel_urgency", score_cancel_urgency, clocks=("clock_hybrid",)),
        ScorerRegistration(
            "subhuman_latency_cancel",
            score_subhuman_latency_cancel,
            clocks=("clock_wall",),
            scales=("scale_50ms",),
        ),
        ScorerRegistration("fleeting_unfilled", score_fleeting_unfilled),
        ScorerRegistration("near_touch_fleeting", score_near_touch_fleeting),
        ScorerRegistration("partial_fill_exit", score_partial_fill_exit),
        ScorerRegistration("marketable_fill", score_marketable_fill),
        ScorerRegistration("instant_fill_fraction", score_instant_fill_fraction),
        ScorerRegistration("depth_consuming", score_depth_consuming),
        ScorerRegistration("multi_level_sweep", score_multi_level_sweep),
        ScorerRegistration("ctrl_one_shot_taker", score_ctrl_one_shot_taker),
        ScorerRegistration(
            "ctrl_random_cancel",
            score_ctrl_random_cancel,
            clocks=("clock_na",),
            sequences=("seq_cancel_first",),
            matchings=("match_na",),
        ),
    )
    return ScorerRegistry(registrations)


def _row_scores(
    artifacts: SharedArtifacts,
    name: str,
    scorer: Callable[[object], float],
) -> pd.Series:
    values = {
        int(row.order_id): float(scorer(row))
        for row in artifacts.lifecycle.itertuples(index=False)
    }
    return pd.Series(values, dtype="float64", name=name).rename_axis("order_id")


def _fleeting_score(row: object, params: ScoreParameters) -> float:
    cancel_fraction = _fraction(row.cancel_ratio)
    execution_fraction = _fraction(row.fill_ratio)
    if math.isnan(cancel_fraction) or math.isnan(execution_fraction):
        return math.nan
    if cancel_fraction == 0.0:
        return 0.0
    kernel = _hybrid_kernel(
        row.submit_ts,
        row.first_cancel_ts,
        row.submit_seq,
        row.first_cancel_seq,
        params,
    )
    unfilled_fraction = 1.0 - execution_fraction
    return kernel * cancel_fraction * unfilled_fraction


def _hybrid_kernel(
    start_ts: object,
    end_ts: object,
    start_seq: object,
    end_seq: object,
    params: ScoreParameters,
) -> float:
    if pd.isna(start_ts) or pd.isna(end_ts) or pd.isna(start_seq) or pd.isna(end_seq):
        return math.nan
    return time_kernels(
        start_ts,
        end_ts,
        int(start_seq),
        int(end_seq),
        theta_wall_seconds=params.theta_wall_seconds,
        theta_events=params.theta_events,
        p=params.p,
    ).hybrid


def _execution_speed(row: object, params: ScoreParameters) -> float:
    submitted = _optional_positive(row.submit_qty)
    if submitted is None:
        return math.nan
    weighted = 0.0
    traded = 0.0
    for event in _event_dicts(row.trade_events):
        qty = _optional_non_negative(event.get("qty"))
        if qty is None:
            return math.nan
        kernel = _hybrid_kernel(
            row.submit_ts,
            event.get("ts"),
            row.submit_seq,
            event.get("seq"),
            params,
        )
        if math.isnan(kernel):
            return math.nan
        traded += qty
        weighted += qty * kernel
    if traded > submitted:
        return math.nan
    return weighted / submitted


def _marketability_for_order(
    artifacts: SharedArtifacts,
    row: object,
    params: ScoreParameters,
) -> float:
    prestate = _prestate_for_order(artifacts, int(row.order_id))
    if prestate is None:
        return math.nan
    side = str(row.side)
    opponent = (
        prestate.get("best_ask_tick_pre")
        if side == "B"
        else prestate.get("best_bid_tick_pre")
        if side == "S"
        else None
    )
    same_best = (
        prestate.get("best_bid_tick_pre")
        if side == "B"
        else prestate.get("best_ask_tick_pre")
        if side == "S"
        else None
    )
    try:
        return marketability(
            side,
            str(row.ord_type),
            row.submit_price_tick,
            opponent_best_tick_pre=opponent,
            theta_ticks=params.theta_marketability_ticks,
            effective_price_tick_pre=same_best,
        )
    except ValueError:
        return math.nan


def _same_side_bbo_distance(row: object, prestate: pd.Series) -> float:
    side = str(row.side)
    same_best = (
        prestate.get("best_bid_tick_pre")
        if side == "B"
        else prestate.get("best_ask_tick_pre")
        if side == "S"
        else None
    )
    best = _optional_positive(same_best)
    kind = str(row.ord_type).upper()
    if best is None or kind not in {"L", "U"}:
        return math.nan
    effective = best if kind == "U" else _optional_positive(row.submit_price_tick)
    if effective is None:
        return math.nan
    return abs(effective - best)


def _first_cancel_after_last_fill(row: object) -> dict[str, object] | None:
    if pd.isna(row.last_trade_seq):
        return None
    last_trade_seq = int(row.last_trade_seq)
    candidates = [
        event
        for event in _event_dicts(row.cancel_events)
        if _optional_non_negative(event.get("seq")) is not None
        and int(event["seq"]) > last_trade_seq
    ]
    return min(candidates, key=lambda event: int(event["seq"])) if candidates else None


def _prestate_for_order(
    artifacts: SharedArtifacts, order_id: int
) -> pd.Series | None:
    if order_id not in artifacts.order_prestate.index:
        return None
    value = artifacts.order_prestate.loc[order_id]
    if isinstance(value, pd.DataFrame):
        raise ValueError(f"duplicate order prestate rows for order_id={order_id}")
    return value


def _event_dicts(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    return [event for event in value if isinstance(event, dict)]


def _indicator_positive(value: object) -> float:
    number = _optional_non_negative(value)
    return math.nan if number is None else float(number > 0)


def _fraction(value: object) -> float:
    number = _optional_non_negative(value)
    if number is None or number > 1.0:
        return math.nan
    return number


def _optional_positive(value: object) -> float | None:
    number = _optional_non_negative(value)
    return number if number is not None and number > 0 else None


def _optional_non_negative(value: object) -> float | None:
    if value is None or pd.isna(value):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number < 0:
        return None
    return number
