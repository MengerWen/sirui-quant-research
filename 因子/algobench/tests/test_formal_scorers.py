from __future__ import annotations

from dataclasses import replace
import json
import math

import numpy as np

import pandas as pd
from pandas.testing import assert_frame_equal
import pytest

from algobench.formal_aggregation import CoverageThresholds, aggregate_order_scores
from algobench.formal_engine import (
    ScoreParameters,
    SharedArtifacts,
    build_shared_artifacts,
)
from algobench.formal_evaluation_specs import default_factor_window_spec
from algobench.formal_pairing import (
    PAIR_CANDIDATE_CANONICAL_COLUMNS,
    PairCandidateBatchConfig,
    build_pair_candidate_store,
    iter_scored_pair_frames,
    match_candidate_edges,
)
from algobench.formal_scorers import (
    FORMAL_SCORER_LOGICS,
    build_market_impact_index,
    build_formal_scorer_registry,
    score_cancel_burst_membership,
    score_cancel_fraction,
    score_cancel_presence,
    score_cancel_urgency,
    score_conditional_lifetime_surprise,
    score_ctrl_one_shot_taker,
    score_ctrl_random_cancel,
    score_depth_consuming,
    score_fleeting_unfilled,
    score_instant_fill_fraction,
    score_marketable_fill,
    score_merge_reallocation,
    score_multi_level_sweep,
    score_near_touch_fleeting,
    score_partial_fill_exit,
    score_subhuman_latency_cancel,
    score_two_sided_quote_management,
    score_urgent_repost,
    score_active_revision_cycle,
    _bounded_grouped_pair_edges,
    _build_evidence_chain_artifact,
    _burst_evidence,
    _causal_trade_prints,
    _chain_execution_prints,
    _collect_local_best_pair_edges,
)
from algobench.formal_scoring_workspace import ScoringWorkspace
from algobench.historical_baselines import (
    HIST_BASELINE_SCHEMA_VERSION,
    LIFETIME_HISTOGRAM_EDGES_SECONDS,
)


def test_market_impact_index_matches_legacy_side_sequence_mask_exactly():
    rng = np.random.default_rng(20260721)
    frame = pd.DataFrame(
        {
            "shock_seq": rng.integers(1, 500, size=1000).astype(object),
            "shock_ts": pd.Timestamp(DAY) + pd.to_timedelta(
                rng.integers(1, 500, size=1000), unit="ms"
            ),
            "response_side": rng.choice(["B", "S"], size=1000),
            "payload": np.arange(1000, dtype=np.int64),
        }
    )
    frame.loc[[17, 91], "shock_seq"] = [None, "invalid"]
    index = build_market_impact_index(frame)

    assert index is not None
    assert index.retained_bytes() > 0
    numeric = pd.to_numeric(frame["shock_seq"], errors="coerce")
    for side in ("B", "S", "unknown"):
        for lower, upper in ((0, 500), (20, 21), (99, 320), (400, 100)):
            expected = frame.loc[
                frame["response_side"].astype(str).eq(side)
                & numeric.gt(lower)
                & numeric.lt(upper)
            ]
            actual = index.between(
                side,
                lower_exclusive=lower,
                upper_exclusive=upper,
            )
            assert_frame_equal(actual, expected, check_exact=True)


DAY = "2024-01-02"
CODE = "000001"
CHANNEL = 2014
PARAMS = ScoreParameters(
    theta_wall_seconds=1.0,
    theta_events=1.0,
    p=1.0,
    theta_bbo_ticks=1.0,
    theta_marketability_ticks=1.0,
    c_depth_consumption=1.0,
    c_quantity_reduction=1.0,
    c_level_span=1.0,
)
PARAMS_50MS = ScoreParameters(
    theta_wall_seconds=0.05,
    theta_events=1.0,
    p=1.0,
    theta_bbo_ticks=1.0,
    theta_marketability_ticks=1.0,
    c_depth_consumption=1.0,
    c_quantity_reduction=1.0,
    c_level_span=1.0,
)
PARAMS_HIST = replace(
    PARAMS,
    calibration="calib_histmed_stock",
    c_z=1.0,
)


