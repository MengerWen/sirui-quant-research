"""First-batch PLAN order scorers over shared formal artifacts only."""

from __future__ import annotations

from .formal_text import normalized_text

import math
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, replace
from statistics import NormalDist
import time
from types import MappingProxyType
from typing import Callable, Mapping

import pandas as pd
from .formal_datetime import to_datetime
import numpy as np

try:  # Optional locally; installed in the formal server runtime.
    from numba import njit
except ImportError:  # pragma: no cover - no-Numba developer environments.
    njit = None

from .formal_chains import (
    AggressiveClusterArtifact,
    ChainArtifact,
    _group_edges_by_chain,
    build_aggressive_clusters,
    build_order_chains,
)
from .formal_artifact_graph import Artifact
from .formal_engine import (
    HistoricalBaselineBlocked,
    ScoreParameters,
    ScorerRegistration,
    ScorerRegistry,
    ScorerOutput,
    SharedArtifacts,
)
from .formal_evaluation_specs import FactorWindowSpec, default_factor_window_spec
from .historical_baselines import (
    lifetime_cdf_from_histogram,
    response_consistency_bucket,
    response_latency_cdf_from_histogram,
    resolve_frozen_hist_baseline,
)
from .formal_aggregation import EvidenceAssignment, assign_evidence_scores
from .formal_pairing import (
    PAIR_CANDIDATE_BASE_COLUMNS,
    PAIR_CANDIDATE_DERIVED_COLUMNS,
    PairCandidateStore,
    filter_candidate_sequence,
    iter_scored_pair_frames,
    match_candidate_edges,
    reduce_local_best,
    score_candidate_components,
    resolve_pair_quantity_contract,
)
from .formal_primitives import (
    bbo_proximity,
    exponential_array_exact,
    marketability,
    positive_exponential_decay_array,
    sat,
    stretched_exponential_kernel,
    time_kernels,
    wall_time_distance,
)
from .formal_price_units import (
    raw_gap_to_ticks,
    raw_gaps_to_ticks,
    resolve_quote_tick_metadata,
)
from .formal_scoring_workspace import (
    chain_cache_key,
    cluster_cache_key,
    current_scoring_workspace,
    matching_cache_key,
    pair_score_key,
    transform_cache_identity,
)
from .formal_pair_reducers import (
    _BoundedGroupView,
    BOUNDED_GROUP_COLUMNS,
    BurstReductionSpec,
    GroupReductionSpec,
    PairReductionResult,
    PairScoreSignature,
    pair_transform_identity,
)
from .formal_response_engine import (
    _response_time_kernel_hybrid_batch,
    _response_time_kernel_hybrid_exact_array,
    RESPONSE_EVALUATOR_IMPACT,
    PairStockContext,
    ResponseActionProfileSignature,
    ResponseBatchEvaluator,
    ResponseComputeGroup,
    ResponseKernelSignature,
    ResponseOutputSpec,
    ResponseQueryResult,
    ResponseReductionPlan,
    ResponseRuleSpec,
    ScoredPairArrays,
    ResponseStockContext,
    response_query_cache_key,
    response_reduction_semantics,
)
from .formal_response_templates import (
    RESPONSE_ACCELERATION_AVAILABLE,
    RESPONSE_REGISTRY_HASH,
    RESPONSE_TEMPLATE_BY_LOGIC,
    THETA_PRICE_TICKS,
    THETA_MARKETABILITY_TICKS,
    build_response_action_table,
    build_response_event_table,
    score_response_factor_bank,
)


@dataclass(frozen=True)
class MarketImpactIndex:
    """Causal side/sequence index over one immutable market-impact table."""

    frame: pd.DataFrame
    by_side: Mapping[str, tuple[np.ndarray, np.ndarray, np.ndarray]]

    def between(
        self,
        side: str,
        *,
        lower_exclusive: int,
        upper_exclusive: int,
    ) -> pd.DataFrame:
        indexed = self.by_side.get(str(side))
        if indexed is None or upper_exclusive <= lower_exclusive:
            return self.frame.iloc[0:0]
        sequences, _, positions = indexed
        left = int(np.searchsorted(sequences, lower_exclusive, side="right"))
        right = int(np.searchsorted(sequences, upper_exclusive, side="left"))
        if left >= right:
            return self.frame.iloc[0:0]
        # Restore source order so exact-tie behaviour matches the legacy mask.
        return self.frame.iloc[np.sort(positions[left:right])]

    def before_action(
        self,
        side: str,
        *,
        action_seq: int,
        action_ts_ns: int,
        lookback_seconds: float,
        evidence_start_ts_ns: int,
    ) -> pd.DataFrame:
        indexed = self.by_side.get(str(side))
        if indexed is None:
            return self.frame.iloc[0:0]
        lookback_ns = round(float(lookback_seconds) * 1_000_000_000)
        if lookback_ns <= 0:
            raise ValueError("lookback_seconds must be positive")
        sequences, timestamps_ns, positions = indexed
        lower_ts_ns = max(
            int(action_ts_ns) - lookback_ns,
            int(evidence_start_ts_ns),
        )
        selected = (
            (sequences < int(action_seq))
            & (timestamps_ns >= lower_ts_ns)
            & (timestamps_ns <= int(action_ts_ns))
        )
        return self.frame.iloc[np.sort(positions[selected])]

    def retained_bytes(self) -> int:
        return int(
            sum(
                values.nbytes
                for indexed in self.by_side.values()
                for values in indexed
            )
        )


def build_market_impact_index(frame: pd.DataFrame) -> MarketImpactIndex | None:
    if frame.empty or not {
        "response_side",
        "shock_seq",
        "shock_ts",
    }.issubset(frame.columns):
        return None
    sequences = pd.to_numeric(frame["shock_seq"], errors="coerce").to_numpy(
        dtype=np.float64
    )
    sides = frame["response_side"].astype(str).to_numpy(dtype=object)
    positions = np.arange(len(frame), dtype=np.int64)
    timestamps_ns = to_datetime(
        frame["shock_ts"], errors="coerce"
    ).to_numpy(dtype="datetime64[ns]").view(np.int64)
    by_side: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}
    for side in sorted(set(map(str, sides))):
        selected = positions[(sides == side) & np.isfinite(sequences)]
        order = np.argsort(sequences[selected], kind="stable")
        ordered_positions = selected[order]
        ordered_sequences = sequences[ordered_positions]
        ordered_timestamps = timestamps_ns[ordered_positions]
        ordered_sequences.setflags(write=False)
        ordered_timestamps.setflags(write=False)
        ordered_positions.setflags(write=False)
        by_side[side] = (
            ordered_sequences,
            ordered_timestamps,
            ordered_positions,
        )
    return MarketImpactIndex(frame=frame, by_side=by_side)


FORMAL_SCORER_LOGICS = (
    "cancel_fraction",
    "cancel_urgency",
    "subhuman_latency_cancel",
    "fleeting_unfilled",
    "near_touch_fleeting",
    "partial_fill_exit",
    "cancel_burst_membership",
    "conditional_lifetime_surprise",
    "soft_repost",
    "urgent_repost",
    "residual_size_repost",
    "same_level_refresh",
    "price_saving_repost",
    "aggressive_repost",
    "queue_improving_repost",
    "queue_priority_component",
    "response_template",
    "split_reallocation",
    "merge_reallocation",
    "cancel_to_marketable",
    "fill_then_reallocate",
    "cancel_repost_burst",
    "queue_optimizing_run",
    "queue_dilution_response",
    "marketable_fill",
    "instant_fill_fraction",
    "depth_consuming",
    "multi_level_sweep",
    "aggressive_burst",
    "child_execution_sequence",
    "liquidity_switching_cycle",
    "soft_run_membership",
    "long_run_saturation",
    "high_confidence_run",
    "repricing_run",
    "bbo_following_run",
    "cost_saving_run",
    "aggressive_escalation_run",
    "execution_completing_run",
    "iceberg_like_replenishment",
    "state_adaptive_run",
    "reactive_nonperiodic_run",
    "best_quote_response",
    "depletion_or_large_trade_response",
    "spread_regime_response",
    "imbalance_flip_response",
    "volatility_jump_response",
    "active_revision_cycle",
    "cost_improving_completed_cycle",
)


