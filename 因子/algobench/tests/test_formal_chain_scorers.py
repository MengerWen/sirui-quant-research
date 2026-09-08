from __future__ import annotations

import math

import pandas as pd
import pytest

from algobench.formal_aggregation import HorizonSpec, factor_observability
from algobench.formal_candidate_gates import CandidateGateConfig
from algobench.formal_engine import ScoreParameters, ScorerOutput, SharedArtifacts
from algobench.formal_pairing import (
    PAIR_CANDIDATE_COLUMNS,
    PAIR_CANDIDATE_GATE_COLUMNS,
    PAIR_CANDIDATE_SCHEMA_VERSION,
)
from algobench.formal_scorers import (
    FORMAL_SCORER_LOGICS,
    build_formal_scorer_registry,
    score_aggressive_burst,
    score_aggressive_escalation_run,
    score_bbo_following_run,
    score_child_execution_sequence,
    score_cost_saving_run,
    score_cost_improving_completed_cycle,
    score_ctrl_fixed_clip,
    score_ctrl_periodic_slicing,
    score_ctrl_volume_participation,
    score_execution_completing_run,
    score_high_confidence_run,
    score_iceberg_like_replenishment,
    score_liquidity_switching_cycle,
    score_long_run_saturation,
    score_queue_optimizing_run,
    score_repricing_run,
    score_soft_run_membership,
)


DAY = "2024-01-02"
GATE_CONFIG = CandidateGateConfig(
    quantity_gate_fraction=1.0,
    limit_price_gate_ticks=10,
)
TEST_PAIR_COLUMNS = tuple(
    dict.fromkeys((*PAIR_CANDIDATE_COLUMNS, *PAIR_CANDIDATE_GATE_COLUMNS))
)
PARAMS = ScoreParameters(
    theta_wall_seconds=20.0,
    theta_events=100.0,
    theta_qty=1.0,
    theta_price=1.0,
    theta_bbo_ticks=1.0,
    theta_marketability_ticks=1.0,
    c_price=1.0,
    c_depth_consumption=1.0,
    c_quantity_reduction=1.0,
    c_queue_improvement=1.0,
    c_level_span=1.0,
    theta_incident_strength=1.0,
    theta_chain_length=1.0,
    c_marketability_gain=1.0,
    c_state_response_ratio=1.0,
    c_z=1.0,
    sequence="seq_both",
    matching="match_local_best",
)


def _ts(seconds: float) -> pd.Timestamp:
    return pd.Timestamp(DAY) + pd.Timedelta(hours=9, minutes=30, seconds=seconds)


def _cancel(seq: int, ts: pd.Timestamp, qty: int = 100) -> dict[str, object]:
    return {
        "seq": seq,
        "ts": ts,
        "qty": qty,
        "remaining_before": qty,
        "remaining_after": 0,
    }


def _aggressive_trade(
    order_id: int, seq: int, ts: pd.Timestamp, qty: int = 100
) -> dict[str, object]:
    return {
        "seq": seq,
        "ts": ts,
        "qty": qty,
        "price_tick": 10100,
        "formal_aggressor_determined": True,
        "formal_aggressor_order_id": order_id,
        "formal_aggressor_side": "B",
        "vendor_aggressor_side_raw": "S",
    }


def _life(
    order_id: int,
    seq: int,
    ts: pd.Timestamp,
    *,
    price: int,
    qty: int = 100,
    side: str = "B",
    cancel: dict[str, object] | None = None,
    trades: list[dict[str, object]] | None = None,
    terminal_ts: pd.Timestamp | None = None,
) -> dict[str, object]:
    trades = trades or []
    traded = sum(int(event["qty"]) for event in trades)
    cancels = [cancel] if cancel is not None else []
    cancelled = sum(int(event["qty"]) for event in cancels)
    return {
        "date": DAY,
        "code": "000001",
        "channel_no": 2014,
        "order_id": order_id,
        "submit_seq": seq,
        "submit_ts": ts,
        "side": side,
        "ord_type": "L",
        "submit_price_tick": price * 100,
        "submit_qty": qty,
        "trade_events": trades,
        "cancel_events": cancels,
        "first_trade_ts": trades[0]["ts"] if trades else pd.NaT,
        "first_trade_seq": trades[0]["seq"] if trades else pd.NA,
        "last_trade_ts": trades[-1]["ts"] if trades else pd.NaT,
        "last_trade_seq": trades[-1]["seq"] if trades else pd.NA,
        "first_cancel_ts": cancel["ts"] if cancel else pd.NaT,
        "first_cancel_seq": cancel["seq"] if cancel else pd.NA,
        "last_cancel_ts": cancel["ts"] if cancel else pd.NaT,
        "last_cancel_seq": cancel["seq"] if cancel else pd.NA,
        "traded_qty": traded,
        "cancelled_qty": cancelled,
        "live_qty": qty - traded - cancelled,
        "fill_ratio": traded / qty,
        "cancel_ratio": cancelled / qty,
        "terminal_ts": terminal_ts or (trades[-1]["ts"] if trades else cancel["ts"] if cancel else ts),
        "terminal_seq": trades[-1]["seq"] if trades else cancel["seq"] if cancel else seq,
        "end_state": "filled" if traded == qty else "unfilled_cancelled" if cancelled == qty else "live_at_1030",
    }


