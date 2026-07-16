"""First-batch PLAN order scorers over shared formal artifacts only."""

from __future__ import annotations

import math
from bisect import bisect_right
from statistics import NormalDist
from typing import Callable

import pandas as pd

from .formal_engine import (
    HistoricalBaselineBlocked,
    ScoreParameters,
    ScorerRegistration,
    ScorerRegistry,
    ScorerOutput,
    SharedArtifacts,
)
from .historical_baselines import lifetime_cdf_from_histogram
from .formal_aggregation import EvidenceAssignment, assign_evidence_scores
from .formal_pairing import (
    filter_candidate_sequence,
    match_candidate_edges,
    score_candidate_components,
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
    "cancel_burst_membership",
    "conditional_lifetime_surprise",
    "soft_repost",
    "urgent_repost",
    "residual_size_repost",
    "same_level_refresh",
    "price_saving_repost",
    "aggressive_repost",
    "queue_improving_repost",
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


def score_cancel_burst_membership(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    """PLAN factor 8: positive conditional cancel-intensity excess only."""

    baseline = _historical_baseline_table(
        artifacts, "cancel_intensity", params.calibration
    )
    required = {
        "order_id",
        "cancel_seq",
        "cancel_intensity_mean",
        "cancel_intensity_std",
    }
    missing = sorted(required - set(baseline.columns))
    if missing:
        raise HistoricalBaselineBlocked(
            f"cancel_intensity baseline missing columns: {missing}"
        )
    if baseline.duplicated(["order_id", "cancel_seq"]).any():
        raise ValueError("cancel_intensity baseline keys must be unique")
    baseline_by_event = {
        (int(row.order_id), int(row.cancel_seq)): row
        for row in baseline.itertuples(index=False)
    }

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

    scores: dict[int, float] = {}
    anchors: dict[int, object] = {}
    for row in artifacts.lifecycle.itertuples(index=False):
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
            reference = baseline_by_event.get(key)
            local = intensity_by_event.get(key)
            if reference is None or local is None:
                continue
            mean = _optional_non_negative(reference.cancel_intensity_mean)
            std = _optional_non_negative(reference.cancel_intensity_std)
            if mean is None or std is None:
                continue
            excess = max((local - mean) / (std + 1e-12), 0.0)
            value = sat(excess, c=params.c_x)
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
    required = {
        "order_id",
        "lifetime_median_seconds",
        "lifetime_hist_counts_json",
    }
    missing = sorted(required - set(baseline.columns))
    if missing:
        raise HistoricalBaselineBlocked(f"lifetime baseline missing columns: {missing}")
    if baseline["order_id"].duplicated().any():
        raise ValueError("lifetime baseline order_id keys must be unique")
    baseline_by_order = {
        int(row.order_id): row for row in baseline.itertuples(index=False)
    }

    def score(row: object) -> float:
        cancel_fraction = _fraction(row.cancel_ratio)
        if math.isnan(cancel_fraction):
            return math.nan
        if cancel_fraction == 0.0:
            return 0.0
        reference = baseline_by_order.get(int(row.order_id))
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
    edges = _scored_pair_edges(artifacts, params, include_price=True)
    return _matched_pair_output(artifacts, "soft_repost", edges, params)


def score_urgent_repost(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    edges = _scored_pair_edges(artifacts, params, include_price=True)
    lifecycle = _lifecycle_by_order(artifacts)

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
        return float(row.edge_score) * kernel if not math.isnan(kernel) else math.nan

    edges["edge_score"] = [urgent(row) for row in edges.itertuples(index=False)]
    return _matched_pair_output(artifacts, "urgent_repost", edges, params)


def score_residual_size_repost(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    edges = _scored_pair_edges(
        artifacts,
        params,
        include_price=True,
        quantity_component="residual",
    )
    return _matched_pair_output(artifacts, "residual_size_repost", edges, params)


def score_same_level_refresh(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    edges = _scored_pair_edges(artifacts, params, include_price=False)
    distance = pd.to_numeric(edges["abs_price_diff_ticks"], errors="coerce")
    edges["edge_score"] *= (-distance / params.same_level_theta_ticks).map(math.exp)
    return _matched_pair_output(artifacts, "same_level_refresh", edges, params)


def score_price_saving_repost(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    edges = _scored_pair_edges(artifacts, params, include_price=False)
    directed = pd.to_numeric(edges["directed_price_change_ticks"], errors="coerce")
    direction_score = directed.map(
        lambda value: sat(max(-float(value), 0.0), c=params.c_price)
        if pd.notna(value)
        else math.nan
    )
    edges["edge_score"] *= direction_score
    return _matched_pair_output(artifacts, "price_saving_repost", edges, params)


def score_aggressive_repost(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    edges = _scored_pair_edges(artifacts, params, include_price=False)
    directed = pd.to_numeric(edges["directed_price_change_ticks"], errors="coerce")
    direction_score = directed.map(
        lambda value: sat(max(float(value), 0.0), c=params.c_price)
        if pd.notna(value)
        else math.nan
    )
    edges["edge_score"] *= direction_score
    return _matched_pair_output(artifacts, "aggressive_repost", edges, params)


def score_queue_improving_repost(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    """Factor 16: L^(-p) times improvement from cancel-pre queue ahead."""

    edges = _scored_pair_edges(artifacts, params, include_price=False)
    cancel_ahead = _cancel_qty_ahead_map(artifacts)

    def queue_score(row: object) -> float:
        old_ahead = cancel_ahead.get((int(row.cancel_order_id), int(row.cancel_seq)))
        replacement = _prestate_for_order(artifacts, int(row.replacement_order_id))
        new_ahead = (
            _optional_non_negative(replacement.get("qty_ahead_pre"))
            if replacement is not None
            else None
        )
        improvement = _queue_improvement(old_ahead, new_ahead, params)
        if math.isnan(improvement) or pd.isna(row.edge_score):
            return math.nan
        return float(row.edge_score) * improvement

    edges["edge_score"] = [queue_score(row) for row in edges.itertuples(index=False)]
    return _matched_pair_output(artifacts, "queue_improving_repost", edges, params)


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
    edges = _scored_pair_edges(artifacts, params, include_price=False)
    lifecycle = _lifecycle_by_order(artifacts)

    def switch_score(row: object) -> float:
        replacement = lifecycle.get(int(row.replacement_order_id))
        if replacement is None:
            return math.nan
        marketable = _marketability_for_order(artifacts, replacement, params)
        speed = _execution_speed(replacement, params)
        if math.isnan(marketable) or math.isnan(speed):
            return math.nan
        return float(row.edge_score) * marketable * speed

    edges["edge_score"] = [switch_score(row) for row in edges.itertuples(index=False)]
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
    """Fail closed until Prompt 9 supplies the preregistered chain artifact."""

    del artifacts, params
    raise RuntimeError(
        "queue_optimizing_run is blocked until Prompt 9 provides chain_v1"
    )


def score_queue_dilution_response(
    artifacts: SharedArtifacts, params: ScoreParameters
) -> ScorerOutput:
    """Factor 43 Response using queue_ahead_increase_fraction_v1 shock strength."""

    edges = _scored_pair_edges(artifacts, params, include_price=False)
    cancel_rows = _cancel_prestate_map(artifacts)
    lifecycle = _lifecycle_by_order(artifacts)
    order_actions = _queue_order_actions(artifacts)

    def response_score(row: object) -> float:
        old = lifecycle.get(int(row.cancel_order_id))
        replacement = _prestate_for_order(artifacts, int(row.replacement_order_id))
        old_submit = _prestate_for_order(artifacts, int(row.cancel_order_id))
        cancel = cancel_rows.get((int(row.cancel_order_id), int(row.cancel_seq)))
        if old is None or replacement is None or old_submit is None or cancel is None:
            return math.nan

        submit_ahead = _optional_non_negative(old_submit.get("qty_ahead_pre"))
        cancel_ahead = _optional_non_negative(cancel.get("qty_ahead_pre"))
        new_ahead = _optional_non_negative(replacement.get("qty_ahead_pre"))
        if submit_ahead is None or cancel_ahead is None or new_ahead is None:
            return math.nan
        net_increase = max(cancel_ahead - submit_ahead, 0.0)
        shock_strength = net_increase / cancel_ahead if cancel_ahead > 0.0 else 0.0
        if shock_strength == 0.0:
            return 0.0

        old_price = _effective_queue_price(old, old_submit)
        shock = _latest_better_price_order(
            order_actions.get(str(old.side), ()),
            old_side=str(old.side),
            old_price=old_price,
            after_seq=int(old.submit_seq),
            through_seq=int(row.cancel_seq),
            excluded_order_ids={int(row.cancel_order_id), int(row.replacement_order_id)},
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
        if math.isnan(time_score) or math.isnan(queue_improvement) or pd.isna(row.edge_score):
            return math.nan
        action_consistency = float(row.edge_score) * queue_improvement
        return shock_strength * time_score * action_consistency

    edges["edge_score"] = [response_score(row) for row in edges.itertuples(index=False)]
    return _matched_pair_output(artifacts, "queue_dilution_response", edges, params)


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
) -> pd.Series | ScorerOutput:
    """Historical simple version or pairing-based ``C_i(1-max_j L_ij)``."""

    lifecycle = artifacts.lifecycle

    if params.matching != "match_na":
        edges = _scored_pair_edges(artifacts, params, include_price=True)
        matched = match_candidate_edges(edges, mode=params.matching)
        best_by_cancel = {
            (int(row.cancel_order_id), int(row.cancel_seq)): float(row.edge_score)
            for row in matched.itertuples(index=False)
        }
        scores = {int(value): 0.0 for value in lifecycle["order_id"]}
        anchors = {int(value): pd.NaT for value in lifecycle["order_id"]}
        for row in lifecycle.itertuples(index=False):
            order_id = int(row.order_id)
            for cancel in _event_dicts(row.cancel_events):
                seq = _optional_non_negative(cancel.get("seq"))
                anchor = cancel.get("ts")
                before = _optional_non_negative(cancel.get("remaining_before"))
                after = _optional_non_negative(cancel.get("remaining_after"))
                submitted = _optional_positive(row.submit_qty)
                if (
                    seq is None
                    or pd.isna(anchor)
                    or before is None
                    or after is None
                    or submitted is None
                    or after > before
                ):
                    continue
                cancel_fraction = (before - after) / submitted
                random_score = cancel_fraction * (
                    1.0 - best_by_cancel.get((order_id, int(seq)), 0.0)
                )
                if random_score >= scores[order_id]:
                    scores[order_id] = random_score
                    anchors[order_id] = pd.Timestamp(anchor)
        return ScorerOutput(
            scores=pd.Series(scores, name="ctrl_random_cancel", dtype="float64").rename_axis(
                "order_id"
            ),
            horizon_anchors=pd.Series(anchors, name="last_cancel_ts").rename_axis(
                "order_id"
            ),
        )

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
        ScorerRegistration("ctrl_one_shot_taker", score_ctrl_one_shot_taker),
        ScorerRegistration(
            "ctrl_random_cancel",
            score_ctrl_random_cancel,
            horizon_anchor_column="last_cancel_ts",
            clocks=("clock_na", "clock_hybrid"),
            sequences=("seq_cancel_first", "seq_both"),
            matchings=("match_na", "match_local_best"),
        ),
    )
    return ScorerRegistry(registrations)


def _scored_pair_edges(
    artifacts: SharedArtifacts,
    params: ScoreParameters,
    *,
    include_price: bool,
    quantity_component: str = "cancelled",
) -> pd.DataFrame:
    candidates = filter_candidate_sequence(artifacts.pair_candidates, params.sequence)
    return score_candidate_components(
        candidates,
        theta_wall_seconds=params.theta_wall_seconds,
        theta_events=params.theta_events,
        theta_qty=params.theta_qty,
        theta_price=params.theta_price,
        p=params.p,
        w_t=params.w_t,
        w_q=params.w_q,
        w_p=params.w_p,
        quantity_component=quantity_component,
        include_price=include_price,
    )


def _matched_pair_output(
    artifacts: SharedArtifacts,
    name: str,
    edges: pd.DataFrame,
    params: ScoreParameters,
) -> ScorerOutput:
    matched = match_candidate_edges(edges, mode=params.matching)
    evidence = [
        (
            (int(row.cancel_order_id), int(row.replacement_order_id)),
            float(row.edge_score),
            pd.Timestamp(row.cancel_ts),
            f"{row.sequence_mode}:{int(row.cancel_seq)}",
        )
        for row in matched.itertuples(index=False)
        if not pd.isna(row.edge_score)
    ]
    return _evidence_output(artifacts, name, evidence)


def _evidence_output(
    artifacts: SharedArtifacts,
    name: str,
    evidence: list[tuple[tuple[int, ...], float, pd.Timestamp, str]],
) -> ScorerOutput:
    order_ids = [int(value) for value in artifacts.lifecycle["order_id"]]
    assignments = [
        EvidenceAssignment(order_ids=ids, score=score, source=source)
        for ids, score, _, source in evidence
        if not math.isnan(float(score))
    ]
    scores = assign_evidence_scores(order_ids, assignments).rename(name)
    anchors: dict[int, pd.Timestamp | pd.NaT] = {
        order_id: pd.NaT for order_id in order_ids
    }
    # A cancellation with no selected replacement is a determinable zero once
    # its cancellation horizon fits.  Unrelated non-cancel orders have no pair
    # anchor and remain outside this factor's determinable denominator.
    for row in artifacts.lifecycle.itertuples(index=False):
        if not pd.isna(row.last_cancel_ts):
            anchors[int(row.order_id)] = pd.Timestamp(row.last_cancel_ts)
    best = scores.to_dict()
    selected_score = {order_id: 0.0 for order_id in order_ids}
    for ids, score, anchor, _ in evidence:
        timestamp = pd.Timestamp(anchor)
        for order_id in ids:
            order_id = int(order_id)
            current = selected_score.get(order_id, 0.0)
            current_anchor = anchors.get(order_id, pd.NaT)
            if score > current or (
                score == current
                and (pd.isna(current_anchor) or timestamp > pd.Timestamp(current_anchor))
            ):
                selected_score[order_id] = float(score)
                anchors[order_id] = timestamp
    # Guard against accidental divergence between assignment max and anchor max.
    for order_id, score in selected_score.items():
        if score > float(best.get(order_id, 0.0)) + 1e-15:
            raise RuntimeError("pair horizon anchor selection exceeded assigned evidence score")
    return ScorerOutput(
        scores=scores,
        horizon_anchors=pd.Series(anchors, name="pair_cancel_ts").rename_axis(
            "order_id"
        ),
    )


def _best_split_groups(
    artifacts: SharedArtifacts,
    params: ScoreParameters,
    *,
    minimum_size: int,
) -> list[tuple[tuple[int, ...], float, pd.Timestamp, str]]:
    edges = _scored_pair_edges(artifacts, params, include_price=True)
    if edges.empty:
        return []
    evidence: list[tuple[tuple[int, ...], float, pd.Timestamp, str]] = []
    for key, members in edges.groupby(["cancel_order_id", "cancel_seq"], sort=True):
        members = members.sort_values(
            ["abs_delta_t_seconds", "abs_delta_event_count", "replacement_submit_seq"],
            kind="mergesort",
        ).drop_duplicates("replacement_order_id", keep="first")
        members = members.head(params.group_max_orders)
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
    edges = _scored_pair_edges(artifacts, params, include_price=True)
    if edges.empty:
        return []
    evidence: list[tuple[tuple[int, ...], float, pd.Timestamp, str]] = []
    for replacement_id, members in edges.groupby("replacement_order_id", sort=True):
        members = members.sort_values(
            ["abs_delta_t_seconds", "abs_delta_event_count", "cancel_seq"],
            kind="mergesort",
        ).drop_duplicates(["cancel_order_id", "cancel_seq"], keep="first")
        members = members.head(params.group_max_orders)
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
                pd.to_datetime(group["cancel_ts"]).max(),
                f"merge:{int(replacement_id)}:n={size}",
            )
            if best is None or score > best[1]:
                best = candidate
        if best is not None:
            evidence.append(best)
    return evidence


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
    edges = _scored_pair_edges(artifacts, params, include_price=True)
    if edges.empty:
        return []
    close = edges.loc[
        pd.to_numeric(edges["abs_delta_t_seconds"], errors="coerce").le(
            params.theta_wall_seconds * params.c_group
        )
        & pd.to_numeric(edges["abs_delta_event_count"], errors="coerce").le(
            params.theta_events * params.c_group
        )
    ].copy()
    if close.empty:
        return []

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

    for row in close.itertuples(index=False):
        union(
            ("c", int(row.cancel_order_id), int(row.cancel_seq)),
            ("r", int(row.replacement_order_id)),
        )
    component_rows: dict[tuple[object, ...], list[int]] = {}
    for index, row in close.iterrows():
        root = find(("c", int(row["cancel_order_id"]), int(row["cancel_seq"])))
        component_rows.setdefault(root, []).append(int(index))

    evidence: list[tuple[tuple[int, ...], float, pd.Timestamp, str]] = []
    for number, indices in enumerate(component_rows.values(), start=1):
        group = close.loc[indices]
        cancels = group.drop_duplicates(["cancel_order_id", "cancel_seq"])
        replacements = group.drop_duplicates("replacement_order_id")
        if len(cancels) < 2 or len(replacements) < 2:
            continue
        score = _reallocation_group_score(
            group,
            total_new=float(replacements["replacement_submit_qty"].sum()),
            total_cancel=float(cancels["cancel_event_qty"].sum()),
            theta_qty=params.theta_qty,
        )
        order_ids = (
            *tuple(int(value) for value in cancels["cancel_order_id"]),
            *tuple(int(value) for value in replacements["replacement_order_id"]),
        )
        evidence.append(
            (
                tuple(dict.fromkeys(order_ids)),
                score,
                pd.to_datetime(cancels["cancel_ts"]).max(),
                f"burst_component:{number}",
            )
        )
    return evidence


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


def _lifecycle_by_order(artifacts: SharedArtifacts) -> dict[int, object]:
    return {
        int(row.order_id): row for row in artifacts.lifecycle.itertuples(index=False)
    }


def _cancel_prestate_map(
    artifacts: SharedArtifacts,
) -> dict[tuple[int, int], pd.Series]:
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
    return sat(fraction, c=params.c_queue)


def _queue_order_actions(
    artifacts: SharedArtifacts,
) -> dict[str, tuple[tuple[int, pd.Timestamp, int, int], ...]]:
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
    result: dict[str, list[tuple[int, pd.Timestamp, int, int]]] = {}
    for _, row in frame.loc[frame["event_leg"].astype(str).eq("order")].iterrows():
        price = _event_queue_price(row)
        if price is None:
            continue
        side = str(row["action_side"])
        result.setdefault(side, []).append(
            (
                int(row["seq"]),
                pd.Timestamp(row["ts"]),
                int(row["action_order_id"]),
                price,
            )
        )
    return {
        side: tuple(sorted(values, key=lambda value: (value[0], value[2])))
        for side, values in result.items()
    }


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
    selected = frame.loc[frame["calibration"].astype(str).eq(calibration)].copy()
    if selected.empty:
        raise HistoricalBaselineBlocked(
            f"missing_hist_baseline:{kind}:{calibration}"
        )
    return selected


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
