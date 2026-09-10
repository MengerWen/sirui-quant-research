from __future__ import annotations

from dataclasses import replace
import math
from types import MappingProxyType

import numpy as np
import pandas as pd
import pytest

import algobench.formal_scorers as formal_scorers
from algobench.formal_candidate_gates import CandidateGateConfig
from algobench.formal_engine import ScoreParameters, ScorerOutput, SharedArtifacts
from algobench.formal_pairing import (
    PAIR_CANDIDATE_CANONICAL_COLUMNS,
    PAIR_CANDIDATE_COLUMNS,
    PAIR_CANDIDATE_FIXED_POLICY_COLUMNS,
    PAIR_CANDIDATE_GATE_COLUMNS,
    PAIR_CANDIDATE_SCHEMA_VERSION,
    read_pair_candidate_store,
    write_pair_candidates,
)
from algobench.formal_price_units import (
    PRICE_UNIT_SEMANTICS,
    QUOTE_METADATA_SCHEMA_VERSION,
    resolve_quote_tick_metadata,
)
from algobench.formal_response_engine import (
    ScoredPairArrays,
    build_pair_stock_context,
)
from algobench.formal_scorers import (
    score_aggressive_repost,
    score_cancel_repost_burst,
    score_cancel_to_marketable,
    score_ctrl_random_cancel,
    score_fill_then_reallocate,
    score_merge_reallocation,
    score_price_saving_repost,
    score_queue_dilution_response,
    score_queue_improving_repost,
    score_residual_size_repost,
    score_same_level_refresh,
    score_soft_repost,
    score_split_reallocation,
    score_urgent_repost,
)


DAY = "2024-01-02"
GATE_CONFIG = CandidateGateConfig(
    quantity_gate_fraction=1.0,
    limit_price_gate_ticks=10,
)
TEST_PAIR_COLUMNS = tuple(
    dict.fromkeys(
        (
            *PAIR_CANDIDATE_COLUMNS,
            *PAIR_CANDIDATE_GATE_COLUMNS,
            *PAIR_CANDIDATE_FIXED_POLICY_COLUMNS,
        )
    )
)
QUOTE_METADATA = resolve_quote_tick_metadata(date=DAY, code="000001")
PAIR_ARTIFACT_METADATA = {
    "pair_candidate_window_seconds": GATE_CONFIG.pair_horizon_seconds,
    "pair_candidate_window_events": GATE_CONFIG.event_horizon,
    "quantity_gate_fraction": GATE_CONFIG.quantity_gate_fraction,
    "limit_price_gate_ticks": GATE_CONFIG.limit_price_gate_ticks,
    "response_lookback_seconds": GATE_CONFIG.response_lookback_seconds,
    "factor_window_id": "open3m_v1",
    "factor_window_spec_hash": "f" * 64,
    "candidate_gate_config_hash": GATE_CONFIG.config_hash,
    "price_unit_semantics": PRICE_UNIT_SEMANTICS,
    "quote_metadata_schema_version": QUOTE_METADATA_SCHEMA_VERSION,
    "quote_metadata_hash": QUOTE_METADATA.metadata_hash,
    "quote_rule_sha256": QUOTE_METADATA.source_sha256,
    "raw_units_per_tick": QUOTE_METADATA.raw_units_per_tick,
    "pair_candidate_fingerprint_version": "pair_candidate_fingerprint_v5",
    "quantity_reference": "best_of_cancelled_or_residual",
    "ordinary_price_hard_gate": True,
    "price_distance_threshold": 10.0,
    "price_distance_threshold_unit": "quote_ticks",
    "candidate_policy_schema_version": "diagnostic_candidate_gate_v2",
    "candidate_policy_hash": GATE_CONFIG.config_hash,
    "price_semantics_version": "diagnostic_limit_tick_gate_v2",
}
BASE_PARAMS = ScoreParameters(
    theta_wall_seconds=1.0,
    theta_events=1.0,
    theta_qty=1.0,
    theta_price=1.0,
    theta_bbo_ticks=1.0,
    theta_marketability_ticks=1.0,
    c_price=1.0,
    c_depth_consumption=1.0,
    c_quantity_reduction=1.0,
    c_level_span=1.0,
    theta_chain_length=1.0,
    same_level_theta_ticks=1.0,
    w_t=1.0,
    w_q=1.0,
    w_p=1.0,
    group_max_orders=6,
    sequence="seq_both",
    matching="match_local_best",
)


