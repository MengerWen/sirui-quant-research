from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from algobench.formal_engine import (
    HistoricalBaselineBlocked,
    ScoreParameters,
    ScorerOutput,
    SharedArtifacts,
)
from algobench.historical_baselines import (
    RESPONSE_LATENCY_HISTOGRAM_EDGES_SECONDS,
)
from algobench.formal_impacts import (
    MARKET_IMPACT_COLUMNS,
    MARKET_IMPACT_SCHEMA_VERSION,
    MARKET_IMPACT_STRENGTH_COLUMNS,
)
from algobench.formal_pairing import (
    PAIR_CANDIDATE_CANONICAL_COLUMNS,
    PAIR_CANDIDATE_SCHEMA_VERSION,
)
from algobench.formal_placebo import (
    ANCHOR_COLUMNS,
    ORDER_COLUMNS,
    PLACEBO_SUFFICIENT_SCHEMA_VERSION,
    PlaceboSufficientArtifact,
    sufficient_fingerprint,
)
from algobench.formal_scoring_workspace import ScoringWorkspace
from algobench.formal_scorers import (
    score_active_revision_cycle,
    score_two_sided_quote_management,
    score_best_quote_response,
    score_depletion_or_large_trade_response,
    score_imbalance_flip_response,
    score_queue_dilution_response,
    score_reactive_nonperiodic_run,
    score_spread_regime_response,
    score_state_adaptive_run,
    score_unexpected_response,
    score_volatility_jump_response,
)


DAY = "2024-01-02"


def _ts(seconds: float) -> pd.Timestamp:
    return pd.Timestamp(DAY) + pd.Timedelta(hours=9, minutes=30, seconds=seconds)


def _params(logic: str, *, calibration: str = "calib_na") -> ScoreParameters:
    return ScoreParameters(
        theta_wall_seconds=20.0,
        theta_events=100.0,
        theta_qty=1.0,
        theta_price=1.0,
        c_price=1.0,
        c_queue_improvement=1.0,
        sequence="seq_both",
        matching="match_local_best",
        calibration=calibration,
        registered_logic=logic,
    )


def _life(
    order_id: int,
    seq: int,
    *,
    price: int,
    cancel: bool,
) -> dict[str, object]:
    cancel_event = {
        "seq": 30,
        "ts": _ts(1.0),
        "qty": 100,
        "remaining_before": 100,
        "remaining_after": 0,
    }
    return {
        "date": DAY,
        "code": "000001",
        "channel_no": 1,
        "order_id": order_id,
        "submit_seq": seq,
        "submit_ts": _ts(0.0) if order_id == 1 else _ts(1.01),
        "side": "B",
        "ord_type": "L",
        "submit_price_tick": price,
        "submit_qty": 100,
        "cancel_events": [cancel_event] if cancel else [],
        "trade_events": [],
        "first_cancel_ts": cancel_event["ts"] if cancel else pd.NaT,
        "first_cancel_seq": cancel_event["seq"] if cancel else pd.NA,
        "last_cancel_ts": cancel_event["ts"] if cancel else pd.NaT,
        "last_cancel_seq": cancel_event["seq"] if cancel else pd.NA,
        "first_trade_ts": pd.NaT,
        "first_trade_seq": pd.NA,
        "last_trade_ts": pd.NaT,
        "last_trade_seq": pd.NA,
        "fill_ratio": 0.0,
        "cancel_ratio": 1.0 if cancel else 0.0,
        "terminal_ts": cancel_event["ts"] if cancel else _ts(1.01),
        "terminal_seq": cancel_event["seq"] if cancel else seq,
    }


