"""Thirty-six Open5m algorithm-purpose and liquidity-mechanism factors."""

from __future__ import annotations

from .formal_text import normalized_text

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
    response_retreat_profile_array,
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

PURPOSE_FACTOR_IDS_V2 = tuple(name for name in PURPOSE_FACTOR_IDS if name[:3] not in {"p05", "p19", "p20"})
PURPOSE_DIRECTIONAL_IDS_V2 = tuple(f"{name}__side_{side}" for name in PURPOSE_FACTOR_IDS_V2 for side in ("buy", "sell"))


@dataclass(frozen=True)
class PurposeFactorResult:
    values: Mapping[str, float]
    telemetry: Mapping[str, object]

    def __post_init__(self) -> None:
        values = dict(self.values)
        if tuple(values) not in (PURPOSE_FACTOR_IDS, PURPOSE_DIRECTIONAL_IDS_V2):
            raise ValueError("purpose factor values must follow a registered purpose schema")
        for factor_id, value in values.items():
            if not math.isnan(float(value)) and not -1.0 <= float(value) <= 1.0:
                raise ValueError(f"purpose factor {factor_id} exceeds [-1, 1]")
        object.__setattr__(self, "values", MappingProxyType(values))
        object.__setattr__(self, "telemetry", MappingProxyType(dict(self.telemetry)))

    def __getitem__(self, factor_id: str) -> float:
        return float(self.values[factor_id])


@dataclass(frozen=True)
class SharedRetreatProfile:
    """Order-aligned retreat values derived from one shared local-best edge set."""

    scores: pd.Series
    action_timestamps: pd.Series
    matched_edge_count: int