def _ts(value: str) -> pd.Timestamp:
    return pd.Timestamp(f"{DAY} {value}")


def _cancel(seq: int, qty: int, *, before: int | None = None) -> dict[str, object]:
    remaining_before = qty if before is None else before
    return {
        "seq": seq,
        "ts": _ts("09:30:10.000"),
        "qty": qty,
        "remaining_before": remaining_before,
        "remaining_after": remaining_before - qty,
    }


def _life(
    order_id: int,
    seq: int,
    *,
    side: str = "B",
    qty: int = 100,
    price: int = 100,
    cancels: list[dict[str, object]] | None = None,
    trades: list[dict[str, object]] | None = None,
    fill_ratio: float = 0.0,
) -> dict[str, object]:
    cancels = cancels or []
    trades = trades or []
    return {
        "order_id": order_id,
        "submit_seq": seq,
        "submit_ts": _ts("09:30:10.000") if seq >= 100 else _ts("09:30:00.000"),
        "side": side,
        "ord_type": "L",
        "submit_price_tick": price * 100,
        "submit_qty": qty,
        "cancel_events": cancels,
        "trade_events": trades,
        "last_cancel_ts": cancels[-1]["ts"] if cancels else pd.NaT,
        "last_cancel_seq": cancels[-1]["seq"] if cancels else pd.NA,
        "first_cancel_ts": cancels[0]["ts"] if cancels else pd.NaT,
        "first_cancel_seq": cancels[0]["seq"] if cancels else pd.NA,
        "last_trade_ts": trades[-1]["ts"] if trades else pd.NaT,
        "last_trade_seq": trades[-1]["seq"] if trades else pd.NA,
        "first_trade_ts": trades[0]["ts"] if trades else pd.NaT,
        "first_trade_seq": trades[0]["seq"] if trades else pd.NA,
        "fill_ratio": fill_ratio,
        "cancel_ratio": sum(float(event["qty"]) for event in cancels) / qty,
    }


