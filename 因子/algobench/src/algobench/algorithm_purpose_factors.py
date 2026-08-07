"""Thirty-six Open5m algorithm-purpose and liquidity-mechanism factors."""

from __future__ import annotations

from dataclasses import dataclass
import math
from types import MappingProxyType
from typing import Mapping, Sequence

import numpy as np
import pandas as pd

from .formal_aggregation import AggregationContext
from .formal_contexts import ContextMatrixResult, WindowStateResult
from .formal_proxy_bank import MechanismEvidence
from .formal_response_engine import (
    CausalTriggerIndex,
    response_action_profile_values,
)


PURPOSE_FACTOR_IDS = tuple(f"p{value:02d}_{name}" for value, name in (
    (1, "maker_wide_spread"),
    (2, "maker_refresh"),
    (3, "maker_depletion_refill"),
    (4, "maker_against_book"),
    (5, "maker_against_ofi"),
    (6, "maker_balanced_sides"),
    (7, "stale_quote_refresh"),
    (8, "queue_competition"),
    (9, "taker_aggressive"),
    (10, "taker_depth_consuming"),
    (11, "taker_multilevel_sweep"),
    (12, "taker_child_execution"),
    (13, "taker_buy_pressure"),
    (14, "taker_sell_pressure"),
    (15, "trend_execution_buy"),
    (16, "trend_execution_sell"),
    (17, "counterflow_buy_liquidity"),
    (18, "counterflow_sell_liquidity"),
    (19, "flow_amplification"),
    (20, "flow_absorption"),
    (21, "withdraw_spread_widening"),
    (22, "withdraw_volatility_jump"),
    (23, "withdraw_imbalance_flip"),
    (24, "cancel_impact_signed_250ms"),
    (25, "cancel_impact_abs_250ms"),
    (26, "algo_refill_100ms"),
    (27, "algo_refill_500ms"),
    (28, "algo_refill_1000ms"),
    (29, "algo_shock_withdrawal"),
    (30, "algo_herding_follow"),
    (31, "algo_herding_contrarian"),
    (32, "high_algo_illiquid"),
    (33, "low_algo_illiquid"),
    (34, "maker_minus_taker"),
    (35, "refill_minus_withdrawal"),
    (36, "directional_taker_net"),
))


@dataclass(frozen=True)
class PurposeFactorResult:
    values: Mapping[str, float]
    telemetry: Mapping[str, object]

    def __post_init__(self) -> None:
        values = dict(self.values)
        if tuple(values) != PURPOSE_FACTOR_IDS:
            raise ValueError("purpose factor values must follow the frozen 36-id order")
        for factor_id, value in values.items():
            if not math.isnan(float(value)) and not -1.0 <= float(value) <= 1.0:
                raise ValueError(f"purpose factor {factor_id} exceeds [-1, 1]")
        object.__setattr__(self, "values", MappingProxyType(values))
        object.__setattr__(self, "telemetry", MappingProxyType(dict(self.telemetry)))

    def __getitem__(self, factor_id: str) -> float:
        return float(self.values[factor_id])