def test_evidence_chain_uses_configured_window_end(monkeypatch):
    before_end = pd.Timestamp(f"{DAY} 09:32:59.999")
    at_end = pd.Timestamp(f"{DAY} 09:33:00")
    lifecycle = pd.DataFrame(
        [
            {
                "submit_ts": pd.Timestamp(f"{DAY} 09:31:00"),
                "submit_seq": 1,
                "trade_events": [
                    {"ts": before_end, "seq": 2, "qty": 10.0},
                    {"ts": at_end, "seq": 3, "qty": 20.0},
                ],
                "cancel_events": [
                    {"ts": before_end, "seq": 4, "qty": 5.0},
                    {"ts": at_end, "seq": 5, "qty": 5.0},
                ],
            }
        ]
    )
    edges = pd.DataFrame(
        {
            "cancel_ts": [before_end, at_end],
            "replacement_submit_ts": [before_end, at_end],
        }
    )
    captured: dict[str, pd.DataFrame] = {}

    monkeypatch.setattr(
        "algobench.formal_scorers._collect_local_best_pair_edges",
        lambda *args, **kwargs: edges,
    )

    def capture_chain(filtered_lifecycle, event_prestate, filtered_edges, **kwargs):
        captured["lifecycle"] = filtered_lifecycle
        captured["edges"] = filtered_edges
        return object()

    monkeypatch.setattr("algobench.formal_scorers.build_order_chains", capture_chain)
    artifacts = SharedArtifacts(
        code=CODE,
        date=DAY,
        lifecycle=lifecycle,
        event_prestate=pd.DataFrame(),
        order_prestate=pd.DataFrame(),
        pair_candidates=None,
        factor_window_id="open3m_v1",
        factor_window_token="win_0930_0933",
        factor_window_spec=default_factor_window_spec("open3m_v1"),
    )

    _build_evidence_chain_artifact(artifacts, PARAMS)

    filtered = captured["lifecycle"].iloc[0]
    assert [event["seq"] for event in filtered["trade_events"]] == [2]
    assert [event["seq"] for event in filtered["cancel_events"]] == [4]
    assert filtered["traded_qty"] == 10.0
    assert filtered["terminal_ts"] == before_end
    assert len(captured["edges"]) == 1


def test_cost_cycle_prints_use_configured_window_end():
    window = default_factor_window_spec("open3m_v1")
    before_end = pd.Timestamp(f"{DAY} 09:32:59.999")
    at_end = pd.Timestamp(f"{DAY} 09:33:00")
    trade_events = [
        {"ts": before_end, "seq": 2, "price_tick": 100.0, "qty": 10.0},
        {"ts": at_end, "seq": 3, "price_tick": 101.0, "qty": 20.0},
    ]
    lifecycle_frame = pd.DataFrame(
        [{"channel_no": CHANNEL, "trade_events": trade_events}]
    )

    assert _causal_trade_prints(lifecycle_frame, window_spec=window) == [
        (before_end, 100.0, 10.0)
    ]

    lifecycle_row = next(lifecycle_frame.itertuples(index=False))
    assert _chain_execution_prints(
        (1,),
        {1: lifecycle_row},
        after=pd.Timestamp(f"{DAY} 09:31:00"),
        window_spec=window,
        raw_units_per_tick=1,
    ) == [(before_end, 100.0, 10.0)]