def _edge(
    old: int,
    cancel_seq: int,
    replacement: int,
    replacement_seq: int,
    *,
    side: str,
    old_price: int,
    new_price: int,
    qty: int = 100,
    cancel_ts: pd.Timestamp,
    replacement_ts: pd.Timestamp,
) -> dict[str, object]:
    change = new_price - old_price
    directed = change if side == "B" else -change
    values = {column: None for column in TEST_PAIR_COLUMNS}
    values.update(
        {
            "schema_version": PAIR_CANDIDATE_SCHEMA_VERSION,
            "date": DAY,
            "code": "000001",
            "channel_no": 2014,
            "cancel_order_id": old,
            "cancel_seq": cancel_seq,
            "cancel_ts": cancel_ts,
            "replacement_order_id": replacement,
            "replacement_submit_seq": replacement_seq,
            "replacement_submit_ts": replacement_ts,
            "side": side,
            "sequence_mode": "cancel_first",
            "cancel_segment_id": "A",
            "replacement_segment_id": "A",
            "delta_t_seconds": 0.0,
            "delta_event_count": 0.0,
            "abs_delta_t_seconds": 0.0,
            "abs_delta_event_count": 0.0,
            "cancel_event_qty": float(qty),
            "cancel_remaining_before": float(qty),
            "cancel_remaining_after": 0.0,
            "replacement_submit_qty": float(qty),
            "abs_log_qty_ratio_cancelled": 0.0,
            "abs_log_qty_ratio_residual": 0.0,
            "cancel_ord_type": "L",
            "replacement_ord_type": "L",
            "replacement_best_opponent_tick_pre": float(new_price + 1),
            "replacement_effective_price_tick_pre": float(new_price),
            "qty_gate_distance_fraction": 0.0,
            "qty_log_distance_best": 0.0,
            "qty_reference_selected": "cancelled",
            "price_gate_lane": "limit_tick",
            "price_gate_distance_ticks": float(abs(change)),
            "replacement_marketability": 0.0,
            "candidate_gate_config_hash": GATE_CONFIG.config_hash,
            "old_price_tick": float(old_price),
            "new_price_tick": float(new_price),
            "price_change_ticks": float(change),
            "directed_price_change_ticks": float(directed),
            "abs_price_diff_ticks": float(abs(change)),
            "cancel_spread_ticks_pre": 1.0,
            "price_distance_spread_units": float(abs(change)),
            "replace_live_at_cancel": False,
            "replace_traded_before_cancel": False,
        }
    )
    return values