def score_cancel_fraction(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> pd.Series:
    del params
    values, valid = _fraction_values(
        artifacts.lifecycle["cancel_ratio"]
    )
    scores = np.full(len(values), np.nan, dtype=np.float64)
    scores[valid] = values[valid]
    return _lifecycle_score_series(
        artifacts,
        "cancel_fraction",
        scores,
    )


def _incremental_cancel_scores(artifacts, params, *, kind, label):
    from .formal_cancel_primitives import build_cancel_primitives, score_cancel_primitives
    workspace = current_scoring_workspace()
    key = (id(artifacts), artifacts.date, artifacts.code)
    primitives = (build_cancel_primitives(artifacts.lifecycle) if workspace is None else
                  workspace.get_or_compute("cancel_event_primitives", key, lambda: build_cancel_primitives(artifacts.lifecycle)))
    values = score_cancel_primitives(primitives, theta_wall=params.theta_wall_seconds,
                                     theta_events=params.theta_events, p=params.p, kind=kind)
    return _lifecycle_score_series(artifacts, label, values)


def score_cancel_urgency(artifacts: SharedArtifacts, params: ScoreParameters) -> pd.Series:
    if params.contract_version == 1:
        return _v1_score_cancel_urgency(artifacts, params)
    return _incremental_cancel_scores(artifacts, params, kind="urgency", label="cancel_urgency")


def score_subhuman_latency_cancel(artifacts: SharedArtifacts, params: ScoreParameters) -> pd.Series:
    if params.contract_version == 1:
        return _v1_score_subhuman_latency_cancel(artifacts, params)
    return _incremental_cancel_scores(artifacts, params, kind="fast", label="subhuman_latency_cancel")


def score_fleeting_unfilled(artifacts: SharedArtifacts, params: ScoreParameters) -> pd.Series:
    if params.contract_version == 1:
        return _v1_score_fleeting_unfilled(artifacts, params)
    return _incremental_cancel_scores(artifacts, params, kind="fleeting", label="fleeting_unfilled")


def score_near_touch_fleeting(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> pd.Series:
    if params.contract_version == 1:
        return _v1_score_near_touch_fleeting(artifacts, params)
    lifecycle = artifacts.lifecycle
    sides = lifecycle["side"].astype(str).to_numpy()
    kinds = normalized_text(lifecycle["ord_type"].astype(str)).to_numpy()
    submit_prices = pd.to_numeric(
        lifecycle["submit_price_tick"],
        errors="coerce",
    ).to_numpy(dtype=np.float64, copy=False)
    bids = _mapping_values_for_lifecycle(
        artifacts,
        _order_prestate_numeric_by_order(
            artifacts,
            "best_bid_tick_pre",
        ),
    )
    asks = _mapping_values_for_lifecycle(
        artifacts,
        _order_prestate_numeric_by_order(
            artifacts,
            "best_ask_tick_pre",
        ),
    )
    best = np.where(sides == "B", bids, asks)
    effective = np.where(kinds == "U", best, submit_prices)
    valid_distance = (
        np.isin(sides, ("B", "S"))
        & np.isin(kinds, ("L", "U"))
        & np.isfinite(best)
        & (best > 0.0)
        & np.isfinite(effective)
        & (effective > 0.0)
    )
    scores = np.full(len(lifecycle), np.nan, dtype=np.float64)
    distances = np.full(len(lifecycle), np.nan, dtype=np.float64)
    distances[valid_distance] = raw_gaps_to_ticks(
        np.abs(effective[valid_distance] - best[valid_distance]),
        _raw_units_per_tick(artifacts),
    )
    fleeting = score_fleeting_unfilled(artifacts, params).to_numpy(dtype=float)
    marketable = _mapping_values_for_lifecycle(artifacts, _marketability_by_order(artifacts, params))
    if artifacts.input_options.public_order_behavior:
        from .formal_factor_input import display_marketability
        marketable = display_marketability(lifecycle, artifacts.order_prestate,
            params.theta_marketability_ticks, _raw_units_per_tick(artifacts), options=artifacts.input_options)
    joint = valid_distance & np.isfinite(fleeting) & np.isfinite(marketable)
    scores[joint] = fleeting[joint] * (1-marketable[joint]) * np.exp(-distances[joint]/params.theta_bbo_ticks)
    market_orders = np.isin(kinds, ("M", "V")) & np.isin(sides, ("B", "S")) & np.isfinite(fleeting)
    scores[market_orders] = 0.
    return _lifecycle_score_series(
        artifacts,
        "near_touch_fleeting",
        scores,
    )


def score_partial_fill_exit(artifacts: SharedArtifacts, params: ScoreParameters) -> pd.Series:
    if params.contract_version == 1:
        return _v1_score_partial_fill_exit(artifacts, params)
    return _incremental_cancel_scores(artifacts, params, kind="post_fill", label="partial_fill_exit")


def score_cancel_burst_membership(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    """PLAN factor 8: positive conditional cancel-intensity excess only."""

    baseline = _historical_baseline_table(
        artifacts, "cancel_intensity", params.calibration
    )
    frozen = _is_frozen_baseline(baseline)
    required = {"cancel_intensity_mean", "cancel_intensity_std"}
    if not frozen:
        required.update({"order_id", "cancel_seq"})
    missing = sorted(required - set(baseline.columns))
    if missing:
        raise HistoricalBaselineBlocked(
            f"cancel_intensity baseline missing columns: {missing}"
        )
    if not frozen and baseline.duplicated(["order_id", "cancel_seq"]).any():
        raise ValueError("cancel_intensity baseline keys must be unique")
    baseline_by_event = (
        {
            (int(row.order_id), int(row.cancel_seq)): row
            for row in baseline.itertuples(index=False)
        }
        if not frozen
        else {}
    )

    cancel = artifacts.event_prestate.loc[
        artifacts.event_prestate["event_leg"].eq("cancel")
        & artifacts.event_prestate["action_side"].isin(["B", "S"])
    ].copy()
    cancel["intraday_bucket"] = cancel["ts"].map(_intraday_minute_bucket)
    cancel["cancel_intensity_current"] = (
        cancel.groupby(["intraday_bucket", "action_side"], sort=False)["seq"].transform("size")
        / 60.0
    )
    intensity_by_event = {
        (int(row.action_order_id), int(row.seq)): float(row.cancel_intensity_current)
        for row in cancel.itertuples(index=False)
    }
    bucket_end_by_event = {
        (int(row.action_order_id), int(row.seq)): _intraday_minute_end(row.ts)
        for row in cancel.itertuples(index=False)
    }
    prestate_by_event = {
        (int(row.action_order_id), int(row.seq)): row
        for row in cancel.itertuples(index=False)
    }

    scores: dict[int, float] = {}
    anchors: dict[int, object] = {}
    for row in _lifecycle_rows(artifacts):
        order_id = int(row.order_id)
        events = _event_dicts(row.cancel_events)
        anchors[order_id] = row.submit_ts
        if not events:
            scores[order_id] = 0.0
            continue
        best = -math.inf
        best_anchor = pd.NaT
        for event in events:
            seq = _optional_non_negative(event.get("seq"))
            if seq is None:
                continue
            key = (order_id, int(seq))
            event_prestate = prestate_by_event.get(key)
            reference = (
                resolve_frozen_hist_baseline(
                    baseline,
                    event_prestate._asdict(),
                    intraday_bucket=int(event_prestate.intraday_bucket),
                    side=str(event_prestate.action_side),
                )
                if frozen and event_prestate is not None
                else baseline_by_event.get(key)
            )
            local = intensity_by_event.get(key)
            if reference is None or local is None:
                continue
            mean = _optional_non_negative(reference.cancel_intensity_mean)
            std = _optional_non_negative(reference.cancel_intensity_std)
            if mean is None or std is None:
                continue
            excess = max((local - mean) / (std + 1e-12), 0.0)
            value = sat(excess, c=params.c_z)
            if value > best:
                best = value
                best_anchor = bucket_end_by_event[key]
        scores[order_id] = best if best > -math.inf else math.nan
        if best > -math.inf:
            anchors[order_id] = best_anchor
    return ScorerOutput(
        scores=pd.Series(
            scores, name="cancel_burst_membership", dtype="float64"
        ).rename_axis("order_id"),
        horizon_anchors=pd.Series(
            anchors, name="cancel_bucket_end_ts"
        ).rename_axis("order_id"),
    )


def score_conditional_lifetime_surprise(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> pd.Series:
    """PLAN factor 9: conditional short-tail z, gated below the median."""

    baseline = _historical_baseline_table(artifacts, "lifetime", params.calibration)
    frozen = _is_frozen_baseline(baseline)
    required = {"lifetime_median_seconds", "lifetime_hist_counts_json"}
    if not frozen:
        required.add("order_id")
    missing = sorted(required - set(baseline.columns))
    if missing:
        raise HistoricalBaselineBlocked(f"lifetime baseline missing columns: {missing}")
    if not frozen and baseline["order_id"].duplicated().any():
        raise ValueError("lifetime baseline order_id keys must be unique")
    baseline_by_order = (
        {int(row.order_id): row for row in baseline.itertuples(index=False)}
        if not frozen
        else {}
    )

    def score(row: object) -> float:
        cancel_fraction = _fraction(row.cancel_ratio)
        if math.isnan(cancel_fraction):
            return math.nan
        if cancel_fraction == 0.0:
            return 0.0
        prestate = _prestate_for_order(artifacts, int(row.order_id))
        reference = (
            resolve_frozen_hist_baseline(
                baseline,
                prestate,
                intraday_bucket=_intraday_minute_bucket(row.submit_ts),
                side=str(prestate.get("action_side")),
            )
            if frozen and prestate is not None
            else baseline_by_order.get(int(row.order_id))
        )
        if reference is None or pd.isna(row.first_cancel_ts):
            return math.nan
        median = _optional_non_negative(reference.lifetime_median_seconds)
        if median is None:
            return math.nan
        lifetime = wall_time_distance(row.submit_ts, row.first_cancel_ts)
        if not math.isfinite(lifetime):
            return math.nan
        if lifetime >= median:
            return 0.0
        percentile = lifetime_cdf_from_histogram(
            lifetime, reference.lifetime_hist_counts_json
        )
        z_short = -NormalDist().inv_cdf(percentile)
        if z_short <= 0.0:
            return 0.0
        return cancel_fraction * sat(z_short, c=params.c_z)

    return _row_scores(artifacts, "conditional_lifetime_surprise", score)


def score_soft_repost(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    edges = _collect_local_best_pair_edges(
        artifacts, params, include_price=True
    )
    return _matched_pair_output(artifacts, "soft_repost", edges, params)


def score_urgent_repost(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    edges = _collect_local_best_pair_edges(
        artifacts,
        params,
        include_price=True,
        transform=build_pair_stream_transform(
            artifacts, params, base_logic="urgent_repost"
        ),
        transform_logic="urgent_repost",
    )
    return _matched_pair_output(artifacts, "urgent_repost", edges, params)


def score_residual_size_repost(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    edges = _collect_local_best_pair_edges(
        artifacts,
        params,
        include_price=True,
        quantity_component="best_of_cancelled_or_residual",
    )
    return _matched_pair_output(artifacts, "residual_size_repost", edges, params)


def score_same_level_refresh(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    edges = _collect_local_best_pair_edges(
        artifacts,
        params,
        include_price=False,
        transform=build_pair_stream_transform(
            artifacts, params, base_logic="same_level_refresh"
        ),
        transform_logic="same_level_refresh",
    )
    return _matched_pair_output(artifacts, "same_level_refresh", edges, params)


def score_price_saving_repost(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    edges = _collect_local_best_pair_edges(
        artifacts,
        params,
        include_price=False,
        transform=build_pair_stream_transform(
            artifacts, params, base_logic="price_saving_repost"
        ),
        transform_logic="price_saving_repost",
    )
    return _matched_pair_output(artifacts, "price_saving_repost", edges, params)


def score_aggressive_repost(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    edges = _collect_local_best_pair_edges(
        artifacts,
        params,
        include_price=False,
        transform=build_pair_stream_transform(
            artifacts, params, base_logic="aggressive_repost"
        ),
        transform_logic="aggressive_repost",
    )
    return _matched_pair_output(artifacts, "aggressive_repost", edges, params)


def score_queue_improving_repost(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    """Factor 16: L^(-p) times improvement from cancel-pre queue ahead."""

    edges = _collect_local_best_pair_edges(
        artifacts,
        params,
        include_price=False,
        transform=build_pair_stream_transform(
            artifacts, params, base_logic="queue_improving_repost"
        ),
        transform_logic="queue_improving_repost",
    )
    return _matched_pair_output(artifacts, "queue_improving_repost", edges, params)


def score_queue_priority_component(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    """Factor 16 price-time priority decomposition over one shared repost edge."""

    component = str(params.registered_logic)
    if component not in {"queueimp_same", "priceprio", "frontkeep", "priorityworse"}:
        raise ValueError(f"unsupported f16 priority component: {component!r}")
    workspace = current_scoring_workspace()
    cache_key = (
        artifacts.date,
        artifacts.code,
        float(params.theta_wall_seconds),
        float(params.theta_events),
        float(params.theta_qty),
        float(params.c_queue_improvement),
        float(params.c_price),
    )
    if params.display_only:
        cache_key = (*cache_key, 'display_only')

    def build_priority_edges() -> pd.DataFrame:
        return _collect_local_best_pair_edges(
            artifacts,
            params,
            include_price=False,
        ).copy()

    edges = (
        build_priority_edges()
        if workspace is None
        else workspace.get_or_compute(
            "f16_priority_edges", cache_key, build_priority_edges
        )
    )
    from .formal_structural_calibration import build_f16_priority_primitives

    def build_priority_primitives():
        return build_f16_priority_primitives(
            edges,
            artifacts.event_prestate.loc[
                artifacts.event_prestate["event_leg"].astype(str).eq("cancel")
            ],
            artifacts.order_prestate,
        )

    primitives = (build_priority_primitives() if workspace is None else workspace.get_or_compute(
        "f16_priority_primitives", cache_key, build_priority_primitives))
    old_ahead = primitives.old_ahead
    new_ahead = primitives.new_ahead
    directed = primitives.directed_price_ticks
    base = pd.to_numeric(edges["edge_score"], errors="coerce").to_numpy(
        dtype=np.float64, copy=False
    )
    valid = primitives.observable & np.isfinite(base)
    multiplier = np.zeros(len(edges), dtype=np.float64)
    if component == "queueimp_same":
        selected = valid & (directed == 0.0) & (new_ahead < old_ahead) & (old_ahead > 0.0)
        ratio = np.zeros(len(edges), dtype=np.float64)
        ratio[selected] = (old_ahead[selected] - new_ahead[selected]) / old_ahead[selected]
        multiplier[selected] = 1.0 - np.exp(-ratio[selected] / params.c_queue_improvement)
    elif component == "priceprio":
        selected = valid & (directed > 0.0)
        multiplier[selected] = 1.0 - np.exp(-directed[selected] / params.c_price)
    elif component == "frontkeep":
        selected = valid & (directed == 0.0) & (old_ahead <= 0.0) & (new_ahead <= 0.0)
        multiplier[selected] = 1.0
    else:
        price_worse = valid & (directed < 0.0)
        multiplier[price_worse] = 1.0 - np.exp(directed[price_worse] / params.c_price)
        queue_worse = valid & (directed == 0.0) & (new_ahead > old_ahead) & (new_ahead > 0.0)
        ratio = np.zeros(len(edges), dtype=np.float64)
        ratio[queue_worse] = (new_ahead[queue_worse] - old_ahead[queue_worse]) / new_ahead[queue_worse]
        multiplier[queue_worse] = 1.0 - np.exp(-ratio[queue_worse] / params.c_queue_improvement)
        options = getattr(artifacts, 'input_options', None)
        if options is not None and options.public_order_behavior and options.public_definition == 'v5':
            displayed = artifacts.lifecycle.set_index('order_id').visible_has_add.reindex(edges.replacement_order_id)
            if displayed.isna().any():
                raise ValueError('public priority edge references an unknown replacement order')
            multiplier[~displayed.to_numpy(bool)] = 0.0
    scores = np.full(len(edges), np.nan, dtype=np.float64)
    scores[valid] = np.clip(base[valid] * multiplier[valid], 0.0, 1.0)
    if workspace is not None:
        primitive_key = (artifacts.date, artifacts.code)
        found, _ = workspace.lookup("calibration_primitive", primitive_key)
        if not found:
            workspace.store(
                "calibration_primitive",
                primitive_key,
                {
                    "f16.queue_improvement_ratio": primitives.queue_improvement_ratio[
                        np.isfinite(primitives.queue_improvement_ratio)
                    ],
                    "f16.price_priority_ticks": primitives.price_priority_ticks[
                        np.isfinite(primitives.price_priority_ticks)
                    ],
                },
            )
    if not edges.empty:
        edges = edges.copy()
        edges["edge_score"] = scores
    return _matched_pair_output(
        artifacts,
        f"queue_priority_component:{component}",
        edges,
        params,
    )


def score_response_template(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    """Evaluate one registered factor from the shared 21-template response bank."""

    logic = str(params.registered_logic)
    spec = RESPONSE_TEMPLATE_BY_LOGIC.get(logic)
    if spec is None:
        raise ValueError(f"unsupported response template logic: {logic!r}")
    public = artifacts.input_options.public_order_behavior
    theta_price = params.theta_price if public else THETA_PRICE_TICKS
    theta_marketability = params.theta_marketability_ticks if public else THETA_MARKETABILITY_TICKS
    raw_units_per_tick = (artifacts.quote_tick_metadata.raw_units_per_tick
        if public and artifacts.quote_tick_metadata is not None else 1.0)
    workspace = current_scoring_workspace()
    cache_key = (
        RESPONSE_REGISTRY_HASH,
        float(theta_price),
        float(params.theta_wall_seconds),
        float(params.theta_events),
        float(params.theta_qty),
        float(theta_marketability),
        float(raw_units_per_tick),
        artifacts.input_options,
        (artifacts.quote_tick_metadata.metadata_hash if artifacts.quote_tick_metadata is not None else None),
    )
    bank: Mapping[str, pd.Series] | None = None
    if workspace is not None:
        found, cached = workspace.lookup("response_factor_bank_v1", cache_key)
        if found:
            bank = cached
    if bank is None:
        event_started = time.perf_counter()
        events = build_response_event_table(
            artifacts.event_prestate,
            encoded_only=RESPONSE_ACCELERATION_AVAILABLE,
        )
        if workspace is not None:
            workspace.add_phase(
                "response_template_event_table",
                time.perf_counter() - event_started,
            )
        action_started = time.perf_counter()
        pair_edges = _collect_local_best_pair_edges(
            artifacts,
            params,
            include_price=False,
            quantity_component="residual",
        )
        actions = build_response_action_table(
            artifacts.lifecycle,
            artifacts.order_prestate,
            pair_edges,
            theta_wall_seconds=params.theta_wall_seconds,
            theta_events=params.theta_events,
            theta_qty=params.theta_qty,
            theta_marketability_ticks=theta_marketability,
            theta_price_ticks=theta_price,
            raw_units_per_tick=raw_units_per_tick,
            encoded_only=RESPONSE_ACCELERATION_AVAILABLE,
            input_options=artifacts.input_options,
        )
        if workspace is not None:
            workspace.add_phase(
                "response_template_action_table",
                time.perf_counter() - action_started,
            )
        bank_started = time.perf_counter()
        evidence = []
        bank, telemetry = score_response_factor_bank(
            artifacts.lifecycle,
            events,
            actions,
            theta_wall_seconds=params.theta_wall_seconds,
            theta_events=params.theta_events,
            evidence_sink=evidence.append if workspace is not None else None,
            evidence_as_arrow=True,
        )
        if workspace is not None:
            workspace.add_phase(
                "response_template_bank",
                time.perf_counter() - bank_started,
            )
            workspace.store("response_factor_bank_v1", cache_key, bank)
            from .formal_response_audit import response_action_channel_summary
            telemetry = {**telemetry, "action_channel_audit": response_action_channel_summary(actions)}
            workspace.store("response_factor_bank_telemetry_v1", cache_key, telemetry)
            workspace.store("response_template_order_evidence", cache_key, evidence[0])
    return ScorerOutput(scores=bank[spec.factor_id])


def score_split_reallocation(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    evidence = _best_split_groups(artifacts, params, minimum_size=2)
    return _evidence_output(artifacts, "split_reallocation", evidence)


def score_merge_reallocation(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    evidence = _best_merge_groups(artifacts, params)
    return _evidence_output(artifacts, "merge_reallocation", evidence)


def score_cancel_to_marketable(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    edges = _collect_local_best_pair_edges(
        artifacts,
        params,
        include_price=False,
        transform=build_pair_stream_transform(
            artifacts, params, base_logic="cancel_to_marketable"
        ),
        transform_logic="cancel_to_marketable",
    )
    return _matched_pair_output(artifacts, "cancel_to_marketable", edges, params)


def score_fill_then_reallocate(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    lifecycle = _lifecycle_by_order(artifacts)
    groups = _best_split_groups(artifacts, params, minimum_size=1)
    evidence: list[tuple[tuple[int, ...], float, pd.Timestamp, str]] = []
    for order_ids, link_score, anchor, source in groups:
        old = lifecycle.get(int(order_ids[0]))
        if old is None:
            continue
        execution_fraction = _fraction(old.fill_ratio)
        if (
            math.isnan(execution_fraction)
            or not 0.0 < execution_fraction < 1.0
            or pd.isna(old.last_trade_ts)
            or pd.isna(old.last_trade_seq)
        ):
            continue
        cancel_seq = _cancel_seq_for_anchor(old, anchor)
        if cancel_seq is None or int(old.last_trade_seq) >= cancel_seq:
            continue
        fill_to_cancel = _hybrid_kernel(
            old.last_trade_ts,
            anchor,
            old.last_trade_seq,
            cancel_seq,
            params,
        )
        if math.isnan(fill_to_cancel):
            continue
        closure = _geometric_mean(
            [execution_fraction, fill_to_cancel, float(link_score)]
        )
        evidence.append((order_ids, closure, anchor, f"fill_then:{source}"))
    return _evidence_output(artifacts, "fill_then_reallocate", evidence)


def score_cancel_repost_burst(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    return _evidence_output(
        artifacts,
        "cancel_repost_burst",
        _burst_evidence(artifacts, params),
    )


def score_queue_optimizing_run(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    """Factor 34: repeated chain steps that improve price-time queue position."""

    chain_artifact = _chain_artifact(artifacts, params)
    improvement_sum_by_chain: dict[str, float] = {}
    improvement_count_by_chain: dict[str, int] = {}
    for chain_id, value in _chain_queue_improvements(artifacts, chain_artifact.edges, params):
        if math.isnan(value):
            continue
        chain_id = str(chain_id)
        improvement_sum_by_chain[chain_id] = (
            improvement_sum_by_chain.get(chain_id, 0.0) + value
        )
        improvement_count_by_chain[chain_id] = (
            improvement_count_by_chain.get(chain_id, 0) + 1
        )
    scores: dict[str, float] = {}
    for chain in chain_artifact.chains.itertuples(index=False):
        chain_id = str(chain.chain_id)
        improvement_count = improvement_count_by_chain.get(chain_id, 0)
        if improvement_count == 0:
            scores[chain_id] = math.nan
            continue
        scores[chain_id] = (
            float(chain.edge_quality_q20)
            * sat(max(int(chain.node_count) - 1, 0), c=params.theta_chain_length)
            * float(chain.quantity_conservation)
            * (
                improvement_sum_by_chain[chain_id]
                / improvement_count
            )
        )
    return _chain_output(
        artifacts, "queue_optimizing_run", chain_artifact, scores
    )


def _chain_queue_improvements(artifacts, edges, params):
    if edges.empty:
        return
    context = artifacts.pair_stock_context
    column = "qty_ahead_pre"
    if isinstance(context, PairStockContext):
        cancels, orders = context.cancel_prestate, context.order_prestate
        if all(column in lookup.columns and lookup.columns[column].dtype.kind in "iuf"
                for lookup in (cancels, orders)):
            from .formal_factor_input import lookup_column
            old = lookup_column(cancels, column, cancels.positions(
                edges.cancel_order_id.to_numpy(np.int64), edges.cancel_seq.to_numpy(np.int64)))
            new = lookup_column(orders, column, orders.positions(edges.replacement_order_id.to_numpy(np.int64)))
            available = np.isfinite(old) & np.isfinite(new) & (old >= 0) & (new >= 0)
            old, new = old[available], new[available]
            improvements = np.zeros(len(old))
            positive = old > 0
            fractions = np.maximum(old[positive]-new[positive], 0.)/old[positive]
            improvements[positive] = 1. - exponential_array_exact(-fractions/params.c_queue_improvement)
            # The chain receives the same contributions in the original edge order.
            yield from zip(edges.chain_id.to_numpy()[available], improvements.tolist(), strict=True)
            return
    cancel_prestate = _cancel_prestate_map(artifacts)
    for edge in edges.itertuples(index=False):
        old = cancel_prestate.get((int(edge.cancel_order_id), int(edge.cancel_seq)))
        new = _prestate_for_order(artifacts, int(edge.replacement_order_id))
        if old is not None and new is not None:
            yield edge.chain_id, _queue_improvement(_optional_non_negative(old.get(column)),
                _optional_non_negative(new.get(column)), params)


def score_queue_dilution_response(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    """Factor 43, preserving score_v1 while routing the appended formal version."""

    if params.registered_logic == "queue_dilution_response_formal":
        return _score_response_pairs(
            artifacts,
            params,
            name="queue_dilution_response",
            rules=(("queue_dilution_strength", "queue", "queue_dilution"),),
        )
    return _score_queue_dilution_simple(artifacts, params)


def _score_queue_dilution_simple(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    """Frozen score_v1 using queue_ahead_increase_fraction_v1."""

    edges = _collect_local_best_pair_edges(
        artifacts,
        params,
        include_price=False,
        transform=build_pair_stream_transform(
            artifacts, params, base_logic="queue_dilution_response"
        ),
        transform_logic="queue_dilution_response",
    )
    return _matched_pair_output(artifacts, "queue_dilution_response", edges, params)


def score_best_quote_response(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    """Factor 42 own/opponent BBO variants selected by registered logic."""

    if params.contract_version == 2:
        from .formal_pair_reducers import pair_transform_identity
        reduction = getattr(artifacts.pair_candidates, "_pair_reduction_result", None)
        identity = pair_transform_identity("best_quote_response", params)
        result = None if reduction is None else reduction.bbo_results.get(identity)
        if result is not None:
            from .visible_candidate_policy import record_reduced_pair_qualification
            record_reduced_pair_qualification(params)
        if result is None:
            from .formal_bbo_matching import BboResponseCollector
            from .formal_response_engine import ScoredPairArrays
            collector = BboResponseCollector(artifacts, params)
            for frame in _iter_scored_pair_edges(artifacts, params, include_price=False, quantity_component="residual"):
                collector.consume(ScoredPairArrays({column: frame[column].to_numpy() for column in frame}))
            result = collector.finish()
        workspace = current_scoring_workspace()
        if workspace is not None:
            workspace.store("bbo_matching_telemetry_v2", params.registered_logic, result.telemetry)
        order_ids, _ = _order_axis(artifacts)
        scores = pd.Series(0.0, index=pd.Index(order_ids, name="order_id"), name="best_quote_response")
        anchors = to_datetime(artifacts.lifecycle.set_index("order_id")["submit_ts"]).reindex(scores.index)
        if not result.matches.empty:
            edges = result.matches
            for column in ("cancel_order_id", "replacement_order_id"):
                best = edges.sort_values(["edge_score", "action_ts", "action_seq"], ascending=[False, True, True], kind="stable").drop_duplicates(column)
                ids = best[column].to_numpy(dtype=np.int64)
                scores.loc[ids] = np.maximum(scores.loc[ids].to_numpy(), best.edge_score.to_numpy())
                anchors.loc[ids] = to_datetime(np.maximum(best.action_ts.to_numpy(), best.replacement_submit_ts.to_numpy()))
        return ScorerOutput(scores=scores, horizon_anchors=anchors)

    if params.registered_logic == "best_quote_response_own_bbo":
        rules = (
            ("own_bbo_aggressive_strength", "aggressive", "own_bbo_aggressive"),
            ("own_bbo_retreat_strength", "retreat", "own_bbo_retreat"),
        )
    elif params.registered_logic == "best_quote_response_opposite_bbo":
        rules = (
            ("opponent_bbo_away_strength", "aggressive", "opponent_bbo_away"),
            ("opponent_bbo_toward_strength", "retreat", "opponent_bbo_toward"),
        )
    else:
        raise ValueError(
            "best_quote_response requires own_bbo or opposite_bbo registered logic"
        )
    return _score_response_pairs(
        artifacts, params, name="best_quote_response", rules=rules
    )


def score_depletion_or_large_trade_response(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    """Factor 44 directional response to depth depletion or a large trade."""

    return _score_response_pairs(
        artifacts,
        params,
        name="depletion_or_large_trade_response",
        rules=(
            (
                "aggressive_trade_pressure_strength",
                "aggressive",
                "trade_pressure_aggressive",
            ),
            ("retreat_trade_pressure_strength", "retreat", "trade_pressure_retreat"),
        ),
    )


def score_spread_regime_response(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    """Factor 45 with opposite narrowing/aggression and widening/retreat semantics."""

    if params.registered_logic == "spread_narrowing_response":
        rules = (("spread_narrowing_strength", "aggressive", "spread_narrowing"),)
    elif params.registered_logic == "spread_widening_response":
        rules = (("spread_widening_strength", "retreat", "spread_widening"),)
    else:
        raise ValueError("spread_regime_response requires narrowing or widening logic")
    return _score_response_pairs(
        artifacts, params, name="spread_regime_response", rules=rules
    )


def score_imbalance_flip_response(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    """Factor 46 directional response to a depth-normalized imbalance flip."""

    return _score_response_pairs(
        artifacts,
        params,
        name="imbalance_flip_response",
        rules=(
            (
                "aggressive_imbalance_flip_strength",
                "aggressive",
                "imbalance_flip_aggressive",
            ),
            (
                "retreat_imbalance_flip_strength",
                "retreat",
                "imbalance_flip_retreat",
            ),
        ),
    )


def score_volatility_jump_response(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    """Factor 47 adverse-selection control after a causal volatility jump."""

    return _score_response_pairs(
        artifacts,
        params,
        name="volatility_jump_response",
        rules=(("volatility_jump_strength", "retreat", "volatility_jump"),),
    )


def score_unexpected_response(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    """Factor 50: response surprise under a strict-prior conditional null."""

    baseline = _historical_baseline_table(
        artifacts, "response_latency", params.calibration
    )
    required = {
        "response_kind",
        "response_direction",
        "response_latency_hist_counts_json",
    }
    if not _is_frozen_baseline(baseline):
        required.update({"order_id", "response_seq", "consistency_bucket"})
    missing = sorted(required - set(baseline.columns))
    if missing:
        raise HistoricalBaselineBlocked(
            f"response_latency baseline missing columns: {missing}"
        )

    matched = _collect_local_best_pair_edges(
        artifacts,
        params,
        include_price=False,
        transform=build_pair_stream_transform(
            artifacts, params, base_logic="unexpected_response"
        ),
        transform_logic="unexpected_response",
    )
    evidence = [
        (
            (int(row.cancel_order_id), int(row.replacement_order_id)),
            float(row.edge_score),
            pd.Timestamp(row.response_action_ts),
            f"{row.sequence_mode}:{row.response_source}:{int(row.cancel_seq)}",
        )
        for row in matched.itertuples(index=False)
        if not pd.isna(row.edge_score)
    ]
    return _evidence_output(artifacts, "unexpected_response", evidence)


def score_marketable_fill(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> pd.Series:
    marketable = _mapping_values_for_lifecycle(
        artifacts,
        _marketability_by_order(artifacts, params),
    )
    speed = _mapping_values_for_lifecycle(
        artifacts,
        _execution_speed_by_order(artifacts, params),
    )
    values = np.full(len(artifacts.lifecycle), np.nan, dtype=np.float64)
    valid = np.isfinite(marketable) & np.isfinite(speed)
    values[valid] = marketable[valid] * np.minimum(1.0, speed[valid])
    return _lifecycle_score_series(
        artifacts,
        "marketable_fill",
        values,
    )


def score_instant_fill_fraction(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> pd.Series:
    return _lifecycle_score_series(
        artifacts,
        "instant_fill_fraction",
        _mapping_values_for_lifecycle(
            artifacts,
            _execution_speed_by_order(artifacts, params),
        ),
    )


def score_depth_consuming(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> pd.Series:
    marketable = _mapping_values_for_lifecycle(
        artifacts,
        _marketability_by_order(artifacts, params),
    )
    speed = _mapping_values_for_lifecycle(
        artifacts,
        _execution_speed_by_order(artifacts, params),
    )
    depth = _mapping_values_for_lifecycle(
        artifacts,
        _order_prestate_numeric_by_order(
            artifacts,
            "opponent_depth_topn_pre",
        ),
    )
    submitted = pd.to_numeric(
        artifacts.lifecycle["submit_qty"],
        errors="coerce",
    ).to_numpy(dtype=np.float64, copy=False)
    values = np.full(len(artifacts.lifecycle), np.nan, dtype=np.float64)
    valid = (
        np.isfinite(marketable)
        & np.isfinite(speed)
        & np.isfinite(depth)
        & (depth > 0.0)
        & np.isfinite(submitted)
        & (submitted > 0.0)
    )
    ratio = submitted[valid] * speed[valid] / (depth[valid] + 1e-12)
    values[valid] = marketable[valid] * (
        1.0 - np.exp(-ratio / float(params.c_depth_consumption))
    )
    return _lifecycle_score_series(
        artifacts,
        "depth_consuming",
        values,
    )


def score_multi_level_sweep(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> pd.Series:
    marketability_by_order = _marketability_by_order(artifacts, params)
    execution_speed_by_order = _execution_speed_by_order(artifacts, params)

    def score(order_id: int, trade_events: object) -> float:
        marketable = marketability_by_order.get(order_id, math.nan)
        speed = execution_speed_by_order.get(order_id, math.nan)
        if math.isnan(marketable) or math.isnan(speed):
            return math.nan
        trades = _event_dicts(trade_events)
        levels = {
            int(event["price_tick"])
            for event in trades
            if _optional_positive(event.get("price_tick")) is not None
        }
        level_evidence = sat(max(len(levels) - 1, 0), c=params.c_level_span)
        return marketable * min(1.0, speed) * level_evidence

    values = {int(order_id): float(score(int(order_id), trades))
              for order_id, trades in zip(artifacts.lifecycle["order_id"],
                                         artifacts.lifecycle["trade_events"])}
    return pd.Series(values, dtype="float64", name="multi_level_sweep").rename_axis("order_id")


def score_aggressive_burst(
    artifacts: SharedArtifacts, params: ScoreParameters, *, specification_id: str = 'f26_default_v1'
) -> ScorerOutput:
    """Factor 26: compact same-side formal-aggressor execution clusters."""

    cluster_artifact = _aggressive_cluster_artifact(artifacts, params, specification_id=specification_id)
    workspace = current_scoring_workspace()
    if workspace is not None and workspace.matrix_scoring:
        values = _cluster_score_columns(cluster_artifact, params, workspace)
        return _aggressive_cluster_output(artifacts, 'aggressive_burst', cluster_artifact, values[:, 0])
    scores: dict[str, float] = {}
    for cluster in cluster_artifact.clusters.itertuples(index=False):
        length = sat(max(int(cluster.node_count) - 1, 0), c=params.theta_chain_length)
        quality = _geometric_mean(
            [
                float(cluster.edge_time_quality_mean),
                float(cluster.quantity_stability),
                float(cluster.depth_consumption),
            ]
        )
        scores[str(cluster.cluster_id)] = length * quality
    return _aggressive_cluster_output(
        artifacts, "aggressive_burst", cluster_artifact, scores
    )


def score_child_execution_sequence(
    artifacts: SharedArtifacts, params: ScoreParameters, *, specification_id: str = 'f27_default_v1'
) -> ScorerOutput:
    """Factor 27: stable child execution with gradual completion/state timing."""

    cluster_artifact = _aggressive_cluster_artifact(artifacts, params, specification_id=specification_id)
    workspace = current_scoring_workspace()
    if workspace is not None and workspace.matrix_scoring:
        values = _cluster_score_columns(cluster_artifact, params, workspace)
        return _aggressive_cluster_output(artifacts, 'child_execution_sequence', cluster_artifact, values[:, 1])
    scores: dict[str, float] = {}
    for cluster in cluster_artifact.clusters.itertuples(index=False):
        length = sat(max(int(cluster.node_count) - 1, 0), c=params.theta_chain_length)
        relation = 0.5 + 0.5 * max(
            float(cluster.state_response),
            float(cluster.market_volume_alignment),
        )
        quality = _geometric_mean(
            [
                float(cluster.edge_time_quality_mean),
                float(cluster.quantity_stability),
                float(cluster.completion_ratio),
            ]
        )
        scores[str(cluster.cluster_id)] = length * quality * relation
    return _aggressive_cluster_output(
        artifacts, "child_execution_sequence", cluster_artifact, scores
    )


def score_liquidity_switching_cycle(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    """Factor 28: passive-to-aggressive chain transitions with execution."""

    chain_artifact = _chain_artifact(artifacts, params)
    marketability_by_order = _marketability_by_order(artifacts, params)
    workspace = current_scoring_workspace()
    if workspace is not None and workspace.matrix_scoring:
        from .formal_stock_score_matrix import component_scores
        values = component_scores(chain_artifact.chains, 'chain', params, marketability_by_order)
        return _chain_output(artifacts, 'liquidity_switching_cycle', chain_artifact, values)
    scores: dict[str, float] = {}
    for chain in chain_artifact.chains.itertuples(index=False):
        path = [
            marketability_by_order.get(int(order_id), math.nan)
            for order_id in chain.order_ids
        ]
        if not path or any(math.isnan(value) for value in path):
            scores[str(chain.chain_id)] = math.nan
            continue
        increases = [max(path[index] - path[index - 1], 0.0) for index in range(1, len(path))]
        switch = sat(sum(increases), c=params.c_marketability_gain)
        passive_start = 1.0 - path[0]
        aggressive_finish = max(path[1:], default=path[0])
        motif = _geometric_mean(
            [passive_start, aggressive_finish, switch, float(chain.completion_ratio)]
        )
        scores[str(chain.chain_id)] = (
            float(chain.edge_quality_q20)
            * sat(max(int(chain.node_count) - 1, 0), c=params.theta_chain_length)
            * motif
        )
    return _chain_output(
        artifacts, "liquidity_switching_cycle", chain_artifact, scores
    )


def score_soft_run_membership(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    """Factor 29: incident matched-edge quality saturation at each node."""

    chain_artifact = _chain_artifact(artifacts, params)
    edges = chain_artifact.edges
    order_axis = pd.Index(artifacts.lifecycle['order_id'])
    keys = ['cancel_order_id', 'replacement_order_id']
    if (not edges.empty and order_axis.dtype == np.dtype(np.int64) and order_axis.is_unique
            and all(edges[name].dtype == np.dtype(np.int64) for name in keys)):
        endpoints = edges[keys].to_numpy(dtype=np.int64).ravel()
        positions = order_axis.get_indexer(endpoints)
        if (positions >= 0).all():
            strength = np.zeros(len(order_axis), dtype=np.float64)
            # Keep each edge's cancel and replacement updates in the scalar traversal order.
            np.add.at(strength, positions, np.repeat(edges.edge_score.to_numpy(dtype=np.float64), 2))
            if np.isfinite(strength).all() and (strength >= 0).all():
                scale = params.theta_incident_strength
                scores = 1.0 - exponential_array_exact(-strength / scale)
                return _chain_node_output(artifacts, "soft_run_membership", chain_artifact,
                    pd.Series(scores, index=order_axis))
    order_ids = [int(value) for value in artifacts.lifecycle["order_id"]]
    scores = {order_id: 0.0 for order_id in order_ids}
    for edge in chain_artifact.edges.itertuples(index=False):
        quality = float(edge.edge_score)
        scores[int(edge.cancel_order_id)] += quality
        scores[int(edge.replacement_order_id)] += quality
    for order_id, value in list(scores.items()):
        scores[order_id] = sat(value, c=params.theta_incident_strength)
    return _chain_node_output(
        artifacts,
        "soft_run_membership",
        chain_artifact,
        pd.Series(scores, dtype="float64").rename_axis("order_id"),
    )


def score_long_run_saturation(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    """Factor 30: mean edge quality times continuous chain-length saturation."""

    chain_artifact = _chain_artifact(artifacts, params)
    if params.contract_version == 2:
        return _simple_path_scorer_output(artifacts, params, chain_artifact, high_confidence=False)
    scores = {
        str(chain.chain_id): float(chain.edge_quality_mean)
        * sat(max(int(chain.node_count) - 1, 0), c=params.theta_chain_length)
        for chain in chain_artifact.chains.itertuples(index=False)
    }
    return _chain_output(artifacts, "long_run_saturation", chain_artifact, scores)


def score_high_confidence_run(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    """Factor 31: chain length constrained by the edge-quality 20% quantile."""

    chain_artifact = _chain_artifact(artifacts, params)
    if params.contract_version == 2:
        return _simple_path_scorer_output(artifacts, params, chain_artifact, high_confidence=True)
    scores = {
        str(chain.chain_id): float(chain.edge_quality_q20)
        * sat(max(int(chain.node_count) - 1, 0), c=params.theta_chain_length)
        for chain in chain_artifact.chains.itertuples(index=False)
    }
    return _chain_output(artifacts, "high_confidence_run", chain_artifact, scores)


def _simple_path_scorer_output(artifacts, params, chain_artifact, *, high_confidence):
    from .formal_simple_paths import simple_path_quality, path_strength
    if high_confidence and params.tau_hc is None:
        raise ValueError("high-confidence paths require frozen tau_hc")
    workspace = current_scoring_workspace()
    def compute():
        edges = chain_artifact.edges
        return simple_path_quality(edges, components=_group_edges_by_chain(edges).values())
    quality = workspace.get_or_compute("simple_path_quality", (id(chain_artifact),), compute, phase="chain") if workspace else compute()
    by_node = {node: row for row in quality for node in row.nodes}
    scores = {}
    for row in chain_artifact.chains.itertuples(index=False):
        path = by_node.get(int(row.order_ids[0]))
        scores[str(row.chain_id)] = path_strength(path, theta_length=params.theta_chain_length,
            tau_hc=params.tau_hc if high_confidence else None) if path is not None else math.nan
    return _chain_output(artifacts, "high_confidence_run" if high_confidence else "long_run_saturation", chain_artifact, scores)


def score_repricing_run(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    """Factor 32: consistent, non-zero directed repricing along a soft chain."""

    chain_artifact = _chain_artifact(artifacts, params)
    scores: dict[str, float] = {}
    for chain in chain_artifact.chains.itertuples(index=False):
        repricing_fraction = float(chain.repricing_edge_fraction)
        direction_consistency = float(
            chain.price_direction_consistency
        )
        absolute_change = float(chain.absolute_price_change_mean)
        if not all(
            math.isfinite(value)
            for value in (
                repricing_fraction,
                direction_consistency,
                absolute_change,
            )
        ):
            scores[str(chain.chain_id)] = math.nan
            continue
        scores[str(chain.chain_id)] = (
            float(chain.edge_quality_mean)
            * sat(
                max(int(chain.node_count) - 1, 0),
                c=params.theta_chain_length,
            )
            * repricing_fraction
            * direction_consistency
            * sat(absolute_change, c=params.c_price)
        )
    return _chain_output(artifacts, "repricing_run", chain_artifact, scores)


def score_bbo_following_run(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    """Factor 33: strong chain whose quote displacement follows same-side BBO."""

    chain_artifact = _chain_artifact(artifacts, params)
    scores: dict[str, float] = {}
    for chain in chain_artifact.chains.itertuples(index=False):
        residual = float(chain.bbo_follow_residual_mean)
        if not math.isfinite(residual):
            scores[str(chain.chain_id)] = math.nan
            continue
        scores[str(chain.chain_id)] = (
            float(chain.edge_quality_q20)
            * sat(max(int(chain.node_count) - 1, 0), c=params.theta_chain_length)
            * float(chain.repricing_edge_fraction)
            * math.exp(-residual / params.theta_bbo_ticks)
        )
    return _chain_output(artifacts, "bbo_following_run", chain_artifact, scores)


def score_cost_saving_run(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    """Factor 35: quantity-conserving saving path that eventually executes."""

    chain_artifact = _chain_artifact(artifacts, params)
    scores = {
        str(chain.chain_id): float(chain.edge_quality_mean)
        * sat(max(int(chain.node_count) - 1, 0), c=params.theta_chain_length)
        * float(chain.quantity_conservation)
        * float(chain.completion_ratio)
        * float(chain.price_direction_consistency)
        * sat(float(chain.saving_price_change_total), c=params.c_price)
        for chain in chain_artifact.chains.itertuples(index=False)
    }
    return _chain_output(artifacts, "cost_saving_run", chain_artifact, scores)


def score_aggressive_escalation_run(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    """Factor 36: monotonically increasing price/marketability urgency."""

    chain_artifact = _chain_artifact(artifacts, params)
    marketability_by_order = _marketability_by_order(artifacts, params)
    if artifacts.input_options.public_order_behavior:
        from .formal_factor_input import public_escalation_scores
        return _chain_output(artifacts,'aggressive_escalation_run',chain_artifact,
            public_escalation_scores(chain_artifact,artifacts.lifecycle,marketability_by_order,params,
                options=artifacts.input_options))
    scores: dict[str, float] = {}
    for chain in chain_artifact.chains.itertuples(index=False):
        path = [
            marketability_by_order.get(int(order_id), math.nan)
            for order_id in chain.order_ids
        ]
        marketability_gain = (
            sum(max(path[index] - path[index - 1], 0.0) for index in range(1, len(path)))
            if path and not any(math.isnan(value) for value in path)
            else 0.0
        )
        urgency = max(
            sat(float(chain.aggressive_price_change_total), c=params.c_price),
            sat(marketability_gain, c=params.c_marketability_gain),
        )
        scores[str(chain.chain_id)] = (
            float(chain.edge_quality_mean)
            * sat(max(int(chain.node_count) - 1, 0), c=params.theta_chain_length)
            * float(chain.quantity_conservation)
            * float(chain.price_direction_consistency)
            * urgency
        )
    return _chain_output(
        artifacts, "aggressive_escalation_run", chain_artifact, scores
    )


def score_execution_completing_run(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    """Factor 37: conserved chain whose root task is progressively completed."""

    chain_artifact = _chain_artifact(artifacts, params)
    scores = {
        str(chain.chain_id): float(chain.edge_quality_mean)
        * sat(max(int(chain.node_count) - 1, 0), c=params.theta_chain_length)
        * float(chain.quantity_conservation)
        * float(chain.completion_ratio)
        for chain in chain_artifact.chains.itertuples(index=False)
    }
    return _chain_output(
        artifacts, "execution_completing_run", chain_artifact, scores
    )


def score_state_adaptive_run(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    """Factor 38: soft-chain quality times consistent market-state response."""

    chain_artifact = _chain_artifact(artifacts, params)
    state_response = _chain_state_response(artifacts, params, chain_artifact)
    scores = {
        str(chain.chain_id): float(chain.edge_quality_q20)
        * sat(max(int(chain.node_count) - 1, 0), c=params.theta_chain_length)
        * state_response.get(str(chain.chain_id), 0.0)
        for chain in chain_artifact.chains.itertuples(index=False)
    }
    return _chain_output(artifacts, "state_adaptive_run", chain_artifact, scores)


def score_two_sided_quote_management(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    """Reject the retired f39 definition under the placebo-free schema."""

    del artifacts, params
    raise RuntimeError(
        "two_sided_quote_management is unsupported: its historical "
        "common-shock/placebo contract is absent from the active schema"
    )


def score_reactive_nonperiodic_run(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    """Factor 41: state response multiplied by one minus clock periodicity."""

    chain_artifact = _chain_artifact(artifacts, params)
    state_response = _chain_state_response(artifacts, params, chain_artifact)
    lifecycle = _lifecycle_by_order(artifacts)
    scores: dict[str, float] = {}
    for chain in chain_artifact.chains.itertuples(index=False):
        timestamps = [
            pd.Timestamp(lifecycle[int(order_id)].submit_ts)
            for order_id in chain.order_ids
            if int(order_id) in lifecycle
        ]
        intervals = [
            max((timestamps[index] - timestamps[index - 1]).total_seconds(), 0.0)
            for index in range(1, len(timestamps))
        ]
        nonperiodicity = _interval_nonperiodicity(intervals)
        scores[str(chain.chain_id)] = (
            float(chain.edge_quality_q20)
            * sat(max(int(chain.node_count) - 1, 0), c=params.theta_chain_length)
            * state_response.get(str(chain.chain_id), 0.0)
            * nonperiodicity
        )
    return _chain_output(
        artifacts, "reactive_nonperiodic_run", chain_artifact, scores
    )


def score_active_revision_cycle(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    """Factor 51 five-ring active revision cycle with missingness preserved."""

    edges = _collect_local_best_pair_edges(
        artifacts,
        params,
        include_price=True,
    ).copy()
    market_observable = _response_surface_observable(artifacts)
    response_scores = _unified_response_scores_for_edges(
        artifacts,
        params,
        edges,
        cache_variant="standard_local_best",
    )
    urgencies = _active_revision_urgencies(artifacts, params, edges)
    geometry = _active_revision_public_geometry(artifacts, edges) if urgencies is not None else None
    if geometry is not None:
        present, old_distances, new_distances, fractions, old_queues, new_queues = geometry
        scores = None
        if market_observable:
            quality = edges.edge_score.to_numpy(dtype=np.float64)
            available = (present & np.isfinite(old_distances) & np.isfinite(new_distances)
                & np.isfinite(fractions) & (fractions >= 0.) & (fractions <= 1.)
                & np.isfinite(urgencies) & (urgencies >= 0.)
                & np.isfinite(quality) & (quality >= 0.)
                & np.isfinite(response_scores) & (response_scores >= 0.))
            columns = (old_distances, new_distances, fractions, urgencies, old_queues, new_queues,
                edges.directed_price_change_ticks.to_numpy(), quality, response_scores)
            from .formal_array_native import current_array_native_execution, load_array_library
            settings = current_array_native_execution()
            if settings.enabled:
                scores = load_array_library(settings.build_manifest).active_revision_ring(columns, available, params)
            if scores is None:
                scores = np.full(len(edges), np.nan, dtype=np.float64)
                scores[available] = [_active_revision_ring_score(params, *row)
                    for row in zip(*(values[available] for values in columns), strict=True)]
        if scores is None:
            scores = np.full(len(edges), np.nan, dtype=np.float64)
        edges["edge_score"] = scores
        return _matched_component_output(artifacts, "active_revision_cycle", edges)
    lifecycle = _lifecycle_by_order(artifacts)
    cancel_rows = _cancel_prestate_map(artifacts)
    scores: list[float] = []
    for edge_position, edge in enumerate(edges.itertuples(index=False)):
        old = lifecycle.get(int(edge.cancel_order_id))
        replacement = lifecycle.get(int(edge.replacement_order_id))
        cancel = cancel_rows.get((int(edge.cancel_order_id), int(edge.cancel_seq)))
        replacement_pre = _prestate_for_order(
            artifacts, int(edge.replacement_order_id)
        )
        if old is None or replacement is None or cancel is None or replacement_pre is None:
            scores.append(math.nan)
            continue
        old_distance = _same_side_bbo_distance(artifacts, old, cancel)
        new_distance = _same_side_bbo_distance(
            artifacts,
            replacement,
            replacement_pre,
        )
        urgency = (float(urgencies[edge_position]) if urgencies is not None else _hybrid_kernel(
            old.submit_ts, edge.cancel_ts, old.submit_seq, edge.cancel_seq, params))
        scores.append(_active_revision_ring_score(params, old_distance, new_distance,
            getattr(old, "cancel_ratio", math.nan), urgency, cancel.get("qty_ahead_pre"),
            replacement_pre.get("qty_ahead_pre"), edge.directed_price_change_ticks,
            float(edge.edge_score), float(response_scores[edge_position]) if market_observable else math.nan))
    edges["edge_score"] = scores
    return _matched_component_output(artifacts, "active_revision_cycle", edges)


def _active_revision_ring_score(params, old_distance, new_distance, cancel_fraction,
                                urgency, old_queue, new_queue, directed, edge_score, response):
    quotes = _geometric_mean([
        bbo_proximity(distance, theta_bbo=params.theta_bbo_ticks) if math.isfinite(distance) else math.nan
        for distance in (old_distance, new_distance)
    ])
    cancellation = _geometric_mean([_fraction(cancel_fraction), urgency])
    queue = _queue_improvement(_optional_non_negative(old_queue), _optional_non_negative(new_queue), params)
    directed = _optional_signed(directed)
    cost = sat(abs(directed), c=params.c_price) if directed is not None else math.nan
    cost_or_queue = (math.nan if math.isnan(cost) and math.isnan(queue)
        else 1.0 - (1.0 - (0.0 if math.isnan(cost) else cost))
                 * (1.0 - (0.0 if math.isnan(queue) else queue)))
    return _geometric_mean([quotes, cancellation, edge_score, cost_or_queue, response])


def score_cost_improving_completed_cycle(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    """Factor 52 causal cost improvement times within-window completion."""

    chain_artifact = _evidence_chain_artifact(artifacts, params)
    lifecycle = _lifecycle_by_order(artifacts)
    cancel_rows = _cancel_prestate_map(artifacts)
    child_window_proven = _lifecycle_child_window_proven(
        artifacts.lifecycle,
        artifacts.factor_window_spec,
    )
    all_prints = _causal_trade_prints(
        artifacts.lifecycle,
        window_spec=artifacts.factor_window_spec,
    )
    raw_units_per_tick = _raw_units_per_tick(artifacts)
    all_prints = [
        (
            timestamp,
            float(
                raw_gap_to_ticks(
                    price,
                    raw_units_per_tick,
                    absolute=False,
                )
            ),
            quantity,
        )
        for timestamp, price, quantity in all_prints
    ]
    trade_index = _CausalTradeIndex.from_prints(all_prints)
    if chain_artifact.edges.empty:
        first_edge_by_chain: dict[str, dict[str, object]] = {}
    else:
        ordered_edges = chain_artifact.edges.sort_values(
            ["cancel_seq", "replacement_submit_seq"],
            kind="mergesort",
        )
        first_edge_by_chain = {
            str(row["chain_id"]): row
            for row in ordered_edges.drop_duplicates(
                "chain_id",
                keep="first",
            ).to_dict("records")
        }
    scores: dict[str, float] = {}
    anchors: dict[str, pd.Timestamp] = {}
    for chain in chain_artifact.chains.itertuples(index=False):
        chain_id = str(chain.chain_id)
        first = first_edge_by_chain.get(chain_id)
        if first is None:
            scores[chain_id] = math.nan
            continue
        cancel_ts = pd.Timestamp(first["cancel_ts"])
        cancel = cancel_rows.get(
            (int(first["cancel_order_id"]), int(first["cancel_seq"]))
        )
        references = _causal_cost_references(
            first,
            cancel,
            trade_index,
            cancel_ts=cancel_ts,
            params=params,
            raw_units_per_tick=raw_units_per_tick,
        )
        executions = _chain_execution_prints(
            chain.order_ids,
            lifecycle,
            after=cancel_ts,
            window_spec=artifacts.factor_window_spec,
            raw_units_per_tick=raw_units_per_tick,
            window_proven=child_window_proven,
        )
        if references is None or not executions:
            scores[chain_id] = math.nan
            continue
        traded_qty = sum(qty for _, _, qty in executions)
        target_qty = sum(
            _optional_non_negative(lifecycle[int(order_id)].submit_qty) or 0.0
            for order_id in chain.root_order_ids
            if int(order_id) in lifecycle
        )
        if target_qty <= 0.0 or traded_qty > target_qty + 1e-12:
            scores[chain_id] = math.nan
            continue
        actual = sum(price * qty for _, price, qty in executions) / traded_qty
        direction = -1.0 if str(chain.side) == "B" else 1.0
        improvements = [direction * (actual - value) for value in references["prices"]]
        minimum = min(improvements)
        improvement = 0.0 if minimum <= 0.0 else sat(
            minimum, c=params.c_price * references["normalizer"]
        )
        completion = traded_qty / target_qty
        scores[chain_id] = _geometric_mean(
            [float(chain.edge_quality_q20), completion, improvement]
        )
        anchors[chain_id] = max(value[0] for value in executions)
    return _chain_output_with_anchors(
        artifacts,
        "cost_improving_completed_cycle",
        chain_artifact,
        scores,
        anchors,
    )


def _score_f40_staged_paths(artifacts, params):
    from .formal_structural_calibration import StructuralCalibrationParameters
    if artifacts.structural_parameters is None:
        raise ValueError("F40 target scorer requires frozen staged parameters")
    groups = artifacts.structural_parameters["bundle"]["parameter_groups"]
    gates = groups["f40_matching_gates"]["values"]
    parameters = StructuralCalibrationParameters(theta_wall_seconds=params.theta_wall_seconds,
        theta_events=params.theta_events, theta_qty=params.theta_qty, theta_price_ticks=params.theta_price, p=params.p,
        f40_episode_wall_seconds=gates["episode_wall_seconds"], f40_episode_event_gap=gates["episode_event_gate"],
        f40_search_wall_seconds=gates["search_wall_seconds"], f40_search_event_gap=gates["search_event_gate"],
        f40_price_upper_ticks=gates["price_upper_ticks"], lambda40=groups["lambda40"]["values"]["lambda40"])
    from dataclasses import astuple
    workspace = current_scoring_workspace()
    key = (id(artifacts), astuple(parameters), gates["theta40_L"], _raw_units_per_tick(artifacts))
    compute = lambda: _compute_f40_path_score(artifacts, parameters, gates["theta40_L"])
    return compute() if workspace is None else workspace.get_or_compute("f40_path_score", key, compute)


def _compute_f40_path_score(artifacts, parameters, theta_length):
    from .formal_structural_calibration import build_f40_trade_episodes
    from .formal_f40_stages import match_f40_sources, score_f40_paths
    started = time.perf_counter()
    lifecycle = artifacts.lifecycle
    options = getattr(artifacts, 'input_options', None)
    if options is not None and options.public_order_behavior and options.public_definition == 'v3':
        lifecycle = lifecycle.loc[lifecycle.visible_has_add].copy()
    episodes, _, _ = build_f40_trade_episodes(lifecycle, canonical_events=artifacts.canonical_events,
        episode_wall_seconds=parameters.f40_episode_wall_seconds, episode_event_gap=parameters.f40_episode_event_gap)
    episode_finished = time.perf_counter()
    matches, matching_telemetry = match_f40_sources(episodes, lifecycle, parameters,
        raw_units_per_tick=_raw_units_per_tick(artifacts))
    matching_finished = time.perf_counter()
    workspace = current_scoring_workspace()
    if workspace is not None:
        edges = matches.loc[:, ["episode_id", "replacement_order_id", "W",
            "episode_end_seq", "replacement_submit_seq"]].copy()
        edges["source_order_id"] = episodes.set_index("episode_id").order_id.reindex(matches.episode_id).to_numpy(dtype=np.int64)
        workspace.store("f40_matching_edges", id(artifacts), edges)
    order_ids, _ = _order_axis(artifacts)
    scores, evidence = score_f40_paths(matches, episodes, order_ids, theta_length=theta_length)
    path_finished = time.perf_counter()
    lifecycle = artifacts.lifecycle.set_index("order_id").reindex(order_ids)
    anchors = to_datetime(lifecycle.submit_ts).copy()
    if not evidence.empty:
        evidence["anchor_ts"] = anchors.reindex(evidence.replacement_order_id).to_numpy()
        path_ends = evidence.groupby("path_id", sort=False).anchor_ts.max()
        for column in ("source_order_id", "replacement_order_id"):
            membership = evidence[["path_id", column]].drop_duplicates(column)
            anchors.loc[membership[column]] = path_ends.reindex(membership.path_id).to_numpy()
    if workspace is not None:
        workspace.store("f40_matching_telemetry", id(artifacts), {
            **matching_telemetry, "matched_edge_count": len(matches), "episode_count": len(episodes),
            "phase_seconds": {"episodes": episode_finished - started,
                "matching_and_cache": matching_finished - episode_finished,
                "paths_and_edge_audit": path_finished - matching_finished,
                "horizon_anchors": time.perf_counter() - path_finished}})
    return ScorerOutput(pd.Series(scores, index=pd.Index(order_ids, name="order_id"), name="iceberg_like_replenishment"),
        anchors.rename("chain_end_ts"))


def score_iceberg_like_replenishment(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    """Factor 40 diagnostic: repeated post-trade same/near-price replenishment."""

    if params.contract_version == 2:
        return _score_f40_staged_paths(artifacts, params)

    lifecycle = artifacts.lifecycle.sort_values(
        ["side", "submit_seq"],
        kind="mergesort",
    ).reset_index(drop=True)
    if len(lifecycle) < 2:
        links: list[tuple[int, int, float, pd.Timestamp]] = []
    else:
        old = lifecycle.iloc[:-1]
        new = lifecycle.iloc[1:]
        old_sides = old["side"].astype(str).to_numpy()
        new_sides = new["side"].astype(str).to_numpy()
        old_kinds = (
            normalized_text(old["ord_type"].astype(str), strip=True).to_numpy()
        )
        new_kinds = (
            normalized_text(new["ord_type"].astype(str), strip=True).to_numpy()
        )
        old_trade_ts = to_datetime(
            old["last_trade_ts"],
            errors="coerce",
        )
        new_submit_ts = to_datetime(
            new["submit_ts"],
            errors="coerce",
        )
        old_price = pd.to_numeric(
            old["submit_price_tick"],
            errors="coerce",
        ).to_numpy(dtype=np.float64, copy=False)
        new_price = pd.to_numeric(
            new["submit_price_tick"],
            errors="coerce",
        ).to_numpy(dtype=np.float64, copy=False)
        old_qty = pd.to_numeric(
            old["submit_qty"],
            errors="coerce",
        ).to_numpy(dtype=np.float64, copy=False)
        new_qty = pd.to_numeric(
            new["submit_qty"],
            errors="coerce",
        ).to_numpy(dtype=np.float64, copy=False)
        time_scores = _hybrid_kernel_values(
            old_trade_ts,
            new_submit_ts,
            old["last_trade_seq"],
            new["submit_seq"],
            params,
        )
        valid = (
            (old_sides == new_sides)
            & (old_kinds == "L")
            & (new_kinds == "L")
            & ~old_trade_ts.isna().to_numpy()
            & (new_submit_ts.to_numpy() >= old_trade_ts.to_numpy())
            & np.isfinite(time_scores)
            & np.isfinite(old_price)
            & (old_price > 0.0)
            & np.isfinite(new_price)
            & (new_price > 0.0)
            & np.isfinite(old_qty)
            & (old_qty > 0.0)
            & np.isfinite(new_qty)
            & (new_qty > 0.0)
        )
        positions = np.flatnonzero(valid)
        price_distances = raw_gaps_to_ticks(
            np.abs(new_price[positions] - old_price[positions]),
            _raw_units_per_tick(artifacts),
        )
        price_scores = np.exp(
            -price_distances / float(params.theta_price)
        )
        quantity_scores = np.exp(
            -np.abs(np.log(new_qty[positions] / old_qty[positions]))
            / float(params.theta_qty)
        )
        scores = np.zeros(len(positions), dtype=np.float64)
        positive = (
            (time_scores[positions] > 0.0)
            & (price_scores > 0.0)
            & (quantity_scores > 0.0)
        )
        scores[positive] = np.exp(
            (
                np.log(time_scores[positions][positive])
                + np.log(price_scores[positive])
                + np.log(quantity_scores[positive])
            )
            / 3.0
        )
        order_ids = lifecycle["order_id"].to_numpy(
            dtype=np.int64,
            copy=False,
        )
        terminal_ts = to_datetime(
            new["terminal_ts"],
            errors="coerce",
        )
        anchor_ts = terminal_ts.where(
            ~terminal_ts.isna(),
            new_submit_ts,
        ).to_numpy()
        links = [
            (
                int(order_ids[position]),
                int(order_ids[position + 1]),
                float(score),
                pd.Timestamp(anchor_ts[position]),
            )
            for position, score in zip(
                positions,
                scores,
                strict=True,
            )
        ]
    evidence = _connected_link_evidence(
        links, params.theta_chain_length, "replenishment"
    )
    return _run_evidence_output(
        artifacts, "iceberg_like_replenishment", evidence
    )


def build_formal_scorer_registry() -> ScorerRegistry:
    """Return the first-batch immutable scorer/H_k registry."""

    registrations = (
        ScorerRegistration("cancel_fraction", score_cancel_fraction, clocks=("clock_na",)),
        ScorerRegistration("cancel_urgency", score_cancel_urgency, clocks=("clock_hybrid",)),
        ScorerRegistration(
            "subhuman_latency_cancel",
            score_subhuman_latency_cancel,
            clocks=("clock_wall",),
            scales=("scale_1s", "scale_3s"),
        ),
        ScorerRegistration("fleeting_unfilled", score_fleeting_unfilled),
        ScorerRegistration("near_touch_fleeting", score_near_touch_fleeting),
        ScorerRegistration("partial_fill_exit", score_partial_fill_exit),
        ScorerRegistration(
            "cancel_burst_membership",
            score_cancel_burst_membership,
            horizon_anchor_column="cancel_bucket_end_ts",
            clocks=("clock_hybrid",),
            calibrations=("calib_histmed_stock", "calib_histmed_liqfallback"),
            baseline_kinds=("cancel_intensity",),
        ),
        ScorerRegistration(
            "conditional_lifetime_surprise",
            score_conditional_lifetime_surprise,
            clocks=("clock_hybrid",),
            calibrations=("calib_histmed_stock", "calib_histmed_liqfallback"),
            baseline_kinds=("lifetime",),
        ),
        ScorerRegistration(
            "soft_repost",
            score_soft_repost,
            horizon_anchor_column="pair_cancel_ts",
            sequences=("seq_cancel_first", "seq_replace_first", "seq_both"),
            matchings=("match_local_best",),
        ),
        ScorerRegistration(
            "urgent_repost",
            score_urgent_repost,
            horizon_anchor_column="pair_cancel_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
        ),
        ScorerRegistration(
            "residual_size_repost",
            score_residual_size_repost,
            horizon_anchor_column="pair_cancel_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
        ),
        ScorerRegistration(
            "same_level_refresh",
            score_same_level_refresh,
            horizon_anchor_column="pair_cancel_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
        ),
        ScorerRegistration(
            "price_saving_repost",
            score_price_saving_repost,
            horizon_anchor_column="pair_cancel_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
        ),
        ScorerRegistration(
            "aggressive_repost",
            score_aggressive_repost,
            horizon_anchor_column="pair_cancel_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
        ),
        ScorerRegistration(
            "queue_improving_repost",
            score_queue_improving_repost,
            horizon_anchor_column="pair_cancel_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
        ),
        ScorerRegistration(
            "queue_priority_component",
            score_queue_priority_component,
            horizon_anchor_column="pair_cancel_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
            specification_ids=(
                "f16_queueimp_same_v2",
                "f16_priceprio_v2",
                "f16_frontkeep_v2",
                "f16_priorityworse_v2",
            ),
        ),
        ScorerRegistration(
            "response_template",
            score_response_template,
            horizon_anchor_column="submit_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
            specification_ids=tuple(
                spec.specification_id for spec in RESPONSE_TEMPLATE_BY_LOGIC.values()
            ),
        ),
        ScorerRegistration(
            "split_reallocation",
            score_split_reallocation,
            horizon_anchor_column="pair_cancel_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
        ),
        ScorerRegistration(
            "merge_reallocation",
            score_merge_reallocation,
            horizon_anchor_column="pair_cancel_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
        ),
        ScorerRegistration(
            "cancel_to_marketable",
            score_cancel_to_marketable,
            horizon_anchor_column="pair_cancel_ts",
            sequences=("seq_cancel_first",),
            matchings=("match_local_best",),
        ),
        ScorerRegistration(
            "fill_then_reallocate",
            score_fill_then_reallocate,
            horizon_anchor_column="pair_cancel_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
        ),
        ScorerRegistration(
            "cancel_repost_burst",
            score_cancel_repost_burst,
            horizon_anchor_column="pair_cancel_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
        ),
        ScorerRegistration(
            "queue_optimizing_run",
            score_queue_optimizing_run,
            horizon_anchor_column="chain_end_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
        ),
        ScorerRegistration(
            "queue_dilution_response",
            score_queue_dilution_response,
            horizon_anchor_column="pair_cancel_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
        ),
        ScorerRegistration("marketable_fill", score_marketable_fill),
        ScorerRegistration("instant_fill_fraction", score_instant_fill_fraction),
        ScorerRegistration("depth_consuming", score_depth_consuming),
        ScorerRegistration("multi_level_sweep", score_multi_level_sweep),
        ScorerRegistration(
            "aggressive_burst",
            score_aggressive_burst,
            horizon_anchor_column="cluster_end_ts",
            clocks=("clock_hybrid",),
            sequences=("seq_na",),
            matchings=("match_na",),
        ),
        ScorerRegistration(
            "child_execution_sequence",
            score_child_execution_sequence,
            horizon_anchor_column="cluster_end_ts",
            sequences=("seq_both",),
            matchings=("match_local_best", "match_na"),
        ),
        ScorerRegistration(
            "liquidity_switching_cycle",
            score_liquidity_switching_cycle,
            horizon_anchor_column="chain_end_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
        ),
        ScorerRegistration(
            "soft_run_membership",
            score_soft_run_membership,
            horizon_anchor_column="chain_end_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
        ),
        ScorerRegistration(
            "long_run_saturation",
            score_long_run_saturation,
            horizon_anchor_column="chain_end_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
        ),
        ScorerRegistration(
            "high_confidence_run",
            score_high_confidence_run,
            horizon_anchor_column="chain_end_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
        ),
        ScorerRegistration(
            "repricing_run",
            score_repricing_run,
            horizon_anchor_column="chain_end_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
        ),
        ScorerRegistration(
            "bbo_following_run",
            score_bbo_following_run,
            horizon_anchor_column="chain_end_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
        ),
        ScorerRegistration(
            "cost_saving_run",
            score_cost_saving_run,
            horizon_anchor_column="chain_end_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
        ),
        ScorerRegistration(
            "aggressive_escalation_run",
            score_aggressive_escalation_run,
            horizon_anchor_column="chain_end_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
        ),
        ScorerRegistration(
            "execution_completing_run",
            score_execution_completing_run,
            horizon_anchor_column="chain_end_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
        ),
        ScorerRegistration(
            "iceberg_like_replenishment",
            score_iceberg_like_replenishment,
            horizon_anchor_column="chain_end_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
        ),
        ScorerRegistration(
            "state_adaptive_run",
            score_state_adaptive_run,
            horizon_anchor_column="chain_end_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
        ),
        ScorerRegistration(
            "reactive_nonperiodic_run",
            score_reactive_nonperiodic_run,
            horizon_anchor_column="chain_end_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
        ),
        ScorerRegistration(
            "best_quote_response",
            score_best_quote_response,
            horizon_anchor_column="pair_cancel_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
        ),
        ScorerRegistration(
            "depletion_or_large_trade_response",
            score_depletion_or_large_trade_response,
            horizon_anchor_column="pair_cancel_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
        ),
        ScorerRegistration(
            "spread_regime_response",
            score_spread_regime_response,
            horizon_anchor_column="pair_cancel_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
        ),
        ScorerRegistration(
            "imbalance_flip_response",
            score_imbalance_flip_response,
            horizon_anchor_column="pair_cancel_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
        ),
        ScorerRegistration(
            "volatility_jump_response",
            score_volatility_jump_response,
            horizon_anchor_column="pair_cancel_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
        ),
        ScorerRegistration(
            "active_revision_cycle",
            score_active_revision_cycle,
            horizon_anchor_column="pair_cancel_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
        ),
        ScorerRegistration(
            "cost_improving_completed_cycle",
            score_cost_improving_completed_cycle,
            horizon_anchor_column="chain_end_ts",
            sequences=("seq_both",),
            matchings=("match_local_best",),
        ),
    )
    return ScorerRegistry(
        replace(
            registration,
            artifacts=_artifacts_for_logic(registration.base_logic),
        )
        for registration in registrations
    )


_PAIR_ARTIFACT_LOGICS = frozenset(
    {
        "soft_repost",
        "urgent_repost",
        "residual_size_repost",
        "same_level_refresh",
        "price_saving_repost",
        "aggressive_repost",
        "queue_improving_repost",
        "queue_priority_component",
        "response_template",
        "split_reallocation",
        "merge_reallocation",
        "cancel_to_marketable",
        "fill_then_reallocate",
        "cancel_repost_burst",
        "queue_optimizing_run",
        "queue_dilution_response",
        "liquidity_switching_cycle",
        "soft_run_membership",
        "long_run_saturation",
        "high_confidence_run",
        "repricing_run",
        "bbo_following_run",
        "cost_saving_run",
        "aggressive_escalation_run",
        "execution_completing_run",
        "state_adaptive_run",
        "reactive_nonperiodic_run",
        "best_quote_response",
        "depletion_or_large_trade_response",
        "spread_regime_response",
        "imbalance_flip_response",
        "volatility_jump_response",
        "active_revision_cycle",
        "cost_improving_completed_cycle",
    }
)

_IMPACT_ARTIFACT_LOGICS = frozenset(
    {
        "state_adaptive_run",
        "reactive_nonperiodic_run",
        "best_quote_response",
        "depletion_or_large_trade_response",
        "spread_regime_response",
        "imbalance_flip_response",
        "volatility_jump_response",
        "active_revision_cycle",
    }
)

def _artifacts_for_logic(base_logic: str) -> frozenset[Artifact]:
    """The audited, explicit shared-artifact contract for one scorer."""

    required = {
        Artifact.PRESTATE,
        Artifact.LIFECYCLE,
        Artifact.ORDER_PRESTATE,
    }
    if base_logic in _PAIR_ARTIFACT_LOGICS:
        required.add(Artifact.PAIRS)
    if base_logic in _IMPACT_ARTIFACT_LOGICS:
        required.add(Artifact.IMPACTS)
    return frozenset(required)


def _scored_pair_edges(
    artifacts: SharedArtifacts,
    params: ScoreParameters,
    *,
    include_price: bool,
    quantity_component: str = "best_of_cancelled_or_residual",
) -> pd.DataFrame:
    quantity_component, quantity_gate = resolve_pair_quantity_contract(params, quantity_component)
    candidates = artifacts.pair_candidates
    if isinstance(candidates, PairCandidateStore):
        raise TypeError(
            "PairCandidateStore scoring must use the bounded batch iterator"
        )
    if str(getattr(candidates, "_pair_scoring_mode", "store")) == "stream":
        raise RuntimeError(
            "stream pair scoring requires an online reduction for every scorer"
        )
    candidates = filter_candidate_sequence(candidates, params.sequence)
    return score_candidate_components(
        candidates,
        theta_marketability_ticks=params.theta_marketability_ticks,
        theta_wall_seconds=params.theta_wall_seconds,
        theta_events=params.theta_events,
        theta_qty=params.theta_qty,
        theta_price_ticks=getattr(
            params, "theta_price_ticks", params.theta_price
        ),
        p=params.p,
        w_t=params.w_t,
        w_q=params.w_q,
        w_p=params.w_p,
        quantity_component=quantity_component,
        include_price=include_price,
        quantity_gate_fraction=quantity_gate,
    )


def _iter_scored_pair_edges(
    artifacts: SharedArtifacts,
    params: ScoreParameters,
    *,
    include_price: bool,
    quantity_component: str = "best_of_cancelled_or_residual",
):
    quantity_component, quantity_gate = resolve_pair_quantity_contract(params, quantity_component)
    workspace = current_scoring_workspace()
    if workspace is not None:
        # A lookup records each scan without retaining the scored batches.
        # Reusable state is cached only after a bounded reduction completes.
        workspace.lookup(
            "pair_score",
            pair_score_key(
                params,
                quantity_component=quantity_component,
                include_price=include_price,
            ),
        )

    source = artifacts.pair_candidates
    if isinstance(source, PairCandidateStore):
        iterator = iter_scored_pair_frames(
            source,
            theta_marketability_ticks=params.theta_marketability_ticks,
            sequence=params.sequence,
            theta_wall_seconds=params.theta_wall_seconds,
            theta_events=params.theta_events,
            theta_qty=params.theta_qty,
            theta_price_ticks=getattr(
                params, "theta_price_ticks", params.theta_price
            ),
            p=params.p,
            w_t=params.w_t,
            w_q=params.w_q,
            w_p=params.w_p,
            quantity_component=quantity_component,
            include_price=include_price,
            quantity_gate_fraction=quantity_gate,
            phase_sink=(
                workspace.add_phase if workspace is not None else None
            ),
        )
    else:
        score_started = time.perf_counter()
        iterator = iter(
            (
                _scored_pair_edges(
                    artifacts,
                    params,
                    include_price=include_price,
                    quantity_component=quantity_component,
                ),
            )
        )
        if workspace is not None:
            workspace.add_phase(
                "pair_score",
                time.perf_counter() - score_started,
            )
    for frame in iterator:
        from .visible_candidate_policy import filter_visible_pairs
        yield filter_visible_pairs(frame)


def _collect_local_best_pair_edges(
    artifacts: SharedArtifacts,
    params: ScoreParameters,
    *,
    include_price: bool,
    quantity_component: str = "best_of_cancelled_or_residual",
    transform: Callable[[pd.DataFrame], pd.DataFrame] | None = None,
    transform_logic: str | None = None,
) -> pd.DataFrame:
    if params.matching != "match_local_best":
        raise ValueError(
            "streaming pair edge collection requires match_local_best; "
            f"got {params.matching!r}"
        )
    workspace = current_scoring_workspace()
    pair_key = pair_score_key(
        params,
        quantity_component=quantity_component,
        include_price=include_price,
    )
    cache_key = matching_cache_key(
        pair_key,
        matching=params.matching,
        transform_identity=transform_cache_identity(transform, params),
    )
    if workspace is not None:
        found, cached = workspace.lookup("matching", cache_key)
        if found:
            return cached.copy(deep=False)
    streamed: pd.DataFrame | None = None
    source = artifacts.pair_candidates
    reduction_result = getattr(source, "_pair_reduction_result", None)
    scoring_mode = str(getattr(source, "_pair_scoring_mode", "store"))
    if isinstance(reduction_result, PairReductionResult):
        if transform_logic is not None:
            identity = pair_transform_identity(transform_logic, params)
            error = reduction_result.transform_errors.get(identity)
            if error is not None:
                raise error
            value = reduction_result.transformed_local_best.get(identity)
        elif transform is None:
            signature = PairScoreSignature.from_parameters(
                params,
                quantity_component=quantity_component,
                include_price=include_price,
            )
            value = reduction_result.local_best.get(signature)
        else:
            value = None
        if value is not None:
            streamed = value.copy(deep=False)
            if params.matching == "match_local_best":
                streamed.attrs["formal_matching_mode"] = "match_local_best"
            if scoring_mode == "stream":
                from .visible_candidate_policy import record_reduced_pair_qualification
                record_reduced_pair_qualification(params)
                if workspace is not None:
                    workspace.store("matching", cache_key, streamed.copy(deep=True))
                return streamed
    if scoring_mode == "stream":
        raise RuntimeError(
            "stream pair scoring requires an online reduction for every scorer"
        )
    current: pd.DataFrame | None = None
    for batch in _iter_scored_pair_edges(
        artifacts,
        params,
        include_price=include_price,
        quantity_component=quantity_component,
    ):
        started = time.perf_counter()
        transformed = transform(batch.copy()) if transform is not None else batch
        current = reduce_local_best(current, transformed)
        if workspace is not None:
            workspace.add_phase(
                "local_best",
                time.perf_counter() - started,
            )
    finalize_started = time.perf_counter()
    if current is not None:
        result = current
    else:
        result = pd.DataFrame(
            columns=[
                *PAIR_CANDIDATE_BASE_COLUMNS,
                *PAIR_CANDIDATE_DERIVED_COLUMNS,
                "time_similarity",
                "quantity_similarity",
                "price_similarity",
                "edge_score",
            ]
        )
    if workspace is not None:
        workspace.add_phase(
            "local_best",
            time.perf_counter() - finalize_started,
        )
        workspace.store("matching", cache_key, result.copy(deep=True))
    if streamed is not None and scoring_mode == "shadow":
        try:
            pd.testing.assert_frame_equal(
                result.reset_index(drop=True),
                streamed.reset_index(drop=True),
                check_exact=True,
                check_dtype=False,
            )
        except AssertionError as exc:
            raise ValueError(
                f"pair local-best stream shadow mismatch: {transform_logic or 'base'}"
            ) from exc
    return result


def _chain_artifact(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ChainArtifact:
    workspace = current_scoring_workspace()
    pair_key = pair_score_key(
        params,
        quantity_component="best_of_cancelled_or_residual",
        include_price=True,
    )
    matching_key = matching_cache_key(
        pair_key,
        matching=params.matching,
        transform_identity=("identity",),
    )
    key = chain_cache_key(
        matching_key,
        chain_variant="standard",
        chain_parameter_signature=("build_order_chains_v1",),
    )

    if workspace is not None:
        found, cached = workspace.lookup("chain", key)
        if found:
            return cached
    edges = _collect_local_best_pair_edges(
        artifacts, params, include_price=True
    )
    started = time.perf_counter()
    result = build_order_chains(
        artifacts.lifecycle,
        artifacts.event_prestate,
        edges,
        matching="match_local_best",
        order_prestate_by_id=_shared_order_prestate(artifacts),
    )
    if workspace is not None:
        workspace.add_phase("chain", time.perf_counter() - started)
        workspace.store("chain", key, result)
    return result


def _evidence_chain_artifact(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ChainArtifact:
    """Build a chain after removing children outside the evidence window."""

    workspace = current_scoring_workspace()
    pair_key = pair_score_key(
        params,
        quantity_component="best_of_cancelled_or_residual",
        include_price=True,
    )
    matching_key = matching_cache_key(
        pair_key,
        matching=params.matching,
        transform_identity=("identity",),
    )
    key = chain_cache_key(
        matching_key,
        chain_variant="evidence_window",
        chain_parameter_signature=(
            "build_order_chains_v1",
            artifacts.factor_window_spec.spec_hash,
        ),
    )

    if workspace is not None:
        found, cached = workspace.lookup("chain", key)
        if found:
            return cached
    result = _build_evidence_chain_artifact(artifacts, params)
    if workspace is not None:
        workspace.store("chain", key, result)
    return result


def _build_evidence_chain_artifact(
    artifacts: SharedArtifacts,
    params: ScoreParameters,
) -> ChainArtifact:
    """Uncached evidence-window chain implementation."""

    workspace = current_scoring_workspace()
    started = time.perf_counter()
    standard = _chain_artifact(artifacts, params)
    if _chain_artifact_fits_evidence_window(
        artifacts,
        standard,
    ):
        if workspace is not None:
            workspace.add_phase(
                "chain",
                time.perf_counter() - started,
            )
        return standard
    lifecycle = artifacts.lifecycle.copy(deep=True)
    evidence_end_time = artifacts.factor_window_spec.evidence_end_exclusive
    filtered_trades: list[list[dict[str, object]]] = []
    filtered_cancels: list[list[dict[str, object]]] = []
    traded_quantities: list[float] = []
    terminal_timestamps: list[pd.Timestamp] = []
    terminal_sequences: list[int] = []
    for row in _lifecycle_rows(artifacts):
        day = pd.Timestamp(row.submit_ts).normalize()
        end = pd.Timestamp.combine(day.date(), evidence_end_time)
        trades = [
            event
            for event in _event_dicts(getattr(row, "trade_events", []))
            if not pd.isna(event.get("ts")) and pd.Timestamp(event["ts"]) < end
        ]
        cancels = [
            event
            for event in _event_dicts(getattr(row, "cancel_events", []))
            if not pd.isna(event.get("ts")) and pd.Timestamp(event["ts"]) < end
        ]
        filtered_trades.append(trades)
        filtered_cancels.append(cancels)
        traded_quantities.append(
            sum(
                _optional_non_negative(event.get("qty")) or 0.0
                for event in trades
            )
        )
        endpoints = [
            (pd.Timestamp(row.submit_ts), int(row.submit_seq)),
            *[
                (pd.Timestamp(event["ts"]), int(event["seq"]))
                for event in [*trades, *cancels]
                if _optional_non_negative(event.get("seq")) is not None
            ],
        ]
        terminal_ts, terminal_seq = max(endpoints, key=lambda value: (value[0], value[1]))
        terminal_timestamps.append(terminal_ts)
        terminal_sequences.append(terminal_seq)
    lifecycle["trade_events"] = filtered_trades
    lifecycle["cancel_events"] = filtered_cancels
    lifecycle["traded_qty"] = traded_quantities
    lifecycle["terminal_ts"] = terminal_timestamps
    lifecycle["terminal_seq"] = terminal_sequences
    if workspace is not None:
        workspace.add_phase("chain", time.perf_counter() - started)
    edges = _collect_local_best_pair_edges(
        artifacts, params, include_price=True
    )
    started = time.perf_counter()
    if not edges.empty:
        cancel_time = to_datetime(edges["cancel_ts"], errors="coerce")
        replacement_time = to_datetime(
            edges["replacement_submit_ts"], errors="coerce"
        )
        within = (
            cancel_time.dt.time.lt(evidence_end_time)
            & replacement_time.dt.time.lt(evidence_end_time)
        )
        edges = edges.loc[within].copy()
    result = build_order_chains(
        lifecycle,
        artifacts.event_prestate,
        edges,
        matching="match_local_best",
        order_prestate_by_id=_shared_order_prestate(artifacts),
    )
    if workspace is not None:
        workspace.add_phase("chain", time.perf_counter() - started)
    return result


def _chain_artifact_fits_evidence_window(
    artifacts: SharedArtifacts,
    artifact: ChainArtifact,
) -> bool:
    """Prove when the standard chain already has evidence-window semantics."""

    end_time = artifacts.factor_window_spec.evidence_end_exclusive
    if not _lifecycle_child_window_proven(
        artifacts.lifecycle,
        artifacts.factor_window_spec,
    ):
        for row in _lifecycle_rows(artifacts):
            day = pd.Timestamp(row.submit_ts).normalize()
            end = pd.Timestamp.combine(day.date(), end_time)
            for event in (
                *_event_dicts(getattr(row, "trade_events", [])),
                *_event_dicts(getattr(row, "cancel_events", [])),
            ):
                timestamp = event.get("ts")
                if pd.isna(timestamp) or pd.Timestamp(timestamp) >= end:
                    return False
    if artifact.edges.empty:
        return True
    cancel_time = to_datetime(
        artifact.edges["cancel_ts"],
        errors="coerce",
    )
    replacement_time = to_datetime(
        artifact.edges["replacement_submit_ts"],
        errors="coerce",
    )
    return bool(
        cancel_time.notna().all()
        and replacement_time.notna().all()
        and cancel_time.dt.time.lt(end_time).all()
        and replacement_time.dt.time.lt(end_time).all()
    )


def _aggressive_cluster_artifact(
    artifacts: SharedArtifacts, params: ScoreParameters, *, specification_id: str
) -> AggressiveClusterArtifact:
    workspace = current_scoring_workspace()
    key = cluster_cache_key(params, specification_id=specification_id)

    def build() -> AggressiveClusterArtifact:
        from .formal_chains import aggressive_cluster_schema
        return build_aggressive_clusters(
            artifacts.lifecycle,
            artifacts.event_prestate,
            theta_wall_seconds=params.theta_wall_seconds,
            theta_events=params.theta_events,
            theta_qty=params.theta_qty,
            p=params.p,
            c_depth_consumption=params.c_depth_consumption,
            c_state_response_ratio=params.c_state_response_ratio,
            order_prestate_by_id=_shared_order_prestate(artifacts),
            schema_version=aggressive_cluster_schema(specification_id),
        )

    if workspace is None:
        return build()
    return workspace.get_or_compute("cluster", key, build, phase="cluster")


def _cluster_score_columns(artifact, params, workspace):
    from .formal_stock_score_matrix import component_scores
    def build():
        values = component_scores(artifact.clusters, 'cluster', params)
        values.setflags(write=False)
        return values
    return workspace.get_or_compute('order_projection',
        ('cluster_score_matrix', id(artifact), float(params.theta_chain_length)), build)


def _component_score_values(values, component_ids):
    if isinstance(values, np.ndarray):
        if values.dtype != np.float64 or values.shape != (len(component_ids),):
            raise ValueError('component score vector differs from the component axis')
        return values
    return np.fromiter((float(values.get(component_id, math.nan)) for component_id in component_ids),
        dtype=np.float64, count=len(component_ids))


def _chain_output(
    artifacts: SharedArtifacts,
    name: str,
    artifact: ChainArtifact,
    score_by_chain: dict[str, float],
) -> ScorerOutput:
    order_ids, _ = _order_axis(artifacts)
    component_ids, component_positions, membership_positions = (
        _component_membership_projection(
            artifacts,
            artifact,
            component_kind="chain",
        )
    )
    component_scores = _component_score_values(score_by_chain, component_ids)
    scores = np.zeros(len(order_ids), dtype=np.float64)
    finite = np.isfinite(component_scores)
    selected = finite[component_positions]
    if np.any(selected):
        np.maximum.at(
            scores,
            membership_positions[selected],
            component_scores[component_positions[selected]],
        )
    unavailable = ~finite[component_positions]
    if np.any(unavailable):
        scores[
            np.unique(membership_positions[unavailable])
        ] = math.nan
    return ScorerOutput(
        scores=pd.Series(
            scores,
            index=pd.Index(order_ids, name="order_id"),
            dtype="float64",
            name=name,
        ),
        horizon_anchors=_chain_horizon_anchors(
            artifacts,
            artifact,
        ).rename("chain_end_ts"),
    )


def _chain_output_with_anchors(
    artifacts: SharedArtifacts,
    name: str,
    artifact: ChainArtifact,
    score_by_chain: dict[str, float],
    anchor_by_chain: dict[str, pd.Timestamp],
) -> ScorerOutput:
    order_ids, positions = _order_axis(artifacts)
    evidence: list[
        tuple[tuple[int, ...], float, pd.Timestamp, str]
    ] = []
    unavailable: set[int] = set()
    for chain in artifact.chains.itertuples(index=False):
        ids = tuple(int(value) for value in chain.order_ids)
        score = float(score_by_chain.get(str(chain.chain_id), math.nan))
        anchor = anchor_by_chain.get(str(chain.chain_id))
        if not math.isfinite(score) or anchor is None:
            unavailable.update(ids)
            continue
        evidence.append(
            (
                ids,
                score,
                pd.Timestamp(anchor),
                f"{name}:{chain.chain_id}",
            )
        )
    scores, anchors = _assign_flat_evidence(
        order_ids,
        evidence,
        base_anchors=np.full(
            len(order_ids),
            np.datetime64("NaT", "ns"),
            dtype="datetime64[ns]",
        ),
    )
    for order_id in unavailable:
        scores[positions[order_id]] = math.nan
    index = pd.Index(order_ids, name="order_id")
    return ScorerOutput(
        scores=pd.Series(
            scores,
            index=index,
            dtype="float64",
            name=name,
        ),
        horizon_anchors=pd.Series(
            anchors,
            index=index,
            name="chain_end_ts",
        ),
    )


def _all_nan_output(
    artifacts: SharedArtifacts, name: str, anchor_name: str
) -> ScorerOutput:
    ids = [int(value) for value in artifacts.lifecycle["order_id"]]
    return ScorerOutput(
        scores=pd.Series(math.nan, index=ids, name=name, dtype="float64").rename_axis(
            "order_id"
        ),
        horizon_anchors=pd.Series(pd.NaT, index=ids, name=anchor_name).rename_axis(
            "order_id"
        ),
    )


def _matched_component_output(
    artifacts: SharedArtifacts, name: str, matched: pd.DataFrame
) -> ScorerOutput:
    if _native_pair_evidence(matched, "cancel_ts"):
        output = _pair_evidence_output(artifacts, name, matched, reject_nonfinite=True)
        if matched.empty:
            return output
        missing = matched["edge_score"].isna().to_numpy()
        if missing.any():
            scores = output.scores.copy()
            for oid in set(matched.loc[missing, ["cancel_order_id", "replacement_order_id"]].to_numpy().ravel()):
                scores.loc[int(oid)] = math.nan
            return ScorerOutput(scores=scores, horizon_anchors=output.horizon_anchors)
        return output
    evidence: list[tuple[tuple[int, ...], float, pd.Timestamp, str]] = []
    unavailable: set[int] = set()
    for row in matched.itertuples(index=False):
        ids = (int(row.cancel_order_id), int(row.replacement_order_id))
        if pd.isna(row.edge_score):
            unavailable.update(ids)
            continue
        evidence.append(
            (
                ids,
                float(row.edge_score),
                pd.Timestamp(row.cancel_ts),
                f"{name}:{int(row.cancel_seq)}",
            )
        )
    output = _evidence_output(artifacts, name, evidence)
    result = output.scores.copy()
    for order_id in unavailable:
        result.loc[order_id] = math.nan
    return ScorerOutput(scores=result, horizon_anchors=output.horizon_anchors)


def _chain_node_output(
    artifacts: SharedArtifacts,
    name: str,
    artifact: ChainArtifact,
    scores: pd.Series,
) -> ScorerOutput:
    result = pd.to_numeric(scores, errors="coerce").astype("float64").rename(name)
    result.index = pd.Index([int(value) for value in result.index], name="order_id")
    return ScorerOutput(
        scores=result,
        horizon_anchors=_chain_horizon_anchors(
            artifacts,
            artifact,
        ).rename("chain_end_ts"),
    )


def _chain_horizon_anchors(
    artifacts: SharedArtifacts,
    artifact: ChainArtifact,
) -> pd.Series:
    """Build the immutable chain anchor vector once per stock-day."""

    workspace = current_scoring_workspace()
    key = ("chain_horizon_anchors_v1", id(artifact))

    def build() -> pd.Series:
        projected = _component_anchor_array(artifacts.lifecycle, artifact.chains, "chain")
        if projected is not None:
            return projected
        anchors: dict[int, pd.Timestamp | pd.NaT] = {}
        columns = [name for name in ("order_id", "submit_ts", "last_cancel_ts", "terminal_ts")
            if name in artifacts.lifecycle]
        for row in artifacts.lifecycle.loc[:, columns].itertuples(index=False):
            order_id = int(row.order_id)
            if not pd.isna(getattr(row, "last_cancel_ts", pd.NaT)):
                anchors[order_id] = pd.Timestamp(row.last_cancel_ts)
            elif not pd.isna(getattr(row, "terminal_ts", pd.NaT)):
                anchors[order_id] = pd.Timestamp(row.terminal_ts)
            else:
                anchors[order_id] = pd.Timestamp(row.submit_ts)
        for chain in artifact.chains.itertuples(index=False):
            end = (
                pd.Timestamp(chain.chain_end_ts)
                if not pd.isna(chain.chain_end_ts)
                else pd.NaT
            )
            for order_id in chain.order_ids:
                anchors[int(order_id)] = end
        return pd.Series(
            anchors,
            name="chain_end_ts",
        ).rename_axis("order_id")

    if workspace is None:
        return build()
    return workspace.get_or_compute("order_projection", key, build)


def _aggressive_cluster_output(
    artifacts: SharedArtifacts,
    name: str,
    artifact: AggressiveClusterArtifact,
    score_by_cluster: dict[str, float],
) -> ScorerOutput:
    order_ids, _ = _order_axis(artifacts)
    component_ids, component_positions, membership_positions = (
        _component_membership_projection(
            artifacts,
            artifact,
            component_kind="cluster",
        )
    )
    component_scores = _component_score_values(score_by_cluster, component_ids)
    scores = np.zeros(len(order_ids), dtype=np.float64)
    finite = np.isfinite(component_scores)
    selected = finite[component_positions]
    if np.any(selected):
        np.maximum.at(
            scores,
            membership_positions[selected],
            component_scores[component_positions[selected]],
        )
    unavailable = ~finite[component_positions]
    if np.any(unavailable):
        scores[
            np.unique(membership_positions[unavailable])
        ] = math.nan
    return ScorerOutput(
        scores=pd.Series(
            scores,
            index=pd.Index(order_ids, name="order_id"),
            dtype="float64",
            name=name,
        ),
        horizon_anchors=_cluster_horizon_anchors(
            artifacts,
            artifact,
        ).rename("cluster_end_ts"),
    )


def _component_membership_projection(
    artifacts: SharedArtifacts,
    artifact: ChainArtifact | AggressiveClusterArtifact,
    *,
    component_kind: str,
) -> tuple[tuple[str, ...], np.ndarray, np.ndarray]:
    """Cache component-to-lifecycle positions shared by related scorers."""

    if component_kind not in {"chain", "cluster"}:
        raise ValueError("component kind must be chain or cluster")
    workspace = current_scoring_workspace()
    key = (
        "component_membership_projection_v1",
        component_kind,
        id(artifact),
    )

    def build() -> tuple[tuple[str, ...], np.ndarray, np.ndarray]:
        _, positions = _order_axis(artifacts)
        frame = (
            artifact.chains
            if component_kind == "chain"
            else artifact.clusters
        )
        id_column = (
            "chain_id"
            if component_kind == "chain"
            else "cluster_id"
        )
        component_ids = tuple(map(str, frame[id_column].to_numpy()))
        paths = frame['order_ids'].to_numpy()
        lengths = np.fromiter(map(len, paths), dtype=np.int64, count=len(paths))
        component_position_array = np.repeat(np.arange(len(paths), dtype=np.int64), lengths)
        membership_position_array = np.fromiter(
            (positions[int(order_id)] for path in paths for order_id in path),
            dtype=np.int64, count=int(lengths.sum()))
        component_position_array.setflags(write=False)
        membership_position_array.setflags(write=False)
        return (
            tuple(component_ids),
            component_position_array,
            membership_position_array,
        )

    if workspace is None:
        return build()
    return workspace.get_or_compute(
        "order_projection",
        key,
        build,
    )


def _cluster_horizon_anchors(
    artifacts: SharedArtifacts,
    artifact: AggressiveClusterArtifact,
) -> pd.Series:
    workspace = current_scoring_workspace()
    key = ("cluster_horizon_anchors_v1", id(artifact))

    def build() -> pd.Series:
        projected = _component_anchor_array(artifacts.lifecycle, artifact.clusters, "cluster")
        if projected is not None:
            return projected
        anchors = {
            int(row.order_id): pd.Timestamp(row.submit_ts)
            for row in artifacts.lifecycle.loc[:, ["order_id", "submit_ts"]].itertuples(index=False)
        }
        for cluster in artifact.clusters.itertuples(index=False):
            end = pd.Timestamp(cluster.cluster_end_ts)
            for order_id in cluster.order_ids:
                anchors[int(order_id)] = end
        return pd.Series(
            anchors,
            name="cluster_end_ts",
        ).rename_axis("order_id")

    if workspace is None:
        return build()
    return workspace.get_or_compute("order_projection", key, build)


def _component_anchor_array(lifecycle, components, kind):
    """Project native timestamp anchors without expanding unrelated ledger fields."""
    end_column = kind + "_end_ts"
    columns = ["submit_ts"]
    if kind == "chain":
        columns += [name for name in ("terminal_ts", "last_cancel_ts") if name in lifecycle]
    if (lifecycle.empty or lifecycle["order_id"].dtype != np.dtype("int64")
            or lifecycle["order_id"].duplicated().any()
            or any(lifecycle[name].dtype != np.dtype("datetime64[ns]") for name in columns)
            or (not components.empty and components[end_column].dtype != np.dtype("datetime64[ns]"))):
        return None
    axis = pd.Index(lifecycle["order_id"].to_numpy(copy=False), name="order_id")
    values = lifecycle["submit_ts"].to_numpy(copy=True)
    for name in columns[1:]:
        candidate = lifecycle[name].to_numpy(copy=False)
        present = ~np.isnat(candidate)
        values[present] = candidate[present]
    if not components.empty:
        ends = components[end_column].to_numpy(copy=False)
        lengths = np.fromiter((len(members) for members in components["order_ids"]),
            dtype=np.int64, count=len(components))
        try:
            members = np.fromiter((int(value) for group in components["order_ids"] for value in group),
                dtype=np.int64, count=int(lengths.sum()))
        except OverflowError:
            return None
        positions = axis.get_indexer(members)
        if np.any(positions < 0):
            return None
        # put visits memberships in component order, preserving the last anchor
        # when an order belongs to more than one component.
        values.put(positions, np.repeat(ends, lengths))
    if np.isnat(values).all():
        return None
    return pd.Series(values, index=axis, name=end_column)


def _chain_marketability_path(
    artifacts: SharedArtifacts,
    order_ids: tuple[int, ...],
    params: ScoreParameters,
) -> list[float]:
    marketability_by_order = _marketability_by_order(artifacts, params)
    return [
        marketability_by_order.get(int(order_id), math.nan)
        for order_id in order_ids
    ]


def _marketability_by_order(
    artifacts: SharedArtifacts,
    params: ScoreParameters,
) -> Mapping[int, float]:
    """Compute each order's marketability at most once per parameter tuple."""

    workspace = current_scoring_workspace()
    key = (
        id(
            artifacts.pair_stock_context
            if isinstance(artifacts.pair_stock_context, PairStockContext)
            else artifacts
        ),
        float(params.theta_marketability_ticks),
    )

    def build() -> dict[int, float]:
        lifecycle = artifacts.lifecycle
        from .visible_candidate_policy import active_policy
        visibility = active_policy()
        if visibility is not None and getattr(visibility, 'version', 2) == 1:
            return dict(zip(lifecycle.order_id.astype('int64'), visibility.v1_marketability(lifecycle.order_id)))
        context = artifacts.pair_stock_context
        if not isinstance(context, PairStockContext):
            return {
                int(row.order_id): _marketability_for_order(
                    artifacts, row, params
                )
                for row in lifecycle.itertuples(index=False)
            }
        order_ids = pd.to_numeric(
            lifecycle["order_id"], errors="raise"
        ).to_numpy(dtype=np.int64)
        sides = lifecycle["side"].astype(str).to_numpy()
        kinds = (
            normalized_text(lifecycle["ord_type"].astype(str), strip=True).to_numpy()
        )
        submit_prices = pd.to_numeric(
            lifecycle["submit_price_tick"], errors="coerce"
        ).to_numpy(dtype=np.float64)
        bid_by_order = _order_prestate_numeric_by_order(
            artifacts,
            "best_bid_tick_pre",
        )
        ask_by_order = _order_prestate_numeric_by_order(
            artifacts,
            "best_ask_tick_pre",
        )
        bids = np.fromiter(
            (
                bid_by_order.get(int(order_id), math.nan)
                for order_id in order_ids
            ),
            dtype=np.float64,
            count=len(order_ids),
        )
        asks = np.fromiter(
            (
                ask_by_order.get(int(order_id), math.nan)
                for order_id in order_ids
            ),
            dtype=np.float64,
            count=len(order_ids),
        )
        valid_side = np.isin(sides, ("B", "S"))
        result = np.full(len(order_ids), np.nan, dtype=np.float64)
        market_orders = valid_side & np.isin(kinds, ("M", "V"))
        result[market_orders] = 1.0
        opponent = np.where(sides == "B", asks, bids)
        same_best = np.where(sides == "B", bids, asks)
        effective = np.where(kinds == "L", submit_prices, same_best)
        soft_orders = (
            valid_side
            & np.isin(kinds, ("L", "U"))
            & np.isfinite(opponent)
            & (opponent > 0.0)
            & np.isfinite(effective)
            & (effective > 0.0)
        )
        adverse_gap_raw = np.where(
            sides == "B",
            np.maximum(opponent - effective, 0.0),
            np.maximum(effective - opponent, 0.0),
        )
        adverse_gap = np.full(len(order_ids), np.nan, dtype=np.float64)
        adverse_gap[soft_orders] = raw_gaps_to_ticks(
            adverse_gap_raw[soft_orders],
            _raw_units_per_tick(artifacts),
        )
        result[soft_orders] = positive_exponential_decay_array(
            adverse_gap[soft_orders],
            theta=float(params.theta_marketability_ticks),
        )
        if artifacts.input_options.public_order_behavior:
            initial = lifecycle.visible_initial_quantity.to_numpy(np.int64) > 0
            result[initial] = 1.0
        return {
            int(order_id): float(value)
            for order_id, value in zip(order_ids, result, strict=True)
        }

    if workspace is None:
        return build()
    return workspace.get_or_compute("order_projection", key, build)


def _execution_speed_by_order(
    artifacts: SharedArtifacts,
    params: ScoreParameters,
) -> Mapping[int, float]:
    workspace = current_scoring_workspace()
    key = (
        "execution_speed_v1",
        id(
            artifacts.pair_stock_context
            if isinstance(artifacts.pair_stock_context, PairStockContext)
            else artifacts
        ),
        float(params.theta_wall_seconds),
        float(params.theta_events),
        float(params.p),
    )

    def build() -> dict[int, float]:
        (
            order_ids,
            submitted,
            start_ns,
            start_seq,
            event_order_positions,
            event_qty,
            event_ns,
            event_seq,
        ) = _execution_speed_projection(artifacts)
        order_count = len(order_ids)
        result = np.full(order_count, np.nan, dtype=np.float64)
        valid_submitted = np.isfinite(submitted) & (submitted > 0.0)
        result[valid_submitted] = 0.0
        if len(event_order_positions):
            positions = event_order_positions
            event_start_ns = start_ns[positions]
            event_start_seq = start_seq[positions]
            valid_event_inputs = (
                np.isfinite(event_qty)
                & (event_qty >= 0.0)
                & (event_ns != np.iinfo(np.int64).min)
                & (event_start_ns != np.iinfo(np.int64).min)
                & np.isfinite(event_seq)
                & np.isfinite(event_start_seq)
            )
            start_days = np.floor_divide(
                event_start_ns,
                86_400_000_000_000,
            )
            end_days = np.floor_divide(event_ns, 86_400_000_000_000)
            start_wall_ns = event_start_ns - (
                start_days * 86_400_000_000_000
            )
            end_wall_ns = event_ns - (end_days * 86_400_000_000_000)
            window = default_factor_window_spec()
            window_start_ns = (
                (
                    window.evidence_start.hour * 3600
                    + window.evidence_start.minute * 60
                    + window.evidence_start.second
                )
                * 1_000_000_000
                + window.evidence_start.microsecond * 1000
            )
            window_end_ns = (
                (
                    window.evidence_end_exclusive.hour * 3600
                    + window.evidence_end_exclusive.minute * 60
                    + window.evidence_end_exclusive.second
                )
                * 1_000_000_000
                + window.evidence_end_exclusive.microsecond * 1000
            )
            within_boundary = valid_event_inputs & (
                (start_days == end_days)
                & (start_wall_ns >= window_start_ns)
                & (start_wall_ns < window_end_ns)
                & (end_wall_ns >= window_start_ns)
                & (end_wall_ns < window_end_ns)
            )
            invalid_order = np.zeros(order_count, dtype=bool)
            np.logical_or.at(
                invalid_order,
                positions,
                ~valid_event_inputs,
            )
            valid_positions = positions[valid_event_inputs]
            if len(valid_positions):
                kernels = np.zeros(
                    int(np.count_nonzero(valid_event_inputs)),
                    dtype=np.float64,
                )
                within_valid = within_boundary[valid_event_inputs]
                if np.any(within_valid):
                    input_start_ns = event_start_ns[valid_event_inputs]
                    input_event_ns = event_ns[valid_event_inputs]
                    input_start_seq = event_start_seq[valid_event_inputs]
                    input_event_seq = event_seq[valid_event_inputs]
                    kernels[within_valid] = _response_time_kernel_hybrid_exact_array(
                        shock_timestamps_ns=input_start_ns[within_valid],
                        action_timestamps_ns=input_event_ns[within_valid],
                        shock_sequences=input_start_seq[within_valid],
                        action_sequences=input_event_seq[within_valid],
                        theta_wall_seconds=params.theta_wall_seconds,
                        theta_events=params.theta_events,
                        p=params.p,
                        boundary_start_ts_ns=np.iinfo(np.int64).min,
                        boundary_end_ts_ns=np.iinfo(np.int64).max,
                    )
                traded = np.zeros(order_count, dtype=np.float64)
                weighted = np.zeros(order_count, dtype=np.float64)
                np.add.at(
                    traded,
                    valid_positions,
                    event_qty[valid_event_inputs],
                )
                np.add.at(
                    weighted,
                    valid_positions,
                    event_qty[valid_event_inputs] * kernels,
                )
                result[valid_submitted] = (
                    weighted[valid_submitted] / submitted[valid_submitted]
                )
                invalid_order |= traded > submitted
            result[invalid_order] = np.nan
        return {
            int(order_id): float(value)
            for order_id, value in zip(order_ids, result, strict=True)
        }

    if workspace is None:
        return build()
    return workspace.get_or_compute("order_projection", key, build)


def _native_execution_event_arrays(events):
    from .formal_array_native import current_array_native_execution
    settings = current_array_native_execution()
    if settings.enabled and settings.trade_payload_manifest and len(events) >= settings.trade_execution_minimum_events:
        from .formal_trade_payload_native import load_trade_payload_library
        result = load_trade_payload_library(settings.trade_payload_manifest).execution_arrays(events)
        if result is not None:
            return result
    return _native_execution_event_arrays_python(events)


def _native_execution_event_arrays_python(events):
    """只对规范化的整数与无时区时间生成数组，其余交给通用解析器。"""
    if len(events) < 128:
        return None
    quantities = [event.get("qty") for event in events]
    sequences = [event.get("seq") for event in events]
    timestamps = [event.get("ts") for event in events]
    if (set(map(type, quantities)) != {int} or set(map(type, sequences)) != {int}
            or set(map(type, timestamps)) != {pd.Timestamp}
            or min(quantities) < -(2**63) or max(quantities) >= 2**63
            or min(sequences) < -(2**63) or max(sequences) >= 2**63
            or any(value.tzinfo is not None for value in timestamps)):
        return None
    try:
        times = np.fromiter((value.value for value in timestamps), dtype=np.int64,
            count=len(timestamps))
    except (ValueError, OverflowError):
        return None
    return np.asarray(quantities, dtype=np.float64), times, np.asarray(sequences, dtype=np.float64)


def _execution_speed_projection(
    artifacts: SharedArtifacts,
) -> tuple[
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
]:
    workspace = current_scoring_workspace()
    context = artifacts.pair_stock_context
    identity = context if isinstance(context, PairStockContext) else artifacts
    key = ("execution_speed_projection_v1", id(identity))

    def build() -> tuple[
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
        np.ndarray,
    ]:
        lifecycle = artifacts.lifecycle
        order_ids = pd.to_numeric(
            lifecycle["order_id"],
            errors="raise",
        ).to_numpy(dtype=np.int64)
        submitted = pd.to_numeric(
            lifecycle["submit_qty"],
            errors="coerce",
        ).to_numpy(dtype=np.float64)
        start_ns = to_datetime(
            lifecycle["submit_ts"],
            errors="coerce",
        ).to_numpy(dtype="datetime64[ns]").view(np.int64)
        start_seq = pd.to_numeric(
            lifecycle["submit_seq"],
            errors="coerce",
        ).to_numpy(dtype=np.float64)
        events_by_order = tuple(
            _event_dicts(value) for value in lifecycle["trade_events"]
        )
        event_counts = np.fromiter(
            (len(events) for events in events_by_order),
            dtype=np.int64,
            count=len(events_by_order),
        )
        event_order_positions = np.repeat(
            np.arange(len(order_ids), dtype=np.int64),
            event_counts,
        )
        events = tuple(
            event
            for order_events in events_by_order
            for event in order_events
        )
        native_events = _native_execution_event_arrays(events)
        if native_events is not None:
            event_qty, event_ns, event_seq = native_events
        elif events:
            event_qty = pd.to_numeric(
                pd.Series(
                    (event.get("qty") for event in events),
                    dtype="object",
                ),
                errors="coerce",
            ).to_numpy(dtype=np.float64)
            event_ns = to_datetime(
                pd.Series(
                    (event.get("ts") for event in events),
                    dtype="object",
                ),
                errors="coerce",
            ).to_numpy(dtype="datetime64[ns]").view(np.int64)
            event_seq = pd.to_numeric(
                pd.Series(
                    (event.get("seq") for event in events),
                    dtype="object",
                ),
                errors="coerce",
            ).to_numpy(dtype=np.float64)
        else:
            event_qty = np.empty(0, dtype=np.float64)
            event_ns = np.empty(0, dtype=np.int64)
            event_seq = np.empty(0, dtype=np.float64)
        for values in (
            order_ids,
            submitted,
            start_ns,
            start_seq,
            event_order_positions,
            event_qty,
            event_ns,
            event_seq,
        ):
            values.setflags(write=False)
        return (
            order_ids,
            submitted,
            start_ns,
            start_seq,
            event_order_positions,
            event_qty,
            event_ns,
            event_seq,
        )

    if workspace is None:
        return build()
    return workspace.get_or_compute("order_projection", key, build)


def _order_prestate_numeric_by_order(
    artifacts: SharedArtifacts,
    column: str,
) -> Mapping[int, float]:
    workspace = current_scoring_workspace()
    context = artifacts.pair_stock_context
    identity = context if isinstance(context, PairStockContext) else artifacts
    key = ("order_prestate_numeric_v1", id(identity), str(column))

    def build() -> dict[int, float]:
        if isinstance(context, PairStockContext):
            lookup = context.order_prestate
            raw = lookup.columns.get(str(column))
            if raw is None:
                return {}
            numeric = pd.to_numeric(
                pd.Series(raw),
                errors="coerce",
            ).to_numpy(dtype=np.float64)
            return {
                int(order_id): float(value)
                for order_id, value in zip(
                    lookup.key_values,
                    numeric,
                    strict=True,
                )
            }
        result: dict[int, float] = {}
        for order_id in artifacts.lifecycle["order_id"]:
            value = _prestate_for_order(artifacts, int(order_id))
            if value is None:
                continue
            number = _optional_signed(value.get(str(column)))
            if number is not None:
                result[int(order_id)] = number
        return result

    if workspace is None:
        return build()
    return workspace.get_or_compute("order_projection", key, build)


def _mapping_values_for_lifecycle(
    artifacts: SharedArtifacts,
    values_by_order: Mapping[int, float],
) -> np.ndarray:
    order_ids = artifacts.lifecycle["order_id"].to_numpy(
        dtype=np.int64,
        copy=False,
    )
    return np.fromiter(
        (
            values_by_order.get(int(order_id), math.nan)
            for order_id in order_ids
        ),
        dtype=np.float64,
        count=len(order_ids),
    )


def _connected_link_evidence(
    links: list[tuple[int, int, float, pd.Timestamp]],
    length_scale: float,
    source: str,
) -> list[tuple[tuple[int, ...], float, pd.Timestamp, str]]:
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

    for old, new, _, _ in links:
        union(old, new)
    by_component: dict[int, list[tuple[int, int, float, pd.Timestamp]]] = {}
    for link in links:
        by_component.setdefault(find(link[0]), []).append(link)
    evidence: list[tuple[tuple[int, ...], float, pd.Timestamp, str]] = []
    for number, component in enumerate(by_component.values(), start=1):
        ids = tuple(
            dict.fromkeys(
                value
                for old, new, _, _ in component
                for value in (int(old), int(new))
            )
        )
        quality = _geometric_mean([float(link[2]) for link in component])
        score = quality * sat(max(len(ids) - 1, 0), c=length_scale)
        evidence.append(
            (
                ids,
                score,
                max(pd.Timestamp(link[3]) for link in component),
                f"{source}:{number}",
            )
        )
    return evidence


def _best_pair_score_by_order(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> dict[int, float]:
    if artifacts.pair_candidates.empty:
        return {}
    matched = _collect_local_best_pair_edges(
        artifacts, params, include_price=True
    )
    best: dict[int, float] = {}
    for edge in matched.itertuples(index=False):
        score = float(edge.edge_score)
        for order_id in (int(edge.cancel_order_id), int(edge.replacement_order_id)):
            best[order_id] = max(best.get(order_id, 0.0), score)
    return best


def _matched_pair_output(
    artifacts: SharedArtifacts,
    name: str,
    edges: pd.DataFrame,
    params: ScoreParameters,
) -> ScorerOutput:
    matched = (
        edges
        if edges.attrs.get("formal_matching_mode") == params.matching
        else match_candidate_edges(edges, mode=params.matching)
    )
    return _pair_evidence_output(artifacts, name, matched)


def _native_pair_evidence(frame, anchor_column):
    if frame.empty:
        return True
    return (frame["edge_score"].dtype == np.dtype("float64")
        and frame["cancel_order_id"].dtype == np.dtype("int64")
        and frame["replacement_order_id"].dtype == np.dtype("int64")
        and frame[anchor_column].dtype == np.dtype("datetime64[ns]"))


def _pair_evidence_output(artifacts, name, matched, *, anchor_column="cancel_ts", reject_nonfinite=False):
    order_ids, _ = _order_axis(artifacts)
    order_index = pd.Index(order_ids, dtype="int64")
    scores = np.zeros(len(order_ids), dtype=np.float64)
    anchors = _pair_base_horizon_anchors(artifacts).copy()
    if not matched.empty:
        edge_scores = pd.to_numeric(
            matched["edge_score"],
            errors="coerce",
        ).to_numpy(dtype=np.float64, copy=False)
        finite = np.isfinite(edge_scores)
        if reject_nonfinite and np.any(~finite & ~np.isnan(edge_scores)):
            raise ValueError("evidence score must be inside [0, 1]")
        invalid = finite & ((edge_scores < 0.0) | (edge_scores > 1.0))
        if np.any(invalid):
            raise ValueError("evidence score must be inside [0, 1]")
        if np.any(finite):
            edge_scores = edge_scores[finite]
            cancel_ids = pd.to_numeric(
                matched.loc[finite, "cancel_order_id"],
                errors="raise",
            ).to_numpy(dtype=np.int64, copy=False)
            replacement_ids = pd.to_numeric(
                matched.loc[finite, "replacement_order_id"],
                errors="raise",
            ).to_numpy(dtype=np.int64, copy=False)
            edge_anchor_ns = (
                to_datetime(
                    matched.loc[finite, anchor_column],
                    errors="coerce",
                )
                .to_numpy(dtype="datetime64[ns]", copy=False)
                .view(np.int64)
            )
            evidence_ids = np.concatenate((cancel_ids, replacement_ids))
            evidence_positions = order_index.get_indexer(evidence_ids)
            unknown_mask = evidence_positions < 0
            if np.any(unknown_mask):
                raise KeyError(
                    "evidence references unknown order ids: "
                    f"{sorted(set(evidence_ids[unknown_mask].tolist()))}"
                )
            evidence_scores = np.concatenate((edge_scores, edge_scores))
            evidence_anchor_ns = np.concatenate(
                (edge_anchor_ns, edge_anchor_ns)
            )
            np.maximum.at(scores, evidence_positions, evidence_scores)

            winning = evidence_scores == scores[evidence_positions]
            nat_ns = np.datetime64("NaT", "ns").view(np.int64)
            winning_anchor_ns = np.full(
                len(order_ids),
                nat_ns,
                dtype=np.int64,
            )
            np.maximum.at(
                winning_anchor_ns,
                evidence_positions[winning],
                evidence_anchor_ns[winning],
            )
            touched = np.zeros(len(order_ids), dtype=bool)
            touched[evidence_positions] = True
            anchor_ns = anchors.view(np.int64)
            positive = touched & (scores > 0.0)
            anchor_ns[positive] = winning_anchor_ns[positive]
            zero = touched & ~positive
            replace_zero = zero & (
                (anchor_ns == nat_ns)
                | (winning_anchor_ns > anchor_ns)
            )
            anchor_ns[replace_zero] = winning_anchor_ns[replace_zero]

    index = pd.Index(order_ids, name="order_id")
    return ScorerOutput(
        scores=pd.Series(
            scores,
            index=index,
            dtype="float64",
            name=name,
        ),
        horizon_anchors=pd.Series(
            anchors,
            index=index,
            name="pair_cancel_ts",
        ),
    )


def _evidence_output(
    artifacts: SharedArtifacts,
    name: str,
    evidence: list[tuple[tuple[int, ...], float, pd.Timestamp, str]],
) -> ScorerOutput:
    order_ids, _ = _order_axis(artifacts)
    anchors = _pair_base_horizon_anchors(artifacts).copy()
    scores, anchors = _assign_flat_evidence(
        order_ids,
        evidence,
        base_anchors=anchors,
    )
    index = pd.Index(order_ids, name="order_id")
    return ScorerOutput(
        scores=pd.Series(
            scores,
            index=index,
            dtype="float64",
            name=name,
        ),
        horizon_anchors=pd.Series(
            anchors,
            index=index,
            name="pair_cancel_ts",
        ),
    )


def _assign_flat_evidence(
    order_ids: tuple[int, ...] | list[int],
    evidence: list[tuple[tuple[int, ...], float, pd.Timestamp, str]],
    *,
    base_anchors: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """Assign max-score/latest-anchor evidence without Python per-order loops."""

    flat_ids: list[int] = []
    flat_scores: list[float] = []
    flat_anchor_ns: list[int] = []
    for ids, raw_score, anchor, _ in evidence:
        score = float(raw_score)
        if math.isnan(score):
            continue
        if not math.isfinite(score) or not 0.0 <= score <= 1.0:
            raise ValueError("evidence score must be inside [0, 1]")
        unique_ids = tuple(dict.fromkeys(int(value) for value in ids))
        if not unique_ids:
            raise ValueError(
                "evidence assignment requires at least one order_id"
            )
        anchor_ns = int(pd.Timestamp(anchor).value)
        flat_ids.extend(unique_ids)
        flat_scores.extend([score] * len(unique_ids))
        flat_anchor_ns.extend([anchor_ns] * len(unique_ids))

    scores = np.zeros(len(order_ids), dtype=np.float64)
    anchors = np.asarray(
        base_anchors,
        dtype="datetime64[ns]",
    ).copy()
    if not flat_ids:
        return scores, anchors

    evidence_ids = np.asarray(flat_ids, dtype=np.int64)
    evidence_scores = np.asarray(flat_scores, dtype=np.float64)
    evidence_anchor_ns = np.asarray(flat_anchor_ns, dtype=np.int64)
    positions = pd.Index(
        np.asarray(order_ids, dtype=np.int64),
        dtype="int64",
    ).get_indexer(evidence_ids)
    unknown = positions < 0
    if np.any(unknown):
        raise KeyError(
            "evidence references unknown order ids: "
            f"{sorted(set(evidence_ids[unknown].tolist()))}"
        )
    np.maximum.at(scores, positions, evidence_scores)
    winning = evidence_scores == scores[positions]
    nat_ns = int(pd.NaT.value)
    winning_anchor_ns = np.full(
        len(order_ids),
        nat_ns,
        dtype=np.int64,
    )
    np.maximum.at(
        winning_anchor_ns,
        positions[winning],
        evidence_anchor_ns[winning],
    )
    touched = np.zeros(len(order_ids), dtype=bool)
    touched[positions] = True
    anchor_ns = anchors.view(np.int64)
    positive = touched & (scores > 0.0)
    anchor_ns[positive] = winning_anchor_ns[positive]
    zero = touched & ~positive
    replace_zero = zero & (
        (anchor_ns == nat_ns)
        | (winning_anchor_ns > anchor_ns)
    )
    anchor_ns[replace_zero] = winning_anchor_ns[replace_zero]
    return scores, anchors


def _order_axis(
    artifacts: SharedArtifacts,
) -> tuple[tuple[int, ...], Mapping[int, int]]:
    workspace = current_scoring_workspace()
    identity = (
        artifacts.pair_stock_context
        if isinstance(artifacts.pair_stock_context, PairStockContext)
        else artifacts
    )
    key = ("order_axis_v1", id(identity))

    def build() -> tuple[tuple[int, ...], Mapping[int, int]]:
        order_ids = tuple(int(value) for value in artifacts.lifecycle["order_id"])
        if len(set(order_ids)) != len(order_ids):
            raise ValueError("formal scorer lifecycle requires unique order_id")
        return (
            order_ids,
            MappingProxyType(
                {order_id: position for position, order_id in enumerate(order_ids)}
            ),
        )

    if workspace is None:
        return build()
    return workspace.get_or_compute("order_projection", key, build)


def _pair_base_horizon_anchors(
    artifacts: SharedArtifacts,
) -> np.ndarray:
    """Return cached cancellation anchors in lifecycle order."""

    workspace = current_scoring_workspace()
    identity = (
        artifacts.pair_stock_context
        if isinstance(artifacts.pair_stock_context, PairStockContext)
        else artifacts
    )
    key = ("pair_base_horizon_anchors_v1", id(identity))

    def build() -> np.ndarray:
        values = (
            artifacts.lifecycle["last_cancel_ts"]
            if "last_cancel_ts" in artifacts.lifecycle.columns
            else pd.Series(pd.NaT, index=artifacts.lifecycle.index)
        )
        anchors = to_datetime(
            values,
            errors="coerce",
        ).to_numpy(dtype="datetime64[ns]", copy=True)
        anchors.setflags(write=False)
        return anchors

    if workspace is None:
        return build()
    return workspace.get_or_compute("order_projection", key, build)


def _run_evidence_output(
    artifacts: SharedArtifacts,
    name: str,
    evidence: list[tuple[tuple[int, ...], float, pd.Timestamp, str]],
) -> ScorerOutput:
    """Assign run evidence with terminal/trade-aware chain-tail anchors."""

    order_ids = tuple(
        int(value) for value in artifacts.lifecycle["order_id"]
    )
    last_trade = to_datetime(
        artifacts.lifecycle["last_trade_ts"],
        errors="coerce",
    ).to_numpy(dtype="datetime64[ns]", copy=False)
    submitted = to_datetime(
        artifacts.lifecycle["submit_ts"],
        errors="coerce",
    ).to_numpy(dtype="datetime64[ns]", copy=False)
    anchors = np.where(
        np.isnat(last_trade),
        submitted,
        last_trade,
    ).astype("datetime64[ns]", copy=False)
    scores, anchors = _assign_flat_evidence(
        order_ids,
        evidence,
        base_anchors=anchors,
    )
    index = pd.Index(order_ids, name="order_id")
    return ScorerOutput(
        scores=pd.Series(
            scores,
            index=index,
            dtype="float64",
            name=name,
        ),
        horizon_anchors=pd.Series(
            anchors,
            index=index,
            name="chain_end_ts",
        ),
    )


def _best_split_groups(
    artifacts: SharedArtifacts,
    params: ScoreParameters,
    *,
    minimum_size: int,
) -> list[tuple[tuple[int, ...], float, pd.Timestamp, str]]:
    groups = _bounded_grouped_pair_edges(
        artifacts,
        params,
        group_columns=("cancel_order_id", "cancel_seq"),
        sort_columns=(
            "abs_delta_t_seconds",
            "abs_delta_event_count",
            "replacement_submit_seq",
        ),
        deduplicate_columns=("replacement_order_id",),
    )
    if not groups:
        return []
    if isinstance(groups, _BoundedGroupView):
        return _best_split_group_view(
            groups,
            params,
            minimum_size=minimum_size,
        )
    evidence: list[tuple[tuple[int, ...], float, pd.Timestamp, str]] = []
    for key in sorted(groups):
        members = groups[key]
        best: tuple[tuple[int, ...], float, pd.Timestamp, str] | None = None
        start = max(int(minimum_size), 1)
        for size in range(start, len(members) + 1):
            group = members.iloc[:size]
            score = _reallocation_group_score(
                group,
                total_new=float(group["replacement_submit_qty"].sum()),
                total_cancel=float(group["cancel_event_qty"].iloc[0]),
                theta_qty=params.theta_qty,
            )
            if math.isnan(score):
                continue
            order_ids = (
                int(key[0]),
                *tuple(int(value) for value in group["replacement_order_id"]),
            )
            candidate = (
                tuple(dict.fromkeys(order_ids)),
                score,
                pd.Timestamp(group["cancel_ts"].iloc[0]),
                f"split:{int(key[0])}:{int(key[1])}:n={size}",
            )
            if best is None or score > best[1]:
                best = candidate
        if best is not None:
            evidence.append(best)
    return evidence


def _best_merge_groups(
    artifacts: SharedArtifacts,
    params: ScoreParameters,
) -> list[tuple[tuple[int, ...], float, pd.Timestamp, str]]:
    groups = _bounded_grouped_pair_edges(
        artifacts,
        params,
        group_columns=("replacement_order_id",),
        sort_columns=(
            "abs_delta_t_seconds",
            "abs_delta_event_count",
            "cancel_seq",
        ),
        deduplicate_columns=("cancel_order_id", "cancel_seq"),
    )
    if not groups:
        return []
    if isinstance(groups, _BoundedGroupView):
        return _best_merge_group_view(groups, params)
    evidence: list[tuple[tuple[int, ...], float, pd.Timestamp, str]] = []
    for key in sorted(groups):
        replacement_id = key[0]
        members = groups[key]
        best: tuple[tuple[int, ...], float, pd.Timestamp, str] | None = None
        for size in range(2, len(members) + 1):
            group = members.iloc[:size]
            score = _reallocation_group_score(
                group,
                total_new=float(group["replacement_submit_qty"].iloc[0]),
                total_cancel=float(group["cancel_event_qty"].sum()),
                theta_qty=params.theta_qty,
            )
            if math.isnan(score):
                continue
            order_ids = (
                *tuple(int(value) for value in group["cancel_order_id"]),
                int(replacement_id),
            )
            candidate = (
                tuple(dict.fromkeys(order_ids)),
                score,
                to_datetime(group["cancel_ts"]).max(),
                f"merge:{int(replacement_id)}:n={size}",
            )
            if best is None or score > best[1]:
                best = candidate
        if best is not None:
            evidence.append(best)
    return evidence


def _reallocation_group_score_arrays(
    time_similarity: np.ndarray,
    price_similarity: np.ndarray,
    *,
    total_new: float,
    total_cancel: float,
    theta_qty: float,
) -> float:
    if total_new <= 0 or total_cancel <= 0:
        return math.nan
    time_score = _geometric_mean_array_exact(time_similarity)
    price_score = _geometric_mean_array_exact(price_similarity)
    quantity_score = math.exp(
        -abs(math.log((total_new + 1e-12) / (total_cancel + 1e-12)))
        / params_or_positive(theta_qty, "theta_qty")
    )
    return _geometric_mean_three_exact(
        time_score,
        quantity_score,
        price_score,
    )


def _best_group_prefixes_impl(
    starts: np.ndarray,
    ends: np.ndarray,
    time_similarity: np.ndarray,
    price_similarity: np.ndarray,
    replacement_quantities: np.ndarray,
    cancel_quantities: np.ndarray,
    theta_qty: float,
    minimum_size: int,
    merge_mode: bool,
) -> tuple[np.ndarray, np.ndarray]:
    """Exact best prefix scores for bounded split/merge groups."""

    best_scores = np.full(len(starts), -math.inf, dtype=np.float64)
    best_sizes = np.zeros(len(starts), dtype=np.int64)
    for group_position in range(len(starts)):
        start = int(starts[group_position])
        end = int(ends[group_position])
        time_log_sum = 0.0
        price_log_sum = 0.0
        time_zero = False
        price_zero = False
        time_invalid = False
        price_invalid = False
        running_quantity = 0.0
        for position in range(start, end):
            time_value = float(time_similarity[position])
            if not math.isfinite(time_value) or time_value < 0.0:
                time_invalid = True
            elif time_value == 0.0:
                time_zero = True
            else:
                time_log_sum += math.log(time_value)
            price_value = float(price_similarity[position])
            if not math.isfinite(price_value) or price_value < 0.0:
                price_invalid = True
            elif price_value == 0.0:
                price_zero = True
            else:
                price_log_sum += math.log(price_value)
            if merge_mode:
                running_quantity += float(cancel_quantities[position])
                total_new = float(replacement_quantities[start])
                total_cancel = running_quantity
            else:
                running_quantity += float(replacement_quantities[position])
                total_new = running_quantity
                total_cancel = float(cancel_quantities[start])
            size = position - start + 1
            if size < minimum_size or total_new <= 0.0 or total_cancel <= 0.0:
                continue
            if time_invalid or price_invalid:
                continue
            time_score = (
                0.0
                if time_zero
                else math.exp(time_log_sum / float(size))
            )
            price_score = (
                0.0
                if price_zero
                else math.exp(price_log_sum / float(size))
            )
            quantity_score = math.exp(
                -abs(
                    math.log(
                        (total_new + 1e-12) / (total_cancel + 1e-12)
                    )
                )
                / theta_qty
            )
            if time_score == 0.0 or price_score == 0.0:
                score = 0.0
            else:
                score = math.exp(
                    (
                        math.log(time_score)
                        + math.log(quantity_score)
                        + math.log(price_score)
                    )
                    / 3.0
                )
            if score > best_scores[group_position]:
                best_scores[group_position] = score
                best_sizes[group_position] = size
    return best_scores, best_sizes


if njit is not None:
    _best_group_prefixes_numba = njit(cache=True)(_best_group_prefixes_impl)
else:  # pragma: no cover - optimized server runtime installs Numba.
    _best_group_prefixes_numba = None


def _best_split_group_view(
    groups: _BoundedGroupView,
    params: ScoreParameters,
    *,
    minimum_size: int,
) -> list[tuple[tuple[int, ...], float, pd.Timestamp, str]]:
    time_similarity = np.asarray(
        groups.array("time_similarity"), dtype=np.float64
    )
    price_similarity = np.asarray(
        groups.array("price_similarity"), dtype=np.float64
    )
    replacement_quantities = np.asarray(
        groups.array("replacement_submit_qty"), dtype=np.float64
    )
    cancel_quantities = np.asarray(
        groups.array("cancel_event_qty"), dtype=np.float64
    )
    replacement_ids = np.asarray(
        groups.array("replacement_order_id"), dtype=np.int64
    )
    cancel_timestamps = groups.array("cancel_ts")
    evidence: list[
        tuple[tuple[int, ...], float, pd.Timestamp, str]
    ] = []
    start_size = max(int(minimum_size), 1)
    theta_qty = params_or_positive(params.theta_qty, "theta_qty")
    slices = tuple(groups.iter_slices())
    compiled = None
    if _best_group_prefixes_numba is not None and slices:
        compiled = _best_group_prefixes_numba(
            np.asarray([start for _, start, _ in slices], dtype=np.int64),
            np.asarray([end for _, _, end in slices], dtype=np.int64),
            time_similarity,
            price_similarity,
            replacement_quantities,
            cancel_quantities,
            theta_qty,
            start_size,
            False,
        )
    for group_position, (key, start, end) in enumerate(slices):
        length = end - start
        if compiled is not None:
            best_score = float(compiled[0][group_position])
            best_size = int(compiled[1][group_position])
        else:
            time_prefix = _geometric_mean_prefix_exact(
                time_similarity[start:end]
            )
            price_prefix = _geometric_mean_prefix_exact(
                price_similarity[start:end]
            )
            total_new = 0.0
            best_score = -math.inf
            best_size = 0
            for offset in range(length):
                total_new += float(replacement_quantities[start + offset])
                size = offset + 1
                if size < start_size:
                    continue
                quantity_score = math.exp(
                    -abs(
                        math.log(
                            (total_new + 1e-12)
                            / (float(cancel_quantities[start]) + 1e-12)
                        )
                    )
                    / theta_qty
                )
                score = _geometric_mean_three_exact(
                    float(time_prefix[offset]),
                    quantity_score,
                    float(price_prefix[offset]),
                )
                if math.isnan(score):
                    continue
                if score > best_score:
                    best_score = score
                    best_size = size
        if best_size:
            stop = start + best_size
            order_ids = (
                int(key[0]),
                *(int(value) for value in replacement_ids[start:stop]),
            )
            evidence.append(
                (
                    tuple(dict.fromkeys(order_ids)),
                    best_score,
                    pd.Timestamp(cancel_timestamps[start]),
                    f"split:{int(key[0])}:{int(key[1])}:n={best_size}",
                )
            )
    return evidence


def _best_merge_group_view(
    groups: _BoundedGroupView,
    params: ScoreParameters,
) -> list[tuple[tuple[int, ...], float, pd.Timestamp, str]]:
    time_similarity = np.asarray(
        groups.array("time_similarity"), dtype=np.float64
    )
    price_similarity = np.asarray(
        groups.array("price_similarity"), dtype=np.float64
    )
    replacement_quantities = np.asarray(
        groups.array("replacement_submit_qty"), dtype=np.float64
    )
    cancel_quantities = np.asarray(
        groups.array("cancel_event_qty"), dtype=np.float64
    )
    cancel_ids = np.asarray(
        groups.array("cancel_order_id"), dtype=np.int64
    )
    cancel_timestamps = to_datetime(
        groups.array("cancel_ts")
    ).to_numpy(dtype="datetime64[ns]")
    evidence: list[
        tuple[tuple[int, ...], float, pd.Timestamp, str]
    ] = []
    theta_qty = params_or_positive(params.theta_qty, "theta_qty")
    slices = tuple(groups.iter_slices())
    compiled = None
    if _best_group_prefixes_numba is not None and slices:
        compiled = _best_group_prefixes_numba(
            np.asarray([start for _, start, _ in slices], dtype=np.int64),
            np.asarray([end for _, _, end in slices], dtype=np.int64),
            time_similarity,
            price_similarity,
            replacement_quantities,
            cancel_quantities,
            theta_qty,
            2,
            True,
        )
    for group_position, (key, start, end) in enumerate(slices):
        length = end - start
        if compiled is not None:
            best_score = float(compiled[0][group_position])
            best_size = int(compiled[1][group_position])
        else:
            time_prefix = _geometric_mean_prefix_exact(
                time_similarity[start:end]
            )
            price_prefix = _geometric_mean_prefix_exact(
                price_similarity[start:end]
            )
            total_cancel = 0.0
            best_score = -math.inf
            best_size = 0
            for offset in range(length):
                total_cancel += float(cancel_quantities[start + offset])
                size = offset + 1
                if size < 2:
                    continue
                quantity_score = math.exp(
                    -abs(
                        math.log(
                            (float(replacement_quantities[start]) + 1e-12)
                            / (total_cancel + 1e-12)
                        )
                    )
                    / theta_qty
                )
                score = _geometric_mean_three_exact(
                    float(time_prefix[offset]),
                    quantity_score,
                    float(price_prefix[offset]),
                )
                if math.isnan(score):
                    continue
                if score > best_score:
                    best_score = score
                    best_size = size
        if best_size:
            stop = start + best_size
            order_ids = (
                *(int(value) for value in cancel_ids[start:stop]),
                int(key[0]),
            )
            evidence.append(
                (
                    tuple(dict.fromkeys(order_ids)),
                    best_score,
                    pd.Timestamp(cancel_timestamps[start:stop].max()),
                    f"merge:{int(key[0])}:n={best_size}",
                )
            )
    return evidence


def _bounded_grouped_pair_edges(
    artifacts: SharedArtifacts,
    params: ScoreParameters,
    *,
    group_columns: tuple[str, ...],
    sort_columns: tuple[str, ...],
    deduplicate_columns: tuple[str, ...],
) -> Mapping[tuple[int, ...], pd.DataFrame]:
    """Keep only the exact deterministic top-k rows required by each group."""

    streamed: Mapping[tuple[int, ...], pd.DataFrame] | None = None
    source = artifacts.pair_candidates
    reduction_result = getattr(source, "_pair_reduction_result", None)
    scoring_mode = str(getattr(source, "_pair_scoring_mode", "store"))
    if isinstance(reduction_result, PairReductionResult):
        spec = GroupReductionSpec(
            signature=PairScoreSignature.from_parameters(params),
            group_max_orders=params.group_max_orders,
        )
        if group_columns == ("cancel_order_id", "cancel_seq"):
            streamed = reduction_result.split_groups.get(spec)
        elif group_columns == ("replacement_order_id",):
            streamed = reduction_result.merge_groups.get(spec)
        if streamed is not None and scoring_mode == "stream":
            from .visible_candidate_policy import record_reduced_pair_qualification
            record_reduced_pair_qualification(params)
            return streamed
    if scoring_mode == "stream":
        raise RuntimeError(
            "stream pair scoring requires an online reduction for every scorer"
        )
    groups: dict[tuple[int, ...], pd.DataFrame] = {}
    for batch in _iter_scored_pair_edges(
        artifacts,
        params,
        include_price=True,
    ):
        if batch.empty:
            continue
        for raw_key, members in batch.groupby(list(group_columns), sort=False):
            values = raw_key if isinstance(raw_key, tuple) else (raw_key,)
            key = tuple(int(value) for value in values)
            current = groups.get(key)
            members = members.loc[:, BOUNDED_GROUP_COLUMNS]
            combined = (
                members.copy()
                if current is None
                else pd.concat([current, members], ignore_index=True)
            )
            groups[key] = (
                combined.sort_values(list(sort_columns), kind="mergesort")
                .drop_duplicates(list(deduplicate_columns), keep="first")
                .head(params.group_max_orders)
                .reset_index(drop=True)
            )
    if streamed is not None and scoring_mode == "shadow":
        if set(groups) != set(streamed):
            raise ValueError("pair group stream shadow key mismatch")
        for key in groups:
            try:
                pd.testing.assert_frame_equal(
                    groups[key].reset_index(drop=True),
                    streamed[key].reset_index(drop=True),
                    check_exact=True,
                )
            except AssertionError as exc:
                raise ValueError(
                    f"pair group stream shadow mismatch for {key}"
                ) from exc
    return groups


def _reallocation_group_score(
    group: pd.DataFrame,
    *,
    total_new: float,
    total_cancel: float,
    theta_qty: float,
) -> float:
    if total_new <= 0 or total_cancel <= 0:
        return math.nan
    time_score = _geometric_mean(
        pd.to_numeric(group["time_similarity"], errors="coerce").tolist()
    )
    price_score = _geometric_mean(
        pd.to_numeric(group["price_similarity"], errors="coerce").tolist()
    )
    quantity_score = math.exp(
        -abs(math.log((total_new + 1e-12) / (total_cancel + 1e-12)))
        / params_or_positive(theta_qty, "theta_qty")
    )
    return _geometric_mean([time_score, quantity_score, price_score])


def _burst_evidence(
    artifacts: SharedArtifacts,
    params: ScoreParameters,
) -> list[tuple[tuple[int, ...], float, pd.Timestamp, str]]:
    streamed: tuple[
        tuple[tuple[int, ...], float, pd.Timestamp, str], ...
    ] | None = None
    source = artifacts.pair_candidates
    reduction_result = getattr(source, "_pair_reduction_result", None)
    scoring_mode = str(getattr(source, "_pair_scoring_mode", "store"))
    if isinstance(reduction_result, PairReductionResult):
        spec = BurstReductionSpec(
            signature=PairScoreSignature.from_parameters(params),
        )
        streamed = reduction_result.burst_evidence.get(spec)
        if streamed is not None and scoring_mode == "stream":
            return list(streamed)
    if scoring_mode == "stream":
        raise RuntimeError(
            "stream pair scoring requires an online reduction for every scorer"
        )
    parent: dict[tuple[object, ...], tuple[object, ...]] = {}

    def find(node: tuple[object, ...]) -> tuple[object, ...]:
        parent.setdefault(node, node)
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def union(left: tuple[object, ...], right: tuple[object, ...]) -> None:
        root_left, root_right = find(left), find(right)
        if root_left != root_right:
            parent[max(root_left, root_right)] = min(root_left, root_right)

    def close_edges(batch: pd.DataFrame) -> pd.DataFrame:
        horizon_multiplier = (-math.log(0.01)) ** (1.0 / params.p)
        return batch.loc[
            pd.to_numeric(batch["abs_delta_t_seconds"], errors="coerce").le(
                params.theta_wall_seconds * horizon_multiplier
            )
            & pd.to_numeric(batch["abs_delta_event_count"], errors="coerce").le(
                params.theta_events * horizon_multiplier
            )
        ]

    # Pass one discovers final connected-component roots without retaining edges.
    for batch in _iter_scored_pair_edges(artifacts, params, include_price=True):
        for row in close_edges(batch).itertuples(index=False):
            union(
                ("c", int(row.cancel_order_id), int(row.cancel_seq)),
                ("r", int(row.replacement_order_id)),
            )
    if not parent:
        if streamed is not None and scoring_mode == "shadow" and streamed:
            raise ValueError("pair burst stream shadow mismatch")
        return []

    components: dict[tuple[object, ...], dict[str, object]] = {}
    # Pass two accumulates exact sufficient statistics and unique component nodes.
    for batch in _iter_scored_pair_edges(artifacts, params, include_price=True):
        for row in close_edges(batch).itertuples(index=False):
            cancel_key = ("c", int(row.cancel_order_id), int(row.cancel_seq))
            root = find(cancel_key)
            state = components.setdefault(
                root,
                {
                    "time_count": 0,
                    "time_log_sum": 0.0,
                    "time_zero": False,
                    "time_invalid": False,
                    "price_count": 0,
                    "price_log_sum": 0.0,
                    "price_zero": False,
                    "price_invalid": False,
                    "cancels": {},
                    "replacements": {},
                },
            )
            _update_geometric_state(state, "time", row.time_similarity)
            _update_geometric_state(state, "price", row.price_similarity)
            cancels = state["cancels"]
            replacements = state["replacements"]
            assert isinstance(cancels, dict)
            assert isinstance(replacements, dict)
            cancels.setdefault(
                (int(row.cancel_order_id), int(row.cancel_seq)),
                (
                    int(row.cancel_order_id),
                    float(row.cancel_event_qty),
                    pd.Timestamp(row.cancel_ts),
                ),
            )
            replacements.setdefault(
                int(row.replacement_order_id),
                float(row.replacement_submit_qty),
            )

    evidence: list[tuple[tuple[int, ...], float, pd.Timestamp, str]] = []
    for number, state in enumerate(components.values(), start=1):
        cancels = state["cancels"]
        replacements = state["replacements"]
        assert isinstance(cancels, dict)
        assert isinstance(replacements, dict)
        if len(cancels) < 2 or len(replacements) < 2:
            continue
        total_new = sum(float(value) for value in replacements.values())
        total_cancel = sum(float(value[1]) for value in cancels.values())
        quantity_score = math.exp(
            -abs(math.log((total_new + 1e-12) / (total_cancel + 1e-12)))
            / params_or_positive(params.theta_qty, "theta_qty")
        )
        score = _geometric_mean(
            [
                _finish_geometric_state(state, "time"),
                quantity_score,
                _finish_geometric_state(state, "price"),
            ]
        )
        order_ids = (
            *tuple(int(value[0]) for value in cancels.values()),
            *tuple(int(value) for value in replacements),
        )
        evidence.append(
            (
                tuple(dict.fromkeys(order_ids)),
                score,
                max(pd.Timestamp(value[2]) for value in cancels.values()),
                f"burst_component:{number}",
            )
        )
    if streamed is not None and scoring_mode == "shadow":
        _assert_burst_shadow_equal(evidence, streamed)
    return evidence


def _assert_burst_shadow_equal(
    stored: list[tuple[tuple[int, ...], float, pd.Timestamp, str]],
    streamed: tuple[tuple[tuple[int, ...], float, pd.Timestamp, str], ...],
) -> None:
    if len(stored) != len(streamed):
        raise ValueError("pair burst stream shadow length mismatch")
    for left, right in zip(stored, streamed):
        if (
            left[0] != right[0]
            or left[2] != right[2]
            or left[3] != right[3]
            or not math.isclose(left[1], right[1], rel_tol=1e-14, abs_tol=1e-15)
        ):
            raise ValueError("pair burst stream shadow mismatch")


def _update_geometric_state(
    state: dict[str, object],
    prefix: str,
    value: object,
) -> None:
    number = float(value)
    state[f"{prefix}_count"] = int(state[f"{prefix}_count"]) + 1
    if not math.isfinite(number) or number < 0:
        state[f"{prefix}_invalid"] = True
    elif number == 0:
        state[f"{prefix}_zero"] = True
    else:
        state[f"{prefix}_log_sum"] = (
            float(state[f"{prefix}_log_sum"]) + math.log(number)
        )


def _finish_geometric_state(state: dict[str, object], prefix: str) -> float:
    count = int(state[f"{prefix}_count"])
    if count == 0 or bool(state[f"{prefix}_invalid"]):
        return math.nan
    if bool(state[f"{prefix}_zero"]):
        return 0.0
    return math.exp(float(state[f"{prefix}_log_sum"]) / count)


def _geometric_mean_array_exact(values: np.ndarray) -> float:
    """Match ``_geometric_mean(values.tolist())`` in one scalar pass."""

    count = len(values)
    if count == 0:
        return math.nan
    log_sum = 0.0
    has_zero = False
    for value in values:
        number = float(value)
        if not math.isfinite(number) or number < 0.0:
            return math.nan
        if number == 0.0:
            has_zero = True
        else:
            log_sum += math.log(number)
    if has_zero:
        return 0.0
    return math.exp(log_sum / count)


def _geometric_mean_prefix_exact(values: np.ndarray) -> np.ndarray:
    """Return every scalar-prefix geometric mean in one ordered pass."""

    result = np.empty(len(values), dtype=np.float64)
    log_sum = 0.0
    has_zero = False
    invalid = False
    for position, value in enumerate(values):
        number = float(value)
        if not math.isfinite(number) or number < 0.0:
            invalid = True
        elif number == 0.0:
            has_zero = True
        else:
            log_sum += math.log(number)
        if invalid:
            result[position] = math.nan
        elif has_zero:
            result[position] = 0.0
        else:
            result[position] = math.exp(log_sum / (position + 1))
    return result


def _geometric_mean_three_exact(
    first: float,
    second: float,
    third: float,
) -> float:
    """Match the three-value generic geometric mean without allocations."""

    values = (float(first), float(second), float(third))
    if any(
        not math.isfinite(value) or value < 0.0
        for value in values
    ):
        return math.nan
    if any(value == 0.0 for value in values):
        return 0.0
    return math.exp(
        (
            math.log(values[0])
            + math.log(values[1])
            + math.log(values[2])
        )
        / 3
    )


def _geometric_mean(values: list[float]) -> float:
    numeric = [float(value) for value in values]
    if not numeric or any(not math.isfinite(value) or value < 0 for value in numeric):
        return math.nan
    if any(value == 0 for value in numeric):
        return 0.0
    return math.exp(sum(math.log(value) for value in numeric) / len(numeric))


def params_or_positive(value: object, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be positive") from exc
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{name} must be positive")
    return number


def _lifecycle_by_order(
    artifacts: SharedArtifacts,
) -> Mapping[int, object]:
    context = artifacts.pair_stock_context
    if isinstance(context, PairStockContext):
        return context.lifecycle
    return {
        int(row.order_id): row for row in _lifecycle_rows(artifacts)
    }


def _cancel_prestate_map(
    artifacts: SharedArtifacts,
) -> Mapping[tuple[int, int], object]:
    context = artifacts.pair_stock_context
    if isinstance(context, PairStockContext):
        return context.cancel_prestate
    frame = artifacts.event_prestate
    required = {"event_leg", "action_order_id", "seq"}
    if frame.empty or not required.issubset(frame.columns):
        return {}
    cancel = frame.loc[frame["event_leg"].astype(str).eq("cancel")]
    if cancel.duplicated(["action_order_id", "seq"]).any():
        raise ValueError("duplicate cancel event prestate rows")
    return {
        (int(row["action_order_id"]), int(row["seq"])): row
        for _, row in cancel.iterrows()
    }


def _cancel_qty_ahead_map(
    artifacts: SharedArtifacts,
) -> dict[tuple[int, int], float | None]:
    return {
        key: _optional_non_negative(row.get("qty_ahead_pre"))
        for key, row in _cancel_prestate_map(artifacts).items()
    }


def _queue_improvement(
    old_ahead: float | None,
    new_ahead: float | None,
    params: ScoreParameters,
) -> float:
    if old_ahead is None or new_ahead is None:
        return math.nan
    if old_ahead <= 0.0:
        return 0.0
    fraction = max(old_ahead - new_ahead, 0.0) / old_ahead
    return sat(fraction, c=params.c_queue_improvement)


def _queue_order_actions(
    artifacts: SharedArtifacts,
) -> dict[str, tuple[tuple[int, pd.Timestamp, int, int], ...]]:
    workspace = current_scoring_workspace()
    context = artifacts.pair_stock_context
    identity = context if isinstance(context, PairStockContext) else artifacts
    key = ("queue_order_actions_v2", id(identity))

    def build() -> dict[
        str,
        tuple[tuple[int, pd.Timestamp, int, int], ...],
    ]:
        frame = artifacts.event_prestate
        required = {
            "event_leg",
            "action_order_id",
            "action_side",
            "seq",
            "ts",
            "ord_type",
            "price_tick",
        }
        if frame.empty or not required.issubset(frame.columns):
            return {}
        order = frame.loc[
            frame["event_leg"].astype(str).eq("order")
        ]
        if order.empty:
            return {}
        kinds = normalized_text(order["ord_type"].astype(str)).to_numpy()
        limit_price = pd.to_numeric(
            order["price_tick"],
            errors="coerce",
        ).to_numpy(dtype=np.float64)
        if "amount_reference_price_tick_pre" in order.columns:
            upper_price = pd.to_numeric(
                order["amount_reference_price_tick_pre"],
                errors="coerce",
            ).to_numpy(dtype=np.float64)
        else:
            upper_price = np.full(len(order), np.nan, dtype=np.float64)
        prices = np.where(
            kinds == "L",
            limit_price,
            np.where(kinds == "U", upper_price, np.nan),
        )
        valid = np.isfinite(prices) & (prices > 0.0)
        if not np.any(valid):
            return {}
        sequences = pd.to_numeric(
            order["seq"],
            errors="raise",
        ).to_numpy(dtype=np.int64)[valid]
        timestamps = to_datetime(
            order["ts"],
            errors="raise",
        ).to_numpy()[valid]
        order_ids = pd.to_numeric(
            order["action_order_id"],
            errors="raise",
        ).to_numpy(dtype=np.int64)[valid]
        sides = order["action_side"].astype(str).to_numpy()[valid]
        queue_prices = prices[valid].astype(np.int64, copy=False)
        result: dict[
            str,
            tuple[tuple[int, pd.Timestamp, int, int], ...],
        ] = {}
        for side in pd.unique(sides):
            selected = sides == side
            positions = np.flatnonzero(selected)
            positions = positions[
                np.lexsort(
                    (
                        order_ids[positions],
                        sequences[positions],
                    )
                )
            ]
            result[str(side)] = tuple(
                (
                    int(sequences[position]),
                    pd.Timestamp(timestamps[position]),
                    int(order_ids[position]),
                    int(queue_prices[position]),
                )
                for position in positions
            )
        return result

    if workspace is None:
        return build()
    return workspace.get_or_compute("order_projection", key, build)


def _event_queue_price(row: pd.Series) -> int | None:
    kind = str(row.get("ord_type", "")).upper()
    if kind == "L":
        value = _optional_positive(row.get("price_tick"))
    elif kind == "U":
        value = _optional_positive(row.get("amount_reference_price_tick_pre"))
    else:
        value = None
    return int(value) if value is not None else None


def _effective_queue_price(row: object, prestate: pd.Series) -> int | None:
    kind = str(row.ord_type).upper()
    if kind == "L":
        value = _optional_positive(row.submit_price_tick)
    elif kind == "U":
        value = _optional_positive(prestate.get("amount_reference_price_tick_pre"))
    else:
        value = None
    return int(value) if value is not None else None


def _latest_better_price_order(
    actions: tuple[tuple[int, pd.Timestamp, int, int], ...],
    *,
    old_side: str,
    old_price: int | None,
    after_seq: int,
    through_seq: int,
    excluded_order_ids: set[int],
) -> tuple[int, pd.Timestamp, int, int] | None:
    if old_price is None or old_side not in {"B", "S"} or not actions:
        return None
    index = bisect_right(actions, int(through_seq), key=lambda value: value[0]) - 1
    while index >= 0:
        candidate = actions[index]
        seq, _, order_id, price = candidate
        if seq <= int(after_seq):
            break
        better = price > old_price if old_side == "B" else price < old_price
        if order_id not in excluded_order_ids and better:
            return candidate
        index -= 1
    return None


def _cancel_seq_for_anchor(row: object, anchor: pd.Timestamp) -> int | None:
    target = pd.Timestamp(anchor)
    candidates = [
        int(event["seq"])
        for event in _event_dicts(row.cancel_events)
        if event.get("seq") is not None
        and not pd.isna(event.get("ts"))
        and pd.Timestamp(event["ts"]) == target
    ]
    return max(candidates) if candidates else None


def _columnar_numeric_values(
    lookup: object,
    column: str,
) -> np.ndarray:
    columns = getattr(lookup, "columns", {})
    raw = columns.get(str(column))
    if raw is None:
        return np.full(len(lookup), np.nan, dtype=np.float64)
    return pd.to_numeric(
        pd.Series(raw),
        errors="coerce",
    ).to_numpy(dtype=np.float64, copy=False)


def _take_int_lookup_values(
    lookup: object,
    values: np.ndarray,
    keys: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    positions = lookup.positions(np.asarray(keys, dtype=np.int64))
    result = np.full(positions.shape, np.nan, dtype=np.float64)
    valid = positions >= 0
    if np.any(valid):
        result[valid] = values[positions[valid]]
    return result, valid


def build_pair_stream_array_transform(
    artifacts: SharedArtifacts,
    params: ScoreParameters,
    *,
    base_logic: str,
) -> Callable[[ScoredPairArrays], np.ndarray] | None:
    """Build exact columnar transforms for non-Response pair scorers."""

    context = artifacts.pair_stock_context
    if not isinstance(context, PairStockContext):
        return None

    def scores(batch: ScoredPairArrays) -> np.ndarray:
        return np.asarray(batch.array("edge_score"), dtype=np.float64)

    if base_logic == "urgent_repost":
        lifecycle = context.lifecycle
        submit_sequences = pd.to_numeric(
            pd.Series(lifecycle.columns["submit_seq"]),
            errors="coerce",
        ).to_numpy(dtype=np.float64)
        submit_timestamps_ns = to_datetime(
            lifecycle.columns["submit_ts"],
            errors="coerce",
        ).to_numpy(dtype="datetime64[ns]").astype(np.int64)
        missing_timestamp = int(pd.NaT.value)

        def transform(batch: ScoredPairArrays) -> np.ndarray:
            order_ids = np.asarray(
                batch.array("cancel_order_id"),
                dtype=np.int64,
            )
            positions = np.searchsorted(lifecycle.key_values, order_ids)
            valid = positions < len(lifecycle.key_values)
            safe = np.minimum(positions, max(len(lifecycle.key_values) - 1, 0))
            if len(lifecycle.key_values):
                valid &= lifecycle.key_values[safe] == order_ids
            else:
                valid[:] = False
            result = np.full(batch.num_rows, np.nan, dtype=np.float64)
            if not np.any(valid):
                return result
            selected = safe[valid]
            cancel_timestamps_ns = to_datetime(
                batch.array("cancel_ts"),
                errors="coerce",
            ).to_numpy(dtype="datetime64[ns]").astype(np.int64)
            cancel_sequences = np.asarray(
                batch.array("cancel_seq"),
                dtype=np.float64,
            )
            start_ns = submit_timestamps_ns[selected]
            valid_rows = valid.copy()
            valid_rows[valid] &= (
                (start_ns != missing_timestamp)
                & (cancel_timestamps_ns[valid] != missing_timestamp)
                & np.isfinite(submit_sequences[selected])
                & np.isfinite(cancel_sequences[valid])
            )
            if not np.any(valid_rows):
                return result
            selected = safe[valid_rows]
            kernel = _response_time_kernel_hybrid_exact_array(
                shock_timestamps_ns=submit_timestamps_ns[selected],
                action_timestamps_ns=cancel_timestamps_ns[valid_rows],
                shock_sequences=submit_sequences[selected],
                action_sequences=cancel_sequences[valid_rows],
                theta_wall_seconds=params.theta_wall_seconds,
                theta_events=params.theta_events,
                p=params.p,
                boundary_start_ts_ns=context.response.kernel_boundary_start_ts_ns,
                boundary_end_ts_ns=context.response.kernel_boundary_end_ts_ns,
            )
            result[valid_rows] = scores(batch)[valid_rows] * kernel
            return result

        return transform

    if base_logic == "same_level_refresh":
        def transform(batch: ScoredPairArrays) -> np.ndarray:
            distance = np.abs(
                np.asarray(
                    batch.array("directed_price_change_ticks"),
                    dtype=np.float64,
                )
            )
            with np.errstate(over="ignore", invalid="ignore"):
                return scores(batch) * exponential_array_exact(
                    -distance / params.same_level_theta_ticks
                )

        return transform

    if base_logic in {"price_saving_repost", "aggressive_repost"}:
        direction = -1.0 if base_logic == "price_saving_repost" else 1.0

        def transform(batch: ScoredPairArrays) -> np.ndarray:
            directed = np.asarray(
                batch.array("directed_price_change_ticks"),
                dtype=np.float64,
            )
            evidence = np.maximum(direction * directed, 0.0)
            with np.errstate(over="ignore", invalid="ignore"):
                direction_score = 1.0 - exponential_array_exact(
                    -evidence / params.c_price
                )
            return scores(batch) * direction_score

        return transform

    if base_logic == "queue_improving_repost":
        cancel_lookup = context.cancel_prestate
        order_lookup = context.order_prestate
        cancel_ahead_values = _columnar_numeric_values(
            cancel_lookup,
            "qty_ahead_pre",
        )
        replacement_ahead_values = _columnar_numeric_values(
            order_lookup,
            "qty_ahead_pre",
        )

        def transform(batch: ScoredPairArrays) -> np.ndarray:
            cancel_ids = np.asarray(
                batch.array("cancel_order_id"),
                dtype=np.int64,
            )
            cancel_sequences = np.asarray(
                batch.array("cancel_seq"),
                dtype=np.int64,
            )
            replacement_ids = np.asarray(
                batch.array("replacement_order_id"),
                dtype=np.int64,
            )
            cancel_positions = (
                cancel_lookup.positions(
                    cancel_ids,
                    cancel_sequences,
                )
                if batch.cancel_anchor_position is None
                else np.asarray(
                    batch.cancel_anchor_position,
                    dtype=np.int64,
                )
            )
            old = np.full(batch.num_rows, np.nan, dtype=np.float64)
            valid_cancel = cancel_positions >= 0
            if np.any(valid_cancel):
                old[valid_cancel] = cancel_ahead_values[
                    cancel_positions[valid_cancel]
                ]
            new, _ = _take_int_lookup_values(
                order_lookup,
                replacement_ahead_values,
                replacement_ids,
            )
            valid = (
                np.isfinite(old)
                & (old >= 0.0)
                & np.isfinite(new)
                & (new >= 0.0)
            )
            improvement = np.full(batch.num_rows, np.nan, dtype=np.float64)
            improvement[valid & (old <= 0.0)] = 0.0
            positive = valid & (old > 0.0)
            fraction = np.maximum(old[positive] - new[positive], 0.0) / old[
                positive
            ]
            improvement[positive] = 1.0 - exponential_array_exact(
                -fraction / params.c_queue_improvement
            )
            return scores(batch) * improvement

        return transform

    if base_logic == "cancel_to_marketable":
        marketability_by_order = _marketability_by_order(
            artifacts,
            params,
        )
        execution_speed_by_order = _execution_speed_by_order(
            artifacts,
            params,
        )
        lifecycle_lookup = context.lifecycle
        marketability_values, speed_values = (
            np.fromiter((values.get(int(order_id), math.nan)
                         for order_id in lifecycle_lookup.key_values),
                        dtype=np.float64, count=len(lifecycle_lookup))
            for values in (marketability_by_order, execution_speed_by_order)
        )

        def transform(batch: ScoredPairArrays) -> np.ndarray:
            replacement_ids = np.asarray(
                batch.array("replacement_order_id"),
                dtype=np.int64,
            )
            marketable, _ = _take_int_lookup_values(
                lifecycle_lookup,
                marketability_values,
                replacement_ids,
            )
            speed, _ = _take_int_lookup_values(lifecycle_lookup, speed_values, replacement_ids)
            return (scores(batch) * marketable) * speed

        return transform

    if base_logic == "queue_dilution_response":
        if params.registered_logic == "queue_dilution_response_formal":
            return None
        lifecycle = context.lifecycle
        cancel_rows = context.cancel_prestate
        order_prestate = context.order_prestate
        order_actions = _queue_order_actions(artifacts)
        anchor_count = len(cancel_rows)
        shock_strength_by_anchor = np.full(
            anchor_count, np.nan, dtype=np.float64
        )
        cancel_ahead_by_anchor = np.full(
            anchor_count, np.nan, dtype=np.float64
        )
        choice_order_ids = np.full(
            (anchor_count, 2), -1, dtype=np.int64
        )
        choice_time_scores = np.full(
            (anchor_count, 2), np.nan, dtype=np.float64
        )
        for anchor_position, (
            cancel_order_id,
            cancel_sequence,
        ) in enumerate(cancel_rows):
            old = lifecycle.get(int(cancel_order_id))
            old_submit = order_prestate.get(int(cancel_order_id))
            cancel = cancel_rows.get(
                (int(cancel_order_id), int(cancel_sequence))
            )
            if old is None or old_submit is None or cancel is None:
                continue
            submit_ahead = _optional_non_negative(
                old_submit.get("qty_ahead_pre")
            )
            cancel_ahead = _optional_non_negative(
                cancel.get("qty_ahead_pre")
            )
            if submit_ahead is None or cancel_ahead is None:
                continue
            net_increase = max(cancel_ahead - submit_ahead, 0.0)
            shock_strength = (
                net_increase / cancel_ahead
                if cancel_ahead > 0.0
                else 0.0
            )
            shock_strength_by_anchor[anchor_position] = shock_strength
            cancel_ahead_by_anchor[anchor_position] = cancel_ahead
            if shock_strength == 0.0:
                continue
            old_side = str(old.side)
            old_price = _effective_queue_price(old, old_submit)
            actions = order_actions.get(old_side, ())
            choices: list[tuple[int, float]] = []
            if (
                old_price is not None
                and old_side in {"B", "S"}
                and actions
            ):
                action_position = (
                    bisect_right(
                        actions,
                        int(cancel_sequence),
                        key=lambda value: value[0],
                    )
                    - 1
                )
                seen_order_ids: set[int] = set()
                while action_position >= 0 and len(choices) < 2:
                    action = actions[action_position]
                    action_sequence, action_ts, action_order_id, price = (
                        action
                    )
                    if action_sequence <= int(old.submit_seq):
                        break
                    better = (
                        price > old_price
                        if old_side == "B"
                        else price < old_price
                    )
                    if (
                        int(action_order_id) != int(cancel_order_id)
                        and int(action_order_id) not in seen_order_ids
                        and better
                    ):
                        seen_order_ids.add(int(action_order_id))
                        choices.append(
                            (
                                int(action_order_id),
                                _hybrid_kernel(
                                    action_ts,
                                    cancel.get("ts"),
                                    action_sequence,
                                    cancel.get("seq"),
                                    params,
                                ),
                            )
                        )
                    action_position -= 1
            for choice_position, (
                choice_order_id,
                choice_time_score,
            ) in enumerate(choices):
                choice_order_ids[
                    anchor_position, choice_position
                ] = choice_order_id
                choice_time_scores[
                    anchor_position, choice_position
                ] = choice_time_score
        replacement_ahead_values = _columnar_numeric_values(
            order_prestate,
            "qty_ahead_pre",
        )

        def transform(batch: ScoredPairArrays) -> np.ndarray:
            cancel_ids = np.asarray(
                batch.array("cancel_order_id"),
                dtype=np.int64,
            )
            cancel_sequences = np.asarray(
                batch.array("cancel_seq"),
                dtype=np.int64,
            )
            replacement_ids = np.asarray(
                batch.array("replacement_order_id"),
                dtype=np.int64,
            )
            edge_scores = scores(batch)
            result = np.full(batch.num_rows, np.nan, dtype=np.float64)
            anchors = (
                cancel_rows.positions(
                    cancel_ids,
                    cancel_sequences,
                )
                if batch.cancel_anchor_position is None
                else np.asarray(
                    batch.cancel_anchor_position,
                    dtype=np.int64,
                )
            )
            new_ahead, replacement_available = (
                _take_int_lookup_values(
                    order_prestate,
                    replacement_ahead_values,
                    replacement_ids,
                )
            )
            available = (
                (anchors >= 0)
                & replacement_available
                & np.isfinite(new_ahead)
                & (new_ahead >= 0.0)
            )
            if not np.any(available):
                return result
            selected = np.flatnonzero(available)
            selected_anchors = anchors[selected]
            shock_strength = shock_strength_by_anchor[
                selected_anchors
            ]
            cancel_ahead = cancel_ahead_by_anchor[selected_anchors]
            projection_available = (
                np.isfinite(shock_strength)
                & np.isfinite(cancel_ahead)
                & (cancel_ahead >= 0.0)
            )
            if not np.any(projection_available):
                return result
            selected = selected[projection_available]
            selected_anchors = anchors[selected]
            shock_strength = shock_strength_by_anchor[
                selected_anchors
            ]
            cancel_ahead = cancel_ahead_by_anchor[selected_anchors]
            zero = shock_strength == 0.0
            result[selected[zero]] = 0.0
            positive_positions = selected[~zero]
            if not len(positive_positions):
                return result
            positive_anchors = anchors[positive_positions]
            first_ids = choice_order_ids[positive_anchors, 0]
            second_ids = choice_order_ids[positive_anchors, 1]
            use_first = (
                (first_ids >= 0)
                & (first_ids != replacement_ids[positive_positions])
            )
            use_second = (
                ~use_first
                & (second_ids >= 0)
                & (second_ids != replacement_ids[positive_positions])
            )
            shock_score = np.full(
                len(positive_positions),
                np.nan,
                dtype=np.float64,
            )
            shock_score[use_first] = choice_time_scores[
                positive_anchors[use_first],
                0,
            ]
            shock_score[use_second] = choice_time_scores[
                positive_anchors[use_second],
                1,
            ]
            old_ahead = cancel_ahead_by_anchor[positive_anchors]
            queue_improvement = np.zeros(
                len(positive_positions),
                dtype=np.float64,
            )
            old_positive = old_ahead > 0.0
            fractions = np.maximum(
                old_ahead[old_positive]
                - new_ahead[positive_positions[old_positive]],
                0.0,
            ) / old_ahead[old_positive]
            queue_improvement[old_positive] = 1.0 - exponential_array_exact(
                -fractions / params.c_queue_improvement
            )
            valid_score = (
                np.isfinite(shock_score)
                & np.isfinite(edge_scores[positive_positions])
            )
            target = positive_positions[valid_score]
            result[target] = (
                (
                    shock_strength_by_anchor[anchors[target]]
                    * shock_score[valid_score]
                )
                * (
                    edge_scores[target]
                    * queue_improvement[valid_score]
                )
            )
            return result

        return transform

    return None


def build_pair_stream_transform(
    artifacts: SharedArtifacts,
    params: ScoreParameters,
    *,
    base_logic: str,
) -> Callable[[pd.DataFrame], pd.DataFrame]:
    """Build the exact scorer transform used by the fused pair reducer."""

    from .visible_candidate_policy import active_policy
    visibility = active_policy()
    if visibility is not None and not getattr(visibility, 'reference_pair_transforms', False):
        from .visible_pair_execution import build_visible_pair_transform
        transformed = build_visible_pair_transform(artifacts, params, base_logic=base_logic)
        if transformed is not None:
            return transformed

    if base_logic == "urgent_repost":
        lifecycle = _lifecycle_by_order(artifacts)

        def transform(batch: pd.DataFrame) -> pd.DataFrame:
            def urgent(row: object) -> float:
                old = lifecycle.get(int(row.cancel_order_id))
                if old is None:
                    return math.nan
                kernel = _hybrid_kernel(
                    old.submit_ts,
                    row.cancel_ts,
                    old.submit_seq,
                    row.cancel_seq,
                    params,
                )
                return (
                    float(row.edge_score) * kernel
                    if not math.isnan(kernel)
                    else math.nan
                )

            batch["edge_score"] = [
                urgent(row) for row in batch.itertuples(index=False)
            ]
            return batch

        return transform

    if base_logic == "same_level_refresh":
        def transform(batch: pd.DataFrame) -> pd.DataFrame:
            distance = pd.to_numeric(
                batch["directed_price_change_ticks"], errors="coerce"
            ).abs()
            batch["edge_score"] *= (
                -distance / params.same_level_theta_ticks
            ).map(math.exp)
            return batch

        return transform

    if base_logic in {"price_saving_repost", "aggressive_repost"}:
        direction = -1.0 if base_logic == "price_saving_repost" else 1.0

        def transform(batch: pd.DataFrame) -> pd.DataFrame:
            directed = pd.to_numeric(
                batch["directed_price_change_ticks"], errors="coerce"
            )
            direction_score = directed.map(
                lambda value: sat(
                    max(direction * float(value), 0.0), c=params.c_price
                )
                if pd.notna(value)
                else math.nan
            )
            batch["edge_score"] *= direction_score
            return batch

        return transform

    if base_logic == "queue_improving_repost":
        cancel_ahead = _cancel_qty_ahead_map(artifacts)

        def transform(batch: pd.DataFrame) -> pd.DataFrame:
            def queue_score(row: object) -> float:
                old_ahead = cancel_ahead.get(
                    (int(row.cancel_order_id), int(row.cancel_seq))
                )
                replacement = _prestate_for_order(
                    artifacts, int(row.replacement_order_id)
                )
                new_ahead = (
                    _optional_non_negative(replacement.get("qty_ahead_pre"))
                    if replacement is not None
                    else None
                )
                improvement = _queue_improvement(old_ahead, new_ahead, params)
                if math.isnan(improvement) or pd.isna(row.edge_score):
                    return math.nan
                return float(row.edge_score) * improvement

            batch["edge_score"] = [
                queue_score(row) for row in batch.itertuples(index=False)
            ]
            return batch

        return transform

    if base_logic == "cancel_to_marketable":
        lifecycle = _lifecycle_by_order(artifacts)

        def transform(batch: pd.DataFrame) -> pd.DataFrame:
            def switch_score(row: object) -> float:
                replacement = lifecycle.get(int(row.replacement_order_id))
                if replacement is None:
                    return math.nan
                marketable = _marketability_for_order(artifacts, replacement, params)
                speed = _execution_speed(replacement, params)
                if math.isnan(marketable) or math.isnan(speed):
                    return math.nan
                return float(row.edge_score) * marketable * speed

            batch["edge_score"] = [
                switch_score(row) for row in batch.itertuples(index=False)
            ]
            return batch

        return transform

    if base_logic == "queue_dilution_response":
        if params.registered_logic == "queue_dilution_response_formal":
            return _build_response_pair_transform(
                artifacts,
                params,
                rules=(("queue_dilution_strength", "queue", "queue_dilution"),),
            )
        cancel_rows = _cancel_prestate_map(artifacts)
        lifecycle = _lifecycle_by_order(artifacts)
        order_actions = _queue_order_actions(artifacts)

        def response_score(row: object) -> float:
            old = lifecycle.get(int(row.cancel_order_id))
            replacement = _prestate_for_order(
                artifacts, int(row.replacement_order_id)
            )
            old_submit = _prestate_for_order(artifacts, int(row.cancel_order_id))
            cancel = cancel_rows.get((int(row.cancel_order_id), int(row.cancel_seq)))
            if (
                old is None
                or replacement is None
                or old_submit is None
                or cancel is None
            ):
                return math.nan
            submit_ahead = _optional_non_negative(old_submit.get("qty_ahead_pre"))
            cancel_ahead = _optional_non_negative(cancel.get("qty_ahead_pre"))
            new_ahead = _optional_non_negative(replacement.get("qty_ahead_pre"))
            if submit_ahead is None or cancel_ahead is None or new_ahead is None:
                return math.nan
            net_increase = max(cancel_ahead - submit_ahead, 0.0)
            shock_strength = (
                net_increase / cancel_ahead if cancel_ahead > 0.0 else 0.0
            )
            if shock_strength == 0.0:
                return 0.0
            old_price = _effective_queue_price(old, old_submit)
            shock = _latest_better_price_order(
                order_actions.get(str(old.side), ()),
                old_side=str(old.side),
                old_price=old_price,
                after_seq=int(old.submit_seq),
                through_seq=int(row.cancel_seq),
                excluded_order_ids={
                    int(row.cancel_order_id),
                    int(row.replacement_order_id),
                },
            )
            if shock is None:
                return math.nan
            time_score = _hybrid_kernel(
                shock[1],
                cancel.get("ts"),
                shock[0],
                cancel.get("seq"),
                params,
            )
            queue_improvement = _queue_improvement(cancel_ahead, new_ahead, params)
            if (
                math.isnan(time_score)
                or math.isnan(queue_improvement)
                or pd.isna(row.edge_score)
            ):
                return math.nan
            action_consistency = float(row.edge_score) * queue_improvement
            return shock_strength * time_score * action_consistency

        def transform(batch: pd.DataFrame) -> pd.DataFrame:
            batch["edge_score"] = [
                response_score(row) for row in batch.itertuples(index=False)
            ]
            return batch

        return transform

    if base_logic in {
        "best_quote_response",
        "depletion_or_large_trade_response",
        "spread_regime_response",
        "imbalance_flip_response",
        "volatility_jump_response",
    }:
        evaluator, _, rule_specs = response_reduction_semantics(
            base_logic,
            params,
        )
        if evaluator != RESPONSE_EVALUATOR_IMPACT:
            raise ValueError(
                f"unexpected response evaluator for {base_logic}: {evaluator}"
            )
        return _build_response_pair_transform(
            artifacts,
            params,
            rules=tuple(
                (
                    rule.strength_column,
                    rule.action_mode,
                    rule.response_kind,
                )
                for rule in rule_specs
            ),
        )
    if base_logic == "unexpected_response":
        return _build_unexpected_response_transform(artifacts, params)
    raise ValueError(f"unsupported streaming pair transform: {base_logic!r}")


def _build_response_pair_transform(
    artifacts: SharedArtifacts,
    params: ScoreParameters,
    *,
    rules: tuple[tuple[str, str, str], ...],
) -> Callable[[pd.DataFrame], pd.DataFrame]:
    from .visible_candidate_policy import active_policy
    visibility = active_policy()
    if visibility is not None and not getattr(visibility, 'reference_response', False):
        from .visible_response_execution import build_visible_response_transform
        return build_visible_response_transform(artifacts, params, rules=rules, policy=visibility)
    lifecycle = _lifecycle_by_order(artifacts)
    cancel_rows = _cancel_prestate_map(artifacts)

    def transform(batch: pd.DataFrame) -> pd.DataFrame:
        response_scores: list[float] = []
        response_anchors: list[pd.Timestamp] = []
        response_sources: list[str] = []
        for edge in batch.itertuples(index=False):
            old = lifecycle.get(int(edge.cancel_order_id))
            replacement = lifecycle.get(int(edge.replacement_order_id))
            action_seq, action_ts = _response_action_anchor(edge)
            response_anchors.append(action_ts)
            if old is None or replacement is None or pd.isna(edge.edge_score):
                response_scores.append(math.nan)
                response_sources.append("unavailable_action")
                continue
            profile = _response_action_profile(
                artifacts,
                edge,
                params,
                cancel_rows=cancel_rows,
            )
            candidates = _response_candidates_for_edge(
                artifacts,
                edge,
                old,
                action_seq=action_seq,
                action_ts=action_ts,
                link_score=float(edge.edge_score),
                action_profile=profile,
                params=params,
                rules=rules,
            )
            if not candidates:
                response_scores.append(0.0)
                response_sources.append("no_shock")
                continue
            best = max(
                candidates,
                key=lambda candidate: (
                    float(candidate["score"]),
                    int(candidate["shock_seq"]),
                    str(candidate["response_kind"]),
                ),
            )
            response_scores.append(float(best["score"]))
            response_sources.append(str(best["response_kind"]))
        batch["edge_score"] = response_scores
        batch["response_action_ts"] = response_anchors
        batch["response_source"] = response_sources
        return batch

    return transform


def _build_unexpected_response_transform(
    artifacts: SharedArtifacts,
    params: ScoreParameters,
) -> Callable[[pd.DataFrame], pd.DataFrame]:
    lifecycle = _lifecycle_by_order(artifacts)
    cancel_rows = _cancel_prestate_map(artifacts)

    def transform(batch: pd.DataFrame) -> pd.DataFrame:
        baseline = _historical_baseline_table(
            artifacts, "response_latency", params.calibration
        )
        frozen = _is_frozen_baseline(baseline)
        required = {
            "response_kind",
            "response_direction",
            "response_latency_hist_counts_json",
        }
        if not frozen:
            required.update({"order_id", "response_seq", "consistency_bucket"})
        missing = sorted(required - set(baseline.columns))
        if missing:
            raise HistoricalBaselineBlocked(
                f"response_latency baseline missing columns: {missing}"
            )
        scores: list[float] = []
        anchors: list[pd.Timestamp] = []
        sources: list[str] = []
        for edge in batch.itertuples(index=False):
            old = lifecycle.get(int(edge.cancel_order_id))
            replacement = lifecycle.get(int(edge.replacement_order_id))
            action_seq, action_ts = _response_action_anchor(edge)
            anchors.append(action_ts)
            if old is None or replacement is None or pd.isna(edge.edge_score):
                scores.append(math.nan)
                sources.append("unavailable_action")
                continue
            profile = _response_action_profile(
                artifacts, edge, params, cancel_rows=cancel_rows
            )
            candidates = _response_candidates_for_edge(
                artifacts,
                edge,
                old,
                action_seq=action_seq,
                action_ts=action_ts,
                link_score=float(edge.edge_score),
                action_profile=profile,
                params=params,
                rules=_unified_response_rules(),
            )
            if not candidates:
                scores.append(0.0)
                sources.append("no_shock")
                continue
            scored_candidates: list[tuple[float, dict[str, object]]] = []
            for candidate in candidates:
                consistency_bucket = response_consistency_bucket(
                    candidate["action_consistency"]
                )
                if int(candidate["action_seq"]) == int(edge.replacement_submit_seq):
                    action_prestate = _prestate_for_order(
                        artifacts, int(edge.replacement_order_id)
                    )
                else:
                    action_prestate = cancel_rows.get(
                        (int(edge.cancel_order_id), int(edge.cancel_seq))
                    )
                if frozen:
                    selected_row = (
                        resolve_frozen_hist_baseline(
                            baseline,
                            action_prestate,
                            intraday_bucket=_intraday_minute_bucket(action_ts),
                            side=str(edge.side),
                            response_kind=str(candidate["response_kind"]),
                            response_direction=str(candidate["response_direction"]),
                            action_consistency=float(candidate["action_consistency"]),
                        )
                        if action_prestate is not None
                        else None
                    )
                    selected = (
                        pd.DataFrame([selected_row])
                        if selected_row is not None
                        else pd.DataFrame()
                    )
                else:
                    selected = baseline.loc[
                        pd.to_numeric(baseline["order_id"], errors="coerce").eq(
                            int(edge.cancel_order_id)
                        )
                        & pd.to_numeric(baseline["response_seq"], errors="coerce").eq(
                            int(candidate["action_seq"])
                        )
                        & baseline["response_kind"].astype(str).eq(
                            str(candidate["response_kind"])
                        )
                        & baseline["response_direction"].astype(str).eq(
                            str(candidate["response_direction"])
                        )
                        & pd.to_numeric(
                            baseline["consistency_bucket"], errors="coerce"
                        ).eq(consistency_bucket)
                    ]
                if selected.empty:
                    raise HistoricalBaselineBlocked(
                        "missing_hist_baseline:response_latency:conditional_response"
                    )
                if len(selected) != 1:
                    raise HistoricalBaselineBlocked(
                        "ambiguous_hist_baseline:response_latency:conditional_response"
                    )
                if frozen and (
                    pd.to_numeric(
                        selected.iloc[0].get("fallback_level"), errors="coerce"
                    )
                    == 8
                    or pd.isna(selected.iloc[0].get("baseline_value"))
                ):
                    raise HistoricalBaselineBlocked(
                        "missing_hist_baseline:response_latency:unavailable_fallback"
                    )
                null_cdf = response_latency_cdf_from_histogram(
                    float(candidate["latency_seconds"]),
                    str(selected.iloc[0]["response_latency_hist_counts_json"]),
                )
                score = (
                    float(candidate["shock_strength"])
                    * float(candidate["action_consistency"])
                    * (1.0 - null_cdf)
                )
                scored_candidates.append((min(max(score, 0.0), 1.0), candidate))
            score, best = max(
                scored_candidates,
                key=lambda value: (
                    value[0],
                    int(value[1]["shock_seq"]),
                    str(value[1]["response_kind"]),
                ),
            )
            scores.append(score)
            sources.append(str(best["response_kind"]))
        batch["edge_score"] = scores
        batch["response_action_ts"] = anchors
        batch["response_source"] = sources
        return batch

    return transform


def _score_response_pairs(
    artifacts: SharedArtifacts,
    params: ScoreParameters,
    *,
    name: str,
    rules: tuple[tuple[str, str, str], ...],
) -> ScorerOutput:
    """Apply PLAN §3.11 to every soft cancel/replacement action."""

    matched = _collect_local_best_pair_edges(
        artifacts,
        params,
        include_price=False,
        transform=_build_response_pair_transform(
            artifacts, params, rules=rules
        ),
        transform_logic=name,
    )
    if _native_pair_evidence(matched, "response_action_ts"):
        return _pair_evidence_output(artifacts, name, matched,
            anchor_column="response_action_ts", reject_nonfinite=True)
    evidence = [
        (
            (int(row.cancel_order_id), int(row.replacement_order_id)),
            float(row.edge_score),
            pd.Timestamp(row.response_action_ts),
            f"{row.sequence_mode}:{row.response_source}:{int(row.cancel_seq)}",
        )
        for row in matched.itertuples(index=False)
        if not pd.isna(row.edge_score)
    ]
    return _evidence_output(artifacts, name, evidence)


def _response_action_anchor(edge: object) -> tuple[int, pd.Timestamp]:
    cancel_seq = int(edge.cancel_seq)
    replacement_seq = int(edge.replacement_submit_seq)
    if replacement_seq < cancel_seq:
        return replacement_seq, pd.Timestamp(edge.replacement_submit_ts)
    return cancel_seq, pd.Timestamp(edge.cancel_ts)


def _response_action_profile(
    artifacts: SharedArtifacts,
    edge: object,
    params: ScoreParameters,
    *,
    cancel_rows: dict[tuple[int, int], pd.Series],
) -> dict[str, float]:
    directed = _optional_signed(edge.directed_price_change_ticks)
    aggressive = sat(max(directed, 0.0), c=params.c_price) if directed is not None else 0.0
    retreat_price = sat(max(-directed, 0.0), c=params.c_price) if directed is not None else 0.0
    old_qty = _optional_positive(edge.cancel_remaining_before)
    new_qty = _optional_non_negative(edge.replacement_submit_qty)
    quantity_reduction = (
        sat(
            max(old_qty - new_qty, 0.0) / old_qty,
            c=params.c_quantity_reduction,
        )
        if old_qty is not None and new_qty is not None
        else 0.0
    )
    retreat = max(retreat_price, quantity_reduction)

    cancel = cancel_rows.get((int(edge.cancel_order_id), int(edge.cancel_seq)))
    replacement = _prestate_for_order(artifacts, int(edge.replacement_order_id))
    old_ahead = (
        _optional_non_negative(cancel.get("qty_ahead_pre")) if cancel is not None else None
    )
    new_ahead = (
        _optional_non_negative(replacement.get("qty_ahead_pre"))
        if replacement is not None
        else None
    )
    from .visible_candidate_policy import active_policy
    visibility = active_policy()
    if visibility is not None and int(edge.replacement_order_id) in visibility.pure_ids:
        new_ahead = None
    queue = _queue_improvement(old_ahead, new_ahead, params)
    if artifacts.input_options.public_order_behavior:
        from .formal_response_engine import ResponseActionProfileSignature
        from .formal_factor_input import public_response_profiles
        signature = ResponseActionProfileSignature('replacement_action_profile_v1',
            params.c_price, params.c_quantity_reduction, params.c_queue_improvement,
            theta_marketability_ticks=params.theta_marketability_ticks)
        context = artifacts.pair_stock_context or build_pair_stock_context(artifacts)
        arguments = dict(cancel_ids=np.array([int(edge.cancel_order_id)]),
            cancel_sequences=np.array([int(edge.cancel_seq)]),
            replacement_ids=np.array([int(edge.replacement_order_id)]),
            cancel_remaining=np.array([float(edge.cancel_remaining_before)]))
        profiles = {signature: (np.array([aggressive]), np.array([retreat]),
                               np.array([0.0 if math.isnan(queue) else queue]))}
        values = public_response_profiles(context, signature, **arguments, profiles=profiles[signature])
        return dict(zip(('aggressive','retreat','queue'), (float(value[0]) for value in values)))
    return {
        "aggressive": aggressive,
        "retreat": retreat,
        "queue": 0.0 if math.isnan(queue) else queue,
    }


def _response_candidates_for_edge(
    artifacts: SharedArtifacts,
    edge: object,
    old: object,
    *,
    action_seq: int,
    action_ts: pd.Timestamp,
    link_score: float,
    action_profile: dict[str, float],
    params: ScoreParameters,
    rules: tuple[tuple[str, str, str], ...],
) -> list[dict[str, object]]:
    side = str(edge.side)
    del old
    context = artifacts.pair_stock_context
    response_context = (
        context.response
        if isinstance(context, PairStockContext)
        else None
    )
    frame = artifacts.market_impacts
    action_ts_ns = int(pd.Timestamp(action_ts).value)
    response_lookback_seconds = float(
        getattr(artifacts, "response_lookback_seconds", 1.0)
    )
    if not math.isfinite(response_lookback_seconds) or (
        response_lookback_seconds <= 0
    ):
        raise ValueError("response_lookback_seconds must be positive")
    evidence_start_ts_ns = int(
        pd.Timestamp.combine(
            pd.Timestamp(str(artifacts.date)).date(),
            artifacts.factor_window_spec.evidence_start,
        ).value
    )
    lower_ts_ns = max(
        action_ts_ns
        - round(response_lookback_seconds * 1_000_000_000),
        evidence_start_ts_ns,
    )
    if isinstance(response_context, ResponseStockContext):
        if not set(column for column, _, _ in rules).issubset(
            response_context.strengths
        ):
            return []
        selected_positions = response_context.before_action(
            side,
            action_seq=int(action_seq),
            action_ts_ns=action_ts_ns,
            lookback_seconds=response_context.response_lookback_seconds,
            evidence_start_ts_ns=response_context.evidence_start_ts_ns,
        )
    else:
        required = {
            "shock_seq",
            "shock_ts",
            "response_side",
            "trigger_order_ids",
            *(column for column, _, _ in rules),
        }
        if frame.empty or not required.issubset(frame.columns):
            return []
        impact_index = artifacts.market_impact_index
        if isinstance(impact_index, MarketImpactIndex):
            selected = impact_index.before_action(
                side,
                action_seq=int(action_seq),
                action_ts_ns=action_ts_ns,
                lookback_seconds=response_lookback_seconds,
                evidence_start_ts_ns=evidence_start_ts_ns,
            )
        else:
            shock_sequences = pd.to_numeric(
                frame["shock_seq"], errors="coerce"
            )
            shock_timestamps_ns = pd.Series(to_datetime(
                frame["shock_ts"], errors="coerce"
            ).to_numpy(dtype="datetime64[ns]").view(np.int64), index=frame.index)
            selected = frame.loc[
                frame["response_side"].astype(str).eq(side)
                & shock_sequences.lt(int(action_seq))
                & shock_timestamps_ns.ge(lower_ts_ns)
                & shock_timestamps_ns.le(action_ts_ns)
            ]
    excluded_ids = {int(edge.cancel_order_id), int(edge.replacement_order_id)}
    candidates: list[dict[str, object]] = []
    if isinstance(response_context, ResponseStockContext):
        impacts = (
            (
                response_context.trigger_ids_at(position),
                pd.Timestamp(response_context.shock_timestamps[position]),
                int(response_context.shock_sequences[position]),
                position,
            )
            for position in selected_positions
        )
    else:
        impacts = (
            (
                _integer_collection(
                    getattr(impact, "trigger_order_ids", ())
                ),
                pd.Timestamp(impact.shock_ts),
                int(impact.shock_seq),
                impact,
            )
            for impact in selected.itertuples(index=False)
        )
    for trigger_values, shock_ts, shock_seq, impact_source in impacts:
        trigger_ids = {int(value) for value in trigger_values}
        if trigger_ids & excluded_ids:
            continue
        if shock_ts > action_ts:
            continue
        time_score = _hybrid_kernel(
            shock_ts,
            action_ts,
            shock_seq,
            action_seq,
            params,
        )
        if math.isnan(time_score):
            continue
        for strength_column, action_mode, response_kind in rules:
            strength = _optional_non_negative(
                response_context.strength_at(
                    strength_column,
                    side,
                    int(impact_source),
                )
                if isinstance(response_context, ResponseStockContext)
                else getattr(impact_source, strength_column, None)
            )
            action = _optional_non_negative(action_profile.get(action_mode))
            if strength is None or action is None or strength <= 0.0 or action <= 0.0:
                continue
            consistency = min(max(link_score * action, 0.0), 1.0)
            score = min(max(strength * time_score * consistency, 0.0), 1.0)
            candidates.append(
                {
                    "score": score,
                    "shock_strength": strength,
                    "time_score": time_score,
                    "action_consistency": consistency,
                    "response_kind": response_kind,
                    "response_direction": action_mode,
                    "shock_seq": shock_seq,
                    "shock_ts": shock_ts,
                    "action_seq": int(action_seq),
                    "action_ts": action_ts,
                    "latency_seconds": max((action_ts - shock_ts).total_seconds(), 0.0),
                }
            )
    return candidates


def _integer_collection(value: object) -> set[int]:
    if isinstance(value, (list, tuple, set, frozenset)):
        items = value
    elif value is None or pd.isna(value):
        items = ()
    else:
        items = (value,)
    result: set[int] = set()
    for item in items:
        try:
            result.add(int(item))
        except (TypeError, ValueError):
            continue
    return result


def _unified_response_rules() -> tuple[tuple[str, str, str], ...]:
    return (
        ("own_bbo_aggressive_strength", "aggressive", "own_bbo_aggressive"),
        ("own_bbo_retreat_strength", "retreat", "own_bbo_retreat"),
        ("opponent_bbo_away_strength", "aggressive", "opponent_bbo_away"),
        ("opponent_bbo_toward_strength", "retreat", "opponent_bbo_toward"),
        ("queue_dilution_strength", "queue", "queue_dilution"),
        (
            "aggressive_trade_pressure_strength",
            "aggressive",
            "trade_pressure_aggressive",
        ),
        ("retreat_trade_pressure_strength", "retreat", "trade_pressure_retreat"),
        ("spread_narrowing_strength", "aggressive", "spread_narrowing"),
        ("spread_widening_strength", "retreat", "spread_widening"),
        (
            "aggressive_imbalance_flip_strength",
            "aggressive",
            "imbalance_flip_aggressive",
        ),
        (
            "retreat_imbalance_flip_strength",
            "retreat",
            "imbalance_flip_retreat",
        ),
        ("volatility_jump_strength", "retreat", "volatility_jump"),
    )


def _response_surface_observable(artifacts: SharedArtifacts) -> bool:
    context = artifacts.pair_stock_context
    if isinstance(context, PairStockContext):
        return set(column for column, _, _ in _unified_response_rules()).issubset(
            context.response.strengths
        )
    required = {
        "shock_seq",
        "shock_ts",
        "response_side",
        "trigger_order_ids",
        *(column for column, _, _ in _unified_response_rules()),
    }
    return required.issubset(artifacts.market_impacts.columns)


def _best_unified_response_candidate(
    artifacts: SharedArtifacts,
    edge: object,
    params: ScoreParameters,
    *,
    lifecycle: dict[int, object],
    cancel_rows: dict[tuple[int, int], pd.Series],
) -> ResponseQueryResult | None:
    rules = _unified_response_rules()
    context_identity = (
        artifacts.pair_stock_context
        if isinstance(artifacts.pair_stock_context, PairStockContext)
        else artifacts
    )
    cache_key = response_query_cache_key(
        context_identity,
        edge,
        params,
        rules,
    )
    workspace = current_scoring_workspace()
    if workspace is not None:
        found, cached = workspace.lookup(
            "response_primitive",
            cache_key,
        )
        if found:
            return cached
    started = time.perf_counter()
    result: ResponseQueryResult | None = None
    if _response_surface_observable(artifacts):
        old = lifecycle.get(int(edge.cancel_order_id))
        if old is not None and not pd.isna(edge.edge_score):
            action_seq, action_ts = _response_action_anchor(edge)
            profile = _response_action_profile(
                artifacts,
                edge,
                params,
                cancel_rows=cancel_rows,
            )
            candidates = _response_candidates_for_edge(
                artifacts,
                edge,
                old,
                action_seq=action_seq,
                action_ts=action_ts,
                link_score=float(edge.edge_score),
                action_profile=profile,
                params=params,
                rules=rules,
            )
            if candidates:
                best = max(
                    candidates,
                    key=lambda value: (
                        float(value["score"]),
                        int(value["shock_seq"]),
                        str(value["response_kind"]),
                    ),
                )
                result = ResponseQueryResult(
                    score=float(best["score"]),
                    shock_seq=int(best["shock_seq"]),
                    shock_ts=pd.Timestamp(best["shock_ts"]),
                    response_kind=str(best["response_kind"]),
                    action_seq=int(best["action_seq"]),
                    action_ts=pd.Timestamp(best["action_ts"]),
                )
    if workspace is not None:
        workspace.add_phase(
            "response_query",
            time.perf_counter() - started,
        )
        workspace.store("response_primitive", cache_key, result)
    return result


def _best_unified_response_for_edge(
    artifacts: SharedArtifacts,
    edge: object,
    params: ScoreParameters,
    *,
    lifecycle: dict[int, object],
    cancel_rows: dict[tuple[int, int], pd.Series],
    surface_observable: bool,
) -> float:
    if not surface_observable:
        return math.nan
    candidate = _best_unified_response_candidate(
        artifacts,
        edge,
        params,
        lifecycle=lifecycle,
        cancel_rows=cancel_rows,
    )
    # A complete response surface with no eligible causal shock is observed
    # absence, not missing data.
    return float(candidate.score) if candidate is not None else 0.0


def _two_sided_leg_quality(
    artifacts: SharedArtifacts,
    edge: object,
    params: ScoreParameters,
    *,
    cancel_rows: dict[tuple[int, int], pd.Series],
    lifecycle: dict[int, object],
) -> float:
    old = lifecycle.get(int(edge.cancel_order_id))
    replacement = lifecycle.get(int(edge.replacement_order_id))
    cancel = cancel_rows.get((int(edge.cancel_order_id), int(edge.cancel_seq)))
    replacement_pre = _prestate_for_order(artifacts, int(edge.replacement_order_id))
    if old is None or replacement is None or cancel is None or replacement_pre is None:
        return math.nan
    old_distance = _same_side_bbo_distance(artifacts, old, cancel)
    replacement_distance = _same_side_bbo_distance(
        artifacts,
        replacement,
        replacement_pre,
    )
    if not math.isfinite(old_distance) or not math.isfinite(replacement_distance):
        return math.nan
    if (
        old_distance > params.theta_bbo_ticks
        or replacement_distance > params.theta_bbo_ticks
    ):
        return 0.0
    return _geometric_mean(
        [
            float(edge.edge_score),
            bbo_proximity(old_distance, theta_bbo=params.theta_bbo_ticks),
            bbo_proximity(
                replacement_distance, theta_bbo=params.theta_bbo_ticks
            ),
        ]
    )


def _chain_state_response(
    artifacts: SharedArtifacts,
    params: ScoreParameters,
    chain_artifact: ChainArtifact,
) -> dict[str, float]:
    response_scores = _unified_response_scores_for_edges(
        artifacts,
        params,
        chain_artifact.edges,
        cache_variant="standard_local_best",
    )
    by_chain_sum: dict[str, float] = {}
    by_chain_count: dict[str, int] = {}
    for chain_id_value, response_score in zip(
        chain_artifact.edges["chain_id"],
        response_scores,
        strict=True,
    ):
        chain_id = str(chain_id_value)
        value = (
            float(response_score)
            if math.isfinite(float(response_score))
            else 0.0
        )
        by_chain_sum[chain_id] = by_chain_sum.get(chain_id, 0.0) + value
        by_chain_count[chain_id] = by_chain_count.get(chain_id, 0) + 1
    return {
        chain_id: total / by_chain_count[chain_id]
        for chain_id, total in by_chain_sum.items()
    }


def _unified_response_scores_for_edges(
    artifacts: SharedArtifacts,
    params: ScoreParameters,
    edges: pd.DataFrame,
    *,
    cache_variant: str,
) -> np.ndarray:
    """Evaluate all unified Response rings in one exact vectorized batch."""

    if edges.empty:
        return np.empty(0, dtype=np.float64)
    context = artifacts.pair_stock_context
    workspace = current_scoring_workspace()
    cache_key = (
        str(cache_variant),
        pair_score_key(
            params,
            quantity_component="best_of_cancelled_or_residual",
            include_price=True,
        ),
        ResponseKernelSignature.from_parameters(params),
        ResponseActionProfileSignature(
            semantics="replacement_action_profile_v1",
            c_price=float(params.c_price),
            c_quantity_reduction=float(params.c_quantity_reduction),
            c_queue_improvement=float(params.c_queue_improvement),
            theta_marketability_ticks=(None if params.theta_marketability_ticks is None
                else float(params.theta_marketability_ticks)),
        ),
        tuple(ResponseRuleSpec(*rule) for rule in _unified_response_rules()),
    )
    if workspace is not None:
        found, cached = workspace.lookup("response_edge_batch", cache_key)
        if found:
            values = np.asarray(cached, dtype=np.float64)
            if len(values) != len(edges):
                raise RuntimeError(
                    "cached unified Response batch row count changed"
                )
            return values

    started = time.perf_counter()
    if isinstance(context, PairStockContext):
        action_profile = cache_key[3]
        rules = cache_key[4]
        assert isinstance(
            action_profile, ResponseActionProfileSignature
        )
        assert isinstance(rules, tuple)
        kernel = ResponseKernelSignature.from_parameters(params)
        pair_signature = ("unified_response_pair_v1", *cache_key[1])
        compute_group = ResponseComputeGroup(
            base_logic="unified_response",
            evaluator=RESPONSE_EVALUATOR_IMPACT,
            pair_score_signature=pair_signature,
            kernel_signature=kernel,
            action_profile_signature=action_profile,
            rule_specs=rules,
        )
        output_identity = ("unified_response_edges_v1",)
        plan = ResponseReductionPlan(
            kernel_signatures=(kernel,),
            rule_specs=rules,
            compute_groups=(compute_group,),
            outputs=(
                ResponseOutputSpec(
                    output_identity=output_identity,
                    base_logic="unified_response",
                    registered_logic="unified_response_v1",
                    compute_group=compute_group,
                ),
            ),
        )
        evaluator = ResponseBatchEvaluator(context=context,plan=plan,execution_mode='optimized')
        batch = evaluator.evaluate(
            None,
            {pair_signature: edges},
        )[output_identity]
        values = np.asarray(batch.edge_score, dtype=np.float64).copy()
        if _response_surface_observable(artifacts):
            values[~np.isfinite(values)] = 0.0
    else:
        lifecycle = _lifecycle_by_order(artifacts)
        cancel_rows = _cancel_prestate_map(artifacts)
        observable = _response_surface_observable(artifacts)
        values = np.fromiter(
            (
                _best_unified_response_for_edge(
                    artifacts,
                    edge,
                    params,
                    lifecycle=lifecycle,
                    cancel_rows=cancel_rows,
                    surface_observable=observable,
                )
                for edge in edges.itertuples(index=False)
            ),
            dtype=np.float64,
            count=len(edges),
        )
    if workspace is not None:
        workspace.add_phase(
            "response_query",
            time.perf_counter() - started,
        )
        workspace.store("response_edge_batch", cache_key, values)
    return values


def _interval_nonperiodicity(intervals: list[float]) -> float:
    if len(intervals) < 2:
        return 0.0
    mean = sum(intervals) / len(intervals)
    if mean <= 0.0:
        return 0.0
    variance = sum((value - mean) ** 2 for value in intervals) / len(intervals)
    cv = math.sqrt(max(variance, 0.0)) / mean
    return min(max(cv / (1.0 + cv), 0.0), 1.0)


def _causal_trade_prints(
    lifecycle: pd.DataFrame,
    *,
    window_spec: FactorWindowSpec,
) -> list[tuple[pd.Timestamp, float, float]]:
    """Deduplicate lifecycle trade children without inspecting future prices."""

    by_identity: dict[tuple[int, int], tuple[pd.Timestamp, float, float]] = {}
    window_proven = _lifecycle_child_window_proven(
        lifecycle,
        window_spec,
    )
    bounds_by_day: dict[
        object,
        tuple[pd.Timestamp, pd.Timestamp],
    ] = {}
    trade_columns = [name for name in ("channel_no", "trade_events") if name in lifecycle.columns]
    trade_lifecycle = lifecycle.loc[:, trade_columns] if "channel_no" in trade_columns else lifecycle
    for row in trade_lifecycle.itertuples(index=False):
        channel = int(getattr(row, "channel_no"))
        for event in _event_dicts(getattr(row, "trade_events", [])):
            timestamp_value = event.get("ts")
            seq_value = _optional_non_negative(event.get("seq"))
            if pd.isna(timestamp_value) or seq_value is None:
                continue
            timestamp = pd.Timestamp(timestamp_value)
            if not window_proven:
                day = timestamp.date()
                bounds = bounds_by_day.get(day)
                if bounds is None:
                    bounds = (
                        pd.Timestamp.combine(
                            day,
                            window_spec.evidence_start,
                        ),
                        pd.Timestamp.combine(
                            day,
                            window_spec.evidence_end_exclusive,
                        ),
                    )
                    bounds_by_day[day] = bounds
                if not bounds[0] <= timestamp < bounds[1]:
                    continue
            price = _optional_positive(event.get("price_tick"))
            qty = _optional_positive(event.get("qty"))
            if price is None or qty is None:
                continue
            key = (channel, int(seq_value))
            value = (timestamp, price, qty)
            existing = by_identity.get(key)
            if existing is not None and existing != value:
                raise ValueError("conflicting duplicated lifecycle trade print")
            by_identity[key] = value
    return sorted(by_identity.values(), key=lambda value: value[0])


@dataclass(frozen=True)
class _CausalTradeIndex:
    timestamps: tuple[pd.Timestamp, ...]
    timestamp_ns: np.ndarray
    prices: np.ndarray
    quantities: np.ndarray
    quantity_prefix: np.ndarray
    price_quantity_prefix: np.ndarray
    price_prefix: np.ndarray
    price_square_prefix: np.ndarray
    interval_value_prefix: np.ndarray

    @classmethod
    def from_prints(
        cls,
        prints: list[tuple[pd.Timestamp, float, float]],
    ) -> "_CausalTradeIndex":
        timestamps = tuple(value[0] for value in prints)
        timestamp_ns = np.asarray(
            [int(value.value) for value in timestamps],
            dtype=np.int64,
        )
        prices = np.asarray([value[1] for value in prints], dtype=np.float64)
        quantities = np.asarray([value[2] for value in prints], dtype=np.float64)

        def prefix(values: np.ndarray) -> np.ndarray:
            return np.concatenate(
                (
                    np.zeros(1, dtype=np.float64),
                    np.cumsum(values, dtype=np.float64),
                )
            )

        interval_values = (
            prices[:-1]
            * (timestamp_ns[1:] - timestamp_ns[:-1]).astype(np.float64)
            / 1_000_000_000.0
            if len(prices) > 1
            else np.empty(0, dtype=np.float64)
        )
        arrays = (
            timestamp_ns,
            prices,
            quantities,
            prefix(quantities),
            prefix(prices * quantities),
            prefix(prices),
            prefix(prices * prices),
            prefix(interval_values),
        )
        for values in arrays:
            values.setflags(write=False)
        return cls(
            timestamps=timestamps,
            timestamp_ns=timestamp_ns,
            prices=prices,
            quantities=quantities,
            quantity_prefix=arrays[3],
            price_quantity_prefix=arrays[4],
            price_prefix=arrays[5],
            price_square_prefix=arrays[6],
            interval_value_prefix=arrays[7],
        )


def _causal_cost_references(
    edge: pd.Series,
    cancel: pd.Series | None,
    trade_index: _CausalTradeIndex,
    *,
    cancel_ts: pd.Timestamp,
    params: ScoreParameters,
    raw_units_per_tick: int,
) -> dict[str, object] | None:
    if cancel is None:
        return None
    bid_raw = _optional_positive(cancel.get("best_bid_tick_pre"))
    ask_raw = _optional_positive(cancel.get("best_ask_tick_pre"))
    microprice_raw = _optional_positive(cancel.get("microprice_tick_pre"))
    old_price = _optional_positive(edge.get("old_price_tick"))
    spread_raw = _optional_non_negative(cancel.get("spread_ticks_pre"))
    side = str(edge.get("side"))
    if (
        bid_raw is None
        or ask_raw is None
        or ask_raw <= bid_raw
        or microprice_raw is None
        or old_price is None
        or spread_raw is None
        or side not in {"B", "S"}
    ):
        return None
    bid = float(
        raw_gap_to_ticks(
            bid_raw,
            raw_units_per_tick,
            absolute=False,
        )
    )
    ask = float(
        raw_gap_to_ticks(
            ask_raw,
            raw_units_per_tick,
            absolute=False,
        )
    )
    # Microprice is a depth-weighted derived coordinate and need not lie on
    # the exchange quote grid even when every contributing BBO price does.
    microprice = float(microprice_raw) / float(raw_units_per_tick)
    spread = float(
        raw_gap_to_ticks(spread_raw, raw_units_per_tick)
    )
    opponent = ask if side == "B" else bid
    start = cancel_ts - pd.Timedelta(seconds=params.theta_wall_seconds)
    left = bisect_left(trade_index.timestamps, start)
    right = bisect_left(
        trade_index.timestamps,
        cancel_ts,
        lo=left,
    )
    if right <= left:
        return None
    total_qty = float(
        trade_index.quantity_prefix[right]
        - trade_index.quantity_prefix[left]
    )
    if total_qty <= 0.0:
        return None
    vwap = float(
        (
            trade_index.price_quantity_prefix[right]
            - trade_index.price_quantity_prefix[left]
        )
        / total_qty
    )
    cancel_ns = int(cancel_ts.value)
    duration_total = max(
        (cancel_ns - int(trade_index.timestamp_ns[left]))
        / 1_000_000_000.0,
        0.0,
    )
    interval_value = float(
        trade_index.interval_value_prefix[right - 1]
        - trade_index.interval_value_prefix[left]
    )
    tail_duration = max(
        (cancel_ns - int(trade_index.timestamp_ns[right - 1]))
        / 1_000_000_000.0,
        0.0,
    )
    twap = (
        (
            interval_value
            + float(trade_index.prices[right - 1]) * tail_duration
        )
        / duration_total
        if duration_total > 0.0
        else float(
            (
                trade_index.price_prefix[right]
                - trade_index.price_prefix[left]
            )
            / (right - left)
        )
    )
    count = right - left
    price_sum = float(
        trade_index.price_prefix[right]
        - trade_index.price_prefix[left]
    )
    mean = price_sum / count
    price_square_sum = float(
        trade_index.price_square_prefix[right]
        - trade_index.price_square_prefix[left]
    )
    variance = max(price_square_sum / count - mean * mean, 0.0)
    normalizer = max(spread, math.sqrt(variance), 1.0)
    references = [old_price, (bid + ask) / 2.0, microprice, vwap, twap, opponent]
    if any(not math.isfinite(value) or value <= 0.0 for value in references):
        return None
    return {"prices": references, "normalizer": normalizer}


def _chain_execution_prints(
    order_ids: tuple[int, ...],
    lifecycle: dict[int, object],
    *,
    after: pd.Timestamp,
    window_spec: FactorWindowSpec,
    raw_units_per_tick: int,
    window_proven: bool = False,
) -> list[tuple[pd.Timestamp, float, float]]:
    end = pd.Timestamp.combine(
        after.date(), window_spec.evidence_end_exclusive
    )
    values: dict[int, tuple[pd.Timestamp, float, float]] = {}
    for order_id in order_ids:
        row = lifecycle.get(int(order_id))
        if row is None:
            continue
        for event in _event_dicts(getattr(row, "trade_events", [])):
            timestamp_value = event.get("ts")
            seq_value = _optional_non_negative(event.get("seq"))
            if pd.isna(timestamp_value) or seq_value is None:
                continue
            timestamp = pd.Timestamp(timestamp_value)
            # Price/quantity are read only after the event passes the causal
            # evidence-window gate.
            if timestamp < after or (
                not window_proven and timestamp >= end
            ):
                continue
            price = _optional_positive(event.get("price_tick"))
            qty = _optional_positive(event.get("qty"))
            if price is None or qty is None:
                continue
            identity = int(seq_value)
            candidate = (
                timestamp,
                float(
                    raw_gap_to_ticks(
                        price,
                        raw_units_per_tick,
                        absolute=False,
                    )
                ),
                qty,
            )
            existing = values.get(identity)
            if existing is not None and existing != candidate:
                raise ValueError("conflicting chain execution print")
            values[identity] = candidate
    return sorted(values.values(), key=lambda value: value[0])


def _lifecycle_child_window_proven(
    lifecycle: pd.DataFrame,
    window_spec: FactorWindowSpec,
) -> bool:
    """Return whether lifecycle children carry the upstream window proof."""

    return (
        str(lifecycle.attrs.get("child_event_window_spec_hash", ""))
        == window_spec.spec_hash
    )


def _optional_signed(value: object) -> float | None:
    if value is None or pd.isna(value):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _non_negative_values(
    values: pd.Series,
) -> tuple[np.ndarray, np.ndarray]:
    numeric = pd.to_numeric(values, errors="coerce").to_numpy(
        dtype=np.float64,
        copy=False,
    )
    valid = np.isfinite(numeric) & (numeric >= 0.0)
    return numeric, valid


def _fraction_values(
    values: pd.Series,
) -> tuple[np.ndarray, np.ndarray]:
    numeric, valid = _non_negative_values(values)
    return numeric, valid & (numeric <= 1.0)


def _wall_distance_values(
    starts: pd.Series,
    ends: pd.Series,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    start_values = to_datetime(
        starts,
        errors="coerce",
    ).to_numpy(dtype="datetime64[ns]", copy=False)
    end_values = to_datetime(
        ends,
        errors="coerce",
    ).to_numpy(dtype="datetime64[ns]", copy=False)
    valid = ~np.isnat(start_values) & ~np.isnat(end_values)
    start_ns = start_values.view(np.int64)
    end_ns = end_values.view(np.int64)
    start_day_ns = (
        start_values.astype("datetime64[D]")
        .astype("datetime64[ns]")
        .view(np.int64)
    )
    end_day_ns = (
        end_values.astype("datetime64[D]")
        .astype("datetime64[ns]")
        .view(np.int64)
    )
    evidence_start_ns = 9 * 3_600_000_000_000 + 30 * 60_000_000_000
    evidence_end_ns = 10 * 3_600_000_000_000 + 30 * 60_000_000_000
    within = (
        valid
        & (start_day_ns == end_day_ns)
        & (start_ns >= start_day_ns + evidence_start_ns)
        & (start_ns < start_day_ns + evidence_end_ns)
        & (end_ns >= end_day_ns + evidence_start_ns)
        & (end_ns < end_day_ns + evidence_end_ns)
    )
    distance = np.abs(end_ns - start_ns).astype(np.float64) / 1_000_000_000.0
    return distance, valid, within


def _wall_kernel_values(
    starts: pd.Series,
    ends: pd.Series,
    *,
    theta: float,
    p: float,
) -> np.ndarray:
    distance, valid, within = _wall_distance_values(starts, ends)
    result = np.full(len(distance), np.nan, dtype=np.float64)
    result[valid & ~within] = 0.0
    selected = valid & within
    result[selected] = np.exp(
        -np.power(distance[selected] / float(theta), float(p))
    )
    return result


def _hybrid_kernel_values(
    starts: pd.Series,
    ends: pd.Series,
    start_sequences: pd.Series,
    end_sequences: pd.Series,
    params: ScoreParameters,
) -> np.ndarray:
    distance, valid_time, within = _wall_distance_values(starts, ends)
    start_values = pd.to_numeric(start_sequences, errors="coerce")
    end_values = pd.to_numeric(end_sequences, errors="coerce")
    def integer_positions(values):
        valid = (np.isfinite(values) & values.ge(0) & values.le(np.iinfo(np.int64).max)
                 & values.mod(1).eq(0))
        return values.where(valid, 0).to_numpy(dtype=np.int64), valid.to_numpy(dtype=bool, na_value=False)
    start_seq, start_valid = integer_positions(start_values)
    end_seq, end_valid = integer_positions(end_values)
    valid_sequence = start_valid & end_valid
    valid = valid_time & valid_sequence
    result = np.full(len(distance), np.nan, dtype=np.float64)
    result[valid & ~within] = 0.0
    selected = valid & within
    event_distance = np.maximum(
        np.abs(end_seq[selected] - start_seq[selected]) - 1.0,
        0.0,
    )
    wall = np.exp(
        -np.power(
            distance[selected] / float(params.theta_wall_seconds),
            float(params.p),
        )
    )
    event = np.exp(
        -np.power(
            event_distance / float(params.theta_events),
            float(params.p),
        )
    )
    result[selected] = np.sqrt(wall * event)
    return result


def _lifecycle_score_series(
    artifacts: SharedArtifacts,
    name: str,
    values: np.ndarray,
) -> pd.Series:
    return pd.Series(
        np.asarray(values, dtype=np.float64),
        index=pd.Index(
            artifacts.lifecycle["order_id"].to_numpy(
                dtype=np.int64,
                copy=False,
            ),
            name="order_id",
        ),
        dtype="float64",
        name=name,
    )


def _row_scores(
    artifacts: SharedArtifacts,
    name: str,
    scorer: Callable[[object], float],
) -> pd.Series:
    values = {
        int(row.order_id): float(scorer(row))
        for row in _lifecycle_rows(artifacts)
    }
    return pd.Series(values, dtype="float64", name=name).rename_axis("order_id")


def _lifecycle_rows(artifacts: SharedArtifacts) -> tuple[object, ...]:
    workspace = current_scoring_workspace()
    identity = (
        artifacts.pair_stock_context
        if isinstance(artifacts.pair_stock_context, PairStockContext)
        else artifacts
    )
    key = ("lifecycle_namedtuples_v1", id(identity), id(artifacts.lifecycle))

    def build() -> tuple[object, ...]:
        return tuple(artifacts.lifecycle.itertuples(index=False))

    if workspace is None:
        return build()
    return workspace.get_or_compute("order_projection", key, build)


def _score_map_series(
    artifacts: SharedArtifacts,
    name: str,
    scorer: Callable[[int], float],
) -> pd.Series:
    values = {
        int(order_id): float(scorer(int(order_id)))
        for order_id in artifacts.lifecycle["order_id"]
    }
    return pd.Series(
        values,
        dtype="float64",
        name=name,
    ).rename_axis("order_id")


def _marketability_speed_product(
    marketability_value: float,
    speed_value: float,
) -> float:
    if (
        not math.isfinite(float(marketability_value))
        or not math.isfinite(float(speed_value))
    ):
        return math.nan
    return float(marketability_value) * min(1.0, float(speed_value))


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


def _active_revision_public_geometry(artifacts, edges):
    """Read F51 geometry once from the certified public limit-order axes."""
    from .formal_factor_input import lookup_column

    if not artifacts.input_options.public_order_behavior:
        return None
    context = artifacts.pair_stock_context
    life, orders, cancels = context.lifecycle, context.order_prestate, context.cancel_prestate
    types, sides = life.columns.get("ord_type"), life.columns.get("side")
    if types is None or sides is None or not np.all(types.astype(str) == "L"):
        return None
    columns = ((life, ("submit_price_tick", "cancel_ratio")),
        (orders, ("best_bid_tick_pre", "best_ask_tick_pre", "qty_ahead_pre")),
        (cancels, ("best_bid_tick_pre", "best_ask_tick_pre", "qty_ahead_pre")))
    if any(lookup.columns[name].dtype.kind not in "iuf" for lookup, names in columns
            for name in names if name in lookup.columns):
        return None

    old_ids = edges.cancel_order_id.to_numpy(dtype=np.int64)
    new_ids = edges.replacement_order_id.to_numpy(dtype=np.int64)
    old, new = life.positions(old_ids), life.positions(new_ids)
    cancel = cancels.positions(old_ids, edges.cancel_seq.to_numpy(dtype=np.int64))
    order = orders.positions(new_ids)
    present = (old >= 0) & (new >= 0) & (cancel >= 0) & (order >= 0)
    if not present.any():
        return None

    def distances(action_lookup, action_positions, life_positions):
        side = sides[np.maximum(life_positions, 0)].astype(str)
        bid = lookup_column(action_lookup, "best_bid_tick_pre", action_positions)
        ask = lookup_column(action_lookup, "best_ask_tick_pre", action_positions)
        best = np.where(side == "B", bid, ask)
        price = lookup_column(life, "submit_price_tick", life_positions)
        valid = present & ((side == "B") | (side == "S")) & np.isfinite(best) & (best > 0)
        valid &= np.isfinite(price) & (price > 0)
        gaps = np.abs(price[valid] - best[valid])
        if np.any(gaps >= 2**53):
            return None
        result = np.full(len(edges), np.nan)
        if len(gaps):
            result[valid] = raw_gaps_to_ticks(gaps, _raw_units_per_tick(artifacts))
        return result

    old_distances, new_distances = distances(cancels, cancel, old), distances(orders, order, new)
    if old_distances is None or new_distances is None:
        return None
    return (present, old_distances, new_distances, lookup_column(life, "cancel_ratio", old),
        lookup_column(cancels, "qty_ahead_pre", cancel), lookup_column(orders, "qty_ahead_pre", order))


def _active_revision_urgencies(
    artifacts: SharedArtifacts, params: ScoreParameters, edges: pd.DataFrame,
) -> np.ndarray | None:
    """Batch scalar urgencies on a bound stock-day axis."""
    context = artifacts.pair_stock_context
    if len(edges) < 128 or not isinstance(context, PairStockContext):
        return None
    if context.date != str(artifacts.date) or context.code != str(artifacts.code).zfill(6):
        return None
    lookup = context.lifecycle
    submitted = lookup.columns.get('submit_ts')
    sequences = lookup.columns.get('submit_seq')
    if submitted is None or sequences is None or submitted.dtype.kind != 'M' or sequences.dtype.kind != 'i':
        return None
    if (not all(isinstance(edges[name].dtype, np.dtype) for name in ('cancel_order_id', 'cancel_seq', 'cancel_ts'))
            or edges.cancel_order_id.dtype.kind != 'i' or edges.cancel_seq.dtype.kind != 'i'
            or edges.cancel_ts.dtype.kind != 'M'):
        return None
    positions = lookup.positions(edges.cancel_order_id.to_numpy())
    found = positions >= 0
    starts = np.full(len(edges), pd.NaT.value, dtype=np.int64)
    first_seq = np.zeros(len(edges), dtype=np.int64)
    starts[found] = submitted[positions[found]].astype('datetime64[ns]').view(np.int64)
    first_seq[found] = sequences[positions[found]]
    ends = edges.cancel_ts.to_numpy(dtype='datetime64[ns]').view(np.int64)
    last_seq = edges.cancel_seq.to_numpy(dtype=np.int64, copy=False)
    if np.any(first_seq < 0) or np.any(last_seq < 0):
        return None
    valid_start, valid_end = starts != pd.NaT.value, ends != pd.NaT.value
    day_ns = pd.Timestamp(artifacts.date).normalize().value
    day_width = 86_400_000_000_000
    if (np.any(starts[valid_start] // day_width != day_ns // day_width)
            or np.any(ends[valid_end] // day_width != day_ns // day_width)):
        return None
    # The scalar urgency uses the primitive's default segment boundary.
    window = default_factor_window_spec()
    def boundary(wall):
        return day_ns + ((wall.hour * 3600 + wall.minute * 60 + wall.second) * 1_000_000_000
            + wall.microsecond * 1000)
    valid = found & valid_start & valid_end
    result = np.full(len(edges), np.nan)
    # F51 retains the scalar urgency's float64 values under either pair backend.
    result[valid] = _response_time_kernel_hybrid_batch(
        starts[valid], ends[valid], first_seq[valid], last_seq[valid],
        float(params.theta_wall_seconds), float(params.theta_events), float(params.p),
        boundary(window.evidence_start), boundary(window.evidence_end_exclusive))
    return result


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
    from .visible_candidate_policy import active_policy
    visibility = active_policy()
    if visibility is not None and getattr(visibility, 'version', 2) == 1:
        return float(visibility.v1_marketability([int(row.order_id)])[0])
    if artifacts.input_options.public_order_behavior and row.visible_initial_quantity > 0:
        return 1.0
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
            'M' if str(row.ord_type) == 'V' else str(row.ord_type),
            row.submit_price_tick,
            opponent_best_tick_pre=opponent,
            theta_ticks=params.theta_marketability_ticks,
            effective_price_tick_pre=same_best,
            tick_size=_raw_units_per_tick(artifacts),
        )
    except ValueError:
        return math.nan


def _same_side_bbo_distance(
    artifacts: SharedArtifacts,
    row: object,
    prestate: pd.Series,
) -> float:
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
    return float(
        raw_gap_to_ticks(
            abs(effective - best),
            _raw_units_per_tick(artifacts),
        )
    )


def _raw_units_per_tick(artifacts: SharedArtifacts) -> int:
    metadata = artifacts.quote_tick_metadata
    if metadata is None:
        metadata = resolve_quote_tick_metadata(
            date=artifacts.date,
            code=artifacts.code,
        )
    if metadata.date != str(artifacts.date) or metadata.code != str(
        artifacts.code
    ).zfill(6):
        raise ValueError(
            "quote tick metadata identity does not match scorer stock-day"
        )
    return int(metadata.raw_units_per_tick)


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
) -> object | None:
    context = artifacts.pair_stock_context
    if isinstance(context, PairStockContext):
        value = context.order_prestate.get(int(order_id))
        return value if value is not None else None
    if order_id not in artifacts.order_prestate.index:
        return None
    value = artifacts.order_prestate.loc[order_id]
    if isinstance(value, pd.DataFrame):
        raise ValueError(f"duplicate order prestate rows for order_id={order_id}")
    return value


def _shared_order_prestate(
    artifacts: SharedArtifacts,
) -> Mapping[int, object] | None:
    """Reuse the immutable columnar lookup built once per stock-day."""

    context = artifacts.pair_stock_context
    if isinstance(context, PairStockContext):
        return context.order_prestate
    return None


def _event_dicts(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    return [event for event in value if isinstance(event, dict)]


def _historical_baseline_table(
    artifacts: SharedArtifacts, kind: str, calibration: str
) -> pd.DataFrame:
    frame = artifacts.historical_baselines.get(kind)
    if frame is None or frame.empty:
        raise HistoricalBaselineBlocked(f"missing_hist_baseline:{kind}")
    if "calibration" not in frame.columns:
        raise HistoricalBaselineBlocked(
            f"missing_hist_baseline_calibration:{kind}"
        )
    calibrations = {calibration}
    if calibration == "calib_histmed_stock":
        calibrations.add("calib_histmed_liqfallback")
    selected = frame.loc[
        frame["calibration"].astype(str).isin(calibrations)
    ].copy()
    selected.attrs.update(frame.attrs)
    if selected.empty:
        raise HistoricalBaselineBlocked(
            f"missing_hist_baseline:{kind}:{calibration}"
        )
    return selected


def _is_frozen_baseline(frame: pd.DataFrame) -> bool:
    return (
        "lookup_mode" in frame.columns
        and not frame.empty
        and set(frame["lookup_mode"].astype(str))
        == {"calibration_frozen_lookup_v1"}
    )


def _intraday_minute_bucket(value: object) -> int:
    timestamp = pd.Timestamp(value)
    start = timestamp.normalize() + pd.Timedelta(hours=9, minutes=30)
    bucket = int((timestamp - start).total_seconds() // 60)
    if not 0 <= bucket < 60:
        raise ValueError("cancel timestamp is outside the formal evidence window")
    return bucket


def _intraday_minute_end(value: object) -> pd.Timestamp:
    timestamp = pd.Timestamp(value)
    start = timestamp.normalize() + pd.Timedelta(hours=9, minutes=30)
    return start + pd.Timedelta(minutes=_intraday_minute_bucket(timestamp) + 1)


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


def _v1_score_cancel_urgency(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> pd.Series:
    lifecycle = artifacts.lifecycle
    cancel_fraction, valid_fraction = _fraction_values(
        lifecycle["cancel_ratio"]
    )
    scores = np.full(len(lifecycle), np.nan, dtype=np.float64)
    zero = valid_fraction & (cancel_fraction == 0.0)
    scores[zero] = 0.0
    active = valid_fraction & ~zero
    kernels = _hybrid_kernel_values(
        lifecycle["submit_ts"],
        lifecycle["first_cancel_ts"],
        lifecycle["submit_seq"],
        lifecycle["first_cancel_seq"],
        params,
    )
    scores[active] = cancel_fraction[active] * kernels[active]
    return _lifecycle_score_series(artifacts, "cancel_urgency", scores)


def _v1_score_subhuman_latency_cancel(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> pd.Series:
    lifecycle = artifacts.lifecycle
    cancel_fraction, valid_fraction = _fraction_values(
        lifecycle["cancel_ratio"]
    )
    scores = np.full(len(lifecycle), np.nan, dtype=np.float64)
    zero = valid_fraction & (cancel_fraction == 0.0)
    scores[zero] = 0.0
    active = valid_fraction & ~zero
    kernels = _wall_kernel_values(
        lifecycle["submit_ts"],
        lifecycle["first_cancel_ts"],
        theta=params.theta_wall_seconds,
        p=params.p,
    )
    scores[active] = cancel_fraction[active] * kernels[active]
    return _lifecycle_score_series(
        artifacts,
        "subhuman_latency_cancel",
        scores,
    )


def _v1_score_fleeting_unfilled(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> pd.Series:
    lifecycle = artifacts.lifecycle
    cancel_fraction, valid_cancel = _fraction_values(
        lifecycle["cancel_ratio"]
    )
    fill_fraction, valid_fill = _fraction_values(
        lifecycle["fill_ratio"]
    )
    valid = valid_cancel & valid_fill
    scores = np.full(len(lifecycle), np.nan, dtype=np.float64)
    zero = valid & (cancel_fraction == 0.0)
    scores[zero] = 0.0
    active = valid & ~zero
    kernels = _hybrid_kernel_values(
        lifecycle["submit_ts"],
        lifecycle["first_cancel_ts"],
        lifecycle["submit_seq"],
        lifecycle["first_cancel_seq"],
        params,
    )
    scores[active] = (
        kernels[active]
        * cancel_fraction[active]
        * (1.0 - fill_fraction[active])
    )
    return _lifecycle_score_series(
        artifacts,
        "fleeting_unfilled",
        scores,
    )


def _v1_score_near_touch_fleeting(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> pd.Series:
    lifecycle = artifacts.lifecycle
    sides = lifecycle["side"].astype(str).to_numpy()
    kinds = normalized_text(lifecycle["ord_type"].astype(str)).to_numpy()
    submit_prices = pd.to_numeric(
        lifecycle["submit_price_tick"],
        errors="coerce",
    ).to_numpy(dtype=np.float64, copy=False)
    bids = _mapping_values_for_lifecycle(
        artifacts,
        _order_prestate_numeric_by_order(
            artifacts,
            "best_bid_tick_pre",
        ),
    )
    asks = _mapping_values_for_lifecycle(
        artifacts,
        _order_prestate_numeric_by_order(
            artifacts,
            "best_ask_tick_pre",
        ),
    )
    best = np.where(sides == "B", bids, asks)
    effective = np.where(kinds == "U", best, submit_prices)
    valid_distance = (
        np.isin(sides, ("B", "S"))
        & np.isin(kinds, ("L", "U"))
        & np.isfinite(best)
        & (best > 0.0)
        & np.isfinite(effective)
        & (effective > 0.0)
    )
    cancel_fraction, valid_cancel = _fraction_values(
        lifecycle["cancel_ratio"]
    )
    fill_fraction, valid_fill = _fraction_values(
        lifecycle["fill_ratio"]
    )
    valid = valid_distance & valid_cancel & valid_fill
    scores = np.full(len(lifecycle), np.nan, dtype=np.float64)
    zero = valid & (cancel_fraction == 0.0)
    scores[zero] = 0.0
    active = valid & ~zero
    kernels = _hybrid_kernel_values(
        lifecycle["submit_ts"],
        lifecycle["first_cancel_ts"],
        lifecycle["submit_seq"],
        lifecycle["first_cancel_seq"],
        params,
    )
    distances = np.full(len(lifecycle), np.nan, dtype=np.float64)
    distances[valid_distance] = raw_gaps_to_ticks(
        np.abs(effective[valid_distance] - best[valid_distance]),
        _raw_units_per_tick(artifacts),
    )
    scores[active] = (
        kernels[active]
        * cancel_fraction[active]
        * (1.0 - fill_fraction[active])
        * np.exp(
            -distances[active] / float(params.theta_bbo_ticks)
        )
    )
    return _lifecycle_score_series(
        artifacts,
        "near_touch_fleeting",
        scores,
    )


def _v1_score_partial_fill_exit(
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