def build_algorithm_purpose_factors(
    *,
    aggregation_context: AggregationContext,
    mechanisms: MechanismEvidence,
    scorer_scores: Mapping[str, object],
    order_contexts: ContextMatrixResult,
    window_states: WindowStateResult,
    lifecycle: pd.DataFrame,
    event_prestate: pd.DataFrame,
    market_impacts: pd.DataFrame,
    retreat_scores: object | None = None,
    tick_size: float = 1.0,
) -> PurposeFactorResult:
    """Evaluate the frozen p01-p36 definitions on one shared stock-day."""

    order_ids = aggregation_context.order_id
    if not np.array_equal(order_ids, mechanisms.order_ids):
        raise ValueError("mechanism evidence differs from the aggregation order axis")
    if not np.array_equal(order_ids, order_contexts.order_ids):
        raise ValueError("order contexts differ from the aggregation order axis")
    lifecycle_by_order = lifecycle.set_index("order_id", drop=False).reindex(order_ids)
    if lifecycle_by_order["order_id"].isna().any():
        raise ValueError("lifecycle is missing proxy-bank order ids")
    _validate_submit_cutoff(lifecycle_by_order)
    denominator = float(aggregation_context.window_count)
    if denominator == 0.0:
        return PurposeFactorResult(
            values={factor_id: math.nan for factor_id in PURPOSE_FACTOR_IDS},
            telemetry={
                "denominator": 0.0,
                "trigger_index_event_count": 0,
                "cancel_impact_coverage": math.nan,
                "retreat_source": "none",
                "window_truncated_cancel_count": 0,
            },
        )
    base = aggregation_context.count_base_mask
    buy = aggregation_context.buy_side_mask
    sell = aggregation_context.sell_side_mask
    side_sign = np.where(buy, 1.0, np.where(sell, -1.0, 0.0))
    if np.any(base & (side_sign == 0.0)):
        raise ValueError("purpose factors require known B/S direction for every count order")

    score = lambda name: _aligned_score(scorer_scores[name], order_ids)
    cancel = np.maximum.reduce(
        [score(name) for name in (
            "f03_curg_hybrid_c",
            "f04_subhuman_50ms_c",
            "f05_fleet_c",
            "f06_touchfleet_c",
            "f07_pfexit_c",
        )]
    )
    refresh = np.maximum(score("f13_refresh_c"), score("f40_iceberg_c"))
    child = np.maximum.reduce(
        [
            score("f27_childseq_c"),
            score("f32_reprice_c"),
            score("f36_escalate_c"),
            score("c03_volpart_c"),
        ]
    )
    if retreat_scores is None:
        retreat = _fallback_retreat_profile(lifecycle_by_order, cancel, score)
        retreat_source = "shared_response_profile_continuous_fallback"
    else:
        retreat = _aligned_score(retreat_scores, order_ids)
        retreat_source = "shared_response_profile"

    context = lambda context_id: order_contexts.values[
        :, order_contexts.ids.index(context_id)
    ]
    x01 = context("x01_spread_wide")
    x02 = context("x02_queue_crowded")
    x05 = context("x05_book_oppose")
    passive = context("x06_passive_neartouch")
    x07 = context("x07_stale_quote_250ms")
    x09 = context("x09_ofi8_align")
    x10 = context("x10_ofi8_oppose")
    aggressive = context("x15_aggressive")
    x16 = context("x16_depth_consuming")
    x17 = context("x17_multilevel_sweep")
    x21 = context("x21_trend32_align")
    union = mechanisms.union
    family_l = mechanisms.family("L")
    family_r = mechanisms.family("R")

    submit_ts = pd.to_datetime(lifecycle_by_order["submit_ts"], errors="raise")
    action_ts = _retreat_action_timestamps(lifecycle_by_order, submit_ts)
    sides = lifecycle_by_order["side"].astype("string").str.upper()
    trigger_index = CausalTriggerIndex.from_market_impacts(market_impacts)
    liquidity_100 = trigger_index.strongest_before(
        submit_ts, sides, strength="liquidity_shock", max_latency_seconds=0.10
    )
    liquidity_500 = trigger_index.strongest_before(
        submit_ts, sides, strength="liquidity_shock", max_latency_seconds=0.50
    )
    liquidity_1000_submit = trigger_index.strongest_before(
        submit_ts, sides, strength="liquidity_shock", max_latency_seconds=1.00
    )
    liquidity_1000_action = trigger_index.strongest_before(
        action_ts, sides, strength="liquidity_shock", max_latency_seconds=1.00
    )
    spread_widening = trigger_index.strongest_before(
        action_ts,
        sides,
        strength="spread_widening_strength",
        max_latency_seconds=1.00,
    )
    volatility_jump = trigger_index.strongest_before(
        action_ts,
        sides,
        strength="volatility_jump_strength",
        max_latency_seconds=1.00,
    )
    imbalance_flip = trigger_index.strongest_before(
        action_ts,
        sides,
        strength="retreat_imbalance_flip_strength",
        max_latency_seconds=1.00,
    )
    directional_strength, directional_side = trigger_index.strongest_directional_before(
        submit_ts,
        max_latency_seconds=0.25,
    )
    impact, impact_coverage, truncated = _cancel_price_association(
        lifecycle_by_order,
        event_prestate,
        tick_size=float(tick_size),
    )

    contributions: dict[str, np.ndarray] = {}
    contributions["p01_maker_wide_spread"] = union * passive * x01
    contributions["p02_maker_refresh"] = refresh * passive
    contributions["p03_maker_depletion_refill"] = refresh * passive * liquidity_1000_submit
    contributions["p04_maker_against_book"] = union * passive * x05
    contributions["p05_maker_against_ofi"] = union * passive * x10
    contributions["p07_stale_quote_refresh"] = np.maximum.reduce(
        [
            score("f13_refresh_c"),
            score("f33_bbofollow_c"),
            score("f42_bq_own_c"),
            score("f42_bq_opp_c"),
        ]
    ) * x07
    contributions["p08_queue_competition"] = np.maximum(
        score("f16_queueimp_c"), score("f34_queueopt_c")
    ) * x02
    contributions["p09_taker_aggressive"] = union * aggressive
    contributions["p10_taker_depth_consuming"] = union * x16
    contributions["p11_taker_multilevel_sweep"] = union * x17
    contributions["p12_taker_child_execution"] = child * aggressive
    contributions["p13_taker_buy_pressure"] = union * aggressive * x09 * buy
    contributions["p14_taker_sell_pressure"] = union * aggressive * x09 * sell
    contributions["p15_trend_execution_buy"] = child * x21 * buy
    contributions["p16_trend_execution_sell"] = child * x21 * sell
    contributions["p17_counterflow_buy_liquidity"] = union * passive * x10 * buy
    contributions["p18_counterflow_sell_liquidity"] = union * passive * x10 * sell
    contributions["p19_flow_amplification"] = union * aggressive * x09
    contributions["p20_flow_absorption"] = union * passive * x10
    lr = np.maximum(family_l, family_r) * retreat
    contributions["p21_withdraw_spread_widening"] = lr * spread_widening
    contributions["p22_withdraw_volatility_jump"] = lr * volatility_jump
    contributions["p23_withdraw_imbalance_flip"] = lr * imbalance_flip
    contributions["p24_cancel_impact_signed_250ms"] = (
        union * cancel * side_sign * impact
    )
    contributions["p25_cancel_impact_abs_250ms"] = union * cancel * np.abs(impact)
    contributions["p26_algo_refill_100ms"] = union * passive * liquidity_100
    contributions["p27_algo_refill_500ms"] = union * passive * liquidity_500
    contributions["p28_algo_refill_1000ms"] = union * passive * liquidity_1000_submit
    contributions["p29_algo_shock_withdrawal"] = union * retreat * liquidity_1000_action
    contributions["p30_algo_herding_follow"] = (
        union * directional_strength * (side_sign == directional_side)
    )
    contributions["p31_algo_herding_contrarian"] = (
        union * directional_strength * (side_sign == -directional_side)
    )

    maker = np.maximum.reduce(
        [
            contributions["p01_maker_wide_spread"],
            contributions["p02_maker_refresh"],
            contributions["p04_maker_against_book"],
            contributions["p05_maker_against_ofi"],
            contributions["p07_stale_quote_refresh"],
            contributions["p08_queue_competition"],
        ]
    )
    taker = np.maximum.reduce(
        [
            contributions["p09_taker_aggressive"],
            contributions["p10_taker_depth_consuming"],
            contributions["p11_taker_multilevel_sweep"],
            contributions["p12_taker_child_execution"],
        ]
    )
    result: dict[str, float] = {
        factor_id: _mean_all(contributions[factor_id], base, denominator)
        for factor_id in PURPOSE_FACTOR_IDS[:5]
    }
    p01 = contributions["p01_maker_wide_spread"]
    result["p06_maker_balanced_sides"] = float(
        2.0 * min(np.sum(p01[base & buy]), np.sum(p01[base & sell])) / denominator
    )
    for factor_id in PURPOSE_FACTOR_IDS[6:31]:
        result[factor_id] = _mean_all(contributions[factor_id], base, denominator)

    attention = _mean_all(union, base, denominator)
    illiquidity = float(
        (
            window_states["z10_local_count_illiquidity"]
            + window_states["z11_average_spread_wide"]
            + window_states["z12_average_opponent_thin"]
        )
        / 3.0
    )
    result["p32_high_algo_illiquid"] = attention * illiquidity
    result["p33_low_algo_illiquid"] = (1.0 - attention) * illiquidity
    result["p34_maker_minus_taker"] = _mean_all(maker - taker, base, denominator)
    result["p35_refill_minus_withdrawal"] = (
        result["p28_algo_refill_1000ms"] - result["p29_algo_shock_withdrawal"]
    )
    result["p36_directional_taker_net"] = (
        result["p13_taker_buy_pressure"] - result["p14_taker_sell_pressure"]
    )
    ordered = {factor_id: float(result[factor_id]) for factor_id in PURPOSE_FACTOR_IDS}
    return PurposeFactorResult(
        values=ordered,
        telemetry={
            "denominator": denominator,
            "trigger_index_event_count": trigger_index.event_count,
            "trigger_query_pass_count": 8,
            "cancel_impact_coverage": float(
                np.count_nonzero(impact_coverage & base) / denominator
            ),
            "window_truncated_cancel_count": int(np.count_nonzero(truncated & base)),
            "retreat_source": retreat_source,
            "low_attention_semantics": "low_observable_algorithm_evidence",
            "non_algo_label_created": False,
        },
    )