def _chain_artifacts(
    prices: list[int],
    *,
    side: str = "B",
    terminal_tail_seconds: float = 21.0,
    fill_tail: bool = False,
    queue_pairs: list[tuple[float, float]] | None = None,
) -> SharedArtifacts:
    rows: list[dict[str, object]] = []
    edges: list[dict[str, object]] = []
    prestates: list[dict[str, object]] = []
    resolved_queues = queue_pairs or [(80.0, 20.0)] * (len(prices) - 1)
    replacement_ahead = {
        position + 2: float(values[1])
        for position, values in enumerate(resolved_queues)
    }
    for offset, price in enumerate(prices):
        order_id = offset + 1
        submit_seq = 10 + offset * 10
        submit_ts = _ts(offset * 10.0)
        is_tail = offset == len(prices) - 1
        cancel = None if is_tail else _cancel(submit_seq + 9, _ts((offset + 1) * 10.0))
        trades = (
            [_aggressive_trade(order_id, submit_seq + 1, _ts(terminal_tail_seconds), 100)]
            if is_tail and fill_tail
            else []
        )
        terminal = _ts(terminal_tail_seconds) if is_tail else cancel["ts"]
        rows.append(
            _life(
                order_id,
                submit_seq,
                submit_ts,
                price=price,
                side=side,
                cancel=cancel,
                trades=trades,
                terminal_ts=terminal,
            )
        )
        best_bid = (99 + offset) * 100
        best_ask = (101 + offset) * 100
        prestates.append(
            {
                "event_leg": "order",
                "action_order_id": order_id,
                "seq": submit_seq,
                "ts": submit_ts,
                "best_bid_tick_pre": best_bid,
                "best_ask_tick_pre": best_ask,
                "opponent_depth_topn_pre": 100.0,
                "recent_trade_qty_pre": 0.0,
                "qty_ahead_pre": replacement_ahead.get(order_id, 80.0),
            }
        )
        if not is_tail:
            old_ahead, _ = resolved_queues[offset]
            prestates.append(
                {
                    "event_leg": "cancel",
                    "action_order_id": order_id,
                    "seq": cancel["seq"],
                    "ts": cancel["ts"],
                    "qty_ahead_pre": old_ahead,
                }
            )
            edges.append(
                _edge(
                    order_id,
                    cancel["seq"],
                    order_id + 1,
                    submit_seq + 10,
                    side=side,
                    old_price=price,
                    new_price=prices[offset + 1],
                    cancel_ts=cancel["ts"],
                    replacement_ts=_ts((offset + 1) * 10.0),
                )
            )
    event_prestate = pd.DataFrame(prestates)
    order_prestate = event_prestate.loc[event_prestate["event_leg"].eq("order")].copy()
    order_prestate = order_prestate.set_index("action_order_id", drop=False)
    order_prestate.index.name = "order_id"
    return SharedArtifacts(
        code="000001",
        date=DAY,
        lifecycle=pd.DataFrame(rows),
        event_prestate=event_prestate,
        order_prestate=order_prestate,
        pair_candidates=pd.DataFrame(edges, columns=TEST_PAIR_COLUMNS),
    )


def _scores(output: ScorerOutput) -> pd.Series:
    assert isinstance(output, ScorerOutput)
    return output.scores.sort_index()


def test_three_order_chain_factors_29_30_31_have_closed_form_answers():
    artifacts = _chain_artifacts([100, 100, 100])

    local = _scores(score_soft_run_membership(artifacts, PARAMS))
    long_run = _scores(score_long_run_saturation(artifacts, PARAMS))
    high_confidence = _scores(score_high_confidence_run(artifacts, PARAMS))

    assert local.to_dict() == pytest.approx(
        {1: 1.0 - math.exp(-1.0), 2: 1.0 - math.exp(-2.0), 3: 1.0 - math.exp(-1.0)}
    )
    expected_chain = 1.0 - math.exp(-2.0)
    assert long_run.tolist() == pytest.approx([expected_chain] * 3)
    assert high_confidence.tolist() == pytest.approx([expected_chain] * 3)


def test_repricing_cost_saving_and_aggressive_escalation_are_direction_monotone():
    repricing = _scores(score_repricing_run(_chain_artifacts([100, 101, 102]), PARAMS))
    reversal = _scores(score_repricing_run(_chain_artifacts([100, 101, 100]), PARAMS))
    saving_artifacts = _chain_artifacts([102, 101, 100], fill_tail=True)
    aggressive_artifacts = _chain_artifacts([100, 101, 102], fill_tail=True)

    assert repricing.mean() > reversal.mean()
    assert _scores(score_cost_saving_run(saving_artifacts, PARAMS)).mean() > _scores(
        score_cost_saving_run(aggressive_artifacts, PARAMS)
    ).mean()
    assert _scores(
        score_aggressive_escalation_run(aggressive_artifacts, PARAMS)
    ).mean() > _scores(score_aggressive_escalation_run(saving_artifacts, PARAMS)).mean()


def test_repricing_run_propagates_missing_price_evidence_without_failure():
    artifacts = _chain_artifacts([100, 101, 102])
    candidates = artifacts.pair_candidates.copy()
    candidates["directed_price_change_ticks"] = math.nan
    missing = SharedArtifacts(
        **{
            **artifacts.__dict__,
            "pair_candidates": candidates,
        }
    )

    scores = _scores(score_repricing_run(missing, PARAMS))

    assert scores.isna().all()