def _edge(
    cancel_order_id: int,
    cancel_seq: int,
    replacement_order_id: int,
    replacement_seq: int,
    *,
    side: str = "B",
    sequence_mode: str = "cancel_first",
    cancel_qty: float = 100.0,
    remaining_before: float | None = None,
    replacement_qty: float = 100.0,
    old_price: float = 100.0,
    new_price: float = 100.0,
    delta_t: float = 0.0,
    delta_events: float = 0.0,
) -> dict[str, object]:
    remaining = cancel_qty if remaining_before is None else remaining_before
    price_change = new_price - old_price
    directed = price_change if side == "B" else -price_change
    qty_cancelled = abs(
        math.log((replacement_qty + 1e-12) / (cancel_qty + 1e-12))
    )
    qty_residual = abs(
        math.log((replacement_qty + 1e-12) / (remaining + 1e-12))
    )
    qty_reference = "cancelled" if qty_cancelled <= qty_residual else "residual"
    qty_reference_value = cancel_qty if qty_reference == "cancelled" else remaining
    values = {column: None for column in TEST_PAIR_COLUMNS}
    values.update(
        {
            "schema_version": PAIR_CANDIDATE_SCHEMA_VERSION,
            "date": DAY,
            "code": "000001",
            "channel_no": 2014,
            "cancel_order_id": cancel_order_id,
            "cancel_seq": cancel_seq,
            "cancel_ts": _ts("09:30:10.000"),
            "replacement_order_id": replacement_order_id,
            "replacement_submit_seq": replacement_seq,
            "replacement_submit_ts": _ts("09:30:10.000"),
            "side": side,
            "sequence_mode": sequence_mode,
            "cancel_segment_id": "A",
            "replacement_segment_id": "A",
            "delta_t_seconds": delta_t,
            "delta_event_count": delta_events,
            "abs_delta_t_seconds": abs(delta_t),
            "abs_delta_event_count": abs(delta_events),
            "cancel_event_qty": cancel_qty,
            "cancel_remaining_before": remaining,
            "cancel_remaining_after": remaining - cancel_qty,
            "replacement_submit_qty": replacement_qty,
            "abs_log_qty_ratio_cancelled": abs(
                math.log((replacement_qty + 1e-12) / (cancel_qty + 1e-12))
            ),
            "abs_log_qty_ratio_residual": abs(
                math.log((replacement_qty + 1e-12) / (remaining + 1e-12))
            ),
            "cancel_ord_type": "L",
            "replacement_ord_type": "L",
            "replacement_best_opponent_tick_pre": new_price + 1.0,
            "replacement_effective_price_tick_pre": new_price,
            "qty_gate_distance_fraction": (
                max(replacement_qty, qty_reference_value)
                / min(replacement_qty, qty_reference_value)
                - 1.0
            ),
            "qty_log_distance_best": min(qty_cancelled, qty_residual),
            "qty_reference_selected": qty_reference,
            "price_gate_lane": "limit_tick",
            "price_gate_distance_ticks": abs(price_change),
            "replacement_marketability": 0.0,
            "candidate_gate_config_hash": GATE_CONFIG.config_hash,
            "candidate_policy_schema_version": (
                "diagnostic_candidate_gate_v2"
            ),
            "candidate_policy_hash": GATE_CONFIG.config_hash,
            "quantity_gate_fraction": 1.0,
            "quantity_distance_fraction": (
                max(replacement_qty, qty_reference_value)
                / min(replacement_qty, qty_reference_value)
                - 1.0
            ),
            "quantity_selected_source": qty_reference,
            "ordinary_price_distance_ticks": abs(price_change),
            "bbo_distance_ticks": 1.0,
            "special_marketability_tick_gap": np.nan,
            "price_hard_gate_applied": True,
            "quote_tick_rule_hash": QUOTE_METADATA.source_sha256,
            "candidate_accepted_before_overlap": True,
            "overlap_accepted": True,
            "old_price_tick": old_price,
            "new_price_tick": new_price,
            "price_change_ticks": price_change,
            "directed_price_change_ticks": directed,
            "abs_price_diff_ticks": abs(price_change),
            "cancel_spread_ticks_pre": 1.0,
            "price_distance_spread_units": abs(price_change),
            "replace_live_at_cancel": sequence_mode == "replace_first",
            "replace_traded_before_cancel": False,
        }
    )
    return values


def _artifacts(
    lifecycle_rows: list[dict[str, object]],
    edges: list[dict[str, object]],
    *,
    event_prestate_rows: list[dict[str, object]] | None = None,
) -> SharedArtifacts:
    lifecycle = pd.DataFrame(lifecycle_rows)
    if event_prestate_rows is None:
        event_prestate = pd.DataFrame(
            [
                {
                    "action_order_id": row["order_id"],
                    "event_leg": "order",
                    "best_bid_tick_pre": 9900,
                    "best_ask_tick_pre": 10000,
                }
                for row in lifecycle_rows
            ]
        )
    else:
        event_prestate = pd.DataFrame(event_prestate_rows)
    order_prestate = event_prestate.loc[event_prestate["event_leg"].eq("order")].copy()
    order_prestate = order_prestate.set_index("action_order_id", drop=False)
    order_prestate.index.name = "order_id"
    return SharedArtifacts(
        code="000001",
        date=DAY,
        lifecycle=lifecycle,
        event_prestate=event_prestate,
        order_prestate=order_prestate,
        pair_candidates=pd.DataFrame(edges, columns=TEST_PAIR_COLUMNS),
    )


def _scores(output: ScorerOutput) -> pd.Series:
    assert isinstance(output, ScorerOutput)
    return output.scores.sort_index()