@pytest.mark.parametrize(
    "collector",
    (
        lambda artifacts: _collect_local_best_pair_edges(
            artifacts,
            replace(PARAMS, matching="match_local_best"),
            include_price=True,
        ),
        lambda artifacts: _bounded_grouped_pair_edges(
            artifacts,
            replace(
                PARAMS,
                matching="match_local_best",
                group_max_orders=3,
            ),
            group_columns=("cancel_order_id", "cancel_seq"),
            sort_columns=("edge_score",),
            deduplicate_columns=("replacement_order_id",),
        ),
        lambda artifacts: _burst_evidence(
            artifacts,
            replace(PARAMS, matching="match_local_best"),
        ),
    ),
)
def test_stream_pair_collectors_fail_closed_without_online_reduction(collector):
    source = type(
        "MissingReductionSource",
        (),
        {
            "empty": False,
            "_pair_scoring_mode": "stream",
            "_pair_reduction_result": None,
        },
    )()
    artifacts = SharedArtifacts(
        code=CODE,
        date=DAY,
        lifecycle=pd.DataFrame(),
        event_prestate=pd.DataFrame(),
        order_prestate=pd.DataFrame(),
        pair_candidates=source,
    )

    with pytest.raises(RuntimeError, match="online reduction"):
        collector(artifacts)


def test_scored_pair_batches_are_not_retained_before_local_best(tmp_path):
    start = pd.Timestamp(f"{DAY} 09:30:00")
    lifecycle = pd.DataFrame(
        [
            {
                "date": DAY,
                "code": CODE,
                "channel_no": CHANNEL,
                "order_id": 1,
                "submit_seq": 1,
                "submit_ts": start,
                "side": "B",
                "ord_type": "L",
                    "submit_price_tick": 10000.0,
                    "submit_qty": 100.0,
                    "pre_best_bid_tick": 9900.0,
                    "pre_best_ask_tick": 100000.0,
                    "effective_price_tick_pre": 10000.0,
                "trade_events": [],
                "cancel_events": [
                    {
                        "seq": 10,
                        "ts": start + pd.Timedelta(milliseconds=10),
                        "qty": 100.0,
                        "remaining_before": 100.0,
                        "remaining_after": 0.0,
                    }
                ],
            },
            *[
                {
                    "date": DAY,
                    "code": CODE,
                    "channel_no": CHANNEL,
                    "order_id": order_id,
                    "submit_seq": 10 + order_id,
                    "submit_ts": start + pd.Timedelta(milliseconds=10 + order_id),
                    "side": "B",
                    "ord_type": "L",
                            "submit_price_tick": (100.0 + order_id) * 100.0,
                        "submit_qty": 100.0,
                            "pre_best_bid_tick": 9900.0,
                            "pre_best_ask_tick": 100000.0,
                            "effective_price_tick_pre": (
                                100.0 + order_id
                            ) * 100.0,
                    "trade_events": [],
                    "cancel_events": [],
                }
                for order_id in range(2, 10)
            ],
        ]
    )
    prestate = pd.DataFrame(
            [{
                "seq": 10,
                "event_leg": "cancel",
                "action_order_id": 1,
                "spread_ticks_pre": 200.0,
            }]
    )
    store = build_pair_candidate_store(
        lifecycle,
        prestate,
        staging_path=tmp_path / "pairs.parquet",
        batch_config=PairCandidateBatchConfig(
            cancel_batch_size=1,
            max_pairs_per_batch=2,
            parquet_row_group_rows=2,
        ),
    )
    assert store.stats.candidate_row_count >= 6
    params = replace(PARAMS, sequence="seq_both", matching="match_local_best")
    artifacts = SharedArtifacts(
        code=CODE,
        date=DAY,
        lifecycle=lifecycle,
        event_prestate=prestate,
        order_prestate=pd.DataFrame(),
        pair_candidates=store,
    )
    reference_batches = list(
        iter_scored_pair_frames(
            store,
            sequence=params.sequence,
            theta_wall_seconds=params.theta_wall_seconds,
            theta_events=params.theta_events,
            theta_qty=params.theta_qty,
            theta_price=params.theta_price,
            p=params.p,
            w_t=params.w_t,
            w_q=params.w_q,
            w_p=params.w_p,
            include_price=True,
        )
    )
    assert len(reference_batches) >= 3
    reference = match_candidate_edges(
        pd.concat(reference_batches, ignore_index=True), mode="local_best"
    )

    workspace = ScoringWorkspace()
    with workspace.activate():
        actual = _collect_local_best_pair_edges(
            artifacts, params, include_price=True
        )

    pd.testing.assert_frame_equal(actual, reference)
    assert workspace.retained_bytes_by_cache()["pair_score"] == 0
    assert workspace.retained_bytes_by_cache()["matching"] > 0
    assert workspace.cache_counts["pair_score_cache_miss"] == 1