def test_iceberg_replenishment_ignores_market_order_vendor_price_payload():
    artifacts = _active_artifacts(
        [0.0, 1.0, 2.0],
        [0.0, 0.0, 0.0],
    )
    lifecycle = artifacts.lifecycle.copy(deep=True)
    lifecycle.loc[1, "ord_type"] = "M"
    lifecycle.loc[1, "submit_price_tick"] = 151_074
    market_payload = SharedArtifacts(
        **{
            **artifacts.__dict__,
            "lifecycle": lifecycle,
        }
    )

    scores = _scores(
        score_iceberg_like_replenishment(market_payload, PARAMS)
    )

    assert scores.tolist() == [0.0, 0.0, 0.0]


def _active_artifacts(intervals: list[float], recent_trade_qty: list[float]) -> SharedArtifacts:
    rows: list[dict[str, object]] = []
    prestates: list[dict[str, object]] = []
    for offset, (seconds, recent_qty) in enumerate(zip(intervals, recent_trade_qty)):
        order_id = offset + 1
        seq = 10 + offset * 10
        submit_ts = _ts(seconds)
        trade = _aggressive_trade(order_id, seq + 1, submit_ts + pd.Timedelta(milliseconds=10))
        rows.append(
            _life(order_id, seq, submit_ts, price=101, trades=[trade], terminal_ts=trade["ts"])
        )
        prestates.append(
            {
                "event_leg": "order",
                "action_order_id": order_id,
                "seq": seq,
                "ts": submit_ts,
                "best_bid_tick_pre": 9900,
                "best_ask_tick_pre": 10000,
                "opponent_depth_topn_pre": 100.0,
                "recent_trade_qty_pre": recent_qty,
                "qty_ahead_pre": 0.0,
            }
        )
    event_prestate = pd.DataFrame(prestates)
    order_prestate = event_prestate.set_index("action_order_id", drop=False)
    order_prestate.index.name = "order_id"
    return SharedArtifacts(
        code="000001",
        date=DAY,
        lifecycle=pd.DataFrame(rows),
        event_prestate=event_prestate,
        order_prestate=order_prestate,
        pair_candidates=pd.DataFrame(columns=TEST_PAIR_COLUMNS),
    )


def test_ctrl_periodic_scores_periodic_sequence_above_event_driven_sequence():
    periodic = _active_artifacts([0.0, 10.0, 20.0, 30.0], [0.0, 0.0, 0.0, 0.0])
    event_driven = _active_artifacts([0.0, 1.0, 5.0, 17.0], [0.0, 100.0, 100.0, 100.0])

    periodic_score = _scores(score_ctrl_periodic_slicing(periodic, PARAMS)).mean()
    event_score = _scores(score_ctrl_periodic_slicing(event_driven, PARAMS)).mean()

    assert periodic_score > event_score
    assert periodic_score > 0.5
    assert event_score < 0.5


def test_cost_improving_cycle_handles_empty_pair_edge_schema():
    artifacts = _active_artifacts(
        [0.0, 1.0, 2.0, 3.0],
        [0.0, 0.0, 0.0, 0.0],
    )

    scores = _scores(
        score_cost_improving_completed_cycle(artifacts, PARAMS)
    )

    assert scores.tolist() == [0.0, 0.0, 0.0, 0.0]


def test_chain_horizon_uses_tail_and_right_censors_near_1030():
    early = score_long_run_saturation(
        _chain_artifacts([100, 100, 100], terminal_tail_seconds=600.0), PARAMS
    )
    late = score_long_run_saturation(
        _chain_artifacts([100, 100, 100], terminal_tail_seconds=3599.0), PARAMS
    )
    spec = HorizonSpec(
        logic="chain_tail_test",
        anchor_column="chain_end_ts",
        theta_wall_seconds=PARAMS.theta_wall_seconds,
        p=PARAMS.p,
    )

    assert early.horizon_anchors is not None and late.horizon_anchors is not None
    assert factor_observability(early.horizon_anchors, spec).all()
    assert not factor_observability(late.horizon_anchors, spec).any()


def test_queue_optimizing_run_rewards_repeated_queue_improvement():
    improving = _chain_artifacts(
        [100, 100, 100], queue_pairs=[(80.0, 20.0), (60.0, 10.0)]
    )
    worsening = _chain_artifacts(
        [100, 100, 100], queue_pairs=[(20.0, 80.0), (10.0, 60.0)]
    )

    improving_score = _scores(score_queue_optimizing_run(improving, PARAMS)).mean()
    worsening_score = _scores(score_queue_optimizing_run(worsening, PARAMS)).mean()

    assert improving_score > worsening_score
    assert improving_score > 0.0