def test_soft_repost_sequence_versions_and_urgent_repost():
    cancel = _cancel(100, 100)
    artifacts = _artifacts(
        [_life(1, 10, cancels=[cancel]), _life(2, 101), _life(3, 90)],
        [
            _edge(1, 100, 2, 101, sequence_mode="cancel_first"),
            _edge(1, 100, 3, 90, sequence_mode="replace_first"),
        ],
    )
    cancel_first = _scores(
        score_soft_repost(artifacts, replace(BASE_PARAMS, sequence="seq_cancel_first"))
    )
    replace_first = _scores(
        score_soft_repost(artifacts, replace(BASE_PARAMS, sequence="seq_replace_first"))
    )

    assert cancel_first.to_dict() == pytest.approx({1: 1.0, 2: 1.0, 3: 0.0})
    assert replace_first.to_dict() == pytest.approx({1: 1.0, 2: 0.0, 3: 1.0})
    urgent = _scores(score_urgent_repost(artifacts, BASE_PARAMS)).max()
    assert 0.0 < urgent < 1.0


def test_soft_repost_store_batches_equal_legacy_frame(tmp_path):
    cancel = _cancel(100, 100)
    artifacts = _artifacts(
        [_life(1, 10, cancels=[cancel]), _life(2, 101), _life(3, 101)],
        [
            _edge(1, 100, 2, 101, delta_t=0.2),
            _edge(1, 100, 3, 101, delta_t=0.1),
        ],
    )
    artifacts.pair_candidates.loc[:, "replacement_submit_ts"] = [
        _ts("09:30:10.200"),
        _ts("09:30:10.100"),
    ]
    path = tmp_path / "pairs.parquet"
    write_pair_candidates(
        artifacts.pair_candidates[
            list(PAIR_CANDIDATE_CANONICAL_COLUMNS)
        ],
        path,
        artifact_metadata=PAIR_ARTIFACT_METADATA,
    )
    store = read_pair_candidate_store(path)
    store.batch_size = 1

    expected = score_soft_repost(artifacts, BASE_PARAMS)
    actual = score_soft_repost(
        replace(artifacts, pair_candidates=store),
        BASE_PARAMS,
    )

    pd.testing.assert_series_equal(_scores(actual), _scores(expected))
    pd.testing.assert_series_equal(
        actual.horizon_anchors.sort_index(),
        expected.horizon_anchors.sort_index(),
    )


def test_matched_pair_output_vector_reduction_preserves_max_score_and_latest_tie():
    artifacts = _artifacts(
        [
            _life(1, 10, cancels=[_cancel(100, 100)]),
            _life(2, 101),
            _life(3, 102),
        ],
        [],
    )
    matched = pd.DataFrame(
        [
            {
                "cancel_order_id": 1,
                "replacement_order_id": 2,
                "edge_score": 0.4,
                "cancel_ts": _ts("09:30:10.100"),
            },
            {
                "cancel_order_id": 1,
                "replacement_order_id": 3,
                "edge_score": 0.8,
                "cancel_ts": _ts("09:30:10.200"),
            },
            {
                "cancel_order_id": 1,
                "replacement_order_id": 2,
                "edge_score": 0.8,
                "cancel_ts": _ts("09:30:10.300"),
            },
        ]
    )
    matched.attrs["formal_matching_mode"] = BASE_PARAMS.matching

    output = formal_scorers._matched_pair_output(
        artifacts,
        "test_pair",
        matched,
        BASE_PARAMS,
    )

    assert output.scores.to_dict() == {1: 0.8, 2: 0.8, 3: 0.8}
    assert output.horizon_anchors.to_dict() == {
        1: _ts("09:30:10.300"),
        2: _ts("09:30:10.300"),
        3: _ts("09:30:10.200"),
    }


def test_residual_size_uses_remaining_before_cancel_not_cancel_event_qty():
    cancel = _cancel(100, 40, before=100)
    artifacts = _artifacts(
        [_life(1, 10, qty=100, cancels=[cancel]), _life(2, 101, qty=100)],
        [_edge(1, 100, 2, 101, cancel_qty=40, remaining_before=100, replacement_qty=100)],
    )

    scores = _scores(score_residual_size_repost(artifacts, BASE_PARAMS))
    assert scores.to_dict() == pytest.approx({1: 1.0, 2: 1.0})