def _event(
    seq: int,
    wall_time: str,
    etype: str,
    *,
    order_id: int = 0,
    bid_id: int = 0,
    ask_id: int = 0,
    qty: int = 0,
    price_tick: int = 0,
    side: str = "",
    ord_type: str = "",
) -> dict[str, object]:
    return {
        "channel_no": CHANNEL,
        "seq": seq,
        "ts": pd.Timestamp(f"{DAY} {wall_time}"),
        "etype": etype,
        "code": CODE,
        "side": side,
        "price_tick": price_tick * 100,
        "qty": qty,
        "order_id": order_id,
        "bid_id": bid_id,
        "ask_id": ask_id,
        "ord_type": ord_type,
    }


def _two_order_artifacts(historical_baselines=None):
    events = pd.DataFrame(
        [
            _event(1, "09:29:59.970", "order", order_id=901, qty=1000, price_tick=100, side="B", ord_type="L"),
            _event(2, "09:29:59.980", "order", order_id=902, qty=100, price_tick=101, side="S", ord_type="L"),
            _event(3, "09:29:59.990", "order", order_id=903, qty=100, price_tick=102, side="S", ord_type="L"),
            # Order 1: 60% filled at two prices, then the 40% remainder is cancelled.
            _event(10, "09:30:00.000", "order", order_id=1, qty=100, price_tick=102, side="B", ord_type="L"),
            _event(11, "09:30:00.100", "trade", bid_id=1, ask_id=902, qty=40, price_tick=101),
            _event(12, "09:30:00.200", "trade", bid_id=1, ask_id=903, qty=20, price_tick=102),
            _event(13, "09:30:00.300", "cancel", order_id=1, qty=40),
            # Order 2: own-BBO unfilled cancellation; it is the last buy submission.
            _event(20, "09:31:00.000", "order", order_id=2, qty=200, price_tick=100, side="B", ord_type="L"),
            _event(21, "09:31:00.100", "cancel", order_id=2, qty=200),
        ]
    )
    return build_shared_artifacts(events, historical_baselines=historical_baselines)


def _one_shot_artifacts():
    events = pd.DataFrame(
        [
            _event(1, "09:29:59.980", "order", order_id=901, qty=1000, price_tick=100, side="B", ord_type="L"),
            _event(2, "09:29:59.990", "order", order_id=902, qty=100, price_tick=101, side="S", ord_type="L"),
            _event(10, "09:30:00.000", "order", order_id=1, qty=100, price_tick=101, side="B", ord_type="L"),
            _event(11, "09:30:00.100", "trade", bid_id=1, ask_id=902, qty=100, price_tick=101),
        ]
    )
    return build_shared_artifacts(events)


def _baseline_common() -> dict[str, object]:
    return {
        "baseline_schema_version": HIST_BASELINE_SCHEMA_VERSION,
        "effective_date": DAY,
        "version_date": "2024-01-01",
        "code": CODE,
        "liquidity_group": "liq_1",
        "calibration": "calib_histmed_stock",
        "history_observations": 100,
    }


def _histogram_json(values: list[float]) -> str:
    counts = np.zeros(len(LIFETIME_HISTOGRAM_EDGES_SECONDS) - 1, dtype="int64")
    for value in values:
        position = int(
            np.searchsorted(LIFETIME_HISTOGRAM_EDGES_SECONDS, value, side="right") - 1
        )
        counts[min(max(position, 0), len(counts) - 1)] += 1
    return json.dumps(counts.tolist(), separators=(",", ":"))