def _edge(new_price: int) -> dict[str, object]:
    values = {column: None for column in PAIR_CANDIDATE_CANONICAL_COLUMNS}
    change = new_price - 100
    values.update(
        {
            "schema_version": PAIR_CANDIDATE_SCHEMA_VERSION,
            "date": DAY,
            "code": "000001",
            "channel_no": 1,
            "cancel_order_id": 1,
            "cancel_seq": 30,
            "cancel_ts": _ts(1.0),
            "replacement_order_id": 2,
            "replacement_submit_seq": 31,
            "replacement_submit_ts": _ts(1.01),
            "side": "B",
            "sequence_mode": "cancel_first",
            "cancel_segment_id": "A",
            "replacement_segment_id": "A",
            "delta_t_seconds": 0.01,
            "delta_event_count": 1.0,
            "abs_delta_t_seconds": 0.01,
            "abs_delta_event_count": 1.0,
            "cancel_event_qty": 100.0,
            "cancel_remaining_before": 100.0,
            "cancel_remaining_after": 0.0,
            "replacement_submit_qty": 100.0,
            "cancel_ord_type": "L",
            "replacement_ord_type": "L",
            "replacement_best_opponent_tick_pre": 101.0,
            "replacement_effective_price_tick_pre": float(new_price),
            "qty_gate_distance_fraction": 0.0,
            "qty_log_distance_best": 0.0,
            "qty_reference_selected": "cancelled",
            "price_gate_lane": "limit_tick",
            "price_gate_distance_ticks": float(abs(change)),
            "replacement_marketability": np.nan,
            "candidate_gate_config_hash": "test-gate-config",
            "abs_log_qty_ratio_cancelled": 0.0,
            "abs_log_qty_ratio_residual": 0.0,
            "old_price_tick": 100.0,
            "new_price_tick": float(new_price),
            "price_change_ticks": float(change),
            "directed_price_change_ticks": float(change),
            "abs_price_diff_ticks": float(abs(change)),
            "cancel_spread_ticks_pre": 2.0,
            "price_distance_spread_units": float(abs(change)) / 2.0,
            "replace_live_at_cancel": False,
            "replace_traded_before_cancel": False,
        }
    )
    return values


def _impact(column: str | None, strength: float = 1.0) -> pd.DataFrame:
    values = {name: 0.0 for name in MARKET_IMPACT_STRENGTH_COLUMNS}
    if column is not None:
        values[column] = strength
    row = {
        "schema_version": MARKET_IMPACT_SCHEMA_VERSION,
        "date": DAY,
        "code": "000001",
        "channel_no": 1,
        "shock_seq": 20,
        "shock_ts": _ts(0.5),
        "shock_event_pos": 19,
        "shock_etype": "order",
        "trigger_order_ids": (99,),
        "response_side": "B",
        **values,
        "normal_trade_qty": 100.0,
        "visible_trade_depth": 100.0,
        "short_volatility": 1.0,
        "normal_volatility": 0.1,
    }
    return pd.DataFrame([row], columns=MARKET_IMPACT_COLUMNS)


def _artifacts(
    *,
    new_price: int,
    shock_column: str | None,
    replacement_ahead: float = 10.0,
    response_latency_baseline: pd.DataFrame | None = None,
) -> SharedArtifacts:
    lifecycle = pd.DataFrame(
        [_life(1, 1, price=100, cancel=True), _life(2, 31, price=new_price, cancel=False)]
    )
    prestate = pd.DataFrame(
        [
            {
                "event_leg": "order",
                "action_order_id": 1,
                "seq": 1,
                "ts": _ts(0.0),
                "best_bid_tick_pre": 99,
                "best_ask_tick_pre": 101,
                "qty_ahead_pre": 20.0,
            },
            {
                "event_leg": "cancel",
                "action_order_id": 1,
                "seq": 30,
                "ts": _ts(1.0),
                "best_bid_tick_pre": 99,
                "best_ask_tick_pre": 101,
                "qty_ahead_pre": 100.0,
            },
            {
                "event_leg": "order",
                "action_order_id": 2,
                "seq": 31,
                "ts": _ts(1.01),
                "best_bid_tick_pre": 99,
                "best_ask_tick_pre": 101,
                "qty_ahead_pre": replacement_ahead,
            },
        ]
    )
    order_prestate = prestate.loc[prestate["event_leg"].eq("order")].copy()
    order_prestate = order_prestate.set_index("action_order_id", drop=False)
    order_prestate.index.name = "order_id"
    return SharedArtifacts(
        code="000001",
        date=DAY,
        lifecycle=lifecycle,
        event_prestate=prestate,
        order_prestate=order_prestate,
        pair_candidates=pd.DataFrame(
            [_edge(new_price)],
            columns=PAIR_CANDIDATE_CANONICAL_COLUMNS,
        ),
        market_impacts=_impact(shock_column),
        historical_baselines=(
            {"response_latency": response_latency_baseline}
            if response_latency_baseline is not None
            else {}
        ),
    )


def _old_score(output: ScorerOutput) -> float:
    assert isinstance(output, ScorerOutput)
    return float(output.scores.loc[1])