@pytest.mark.parametrize(
    ("side", "saving_price", "aggressive_price"),
    [("B", 99.0, 101.0), ("S", 101.0, 99.0)],
)
def test_same_level_and_price_direction_scores_do_not_double_count_price(
    side, saving_price, aggressive_price
):
    cancel = _cancel(100, 100)
    lifecycle = [
        _life(1, 10, side=side, cancels=[cancel]),
        _life(2, 101, side=side, price=int(saving_price)),
        _life(3, 102, side=side, price=int(aggressive_price)),
    ]
    artifacts = _artifacts(
        lifecycle,
        [
            _edge(1, 100, 2, 101, side=side, new_price=saving_price),
            _edge(1, 100, 3, 102, side=side, new_price=aggressive_price),
        ],
    )

    same_level = _scores(score_same_level_refresh(artifacts, BASE_PARAMS))
    saving = _scores(score_price_saving_repost(artifacts, BASE_PARAMS))
    aggressive = _scores(score_aggressive_repost(artifacts, BASE_PARAMS))

    assert same_level.loc[1] == pytest.approx(math.exp(-1.0))
    assert saving.loc[2] == pytest.approx(1.0 - math.exp(-1.0))
    assert saving.loc[3] == 0.0
    assert aggressive.loc[3] == pytest.approx(1.0 - math.exp(-1.0))
    assert aggressive.loc[2] == 0.0


def test_split_and_merge_use_group_total_quantity_conservation():
    split_lifecycle = [
        _life(1, 10, cancels=[_cancel(100, 100)]),
        _life(2, 101, qty=40),
        _life(3, 102, qty=60),
    ]
    exact_split = _artifacts(
        split_lifecycle,
        [
            _edge(1, 100, 2, 101, replacement_qty=40),
            _edge(1, 100, 3, 102, replacement_qty=60),
        ],
    )
    weak_split = _artifacts(
        [split_lifecycle[0], split_lifecycle[1], _life(3, 102, qty=20)],
        [
            _edge(1, 100, 2, 101, replacement_qty=40),
            _edge(1, 100, 3, 102, replacement_qty=20),
        ],
    )
    assert _scores(score_split_reallocation(exact_split, BASE_PARAMS)).loc[1] == pytest.approx(1.0)
    assert _scores(score_split_reallocation(weak_split, BASE_PARAMS)).loc[1] < 1.0

    merge_lifecycle = [
        _life(1, 10, qty=40, cancels=[_cancel(100, 40)]),
        _life(2, 20, qty=60, cancels=[_cancel(110, 60)]),
        _life(3, 111, qty=100),
    ]
    exact_merge = _artifacts(
        merge_lifecycle,
        [
            _edge(1, 100, 3, 111, cancel_qty=40, replacement_qty=100),
            _edge(2, 110, 3, 111, cancel_qty=60, replacement_qty=100),
        ],
    )
    assert _scores(score_merge_reallocation(exact_merge, BASE_PARAMS)).loc[3] == pytest.approx(1.0)


def test_grouped_pair_evidence_is_exact_across_store_batches(tmp_path):
    artifacts = _artifacts(
        [
            _life(1, 10, qty=40, cancels=[_cancel(100, 40)]),
            _life(2, 20, qty=60, cancels=[_cancel(110, 60)]),
            _life(3, 101, qty=50),
            _life(4, 111, qty=50),
        ],
        [
            _edge(
                1, 100, 3, 101, cancel_qty=40, replacement_qty=50, delta_events=0
            ),
            _edge(
                1, 100, 4, 111, cancel_qty=40, replacement_qty=50, delta_events=10
            ),
            _edge(
                2, 110, 3, 101, cancel_qty=60, replacement_qty=50, delta_events=-8
            ),
            _edge(
                2, 110, 4, 111, cancel_qty=60, replacement_qty=50, delta_events=0
            ),
        ],
    )
    path = tmp_path / "grouped-pairs.parquet"
    write_pair_candidates(
        artifacts.pair_candidates[
            list(PAIR_CANDIDATE_CANONICAL_COLUMNS)
        ],
        path,
        artifact_metadata=PAIR_ARTIFACT_METADATA,
    )
    store = read_pair_candidate_store(path)
    store.batch_size = 1
    streamed = replace(artifacts, pair_candidates=store)
    grouped_params = replace(BASE_PARAMS, theta_events=100.0)

    cases = (
        (
            lambda value: formal_scorers._best_split_groups(
                value, grouped_params, minimum_size=2
            ),
            "split",
        ),
        (
            lambda value: formal_scorers._best_merge_groups(value, grouped_params),
            "merge",
        ),
        (
            lambda value: formal_scorers._burst_evidence(value, grouped_params),
            "burst",
        ),
    )
    for scorer, label in cases:
        expected = scorer(artifacts)
        actual = scorer(streamed)
        assert len(actual) == len(expected), label
        for actual_row, expected_row in zip(actual, expected, strict=True):
            assert actual_row[0] == expected_row[0]
            assert actual_row[1] == pytest.approx(expected_row[1]), label
            assert actual_row[2] == expected_row[2]
            assert actual_row[3] == expected_row[3]