def _lifetime_shape_artifacts():
    events = pd.DataFrame(
        [
            _event(10, "09:30:00.000", "order", order_id=1, qty=100, price_tick=100, side="B", ord_type="L"),
            _event(11, "09:30:00.050", "cancel", order_id=1, qty=100),
            _event(20, "09:31:00.000", "order", order_id=2, qty=100, price_tick=100, side="B", ord_type="L"),
            _event(21, "09:31:00.500", "cancel", order_id=2, qty=100),
            _event(30, "09:32:00.000", "order", order_id=3, qty=100, price_tick=100, side="B", ord_type="L"),
            _event(31, "09:32:01.000", "cancel", order_id=3, qty=100),
            _event(40, "09:33:00.000", "order", order_id=4, qty=100, price_tick=100, side="B", ord_type="L"),
            _event(41, "09:33:02.000", "cancel", order_id=4, qty=100),
        ]
    )
    lifetime = pd.DataFrame(
        [
            {
                **_baseline_common(),
                "order_id": order_id,
                "lifetime_median_seconds": 1.0,
                "lifetime_hist_counts_json": _histogram_json(
                    [0.05, 0.2, 0.5, 1.0, 2.0, 3.0]
                ),
            }
            for order_id in (1, 2, 3, 4)
        ]
    )
    return build_shared_artifacts(events, historical_baselines={"lifetime": lifetime})


K_CANCEL_1 = math.exp(-1.15)  # sqrt(exp(-0.3 wall) * exp(-2 intervening events))
K_CANCEL_2 = math.exp(-0.05)  # sqrt(exp(-0.1 wall) * exp(0 events))
K_TRADE_1 = math.exp(-0.05)
K_TRADE_2 = math.exp(-0.6)
X_ORDER_1 = (40.0 * K_TRADE_1 + 20.0 * K_TRADE_2) / 100.0
DEPTH_ORDER_1 = 1.0 - math.exp(-((100.0 * X_ORDER_1) / (200.0 + 1e-12)))
LEVEL_SATURATION = 1.0 - math.exp(-1.0)


@pytest.mark.parametrize(
    ("logic", "scorer", "params", "score_1", "score_2"),
    [
        ("cancel_presence", score_cancel_presence, PARAMS, 1.0, 1.0),
        ("cancel_fraction", score_cancel_fraction, PARAMS, 0.4, 1.0),
        ("cancel_urgency", score_cancel_urgency, PARAMS, 0.4 * K_CANCEL_1, K_CANCEL_2),
        (
            "subhuman_latency_cancel",
            score_subhuman_latency_cancel,
            PARAMS_50MS,
            0.4 * math.exp(-6.0),
            math.exp(-2.0),
        ),
        ("fleeting_unfilled", score_fleeting_unfilled, PARAMS, 0.4 * 0.4 * K_CANCEL_1, K_CANCEL_2),
        (
            "near_touch_fleeting",
            score_near_touch_fleeting,
            PARAMS,
            0.4 * 0.4 * K_CANCEL_1 * math.exp(-2.0),
            K_CANCEL_2,
        ),
        ("partial_fill_exit", score_partial_fill_exit, PARAMS, 0.4 * math.exp(-0.05), 0.0),
        ("marketable_fill", score_marketable_fill, PARAMS, X_ORDER_1, 0.0),
        ("instant_fill_fraction", score_instant_fill_fraction, PARAMS, X_ORDER_1, 0.0),
        ("depth_consuming", score_depth_consuming, PARAMS, DEPTH_ORDER_1, 0.0),
        (
            "multi_level_sweep",
            score_multi_level_sweep,
            PARAMS,
            X_ORDER_1 * LEVEL_SATURATION,
            0.0,
        ),
        ("ctrl_random_cancel", score_ctrl_random_cancel, PARAMS, 0.0, 1.0),
    ],
)
def test_scorer_known_order_vectors_and_three_aggregation_answers(
    logic, scorer, params, score_1, score_2
):
    artifacts = _two_order_artifacts()
    scores = scorer(artifacts, params).sort_index()

    assert scores.name == logic
    assert scores.index.tolist() == [1, 2]
    assert scores.tolist() == pytest.approx([score_1, score_2], rel=1e-12, abs=1e-12)

    lifecycle = artifacts.lifecycle.copy()
    lifecycle["observable_for_known_answer"] = True
    result = aggregate_order_scores(
        lifecycle,
        scores,
        observable_column="observable_for_known_answer",
        coverage_thresholds=CoverageThresholds(count=0.0, qty=0.0, amount=0.0),
            price_tick_scale=100.0,
    )
    # Hand calculation: q=(100,200), amount=(100*102,200*100).
    expected_count = (score_1 + score_2) / 2.0
    expected_qty = (100.0 * score_1 + 200.0 * score_2) / 300.0
    expected_amount = (10200.0 * score_1 + 20000.0 * score_2) / 30200.0
    assert result.share_count == pytest.approx(expected_count, rel=1e-12, abs=1e-12)
    assert result.share_qty == pytest.approx(expected_qty, rel=1e-12, abs=1e-12)
    assert result.share_amount == pytest.approx(expected_amount, rel=1e-12, abs=1e-12)
    assert (result.coverage_count, result.coverage_qty, result.coverage_amount) == (1.0, 1.0, 1.0)
    assert result.activity_count == pytest.approx(score_1 + score_2)
    assert result.activity_qty == pytest.approx(100.0 * score_1 + 200.0 * score_2)
    assert result.activity_amount == pytest.approx(10200.0 * score_1 + 20000.0 * score_2)