def build_shared_retreat_profile(
    lifecycle: pd.DataFrame,
    matched_edges: pd.DataFrame,
    *,
    c_price: float,
    c_quantity_reduction: float,
) -> SharedRetreatProfile:
    """Project the frozen local-best repost edge through the shared response profile.

    The expensive pair stream has already selected at most one local-best edge per
    cancel anchor.  This function only performs an order-level reduction and never
    scans or reconstructs candidate pairs.
    """

    if "order_id" not in lifecycle:
        raise KeyError("lifecycle is missing order_id for retreat projection")
    order_ids = pd.to_numeric(lifecycle["order_id"], errors="raise").astype("int64")
    if order_ids.duplicated().any():
        raise ValueError("lifecycle order_id must be unique for retreat projection")
    index = pd.Index(order_ids.to_numpy(), name="order_id")
    scores = pd.Series(np.zeros(len(index), dtype=np.float64), index=index)
    cancel_ts = pd.to_datetime(
        lifecycle.get("first_cancel_ts", pd.Series(pd.NaT, index=lifecycle.index)),
        errors="coerce",
    )
    submit_ts = pd.to_datetime(
        lifecycle.get("submit_ts", pd.Series(pd.NaT, index=lifecycle.index)),
        errors="coerce",
    )
    default_action = cancel_ts.where(cancel_ts.notna(), submit_ts)
    action_timestamps = pd.Series(default_action.to_numpy(), index=index)
    if matched_edges.empty:
        return SharedRetreatProfile(scores, action_timestamps, 0)

    required = {
        "cancel_order_id",
        "cancel_seq",
        "cancel_ts",
        "replacement_order_id",
        "replacement_submit_seq",
        "replacement_submit_ts",
        "directed_price_change_ticks",
        "cancel_remaining_before",
        "replacement_submit_qty",
    }
    missing = sorted(required.difference(matched_edges.columns))
    if missing:
        raise KeyError(f"local-best retreat edges are missing columns: {missing}")
    edge_order_ids = pd.to_numeric(
        matched_edges["cancel_order_id"], errors="raise"
    ).to_numpy(dtype=np.int64)
    unknown = ~pd.Index(edge_order_ids).isin(index)
    if np.any(unknown):
        raise ValueError(
            f"retreat edge references unknown order_id={edge_order_ids[unknown][0]}"
        )
    cancel_sequences = pd.to_numeric(
        matched_edges["cancel_seq"], errors="raise"
    ).to_numpy(dtype=np.int64)
    replacement_sequences = pd.to_numeric(
        matched_edges["replacement_submit_seq"], errors="raise"
    ).to_numpy(dtype=np.int64)
    cancel_timestamps = pd.to_datetime(
        matched_edges["cancel_ts"], errors="raise"
    )
    replacement_timestamps = pd.to_datetime(
        matched_edges["replacement_submit_ts"], errors="raise"
    )
    replace_first = replacement_sequences < cancel_sequences
    action = cancel_timestamps.where(~replace_first, replacement_timestamps)
    if action.isna().any():
        raise ValueError("retreat edge action timestamp may not be missing")
    reduced = pd.DataFrame(
        {
            "order_id": edge_order_ids,
            "score": response_retreat_profile_array(
                directed_price_change=pd.to_numeric(
                    matched_edges["directed_price_change_ticks"], errors="coerce"
                ).to_numpy(dtype=np.float64),
                cancel_remaining_before=pd.to_numeric(
                    matched_edges["cancel_remaining_before"], errors="coerce"
                ).to_numpy(dtype=np.float64),
                replacement_submit_qty=pd.to_numeric(
                    matched_edges["replacement_submit_qty"], errors="coerce"
                ).to_numpy(dtype=np.float64),
                c_price=float(c_price),
                c_quantity_reduction=float(c_quantity_reduction),
            ),
            "action_ts": action.to_numpy(),
            "replacement_seq": replacement_sequences,
            "replacement_order_id": pd.to_numeric(
                matched_edges["replacement_order_id"], errors="raise"
            ).to_numpy(dtype=np.int64),
        }
    )
    best = (
        reduced.sort_values(
            [
                "order_id",
                "score",
                "action_ts",
                "replacement_seq",
                "replacement_order_id",
            ],
            ascending=[True, False, True, True, True],
            kind="mergesort",
        )
        .drop_duplicates("order_id", keep="first")
        .set_index("order_id")
    )
    scores.loc[best.index] = best["score"].to_numpy(dtype=np.float64)
    action_timestamps.loc[best.index] = best["action_ts"].to_numpy()
    return SharedRetreatProfile(
        scores=scores,
        action_timestamps=action_timestamps,
        matched_edge_count=int(len(matched_edges)),
    )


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
    retreat_action_timestamps: object | None = None,
    retreat_matched_edge_count: int | None = None,
    tick_size: float = 1.0,
    raw_bank: bool = False,
    recovery: object | None = None,
    theta_p03: float | None = None,
    scorer_observable: Mapping[str, object] | None = None,
    compute_illiquidity: bool = True,
    input_options=None,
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
        from .formal_purpose_version_comparison import empty_purpose_version_evidence
        retreat_source = (
            "shared_local_best_response_action_profile"
            if retreat_scores is not None
            else "none"
        )
        return PurposeFactorResult(
            values={factor_id: math.nan for factor_id in (PURPOSE_DIRECTIONAL_IDS_V2 if raw_bank else PURPOSE_FACTOR_IDS)},
            telemetry={
                "denominator": 0.0,
                "trigger_index_event_count": 0,
                "cancel_impact_coverage": math.nan,
                "retreat_source": retreat_source,
                "retreat_matched_edge_count": int(
                    retreat_matched_edge_count or 0
                ),
                "window_truncated_cancel_count": 0,
                **({"version_comparison": empty_purpose_version_evidence()} if raw_bank else {}),
            },
        )
    base = aggregation_context.count_base_mask
    buy = aggregation_context.buy_side_mask
    sell = aggregation_context.sell_side_mask
    side_sign = np.where(buy, 1.0, np.where(sell, -1.0, 0.0))
    if np.any(base & (side_sign == 0.0)):
        raise ValueError("purpose factors require known B/S direction for every count order")

    from .formal_scoring_workspace import ScorerMatrix
    if isinstance(scorer_scores, ScorerMatrix):
        if not np.array_equal(scorer_scores.order_ids, order_ids):
            raise ValueError('scoring matrix order axis differs from purpose context')
        score = scorer_scores.__getitem__
    else:
        score = lambda name: _aligned_score(scorer_scores[name], order_ids)
    cancel = np.maximum.reduce(
        [score(name) for name in (
            "f03_curg_hybrid_c",
            "f04_fastcancel_1s_c",
            "f05_fleet_c",
            "f06_touchfleet_c",
            "f07_pfexit_c",
        )]
    )
    refresh = np.maximum(score("f13_refresh_c"), score("f40_iceberg_c"))
    child_members = ("f27_childseq_c", "f36_escalate_c") if (
        input_options is not None and input_options.union_a
    ) else ("f27_childseq_c", "f32_reprice_c", "f36_escalate_c")
    child = np.maximum.reduce([score(name) for name in child_members])
    if retreat_scores is None:
        retreat = cancel.copy()
        retreat_source = "cancel_component_only"
        shared_action_ts = None
    else:
        shared_retreat = _aligned_score(retreat_scores, order_ids)
        retreat = np.maximum(cancel, shared_retreat)
        retreat_source = "shared_local_best_response_action_profile"
        shared_action_ts = _aligned_timestamps(
            retreat_action_timestamps,
            order_ids,
        )

    context = lambda context_id: order_contexts.values[
        :, order_contexts.ids.index(context_id)
    ]
    x01 = context("x01_spread_wide")
    x02 = context("x02_queue_crowded")
    x05 = np.maximum(-context("x04_signed_book_imbalance"), 0.0) if raw_bank else context("x05_book_oppose")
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
    action_ts = _retreat_action_timestamps(
        lifecycle_by_order,
        submit_ts,
        shared_action_ts=shared_action_ts,
        use_shared=(shared_retreat > cancel) if retreat_scores is not None else None,
    )
    sides = normalized_text(lifecycle_by_order["side"].astype("string"))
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
    contributions["p02_maker_refresh"] = maker_refresh_contribution(refresh, passive)
    if not raw_bank:
        contributions["p03_maker_depletion_refill"] = refresh * passive * liquidity_1000_submit
    contributions["p04_maker_against_book"] = union * passive * x05
    if not raw_bank:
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
        score("f16_queueimp_same_c" if raw_bank else "f16_queueimp_c"), score("f34_queueopt_c")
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
    if not raw_bank:
        contributions["p19_flow_amplification"] = union * aggressive * x09
    if not raw_bank:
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

    if raw_bank:
        if recovery is None or theta_p03 is None or not math.isfinite(theta_p03) or theta_p03 <= 0:
            raise ValueError("raw purpose factors require shared recovery and frozen theta_p03")
        recovery_positions = pd.Index(recovery.order_ids).get_indexer(order_ids)
        present = recovery_positions >= 0
        recovery_valid = np.zeros(len(order_ids), dtype=bool)
        refill = np.zeros(len(order_ids))
        positions = np.flatnonzero(present)
        r = recovery_positions[present]
        recovery_valid[positions] = recovery.observed[r]
        positive = recovery.observed[r] & (recovery.depletion[r] > 0)
        chosen, rc = positions[positive], r[positive]
        refill[chosen] = recovery.shock_strength[rc] * (-np.expm1(-recovery.depletion[rc] / theta_p03)) * np.clip(recovery.added_depth[rc] / recovery.depletion[rc], 0.0, 1.0)
        contributions["p03_maker_depletion_refill"] = refresh * passive * refill
        passive_valid = order_contexts.coverage[:, order_contexts.ids.index("x06_passive_neartouch")]
        aggressive_valid = order_contexts.coverage[:, order_contexts.ids.index("x15_aggressive")]
        def score_known(name):
            valid = np.isfinite(_raw_aligned(scorer_scores[name], order_ids))
            if scorer_observable is not None:
                mask = _raw_aligned(scorer_observable[name], order_ids)
                valid &= np.isfinite(mask) & (mask != 0)
            return valid
        refresh_valid = score_known("f13_refresh_c") | score_known("f40_iceberg_c")
        cancel_valid = np.any(np.column_stack([score_known(name) for name in ("f03_curg_hybrid_c", "f04_fastcancel_1s_c", "f05_fleet_c", "f06_touchfleet_c", "f07_pfexit_c")]), axis=1)
        retreat_valid = cancel_valid if retreat_scores is None else cancel_valid | np.isfinite(_raw_aligned(retreat_scores, order_ids))
        # The shared event feed establishes shock visibility; absent evidence is not a zero shock.
        shock_feed_known = not event_prestate.empty and not market_impacts.empty
        if not market_impacts.empty:
            strength_columns = [name for name in ("liquidity_shock_strength", "spread_widening_strength", "volatility_jump_strength", "retreat_imbalance_flip_strength") if name in market_impacts]
            shock_feed_known &= bool(strength_columns) and np.isfinite(market_impacts[strength_columns].to_numpy(dtype=float)).all()
        withdrawal_valid = mechanisms.observable & retreat_valid & action_ts.notna().to_numpy() & shock_feed_known
        result = _reduce_purposes_v2(aggregation_context, mechanisms, contributions, passive, aggressive,
            passive_valid, aggressive_valid, recovery_valid & refresh_valid & passive_valid,
            withdrawal_valid, window_states, {"trigger_index_event_count": trigger_index.event_count,
            "retreat_source": retreat_source, "retreat_matched_edge_count": int(retreat_matched_edge_count or 0)},
            compute_illiquidity=compute_illiquidity, matrix_reduction=isinstance(scorer_scores, ScorerMatrix))
        from .formal_purpose_version_comparison import build_purpose_version_evidence
        reference = {"p34_maker_minus_taker": _historical_maker_taker_contrast(contributions,
            contributions["p17_counterflow_buy_liquidity"] + contributions["p18_counterflow_sell_liquidity"]),
            "p03_maker_depletion_refill": refresh * passive * liquidity_1000_submit}
        evidence = build_purpose_version_evidence(aggregation_context, reference, contributions, result,
            recovery, recovery_positions, recovery_valid & refresh_valid & passive_valid)
        return PurposeFactorResult(result.values, {**result.telemetry, "version_comparison": evidence})

    maker_taker = _historical_maker_taker_contrast(contributions, contributions["p05_maker_against_ofi"])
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
    result["p34_maker_minus_taker"] = _mean_all(maker_taker, base, denominator)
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
            "retreat_matched_edge_count": int(retreat_matched_edge_count or 0),
            "low_attention_semantics": "low_observable_algorithm_evidence",
            "non_algo_label_created": False,
        },
    )