def test_cancel_to_marketable_fill_then_reallocate_and_burst_known_answers():
    trade = {"seq": 102, "ts": _ts("09:30:10.000"), "qty": 100, "price_tick": 100}
    cancel = _cancel(100, 50, before=50)
    old = _life(
        1,
        10,
        qty=100,
        cancels=[cancel],
        trades=[{"seq": 99, "ts": _ts("09:30:10.000"), "qty": 50, "price_tick": 100}],
        fill_ratio=0.5,
    )
    replacement = _life(2, 101, trades=[trade], fill_ratio=1.0)
    artifacts = _artifacts(
        [old, replacement],
        [_edge(1, 100, 2, 101, cancel_qty=50, replacement_qty=50)],
    )
    assert _scores(
        score_cancel_to_marketable(
            artifacts, replace(BASE_PARAMS, sequence="seq_cancel_first")
        )
    ).loc[1] == pytest.approx(1.0)
    assert _scores(score_fill_then_reallocate(artifacts, BASE_PARAMS)).loc[1] == pytest.approx(
        0.5 ** (1.0 / 3.0)
    )

    burst = _artifacts(
        [
            _life(1, 10, qty=40, cancels=[_cancel(100, 40)]),
            _life(2, 20, qty=60, cancels=[_cancel(110, 60)]),
            _life(3, 101, qty=50),
            _life(4, 111, qty=50),
        ],
        [
            _edge(1, 100, 3, 101, cancel_qty=40, replacement_qty=50),
            _edge(1, 100, 4, 111, cancel_qty=40, replacement_qty=50),
            _edge(2, 110, 3, 101, cancel_qty=60, replacement_qty=50),
            _edge(2, 110, 4, 111, cancel_qty=60, replacement_qty=50),
        ],
    )
    assert _scores(score_cancel_repost_burst(burst, BASE_PARAMS)).loc[1] == pytest.approx(1.0)


def test_pairing_based_random_cancel_is_one_minus_best_link():
    artifacts = _artifacts(
        [
            _life(1, 10, cancels=[_cancel(100, 100)]),
            _life(2, 101),
            _life(4, 20, cancels=[_cancel(200, 100)]),
        ],
        [_edge(1, 100, 2, 101)],
    )
    scores = _scores(score_ctrl_random_cancel(artifacts, BASE_PARAMS))

    assert scores.loc[1] == pytest.approx(0.0)
    assert scores.loc[4] == pytest.approx(1.0)