def test_one_shot_taker_known_answer_and_three_aggregation_answers():
    artifacts = _one_shot_artifacts()
    scores = score_ctrl_one_shot_taker(artifacts, PARAMS)
    expected = math.exp(-0.05)

    assert scores.to_dict() == pytest.approx({1: expected}, rel=1e-12, abs=1e-12)
    lifecycle = artifacts.lifecycle.copy()
    lifecycle["observable_for_known_answer"] = True
    result = aggregate_order_scores(
        lifecycle,
        scores,
        observable_column="observable_for_known_answer",
        coverage_thresholds=CoverageThresholds(count=0.0, qty=0.0, amount=0.0),
        price_tick_scale=100.0,
    )
    assert result.share_count == pytest.approx(expected)
    assert result.share_qty == pytest.approx(expected)
    assert result.share_amount == pytest.approx(expected)
    assert result.activity_count == pytest.approx(expected)
    assert result.activity_qty == pytest.approx(100.0 * expected)
    assert result.activity_amount == pytest.approx(10100.0 * expected)


def test_cancel_burst_scores_only_positive_conditional_excess():
    cancel_baseline = pd.DataFrame(
        [
            {
                **_baseline_common(),
                "order_id": 1,
                "cancel_seq": 13,
                "cancel_intensity_mean": 0.0,
                "cancel_intensity_std": 1.0 / 60.0,
            },
            {
                **_baseline_common(),
                "order_id": 2,
                "cancel_seq": 21,
                "cancel_intensity_mean": 2.0 / 60.0,
                "cancel_intensity_std": 1.0 / 60.0,
            },
        ]
    )
    artifacts = _two_order_artifacts(
        {"cancel_intensity": cancel_baseline}
    )

    output = score_cancel_burst_membership(artifacts, PARAMS_HIST)
    scores = output.scores.sort_index()

    assert scores.loc[1] == pytest.approx(1.0 - math.exp(-1.0))
    assert scores.loc[2] == 0.0
    assert output.horizon_anchors is not None


def test_conditional_lifetime_surprise_has_short_tail_score_shape():
    artifacts = _lifetime_shape_artifacts()

    scores = score_conditional_lifetime_surprise(artifacts, PARAMS_HIST).sort_index()

    assert scores.loc[1] > scores.loc[2] > 0.0
    assert scores.loc[3] == 0.0  # exactly at the conditional median
    assert scores.loc[4] == 0.0  # longer than the conditional median