def maker_refresh_contribution(refresh, passive_neartouch):
    """The F99 order contribution before the all-orders directional reduction."""
    return refresh * passive_neartouch


def _historical_maker_taker_contrast(contributions, opposing_passive_flow):
    """Historical contrasts on supplied common-input contribution arrays."""
    maker = np.maximum.reduce(
        [
            contributions["p01_maker_wide_spread"],
            contributions["p02_maker_refresh"],
            contributions["p04_maker_against_book"],
            opposing_passive_flow,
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
    return maker - taker


def _raw_aligned(raw, order_ids):
    return raw.reindex(order_ids).to_numpy(dtype=float) if isinstance(raw, pd.Series) else np.asarray(raw, dtype=float)


def _reduce_purposes_v2(aggregation, mechanisms, contributions, passive, aggressive,
        passive_valid, aggressive_valid, refill_valid, withdrawal_valid, states, telemetry, *,
        compute_illiquidity=True, matrix_reduction=False):
    """Reduce directional activities and contrasts against the same all-order axis."""
    base, denominator = aggregation.count_base_mask, float(aggregation.window_count)
    sides = {"buy": base & aggregation.buy_side_mask, "sell": base & aggregation.sell_side_mask}
    result = {}
    names = tuple(name for name in PURPOSE_FACTOR_IDS_V2 if name in contributions)
    if matrix_reduction:
        from .formal_aggregation import reduce_count_directional_matrix
        projection = reduce_count_directional_matrix(aggregation,
            np.column_stack([contributions[name] for name in names]), minimum=-1., maximum=1.,
            preserve_column_sum_order=True)
        for position, name in enumerate(names):
            for side in sides:
                result[f'{name}__side_{side}'] = float(getattr(projection, side)[position])
    else:
        for name in names:
            for side, mask in sides.items():
                result[f"{name}__side_{side}"] = _mean_all(contributions[name], mask, denominator)
    p01 = contributions["p01_maker_wide_spread"]
    balance = min(float(p01[sides["buy"]].sum()), float(p01[sides["sell"]].sum())) / denominator
    illiquidity = math.nan
    if compute_illiquidity:
        ill_positions = [next(i for i, name in enumerate(states.ids) if name.startswith(token)) for token in ("z10_", "z11_", "z12_")]
        illiquidity = float(np.mean(states.values[ill_positions])) if np.all(states.coverage[ill_positions]) else math.nan
    joint_maker = base & mechanisms.observable & passive_valid & aggressive_valid
    joint_recovery = base & refill_valid & withdrawal_valid
    joint_share = float(joint_recovery.sum() / denominator)
    pressures = [float(contributions[name][base].sum()) for name in ("p13_taker_buy_pressure", "p14_taker_sell_pressure")]
    def contrast(left, right):
        return (left-right)/(left+right) if left+right > 0 else 0.0
    activities = []
    for index, (side, mask) in enumerate(sides.items()):
        result[f"p06_maker_balanced_sides__side_{side}"] = balance
        attention = float(mechanisms.union[mask].sum() / denominator) if compute_illiquidity else math.nan
        result[f"p32_high_algo_illiquid__side_{side}"] = attention * illiquidity
        result[f"p33_low_algo_illiquid__side_{side}"] = float(np.sum(1.0-mechanisms.union[mask]) / denominator) * illiquidity if compute_illiquidity else math.nan
        joint = mask & joint_maker
        result[f"p34_maker_minus_taker__side_{side}"] = contrast(float(np.sum(mechanisms.union[joint]*passive[joint])), float(np.sum(mechanisms.union[joint]*aggressive[joint])))
        joint = mask & joint_recovery
        result[f"p35_refill_minus_withdrawal__side_{side}"] = contrast(float(contributions["p03_maker_depletion_refill"][joint].sum()), float(contributions["p29_algo_shock_withdrawal"][joint].sum())) if joint_share >= .8 else math.nan
        result[f"p36_directional_taker_net__side_{side}"] = pressures[index] / sum(pressures) if sum(pressures) > 0 else 0.0
        activities.append(dict(side=side,
            p34_activity=float(np.sum(mechanisms.union[mask & joint_maker]*passive[mask & joint_maker])) + float(np.sum(mechanisms.union[mask & joint_maker]*aggressive[mask & joint_maker])),
            p35_activity=float(contributions["p03_maker_depletion_refill"][joint].sum()) + float(contributions["p29_algo_shock_withdrawal"][joint].sum()),
            p36_activity=sum(pressures),
            p34_observed_orders=int(np.count_nonzero(mask & joint_maker)),
            p35_observed_orders=int(np.count_nonzero(joint)), side_orders=int(mask.sum())))
    return PurposeFactorResult({name: result[name] for name in PURPOSE_DIRECTIONAL_IDS_V2},
        {**telemetry, "schema_version": "open5m-purpose-directional-v2", "denominator": denominator,
         "p35_joint_coverage": joint_share, "p35_minimum_coverage": .8, "activities": activities,
         "low_attention_semantics": "low_observable_algorithm_evidence"})


def _retreat_action_timestamps(
    lifecycle: pd.DataFrame,
    submit_ts: pd.Series,
    *,
    shared_action_ts: pd.Series | None = None,
    use_shared: np.ndarray | None = None,
) -> pd.Series:
    cancel_ts = pd.to_datetime(
        lifecycle.get("first_cancel_ts", pd.Series(pd.NaT, index=lifecycle.index)),
        errors="coerce",
    )
    result = cancel_ts.where(cancel_ts.notna(), submit_ts)
    if shared_action_ts is not None and use_shared is not None:
        valid = np.asarray(use_shared, dtype=bool) & shared_action_ts.notna().to_numpy()
        result = result.copy()
        result.iloc[np.flatnonzero(valid)] = shared_action_ts.iloc[
            np.flatnonzero(valid)
        ].to_numpy()
    return result


def _cancel_price_association(
    lifecycle: pd.DataFrame,
    event_prestate: pd.DataFrame,
    *,
    tick_size: float,
    _endpoint_quote_rows: pd.DataFrame | None = None,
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
    columns = ("event_pos", "seq", "ts", "microprice_tick_pre", "spread_ticks_pre",
        "event_leg", "action_order_id")
    source = pd.DataFrame(event_prestate, copy=False)
    events = (
        source.loc[:, [name for name in columns if name in source]].sort_values(["event_pos", "seq"], kind="mergesort")
        .drop_duplicates("event_pos", keep="first")
        .reset_index(drop=True)
    )
    times = pd.to_datetime(events["ts"], errors="raise")
    time_ns = times.to_numpy(dtype="datetime64[ns]").astype(np.int64)
    micro = pd.to_numeric(events["microprice_tick_pre"], errors="coerce").to_numpy(
        dtype=np.float64
    )
    if _endpoint_quote_rows is None:
        from .replay_options import temporal_quote_frame
        _endpoint_quote_rows = temporal_quote_frame(event_prestate,
            columns=("event_pos", "microprice_tick_pre"))
    endpoint_micro = micro
    if _endpoint_quote_rows is not None:
        endpoint_rows = (_endpoint_quote_rows.drop_duplicates('event_pos').set_index('event_pos')
            .loc[events.event_pos])
        endpoint_micro = pd.to_numeric(endpoint_rows['microprice_tick_pre'], errors='coerce').to_numpy(
            dtype=np.float64, na_value=np.nan)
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
    cancel_ns = cancel_ts.to_numpy(dtype="datetime64[ns]").astype(np.int64)
    endpoint_ns = np.zeros_like(cancel_ns)
    endpoint_ns[observed] = cancel_ns[observed] + 250_000_000
    cutoff_ns = int(cutoff.value)
    truncated[:] = observed & (endpoint_ns >= cutoff_ns)
    eligible_positions = np.flatnonzero(observed & ~truncated)
    if not len(eligible_positions):
        return result, coverage, truncated
    exact = None
    if {
        "order_id",
        "first_cancel_seq",
    }.issubset(lifecycle.columns) and {
        "event_leg",
        "action_order_id",
        "seq",
    }.issubset(events.columns):
        cancel_events = events.loc[events["event_leg"].astype("string").eq("cancel")]
        exact = (
            pd.to_numeric(lifecycle["order_id"], errors="raise").to_numpy(dtype=np.int64),
            pd.to_numeric(lifecycle["first_cancel_seq"], errors="coerce").to_numpy(dtype=np.float64),
            cancel_events.index.to_numpy(dtype=np.int64),
            cancel_events["action_order_id"].to_numpy(dtype=np.int64),
            cancel_events["seq"].to_numpy(dtype=np.int64),
        )
    from .formal_array_native import current_array_native_execution, load_array_library
    settings = current_array_native_execution()
    native_safe = exact is None or np.all(~np.isfinite(exact[1]) | ((exact[1] >= -2.**63) & (exact[1] < 2.**63)))
    function = (load_array_library(settings.build_manifest).cancel_price
        if (settings.enabled and settings.cancel_price and len(lifecycle) >= settings.cancel_price_minimum_rows
            and tick_size > 0 and native_safe)
        else _cancel_price_arrays)
    result, coverage = function(time_ns, micro, endpoint_micro, spread, eligible_positions,
        cancel_ns, endpoint_ns, tick_size, exact)
    return result, coverage, truncated


def _cancel_price_arrays(time_ns, micro, endpoint_micro, spread, eligible_positions,
        cancel_ns, endpoint_ns, tick_size, exact=None):
    result = np.zeros(len(cancel_ns), dtype=np.float64)
    coverage = np.zeros(len(cancel_ns), dtype=bool)
    starts = np.searchsorted(time_ns, cancel_ns[eligible_positions], side="left")
    if exact is not None:
        lifecycle_ids, first_sequences, positions, order_ids, sequences = exact
        exact_offsets = {(int(order), int(seq)): int(pos)
            for pos, order, seq in zip(positions, order_ids, sequences, strict=True)}
        for output_position, lifecycle_position in enumerate(eligible_positions):
            sequence = first_sequences[lifecycle_position]
            starts[output_position] = (exact_offsets.get(
                (lifecycle_ids[lifecycle_position], int(sequence)), -1)
                if math.isfinite(sequence) else -1)
    raw_stops = (
        np.searchsorted(
            time_ns, endpoint_ns[eligible_positions], side="right"
        )
        - 1
    )
    previous_valid_micro = np.maximum.accumulate(
        np.where(np.isfinite(endpoint_micro), np.arange(len(time_ns), dtype=np.int64), -1)
    )
    stops = np.full_like(raw_stops, -1)
    valid_raw_stops = raw_stops >= 0
    stops[valid_raw_stops] = previous_valid_micro[raw_stops[valid_raw_stops]]
    within = (starts >= 0) & (starts < len(time_ns)) & (stops >= starts)
    candidate_positions = eligible_positions[within]
    starts = starts[within]
    stops = stops[within]
    finite = (
        np.isfinite(micro[starts])
        & np.isfinite(endpoint_micro[stops])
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
            (float(endpoint_micro[stop]) - float(micro[start])) / scale
        )
    coverage[candidate_positions] = True
    return result, coverage


def _aligned_timestamps(raw: object | None, order_ids: np.ndarray) -> pd.Series:
    if raw is None:
        raise ValueError("shared retreat scores require action timestamps")
    if isinstance(raw, pd.Series):
        aligned = raw.reindex(order_ids)
    else:
        values = pd.to_datetime(raw, errors="coerce")
        if np.asarray(values).shape != order_ids.shape:
            raise ValueError("retreat action timestamps must match the order axis")
        aligned = pd.Series(values, index=order_ids)
    return pd.to_datetime(aligned, errors="coerce")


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