def test_queue_improving_repost_uses_cancel_pre_ahead_as_denominator():
    artifacts = _artifacts(
        [_life(1, 10, cancels=[_cancel(100, 100)]), _life(2, 101)],
        [_edge(1, 100, 2, 101)],
        event_prestate_rows=[
            {"action_order_id": 1, "seq": 10, "ts": _ts("09:30:00.000"), "event_leg": "order", "action_side": "B", "ord_type": "L", "price_tick": 100, "qty": 100, "qty_ahead_pre": 120},
            {"action_order_id": 1, "seq": 100, "ts": _ts("09:30:10.000"), "event_leg": "cancel", "action_side": "B", "ord_type": "L", "price_tick": 100, "qty": 100, "qty_ahead_pre": 80},
            {"action_order_id": 2, "seq": 101, "ts": _ts("09:30:10.000"), "event_leg": "order", "action_side": "B", "ord_type": "L", "price_tick": 101, "qty": 100, "qty_ahead_pre": 20},
        ],
    )

    scores = _scores(score_queue_improving_repost(artifacts, BASE_PARAMS))
    expected = 1.0 - math.exp(-0.75)

    assert scores.to_dict() == pytest.approx({1: expected, 2: expected})


def test_queue_dilution_response_uses_registered_simple_response_formula():
    artifacts = _artifacts(
        [
            _life(1, 10, price=100, cancels=[_cancel(100, 100)]),
            _life(2, 101, price=102),
            _life(3, 98, price=101, qty=50),
        ],
        [_edge(1, 100, 2, 101, old_price=100, new_price=102)],
        event_prestate_rows=[
                {"action_order_id": 1, "seq": 10, "ts": _ts("09:30:00.000"), "event_leg": "order", "action_side": "B", "ord_type": "L", "price_tick": 10000, "qty": 100, "qty_ahead_pre": 0},
                {"action_order_id": 3, "seq": 98, "ts": _ts("09:30:10.000"), "event_leg": "order", "action_side": "B", "ord_type": "L", "price_tick": 10100, "qty": 50, "qty_ahead_pre": 0},
                {"action_order_id": 1, "seq": 100, "ts": _ts("09:30:10.000"), "event_leg": "cancel", "action_side": "B", "ord_type": "L", "price_tick": 10000, "qty": 100, "qty_ahead_pre": 50},
                {"action_order_id": 2, "seq": 101, "ts": _ts("09:30:10.000"), "event_leg": "order", "action_side": "B", "ord_type": "L", "price_tick": 10200, "qty": 100, "qty_ahead_pre": 0},
        ],
    )

    scores = _scores(score_queue_dilution_response(artifacts, BASE_PARAMS))
    expected = math.exp(-0.5) * (1.0 - math.exp(-1.0))

    assert scores.to_dict() == pytest.approx({1: expected, 2: expected, 3: 0.0})


def test_queue_dilution_array_transform_is_exact_for_excluded_shocks():
    artifacts = _artifacts(
        [
            _life(1, 10, price=100, cancels=[_cancel(100, 100)]),
            _life(2, 91, price=103),
            _life(3, 98, price=102),
            _life(4, 101, price=104),
        ],
        [
            _edge(1, 100, 2, 101, old_price=100, new_price=104),
            _edge(1, 100, 3, 102, old_price=100, new_price=104),
            _edge(1, 100, 4, 103, old_price=100, new_price=104),
        ],
        event_prestate_rows=[
            {
                "action_order_id": 1,
                "seq": 10,
                "ts": _ts("09:30:00.000"),
                "event_leg": "order",
                "action_side": "B",
                "ord_type": "L",
                "price_tick": 100,
                "qty": 100,
                "qty_ahead_pre": 0,
            },
            {
                "action_order_id": 2,
                "seq": 91,
                "ts": _ts("09:30:09.100"),
                "event_leg": "order",
                "action_side": "B",
                "ord_type": "L",
                "price_tick": 103,
                "qty": 100,
                "qty_ahead_pre": 5,
            },
            {
                "action_order_id": 3,
                "seq": 98,
                "ts": _ts("09:30:09.800"),
                "event_leg": "order",
                "action_side": "B",
                "ord_type": "L",
                "price_tick": 102,
                "qty": 100,
                "qty_ahead_pre": 10,
            },
            {
                "action_order_id": 1,
                "seq": 100,
                "ts": _ts("09:30:10.000"),
                "event_leg": "cancel",
                "action_side": "B",
                "ord_type": "L",
                "price_tick": 100,
                "qty": 100,
                "qty_ahead_pre": 50,
            },
            {
                "action_order_id": 4,
                "seq": 101,
                "ts": _ts("09:30:10.000"),
                "event_leg": "order",
                "action_side": "B",
                "ord_type": "L",
                "price_tick": 104,
                "qty": 100,
                "qty_ahead_pre": 0,
            },
        ],
    )
    artifacts = replace(
        artifacts,
        pair_stock_context=build_pair_stock_context(artifacts),
    )
    frame = pd.DataFrame(
        {
            "cancel_order_id": [1, 1, 1],
            "cancel_seq": [100, 100, 100],
            "replacement_order_id": [2, 3, 4],
            "edge_score": [0.75, 0.5, np.nan],
        }
    )
    expected = formal_scorers.build_pair_stream_transform(
        artifacts,
        BASE_PARAMS,
        base_logic="queue_dilution_response",
    )(frame.copy())["edge_score"].to_numpy()
    array_transform = formal_scorers.build_pair_stream_array_transform(
        artifacts,
        BASE_PARAMS,
        base_logic="queue_dilution_response",
    )

    assert array_transform is not None
    actual = array_transform(
        ScoredPairArrays(
            columns=MappingProxyType(
                {
                    column: frame[column].to_numpy()
                    for column in frame.columns
                }
            )
        )
    )

    assert np.array_equal(actual, expected, equal_nan=True)