def test_active_scorers_register_expected_submit_cancel_chain_or_cluster_anchors():
    registry = build_formal_scorer_registry()

    assert tuple(registry) == FORMAL_SCORER_LOGICS
    assert len(registry) == 53
    assert "two_sided_quote_management" not in registry
    assert "unexpected_response" not in registry
    assert {registration.horizon_anchor_column for registration in registry.values()} == {
        "submit_ts",
        "pair_cancel_ts",
        "last_cancel_ts",
        "chain_end_ts",
        "cluster_end_ts",
        "cancel_bucket_end_ts",
    }
    pair_logics = {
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
        "queue_dilution_response",
        "best_quote_response",
        "depletion_or_large_trade_response",
        "spread_regime_response",
        "imbalance_flip_response",
        "volatility_jump_response",
        "active_revision_cycle",
    }
    assert {
        logic
        for logic, registration in registry.items()
        if registration.horizon_anchor_column == "pair_cancel_ts"
    } == pair_logics


def test_queue_order_actions_is_columnar_sorted_and_workspace_cached(
    monkeypatch,
):
    import algobench.formal_scorers as module

    event_prestate = pd.DataFrame(
        [
            {
                "event_leg": "order",
                "action_order_id": 3,
                "action_side": "B",
                "seq": 30,
                "ts": pd.Timestamp(f"{DAY} 09:30:00.030"),
                "ord_type": "L",
                "price_tick": 103,
                "amount_reference_price_tick_pre": 100,
            },
            {
                "event_leg": "order",
                "action_order_id": 1,
                "action_side": "B",
                "seq": 10,
                "ts": pd.Timestamp(f"{DAY} 09:30:00.010"),
                "ord_type": "U",
                "price_tick": pd.NA,
                "amount_reference_price_tick_pre": 101,
            },
            {
                "event_leg": "order",
                "action_order_id": 2,
                "action_side": "S",
                "seq": 20,
                "ts": pd.Timestamp(f"{DAY} 09:30:00.020"),
                "ord_type": "M",
                "price_tick": pd.NA,
                "amount_reference_price_tick_pre": 102,
            },
            {
                "event_leg": "cancel",
                "action_order_id": 4,
                "action_side": "B",
                "seq": 40,
                "ts": pd.Timestamp(f"{DAY} 09:30:00.040"),
                "ord_type": "L",
                "price_tick": 104,
                "amount_reference_price_tick_pre": 100,
            },
        ]
    )
    artifacts = SharedArtifacts(
        code=CODE,
        date=DAY,
        lifecycle=pd.DataFrame(),
        event_prestate=event_prestate,
        order_prestate=pd.DataFrame(),
        pair_candidates=None,
    )
    monkeypatch.setattr(
        pd.DataFrame,
        "iterrows",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("queue action projection used iterrows")
        ),
    )
    workspace = ScoringWorkspace()

    with workspace.activate():
        first = module._queue_order_actions(artifacts)
        second = module._queue_order_actions(artifacts)

    assert first is second
    assert first == {
        "B": (
            (10, pd.Timestamp(f"{DAY} 09:30:00.010"), 1, 101),
            (30, pd.Timestamp(f"{DAY} 09:30:00.030"), 3, 103),
        )
    }
    assert (
        workspace.cache_counts["order_projection_cache_hit"] == 1
    )