def _fallback_retreat_profile(
    lifecycle: pd.DataFrame,
    cancel: np.ndarray,
    score,
) -> np.ndarray:
    submit_qty = pd.to_numeric(lifecycle.get("submit_qty"), errors="coerce").to_numpy(
        dtype=np.float64
    )
    traded_qty = pd.to_numeric(
        lifecycle.get("traded_qty", pd.Series(np.zeros(len(lifecycle)), index=lifecycle.index)),
        errors="coerce",
    ).fillna(0.0).to_numpy(dtype=np.float64)
    remaining = np.maximum(submit_qty - traded_qty, 0.0)
    first_cancel = pd.to_datetime(
        lifecycle.get("first_cancel_ts", pd.Series(pd.NaT, index=lifecycle.index)),
        errors="coerce",
    ).notna().to_numpy()
    profile = np.zeros(len(lifecycle), dtype=np.float64)
    retreat = response_action_profile_values(
        directed_price_change=0.0,
        cancel_remaining_before=1.0,
        replacement_submit_qty=0.0,
    )[1]
    profile[first_cancel & (remaining > 0.0)] = retreat
    response = np.maximum.reduce(
        [
            score("f43_qdformal_c"),
            score("f44_deplete_c"),
            score("f45_spread_wid_c"),
            score("f46_imbflip_c"),
            score("f47_voljump_c"),
        ]
    )
    return np.maximum.reduce((cancel, profile, response))