def test_active_revision_cycle_requires_all_five_observable_rings() -> None:
    complete = _artifacts(
        new_price=101,
        shock_column="own_bbo_aggressive_strength",
        replacement_ahead=0.0,
    )
    full = _old_score(score_active_revision_cycle(complete, _params("active_revision_cycle")))

    no_response = _artifacts(
        new_price=101,
        shock_column=None,
        replacement_ahead=0.0,
    )
    absent = _old_score(
        score_active_revision_cycle(no_response, _params("active_revision_cycle"))
    )
    missing = SharedArtifacts(
        **{
            **complete.__dict__,
            "market_impacts": pd.DataFrame(),
        }
    )
    unavailable = _old_score(
        score_active_revision_cycle(missing, _params("active_revision_cycle"))
    )

    assert 0.0 < full <= 1.0
    assert absent == 0.0
    assert pd.isna(unavailable)


def _nonempty_placebo() -> PlaceboSufficientArtifact:
    anchor = {column: None for column in ANCHOR_COLUMNS}
    anchor.update(
        {
            "schema_version": PLACEBO_SUFFICIENT_SCHEMA_VERSION,
            "date": DAY,
            "code": "000001",
            "channel_no": 1,
            "cancel_order_id": 1,
            "cancel_seq": 30,
            "cancel_ts": _ts(1.0),
            "old_submit_seq": 1,
            "old_submit_ts": _ts(0.0),
            "side": "B",
            "state_key": "1|B|0|1|1|1|0",
            "observable_state": True,
        }
    )
    order = {column: None for column in ORDER_COLUMNS}
    order.update(
        {
            "schema_version": PLACEBO_SUFFICIENT_SCHEMA_VERSION,
            "date": DAY,
            "code": "000001",
            "channel_no": 1,
            "order_id": 2,
            "submit_seq": 31,
            "submit_ts": _ts(1.01),
            "terminal_ts": pd.NaT,
            "side": "B",
            "state_key": "1|B|0|1|1|1|0",
            "observable_state": True,
        }
    )
    anchors = pd.DataFrame([anchor], columns=ANCHOR_COLUMNS)
    orders = pd.DataFrame([order], columns=ORDER_COLUMNS)
    return PlaceboSufficientArtifact(
        anchors=anchors,
        orders=orders,
        fingerprint=sufficient_fingerprint(anchors, orders),
    )