@pytest.mark.parametrize("logic", ["urgent_repost", "same_level_refresh", "price_saving_repost", "aggressive_repost", "queue_improving_repost", "cancel_to_marketable"])
def test_pair_array_transforms_match_scalar_at_frozen_scales(logic):
    rng = np.random.default_rng(20260910)
    lives, edges, prestates = [], [], []
    for index in range(128):
        old_id, new_id = index + 1, index + 1001
        cancel_seq = 100000 + index * 2
        old = _life(old_id, index + 1)
        old["submit_ts"] = _ts("09:30:00") + pd.Timedelta(int(rng.integers(0, 1000000000)), unit="ns")
        new = _life(new_id, cancel_seq + 1)
        new["submit_price_tick"] = float(10000 - 100 * rng.integers(1, 10))
        new["trade_events"] = [dict(seq=cancel_seq+2,
            ts=new["submit_ts"] + pd.Timedelta(int(rng.integers(1, 3000000000)), unit="ns"),
            qty=float(rng.uniform(1., 80.)))]
        edge = _edge(old_id, cancel_seq, new_id, cancel_seq + 1,
                     new_price=100. + rng.uniform(-20., 20.))
        edge["cancel_ts"] = _ts("09:30:02") + pd.Timedelta(int(rng.integers(0, 20000000000)), unit="ns")
        edge["edge_score"] = float(rng.uniform(0., 1.))
        lives.extend([old, new]); edges.append(edge)
        prestates.extend([
            dict(action_order_id=old_id, event_leg="cancel", seq=cancel_seq, qty_ahead_pre=float(rng.uniform(1., 10000.))),
            dict(action_order_id=new_id, event_leg="order", seq=cancel_seq+1, qty_ahead_pre=float(rng.uniform(0., 10000.)), best_bid_tick_pre=9900., best_ask_tick_pre=10000.),
        ])
    artifacts = _artifacts(lives, edges, event_prestate_rows=prestates)
    artifacts = replace(artifacts, pair_stock_context=build_pair_stock_context(artifacts))
    parameters = replace(BASE_PARAMS, theta_wall_seconds=1.9476383052001007,
        theta_events=24785.500802472394, c_price=5.7707801635558535,
        same_level_theta_ticks=5.7707801635558535, c_queue_improvement=.1069152039165119,
        theta_marketability_ticks=2.8853900817779268)
    frame = pd.DataFrame(edges)
    expected = formal_scorers.build_pair_stream_transform(artifacts, parameters, base_logic=logic)(frame.copy())["edge_score"].to_numpy()
    transform = formal_scorers.build_pair_stream_array_transform(artifacts, parameters, base_logic=logic)
    actual = transform(ScoredPairArrays(columns=MappingProxyType({name: frame[name].to_numpy() for name in frame})))
    np.testing.assert_array_equal(actual, expected)
    assert np.count_nonzero(actual > 0.) > 0