def _retreat_action_timestamps(
    lifecycle: pd.DataFrame,
    submit_ts: pd.Series,
) -> pd.Series:
    cancel_ts = pd.to_datetime(
        lifecycle.get("first_cancel_ts", pd.Series(pd.NaT, index=lifecycle.index)),
        errors="coerce",
    )
    return cancel_ts.where(cancel_ts.notna(), submit_ts)


def _cancel_price_association(
    lifecycle: pd.DataFrame,
    event_prestate: pd.DataFrame,
    *,
    tick_size: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    result = np.zeros(len(lifecycle), dtype=np.float64)
    coverage = np.zeros(len(lifecycle), dtype=bool)
    truncated = np.zeros(len(lifecycle), dtype=bool)
    if event_prestate.empty:
        return result, coverage, truncated
    required = {"event_pos", "ts", "microprice_tick_pre", "spread_ticks_pre"}
    missing = sorted(required.difference(event_prestate.columns))
    if missing:
        raise KeyError(f"event prestate is missing cancel-impact columns: {missing}")
    events = (
        event_prestate.sort_values(["event_pos", "seq"], kind="mergesort")
        .drop_duplicates("event_pos", keep="first")
        .reset_index(drop=True)
    )
    times = pd.to_datetime(events["ts"], errors="raise")
    time_ns = times.astype("int64").to_numpy(dtype=np.int64)
    micro = pd.to_numeric(events["microprice_tick_pre"], errors="coerce").to_numpy(
        dtype=np.float64
    )
    spread = pd.to_numeric(events["spread_ticks_pre"], errors="coerce").to_numpy(
        dtype=np.float64
    )
    if not len(times):
        return result, coverage, truncated
    cutoff = times.iloc[0].normalize() + pd.Timedelta(hours=9, minutes=35)
    cancel_ts = pd.to_datetime(
        lifecycle.get("first_cancel_ts", pd.Series(pd.NaT, index=lifecycle.index)),
        errors="coerce",
    )
    observed = cancel_ts.notna().to_numpy()
    cancel_ns = cancel_ts.astype("int64").to_numpy(dtype=np.int64)
    endpoint_ns = np.zeros_like(cancel_ns)
    endpoint_ns[observed] = cancel_ns[observed] + 250_000_000
    cutoff_ns = int(cutoff.value)
    truncated[:] = observed & (endpoint_ns >= cutoff_ns)
    eligible_positions = np.flatnonzero(observed & ~truncated)
    if not len(eligible_positions):
        return result, coverage, truncated
    starts = np.searchsorted(
        time_ns, cancel_ns[eligible_positions], side="left"
    )
    stops = (
        np.searchsorted(
            time_ns, endpoint_ns[eligible_positions], side="right"
        )
        - 1
    )
    within = (starts < len(time_ns)) & (stops >= starts)
    candidate_positions = eligible_positions[within]
    starts = starts[within]
    stops = stops[within]
    finite = (
        np.isfinite(micro[starts])
        & np.isfinite(micro[stops])
        & np.isfinite(spread[starts])
    )
    candidate_positions = candidate_positions[finite]
    starts = starts[finite]
    stops = stops[finite]
    for position, start, stop in zip(
        candidate_positions, starts, stops, strict=True
    ):
        scale = max(float(spread[start]), float(tick_size))
        result[position] = math.tanh(
            (float(micro[stop]) - float(micro[start])) / scale
        )
    coverage[candidate_positions] = True
    return result, coverage, truncated


def _mean_all(values: np.ndarray, mask: np.ndarray, denominator: float) -> float:
    array = np.asarray(values, dtype=np.float64)
    if not np.isfinite(array).all():
        raise ValueError("purpose contributions must be finite")
    if np.any((array < -1.0) | (array > 1.0)):
        raise ValueError("purpose contributions exceed [-1, 1]")
    return float(np.sum(array[mask], dtype=np.float64) / denominator)


def _aligned_score(raw: object, order_ids: np.ndarray) -> np.ndarray:
    if isinstance(raw, pd.Series):
        values = pd.to_numeric(raw.reindex(order_ids), errors="coerce").to_numpy(
            dtype=np.float64, copy=True
        )
    else:
        values = np.asarray(raw, dtype=np.float64)
    if values.shape != order_ids.shape:
        raise ValueError("purpose scorer vector must match the order axis")
    observed = np.isfinite(values)
    if np.any(observed & ((values < 0.0) | (values > 1.0))):
        raise ValueError("purpose scorer values must be inside [0, 1]")
    return np.where(observed, values, 0.0)


def _validate_submit_cutoff(lifecycle: pd.DataFrame) -> None:
    timestamps = pd.to_datetime(lifecycle["submit_ts"], errors="raise")
    day = timestamps.dt.normalize()
    if day.nunique() != 1:
        raise ValueError("purpose lifecycle must contain one stock-day")
    cutoff = day.iloc[0] + pd.Timedelta(hours=9, minutes=35)
    if bool((timestamps >= cutoff).any()):
        raise ValueError("purpose inputs must be strictly before 09:35:00")