def _cost_cycle_artifacts(actual_price: int) -> SharedArtifacts:
    artifacts = _chain_artifacts([102, actual_price], fill_tail=True)
    lifecycle = artifacts.lifecycle.copy(deep=True)
    tail = lifecycle["order_id"].eq(2)
    trade = dict(lifecycle.loc[tail, "trade_events"].iloc[0][0])
    trade["price_tick"] = actual_price * 100
    lifecycle.at[lifecycle.index[tail][0], "trade_events"] = [trade]
    reference_trade = _aggressive_trade(99, 5, _ts(5.0), 100)
    reference_trade["price_tick"] = 10500
    reference = _life(
        99,
        4,
        _ts(4.0),
        price=105,
        trades=[reference_trade],
        terminal_ts=_ts(5.0),
    )
    lifecycle = pd.concat([lifecycle, pd.DataFrame([reference])], ignore_index=True)
    prestate = artifacts.event_prestate.copy()
    cancel = prestate["event_leg"].eq("cancel") & prestate["action_order_id"].eq(1)
    prestate.loc[cancel, "best_bid_tick_pre"] = 9900.0
    prestate.loc[cancel, "best_ask_tick_pre"] = 10100.0
    prestate.loc[cancel, "microprice_tick_pre"] = 10000.0
    prestate.loc[cancel, "spread_ticks_pre"] = 200.0
    return SharedArtifacts(
        **{
            **artifacts.__dict__,
            "lifecycle": lifecycle,
            "event_prestate": prestate,
        }
    )


def test_cost_improving_cycle_rewards_buying_lower_and_ignores_post_1030() -> None:
    improved = _cost_cycle_artifacts(98)
    worsened = _cost_cycle_artifacts(103)

    positive = _scores(score_cost_improving_completed_cycle(improved, PARAMS)).mean()
    reverse = _scores(score_cost_improving_completed_cycle(worsened, PARAMS)).mean()
    assert positive > 0.0
    assert reverse == 0.0

    lifecycle = improved.lifecycle.copy(deep=True)
    tail = lifecycle["order_id"].eq(2)
    events = list(lifecycle.loc[tail, "trade_events"].iloc[0])
    events.append(
        {
            **events[0],
            "seq": 9999,
            "ts": pd.Timestamp(DAY) + pd.Timedelta(hours=10, minutes=30),
            "price_tick": 1,
        }
    )
    lifecycle.at[lifecycle.index[tail][0], "trade_events"] = events
    contaminated = SharedArtifacts(**{**improved.__dict__, "lifecycle": lifecycle})
    unchanged = _scores(
        score_cost_improving_completed_cycle(contaminated, PARAMS)
    ).mean()
    assert unchanged == pytest.approx(positive)


def test_remaining_requested_scorers_return_bounded_motif_scores():
    chain = _chain_artifacts(
        [99, 100, 101], fill_tail=True, queue_pairs=[(80.0, 20.0), (60.0, 10.0)]
    )
    active = _active_artifacts([0.0, 5.0, 10.0, 15.0], [0.0, 20.0, 40.0, 80.0])
    scorers_and_artifacts = [
        (score_aggressive_burst, active),
        (score_child_execution_sequence, active),
        (score_liquidity_switching_cycle, chain),
        (score_bbo_following_run, chain),
        (score_queue_optimizing_run, chain),
        (score_execution_completing_run, chain),
        (score_iceberg_like_replenishment, active),
        (score_ctrl_fixed_clip, active),
        (score_ctrl_volume_participation, active),
    ]

    for scorer, artifacts in scorers_and_artifacts:
        output = scorer(artifacts, PARAMS)
        scores = output.scores if isinstance(output, ScorerOutput) else output
        assert scores.notna().any(), scorer.__name__
        assert scores.dropna().between(0.0, 1.0, inclusive="both").all(), scorer.__name__


def test_registry_contains_all_prompt_scorers():
    expected = {
        "aggressive_burst",
        "child_execution_sequence",
        "liquidity_switching_cycle",
        "soft_run_membership",
        "long_run_saturation",
        "high_confidence_run",
        "repricing_run",
        "bbo_following_run",
        "queue_optimizing_run",
        "cost_saving_run",
        "aggressive_escalation_run",
        "execution_completing_run",
        "iceberg_like_replenishment",
        "state_adaptive_run",
        "reactive_nonperiodic_run",
        "ctrl_periodic_slicing",
        "ctrl_fixed_clip",
        "ctrl_volume_participation",
    }
    registry = build_formal_scorer_registry()

    assert expected.issubset(FORMAL_SCORER_LOGICS)
    assert tuple(registry) == FORMAL_SCORER_LOGICS
    assert len(registry) == 54