def _two_sided_artifacts() -> SharedArtifacts:
    buy = _artifacts(
        new_price=101,
        shock_column="own_bbo_aggressive_strength",
        replacement_ahead=0.0,
    )
    buy.event_prestate.loc[
        buy.event_prestate["action_order_id"].eq(2), "best_bid_tick_pre"
    ] = 100
    buy_order_prestate = buy.event_prestate.loc[
        buy.event_prestate["event_leg"].eq("order")
    ].set_index("action_order_id", drop=False)
    buy_order_prestate.index.name = "order_id"
    buy = SharedArtifacts(
        **{
            **buy.__dict__,
            "order_prestate": buy_order_prestate,
        }
    )
    sell_life = pd.DataFrame(
        [_life(3, 2, price=101, cancel=True), _life(4, 32, price=100, cancel=False)]
    )
    sell_life["side"] = "S"
    sell_life.loc[sell_life["order_id"].eq(3), "submit_price_tick"] = 101
    sell_life.loc[sell_life["order_id"].eq(4), "submit_price_tick"] = 100
    sell_life.loc[sell_life["order_id"].eq(3), ["first_cancel_seq", "last_cancel_seq", "terminal_seq"]] = 31
    sell_life.loc[sell_life["order_id"].eq(3), ["first_cancel_ts", "last_cancel_ts", "terminal_ts"]] = _ts(1.0)
    cancel_events = list(sell_life.loc[sell_life["order_id"].eq(3), "cancel_events"].iloc[0])
    cancel_events[0] = {**cancel_events[0], "seq": 31}
    sell_life.at[sell_life.index[sell_life["order_id"].eq(3)][0], "cancel_events"] = cancel_events
    sell_edge = _edge(100)
    sell_edge.update(
        {
            "cancel_order_id": 3,
            "cancel_seq": 31,
            "replacement_order_id": 4,
            "replacement_submit_seq": 32,
            "side": "S",
            "old_price_tick": 101.0,
            "new_price_tick": 100.0,
            "price_change_ticks": -1.0,
            "directed_price_change_ticks": 1.0,
        }
    )
    sell_pre = pd.DataFrame(
        [
            {
                "event_leg": "order",
                "action_order_id": 3,
                "seq": 2,
                "ts": _ts(0.0),
                "best_bid_tick_pre": 99,
                "best_ask_tick_pre": 101,
                "qty_ahead_pre": 20.0,
            },
            {
                "event_leg": "cancel",
                "action_order_id": 3,
                "seq": 31,
                "ts": _ts(1.0),
                "best_bid_tick_pre": 99,
                "best_ask_tick_pre": 101,
                "qty_ahead_pre": 100.0,
            },
            {
                "event_leg": "order",
                "action_order_id": 4,
                "seq": 32,
                "ts": _ts(1.01),
                "best_bid_tick_pre": 99,
                "best_ask_tick_pre": 101,
                "qty_ahead_pre": 0.0,
            },
        ]
    )
    lifecycle = pd.concat([buy.lifecycle, sell_life], ignore_index=True)
    prestate = pd.concat([buy.event_prestate, sell_pre], ignore_index=True)
    order_prestate = prestate.loc[prestate["event_leg"].eq("order")].set_index(
        "action_order_id", drop=False
    )
    order_prestate.index.name = "order_id"
    impacts = pd.concat([buy.market_impacts, _impact("own_bbo_aggressive_strength")])
    impacts.iloc[1, impacts.columns.get_loc("shock_seq")] = 22
    impacts.iloc[1, impacts.columns.get_loc("shock_ts")] = _ts(0.6)
    impacts.iloc[1, impacts.columns.get_loc("response_side")] = "S"
    impacts.attrs["common_shock_controlled"] = True
    return SharedArtifacts(
        code=buy.code,
        date=buy.date,
        lifecycle=lifecycle,
        event_prestate=prestate,
        order_prestate=order_prestate,
        pair_candidates=pd.DataFrame(
            [buy.pair_candidates.iloc[0].to_dict(), sell_edge],
            columns=PAIR_CANDIDATE_CANONICAL_COLUMNS,
        ),
        market_impacts=impacts,
        placebo_sufficient=_nonempty_placebo(),
    )


def test_two_sided_experimental_scorer_rejects_weak_identification() -> None:
    artifacts = _two_sided_artifacts()
    params = _params("two_sided_quote_management")
    assert score_two_sided_quote_management(artifacts, params).scores.max() > 0.0

    single = SharedArtifacts(
        **{
            **artifacts.__dict__,
            "pair_candidates": artifacts.pair_candidates.iloc[:1].copy(),
        }
    )
    assert score_two_sided_quote_management(single, params).scores.max() == 0.0

    far_prestate = artifacts.event_prestate.copy()
    far_prestate.loc[far_prestate["action_order_id"].eq(4), "best_ask_tick_pre"] = 120
    far_order = far_prestate.loc[far_prestate["event_leg"].eq("order")].set_index(
        "action_order_id", drop=False
    )
    far_order.index.name = "order_id"
    far = SharedArtifacts(
        **{
            **artifacts.__dict__,
            "event_prestate": far_prestate,
            "order_prestate": far_order,
        }
    )
    assert score_two_sided_quote_management(far, params).scores.max() == 0.0

    common_impacts = artifacts.market_impacts.copy()
    common_impacts.loc[:, "shock_seq"] = 20
    common_impacts.attrs["common_shock_controlled"] = True
    common = SharedArtifacts(**{**artifacts.__dict__, "market_impacts": common_impacts})
    assert score_two_sided_quote_management(common, params).scores.isna().all()

    uncontrolled_impacts = artifacts.market_impacts.copy()
    uncontrolled_impacts.attrs.clear()
    uncontrolled = SharedArtifacts(
        **{**artifacts.__dict__, "market_impacts": uncontrolled_impacts}
    )
    assert score_two_sided_quote_management(uncontrolled, params).scores.isna().all()


