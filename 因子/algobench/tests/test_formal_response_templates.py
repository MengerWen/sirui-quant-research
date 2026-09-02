from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pandas as pd

from algobench.formal_consensus import FORMAL_SCORER_MEMBER_ORDER
from algobench.formal_preregister_loader import load_count_proxy_registry
from algobench.formal_response_templates import (
    RESPONSE_ACTION_CONTRACT_HASH,
    RESPONSE_ACTION_SCHEMA_HASH,
    RESPONSE_EVENT_SCHEMA_HASH,
    RESPONSE_REGISTRY_HASH,
    RESPONSE_SCORE_SCHEMA_HASH,
    RESPONSE_TEMPLATE_SPECS,
    _score_response_factor_bank_reference,
    evaluate_columnar_exact,
    response_event_action_kernel,
    response_marketability_gain,
    response_pair_quality,
    response_price_action_strength,
    response_queue_improvement_strength,
    response_shrink_strength,
    response_target_repair_strength,
    score_response_factor_bank,
)


ROOT = Path(__file__).resolve().parents[3]
V4 = ROOT / "PLAN/factor_preregister_intraday_open5m_count_proxy_v4.yaml"


def test_final_v4_registry_is_exactly_the_63_member_consensus_inventory() -> None:
    registry = load_count_proxy_registry(V4)

    assert registry.scorers == FORMAL_SCORER_MEMBER_ORDER
    assert len(registry.scorers) == 63
    assert len(RESPONSE_TEMPLATE_SPECS) == 21
    assert len(registry.formal_factor_ids) == 493
    assert len(registry.factor_ids) == 498
    for scorer in registry.scorers:
        expected = (
            ("buy", "sell")
            if scorer.endswith(("_eventmatch_c", "_targetrepair_c"))
            else ("total", "buy", "sell", "net", "absnet")
        )
        assert registry.source_projections[scorer] == expected


def test_response_registry_materializes_machine_predicates_and_schema_hashes() -> None:
    assert len({spec.factor_id for spec in RESPONSE_TEMPLATE_SPECS}) == 21
    assert all(spec.event_predicate_id.endswith("_v1") for spec in RESPONSE_TEMPLATE_SPECS)
    assert all(spec.branch_to_action_profile for spec in RESPONSE_TEMPLATE_SPECS)
    for digest in (
        RESPONSE_EVENT_SCHEMA_HASH,
        RESPONSE_ACTION_SCHEMA_HASH,
        RESPONSE_ACTION_CONTRACT_HASH,
        RESPONSE_SCORE_SCHEMA_HASH,
        RESPONSE_REGISTRY_HASH,
    ):
        assert len(digest) == 64
        int(digest, 16)


def test_public_response_functions_are_exact_across_scalar_and_columnar_paths() -> None:
    directed = [-2.0, 0.0, 1.0, 5.7707801635558535]
    expected = np.asarray(
        [response_price_action_strength(value, direction="chase").value for value in directed]
    )
    values, observed, reasons = evaluate_columnar_exact(
        response_price_action_strength,
        (directed,),
        kwargs={"direction": "chase"},
    )
    np.testing.assert_array_equal(values, expected)
    np.testing.assert_array_equal(observed, np.ones(4, dtype=bool))
    assert reasons == ("",) * 4

    assert response_shrink_strength(100, 100).value == 1.0
    assert response_queue_improvement_strength(100, 25).value == 0.75
    assert response_marketability_gain(99, 101, 102, side_sign=1).value > 0.0
    assert response_target_repair_strength(100, 102, 102, 1).value == 1.0


def test_both_response_hard_gates_include_311_and_exclude_the_next_nanosecond() -> None:
    exact = response_event_action_kernel(
        0,
        3_110_000_000,
        10,
        11,
        theta_wall_seconds=1.0,
        theta_events=10.0,
    )
    outside = response_event_action_kernel(
        0,
        3_110_000_001,
        10,
        11,
        theta_wall_seconds=1.0,
        theta_events=10.0,
    )
    assert exact > 0.0
    assert outside == 0.0

    pair_exact = response_pair_quality(
        3.11,
        1,
        100,
        100,
        theta_wall_seconds=1.0,
        theta_events=10.0,
        theta_qty=1.0,
    )
    pair_outside = response_pair_quality(
        math.nextafter(3.11, math.inf),
        1,
        100,
        100,
        theta_wall_seconds=1.0,
        theta_events=10.0,
        theta_qty=1.0,
    )
    assert pair_exact.observed and pair_exact.value > 0.0
    assert pair_outside.observed and pair_outside.value == 0.0


def test_response_missing_values_remain_unobservable_instead_of_zero() -> None:
    assert not response_price_action_strength(None, direction="chase").observed
    assert not response_shrink_strength(None, 1).observed
    assert not response_queue_improvement_strength(None, 1).observed
    assert not response_marketability_gain(None, 1, 2, side_sign=1).observed
    assert not response_target_repair_strength(1, None, 2, 1).observed