def test_execution_speed_columnar_projection_matches_scalar_reference():
    import algobench.formal_scorers as module

    rng = np.random.default_rng(20260728)
    lifecycle_rows: list[dict[str, object]] = []
    start = pd.Timestamp(f"{DAY} 09:30:00")
    for position in range(60):
        submitted = float(rng.integers(10, 1000))
        submit_seq = int(rng.integers(1, 10_000))
        submit_ts = start + pd.Timedelta(
            milliseconds=int(rng.integers(0, 1_000))
        )
        quantities = rng.random(int(rng.integers(0, 6)))
        if len(quantities):
            quantities = quantities / quantities.sum() * submitted * 0.9
        lifecycle_rows.append(
            {
                "order_id": position + 1,
                "submit_qty": submitted,
                "submit_seq": submit_seq,
                "submit_ts": submit_ts,
                "trade_events": [
                    {
                        "qty": float(qty),
                        "seq": submit_seq + int(offset) + 1,
                        "ts": submit_ts
                        + pd.Timedelta(milliseconds=10 * int(offset + 1)),
                    }
                    for offset, qty in enumerate(quantities)
                ],
            }
        )
    lifecycle_rows.extend(
        (
            {
                "order_id": 101,
                "submit_qty": 0.0,
                "submit_seq": 1,
                "submit_ts": start,
                "trade_events": [],
            },
            {
                "order_id": 102,
                "submit_qty": 10.0,
                "submit_seq": 1,
                "submit_ts": start,
                "trade_events": [
                    {"qty": -1.0, "seq": 2, "ts": start}
                ],
            },
            {
                "order_id": 103,
                "submit_qty": 10.0,
                "submit_seq": 1,
                "submit_ts": start,
                "trade_events": [
                    {"qty": 11.0, "seq": 2, "ts": start}
                ],
            },
            {
                "order_id": 104,
                "submit_qty": 10.0,
                "submit_seq": 1,
                "submit_ts": pd.Timestamp(f"{DAY} 09:29:59.999"),
                "trade_events": [
                    {
                        "qty": 1.0,
                        "seq": 2,
                        "ts": pd.Timestamp(f"{DAY} 09:30:00"),
                    }
                ],
            },
        )
    )
    lifecycle = pd.DataFrame(lifecycle_rows)
    artifacts = SharedArtifacts(
        code=CODE,
        date=DAY,
        lifecycle=lifecycle,
        event_prestate=pd.DataFrame(),
        order_prestate=pd.DataFrame(),
        pair_candidates=None,
    )
    expected = {
        int(row.order_id): module._execution_speed(row, PARAMS)
        for row in lifecycle.itertuples(index=False)
    }
    workspace = ScoringWorkspace()

    with workspace.activate():
        actual = module._execution_speed_by_order(artifacts, PARAMS)
        projection = module._execution_speed_projection(artifacts)
        assert projection is module._execution_speed_projection(artifacts)

    assert actual.keys() == expected.keys()
    for order_id, reference in expected.items():
        if math.isnan(reference):
            assert math.isnan(actual[order_id])
        else:
            assert actual[order_id] == pytest.approx(
                reference,
                rel=1e-12,
                abs=1e-12,
            )
    assert workspace.cache_counts["order_projection_cache_hit"] >= 1


@pytest.mark.parametrize(
    "scorer",
    (
        score_urgent_repost,
        score_merge_reallocation,
        score_active_revision_cycle,
    ),
)
def test_retained_pair_scorers_run_without_placebo_artifact(scorer):
    empty_pairs = pd.DataFrame(
        {
            column: pd.Series(dtype="object")
            for column in PAIR_CANDIDATE_CANONICAL_COLUMNS
        }
    )
    artifacts = SharedArtifacts(
        code=CODE,
        date=DAY,
        lifecycle=pd.DataFrame({"order_id": pd.Series(dtype="int64")}),
        event_prestate=pd.DataFrame(),
        order_prestate=pd.DataFrame(),
        pair_candidates=empty_pairs,
    )

    output = scorer(
        artifacts,
        replace(PARAMS, sequence="seq_both", matching="match_local_best"),
    )

    assert output.scores.empty
    assert "placebo_sufficient" not in SharedArtifacts.__dataclass_fields__


def test_retired_two_sided_scorer_fails_with_unsupported_schema():
    artifacts = SharedArtifacts(
        code=CODE,
        date=DAY,
        lifecycle=pd.DataFrame(),
        event_prestate=pd.DataFrame(),
        order_prestate=pd.DataFrame(),
        pair_candidates=None,
    )

    with pytest.raises(RuntimeError, match="unsupported"):
        score_two_sided_quote_management(artifacts, PARAMS)