@pytest.mark.parametrize(
    ("scorer", "logic", "shock_column", "consistent_price", "contradictory_price"),
    [
        (
            score_best_quote_response,
            "best_quote_response_own_bbo",
            "own_bbo_aggressive_strength",
            102,
            98,
        ),
        (
            score_best_quote_response,
            "best_quote_response_opposite_bbo",
            "opponent_bbo_away_strength",
            102,
            98,
        ),
        (
            score_depletion_or_large_trade_response,
            "depletion_or_large_trade_response",
            "aggressive_trade_pressure_strength",
            102,
            98,
        ),
        (
            score_spread_regime_response,
            "spread_narrowing_response",
            "spread_narrowing_strength",
            102,
            98,
        ),
        (
            score_spread_regime_response,
            "spread_widening_response",
            "spread_widening_strength",
            98,
            102,
        ),
        (
            score_imbalance_flip_response,
            "imbalance_flip_response",
            "aggressive_imbalance_flip_strength",
            102,
            98,
        ),
        (
            score_volatility_jump_response,
            "volatility_jump_response",
            "volatility_jump_strength",
            98,
            102,
        ),
    ],
)
def test_response_triplet_consistent_shock_high_no_shock_and_contradiction_low(
    scorer, logic, shock_column, consistent_price, contradictory_price
):
    params = _params(logic)
    consistent = _old_score(
        scorer(
            _artifacts(new_price=consistent_price, shock_column=shock_column), params
        )
    )
    no_shock = _old_score(
        scorer(_artifacts(new_price=consistent_price, shock_column=None), params)
    )
    contradictory = _old_score(
        scorer(
            _artifacts(new_price=contradictory_price, shock_column=shock_column), params
        )
    )

    assert consistent > 0.3
    assert no_shock == pytest.approx(0.0)
    assert contradictory == pytest.approx(0.0)


def test_queue_dilution_formal_artifact_triplet():
    params = _params("queue_dilution_response_formal")
    consistent = _old_score(
        score_queue_dilution_response(
            _artifacts(
                new_price=101,
                shock_column="queue_dilution_strength",
                replacement_ahead=10.0,
            ),
            params,
        )
    )
    no_shock = _old_score(
        score_queue_dilution_response(
            _artifacts(new_price=101, shock_column=None, replacement_ahead=10.0),
            params,
        )
    )
    contradictory = _old_score(
        score_queue_dilution_response(
            _artifacts(
                new_price=101,
                shock_column="queue_dilution_strength",
                replacement_ahead=120.0,
            ),
            params,
        )
    )

    assert consistent > 0.3
    assert no_shock == pytest.approx(0.0)
    assert contradictory == pytest.approx(0.0)


def test_spread_narrowing_and_widening_have_opposite_action_semantics():
    aggressive_narrow = _old_score(
        score_spread_regime_response(
            _artifacts(new_price=102, shock_column="spread_narrowing_strength"),
            _params("spread_narrowing_response"),
        )
    )
    aggressive_wide = _old_score(
        score_spread_regime_response(
            _artifacts(new_price=102, shock_column="spread_widening_strength"),
            _params("spread_widening_response"),
        )
    )
    retreat_narrow = _old_score(
        score_spread_regime_response(
            _artifacts(new_price=98, shock_column="spread_narrowing_strength"),
            _params("spread_narrowing_response"),
        )
    )
    retreat_wide = _old_score(
        score_spread_regime_response(
            _artifacts(new_price=98, shock_column="spread_widening_strength"),
            _params("spread_widening_response"),
        )
    )

    assert aggressive_narrow > aggressive_wide
    assert retreat_wide > retreat_narrow


def _response_latency_baseline(*, response_kind: str) -> pd.DataFrame:
    counts = [0] * (len(RESPONSE_LATENCY_HISTOGRAM_EDGES_SECONDS) - 1)
    counts[-1] = 100
    return pd.DataFrame(
        [
            {
                "calibration": "calib_placebo",
                "order_id": 1,
                "response_seq": 30,
                "response_kind": response_kind,
                "response_direction": "aggressive",
                "consistency_bucket": bucket,
                "response_latency_hist_counts_json": json.dumps(counts),
            }
            for bucket in range(5)
        ]
    )


def test_unexpected_response_requires_exact_conditional_latency_baseline():
    params = _params("unexpected_response", calibration="calib_placebo")
    artifacts = _artifacts(
        new_price=102,
        shock_column="own_bbo_aggressive_strength",
    )
    with pytest.raises(HistoricalBaselineBlocked, match="response_latency"):
        score_unexpected_response(artifacts, params)

    wrong_condition = _artifacts(
        new_price=102,
        shock_column="own_bbo_aggressive_strength",
        response_latency_baseline=_response_latency_baseline(
            response_kind="spread_narrowing"
        ),
    )
    with pytest.raises(HistoricalBaselineBlocked, match="conditional_response"):
        score_unexpected_response(wrong_condition, params)