def test_encoded_response_bank_matches_reference_exactly() -> None:
    lifecycle = pd.DataFrame({"order_id": [10, 20]})
    events = pd.DataFrame(
        {
            "seq": [2],
            "ts_ns": [100_000_000],
            "predicate_id": ["own_bbo_single_side_tick_change_v1"],
            "branch": ["aggressive"],
            "response_side": ["B"],
            "trigger_order_ids": [()],
            "prestate": [
                {
                    "best_bid_tick_pre": 100.0,
                    "best_ask_tick_pre": 102.0,
                    "action_side": "B",
                    "price_tick": 101.0,
                    "qty": 10.0,
                }
            ],
            "poststate": [
                {
                    "best_bid_tick_pre": 101.0,
                    "best_ask_tick_pre": 102.0,
                }
            ],
        }
    )
    actions = pd.DataFrame(
        {
            "action_order_id": [20],
            "old_order_id": [10],
            "side": ["B"],
            "seq": [3],
            "ts_ns": [200_000_000],
            "action_kind": ["replace"],
            "profile_values": [
                {
                    "chase": 0.8,
                    "priority": 0.8,
                    "active_priority": 0.7,
                    "retreat": 0.0,
                }
            ],
            "pair_quality": [0.9],
            "old_submit_seq": [1],
            "old_terminal_seq": [10],
            "old_effective_price": [100.0],
            "new_effective_price": [101.0],
            "new_qty_ahead": [0.0],
            "new_is_market": [False],
        }
    )
    kwargs = {"theta_wall_seconds": 1.0, "theta_events": 10.0}

    expected, expected_telemetry = _score_response_factor_bank_reference(
        lifecycle, events, actions, **kwargs
    )
    actual, actual_telemetry = score_response_factor_bank(
        lifecycle, events, actions, **kwargs
    )

    assert actual_telemetry == expected_telemetry
    for specification in RESPONSE_TEMPLATE_SPECS:
        np.testing.assert_array_equal(
            actual[specification.factor_id].to_numpy(),
            expected[specification.factor_id].to_numpy(),
        )


def test_encoded_response_bank_covers_every_registered_branch_exactly() -> None:
    registered = sorted(
        {
            (specification.event_predicate_id, branch)
            for specification in RESPONSE_TEMPLATE_SPECS
            for branch in specification.branch_to_action_profile
        }
    )
    events = []
    actions = []
    order_ids = []
    for position, (predicate, branch) in enumerate(registered):
        sequence = 10 + position * 2
        timestamp = 1_000_000_000 + position * 10_000_000
        action_order_id = 10_000 + position
        old_order_id = 20_000 + position
        events.append(
            {
                "seq": sequence,
                "ts_ns": timestamp,
                "predicate_id": predicate,
                "branch": branch,
                "response_side": "B",
                "trigger_order_ids": (),
                "prestate": {
                    "best_bid_tick_pre": 100.0,
                    "best_ask_tick_pre": 105.0,
                    "action_side": "B",
                    "price_tick": 101.0,
                    "qty": 10.0,
                },
                "poststate": {
                    "best_bid_tick_pre": 101.0,
                    "best_ask_tick_pre": 104.0,
                },
            }
        )
        actions.append(
            {
                "action_order_id": action_order_id,
                "old_order_id": old_order_id,
                "side": "B",
                "seq": sequence + 1,
                "ts_ns": timestamp + 1_000_000,
                "action_kind": "replace",
                "profile_values": {
                    "chase": 0.8,
                    "priority": 0.8,
                    "active_priority": 0.7,
                    "retreat": 0.6,
                },
                "pair_quality": 0.9,
                "old_submit_seq": 1,
                "old_terminal_seq": sequence + 10,
                "old_effective_price": 100.0,
                "new_effective_price": 101.0,
                "new_qty_ahead": 0.0,
                "new_is_market": False,
            }
        )
        order_ids.append(action_order_id)
    lifecycle = pd.DataFrame({"order_id": order_ids})
    kwargs = {"theta_wall_seconds": 1.0, "theta_events": 10.0}

    expected, expected_telemetry = _score_response_factor_bank_reference(
        lifecycle, pd.DataFrame(events), pd.DataFrame(actions), **kwargs
    )
    actual, actual_telemetry = score_response_factor_bank(
        lifecycle, pd.DataFrame(events), pd.DataFrame(actions), **kwargs
    )

    assert actual_telemetry == expected_telemetry
    for specification in RESPONSE_TEMPLATE_SPECS:
        np.testing.assert_array_equal(
            actual[specification.factor_id].to_numpy(),
            expected[specification.factor_id].to_numpy(),
        )