def test_unexpected_response_rewards_fast_consistent_shock_response():
    artifacts = _artifacts(
        new_price=102,
        shock_column="own_bbo_aggressive_strength",
        response_latency_baseline=_response_latency_baseline(
            response_kind="own_bbo_aggressive"
        ),
    )
    score = _old_score(
        score_unexpected_response(
            artifacts,
            _params("unexpected_response", calibration="calib_placebo"),
        )
    )

    assert score > 0.5


def _chain_life(
    order_id: int,
    submit_seq: int,
    submit_seconds: float,
    price: int,
    *,
    cancel_seq: int | None,
    cancel_seconds: float | None,
) -> dict[str, object]:
    cancel = (
        {
            "seq": cancel_seq,
            "ts": _ts(float(cancel_seconds)),
            "qty": 100,
            "remaining_before": 100,
            "remaining_after": 0,
        }
        if cancel_seq is not None and cancel_seconds is not None
        else None
    )
    return {
        "date": DAY,
        "code": "000001",
        "channel_no": 1,
        "order_id": order_id,
        "submit_seq": submit_seq,
        "submit_ts": _ts(submit_seconds),
        "side": "B",
        "ord_type": "L",
        "submit_price_tick": price,
        "submit_qty": 100,
        "traded_qty": 0,
        "cancelled_qty": 100 if cancel else 0,
        "cancel_events": [cancel] if cancel else [],
        "trade_events": [],
        "first_cancel_ts": cancel["ts"] if cancel else pd.NaT,
        "first_cancel_seq": cancel["seq"] if cancel else pd.NA,
        "last_cancel_ts": cancel["ts"] if cancel else pd.NaT,
        "last_cancel_seq": cancel["seq"] if cancel else pd.NA,
        "first_trade_ts": pd.NaT,
        "first_trade_seq": pd.NA,
        "last_trade_ts": pd.NaT,
        "last_trade_seq": pd.NA,
        "fill_ratio": 0.0,
        "cancel_ratio": 1.0 if cancel else 0.0,
        "terminal_ts": cancel["ts"] if cancel else _ts(submit_seconds),
        "terminal_seq": cancel["seq"] if cancel else submit_seq,
    }


def _chain_edge(
    old: int,
    cancel_seq: int,
    cancel_seconds: float,
    replacement: int,
    replacement_seq: int,
    replacement_seconds: float,
    old_price: int,
    new_price: int,
) -> dict[str, object]:
    values = _edge(new_price)
    change = new_price - old_price
    values.update(
        {
            "cancel_order_id": old,
            "cancel_seq": cancel_seq,
            "cancel_ts": _ts(cancel_seconds),
            "replacement_order_id": replacement,
            "replacement_submit_seq": replacement_seq,
            "replacement_submit_ts": _ts(replacement_seconds),
            "delta_t_seconds": replacement_seconds - cancel_seconds,
            "delta_event_count": replacement_seq - cancel_seq - 1,
            "abs_delta_t_seconds": abs(replacement_seconds - cancel_seconds),
            "abs_delta_event_count": abs(replacement_seq - cancel_seq - 1),
            "old_price_tick": float(old_price),
            "new_price_tick": float(new_price),
            "price_change_ticks": float(change),
            "directed_price_change_ticks": float(change),
            "abs_price_diff_ticks": float(abs(change)),
            "price_distance_spread_units": float(abs(change)) / 2.0,
        }
    )
    return values


def _chain_artifacts(
    submit_seconds: tuple[float, float, float], *, shocks: bool
) -> SharedArtifacts:
    submit_seqs = (1, 31, 81)
    cancel_seqs = (30, 80)
    cancel_seconds = (submit_seconds[1] - 0.01, submit_seconds[2] - 0.01)
    lifecycle = pd.DataFrame(
        [
            _chain_life(
                1,
                submit_seqs[0],
                submit_seconds[0],
                100,
                cancel_seq=cancel_seqs[0],
                cancel_seconds=cancel_seconds[0],
            ),
            _chain_life(
                2,
                submit_seqs[1],
                submit_seconds[1],
                102,
                cancel_seq=cancel_seqs[1],
                cancel_seconds=cancel_seconds[1],
            ),
            _chain_life(
                3,
                submit_seqs[2],
                submit_seconds[2],
                104,
                cancel_seq=None,
                cancel_seconds=None,
            ),
        ]
    )
    prestate_rows: list[dict[str, object]] = []
    for order_id, seq, seconds, ahead in zip(
        (1, 2, 3), submit_seqs, submit_seconds, (20.0, 10.0, 5.0)
    ):
        prestate_rows.append(
            {
                "event_leg": "order",
                "action_order_id": order_id,
                "seq": seq,
                "ts": _ts(seconds),
                "best_bid_tick_pre": 99 + order_id,
                "best_ask_tick_pre": 102 + order_id,
                "qty_ahead_pre": ahead,
            }
        )
    for order_id, seq, seconds in zip((1, 2), cancel_seqs, cancel_seconds):
        prestate_rows.append(
            {
                "event_leg": "cancel",
                "action_order_id": order_id,
                "seq": seq,
                "ts": _ts(seconds),
                "best_bid_tick_pre": 100 + order_id,
                "best_ask_tick_pre": 103 + order_id,
                "qty_ahead_pre": 100.0,
            }
        )
    prestate = pd.DataFrame(prestate_rows)
    order_prestate = prestate.loc[prestate["event_leg"].eq("order")].copy()
    order_prestate = order_prestate.set_index("action_order_id", drop=False)
    order_prestate.index.name = "order_id"
    edges = [
        _chain_edge(1, 30, cancel_seconds[0], 2, 31, submit_seconds[1], 100, 102),
        _chain_edge(2, 80, cancel_seconds[1], 3, 81, submit_seconds[2], 102, 104),
    ]
    impact_frames = []
    for seq, seconds in ((20, cancel_seconds[0] - 0.25), (70, cancel_seconds[1] - 0.25)):
        frame = _impact("own_bbo_aggressive_strength" if shocks else None)
        frame.loc[:, "shock_seq"] = seq
        frame.loc[:, "shock_ts"] = _ts(seconds)
        impact_frames.append(frame)
    return SharedArtifacts(
        code="000001",
        date=DAY,
        lifecycle=lifecycle,
        event_prestate=prestate,
        order_prestate=order_prestate,
        pair_candidates=pd.DataFrame(
            edges,
            columns=PAIR_CANDIDATE_CANONICAL_COLUMNS,
        ),
        market_impacts=pd.concat(impact_frames, ignore_index=True),
    )


def test_state_adaptive_and_reactive_nonperiodic_runs_reuse_chain_impact_evidence():
    params = _params("state_adaptive_run")
    irregular = _chain_artifacts((0.0, 1.0, 5.0), shocks=True)
    no_shock = _chain_artifacts((0.0, 1.0, 5.0), shocks=False)
    periodic = _chain_artifacts((0.0, 2.0, 4.0), shocks=True)

    adaptive = _old_score(score_state_adaptive_run(irregular, params))
    adaptive_without_shock = _old_score(score_state_adaptive_run(no_shock, params))
    reactive_irregular = _old_score(
        score_reactive_nonperiodic_run(
            irregular, _params("reactive_nonperiodic_run")
        )
    )
    reactive_periodic = _old_score(
        score_reactive_nonperiodic_run(periodic, _params("reactive_nonperiodic_run"))
    )

    assert adaptive > 0.0
    assert adaptive_without_shock == pytest.approx(0.0)
    assert reactive_irregular > reactive_periodic


def test_f38_f41_f51_share_response_primitives_not_scorer_outputs():
    artifacts = _chain_artifacts((0.0, 1.0, 5.0), shocks=True)
    workspace = ScoringWorkspace()

    with workspace.activate():
        score_state_adaptive_run(
            artifacts,
            _params("state_adaptive_run"),
        )
        score_reactive_nonperiodic_run(
            artifacts,
            _params("reactive_nonperiodic_run"),
        )
        score_active_revision_cycle(
            artifacts,
            _params("active_revision_cycle"),
        )

    counts = workspace.cache_counts
    assert counts["response_primitive_cache_miss"] > 0
    assert counts["response_primitive_cache_hit"] >= (
        counts["response_primitive_cache_miss"]
    )
    assert counts["scorer_output_cache_hit"] == 0
    assert counts["scorer_output_cache_miss"] == 0
    assert workspace.phase_seconds["response_query"] >= 0.0
