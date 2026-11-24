from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from algobench.formal_consensus import FORMAL_SCORER_MEMBER_ORDER
from algobench.formal_preregister_loader import load_count_proxy_registry
from algobench.formal_response_templates import (
    RESPONSE_ACTION_CONTRACT_HASH,
    RESPONSE_ACTION_SCHEMA_HASH,
    RESPONSE_EVENT_SCHEMA_HASH,
    RESPONSE_REGISTRY_HASH,
    RESPONSE_SCORE_SCHEMA_HASH,
    RESPONSE_TEMPLATE_SPECS,
    _prepare_response_event_arrays,
    _score_response_factor_bank_reference,
    build_response_event_table,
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


@pytest.mark.parametrize('event_legs', ([0, 1, 0], ['trade_bid', 'trade_ask', 'order']))
def test_response_event_builder_materializes_trade_threshold_events(event_legs) -> None:
    frame = pd.DataFrame(
        {
            "seq": [1, 1, 2],
            "ts": pd.to_datetime(
                [
                    "2026-04-22 09:30:00",
                    "2026-04-22 09:30:00",
                    "2026-04-22 09:30:01",
                ]
            ),
            "event_pos": [0, 0, 1],
            "etype": ["trade", "trade", "order"],
            "event_leg": event_legs,
            "action_order_id": [10, 11, 20],
            "action_side": ["", "", ""],
            "ord_type": ["M", "M", "M"],
            "price_tick": [101.0, 101.0, 101.0],
            "qty": [4.0, 4.0, 0.0],
            "best_bid_tick_pre": [100.0, 100.0, 100.0],
            "best_ask_tick_pre": [102.0, 102.0, 102.0],
            "best_bid_qty_pre": [10.0, 10.0, 10.0],
            "best_ask_qty_pre": [10.0, 10.0, 10.0],
            "bid_depth_topn_pre": [50.0, 50.0, 50.0],
            "ask_depth_topn_pre": [50.0, 50.0, 50.0],
            "spread_ticks_pre": [2.0, 2.0, 2.0],
            "book_imbalance_pre": [0.0, 0.0, 0.0],
            "microprice_tick_pre": [101.0, 101.0, 101.0],
            "last_trade_direction_pre": [0.0, 0.0, 1.0],
            "recent_trade_count_pre": [2.0, 2.0, 2.0],
            "recent_trade_qty_pre": [4.0, 4.0, 4.0],
        }
    )
    frame.attrs["top_n"] = 5

    events = build_response_event_table(frame)
    encoded = build_response_event_table(frame, encoded_only=True)

    selected = events.loc[
        events["predicate_id"].eq(
            "trade_normal_qty_or_same_side_top5_depletion_v1"
        )
    ]
    assert set(zip(selected["response_side"], selected["branch"], strict=True)) == {
        ("B", "aligned"),
        ("S", "opposed"),
    }
    materialized_arrays = _prepare_response_event_arrays(events)
    encoded_arrays = _prepare_response_event_arrays(encoded)
    for actual, expected in zip(
        encoded_arrays[0], materialized_arrays[0], strict=True
    ):
        np.testing.assert_equal(actual, expected)
    for position in range(1, 7):
        np.testing.assert_equal(
            encoded_arrays[position], materialized_arrays[position]
        )
    np.testing.assert_equal(encoded_arrays[7], materialized_arrays[7])


def test_encoded_response_source_preserves_same_order_trigger_and_stable_legs() -> None:
    from algobench.formal_response_templates import _encoded_response_source_rows

    frame = pd.DataFrame(dict(seq=[1, 1, 2, 2, 3], event_pos=[0, 0, 1, 1, 2],
        action_order_id=[9, 9, 12, 11, 13], event_leg=['trade_bid', 'trade_ask', 'order', 'order', 'cancel']))
    canonical, starts, stops, triggers = _encoded_response_source_rows(frame)
    assert canonical.index.tolist() == [1, 3, 4]
    np.testing.assert_array_equal(starts, [0, 1, 3])
    np.testing.assert_array_equal(stops, [1, 3, 4])
    np.testing.assert_array_equal(triggers, [9, 11, 12, 13])
    with pytest.raises(ValueError, match='duplicate response action legs'):
        _encoded_response_source_rows(frame.assign(action_order_id=[9, 9, 12, 12, 13]))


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


@pytest.mark.parametrize("repeated_order_action", [False, True])
def test_encoded_response_bank_matches_reference_exactly(repeated_order_action) -> None:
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
    if repeated_order_action:
        first = actions.copy()
        first["pair_quality"] = .2
        second = actions.copy()
        second["seq"] = 4
        second["ts_ns"] = 210_000_000
        actions = pd.concat([first, second], ignore_index=True)
    kwargs = {"theta_wall_seconds": 1.0, "theta_events": 10.0}

    expected_evidence, actual_evidence = [], []
    expected, expected_telemetry = _score_response_factor_bank_reference(
        lifecycle, events, actions, evidence_sink=expected_evidence.append, **kwargs
    )
    actual, actual_telemetry = score_response_factor_bank(
        lifecycle, events, actions, evidence_sink=actual_evidence.append, **kwargs
    )

    pd.testing.assert_frame_equal(actual_evidence[0], expected_evidence[0], check_exact=True)
    from algobench.formal_response_audit import response_winner_summary, verify_response_winners
    summary = response_winner_summary(actual_evidence[0], **kwargs)
    verify_response_winners(actual_evidence[0], summary)
    assert actual_telemetry == expected_telemetry
    for specification in RESPONSE_TEMPLATE_SPECS:
        assert actual_telemetry["nonzero_order_count"][specification.factor_id] == int(
            (actual[specification.factor_id] > 0).sum())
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


def test_indexed_response_bank_matches_reference_on_random_causal_streams() -> None:
    registered = sorted(
        {
            (specification.event_predicate_id, branch)
            for specification in RESPONSE_TEMPLATE_SPECS
            for branch in specification.branch_to_action_profile
        }
    )
    for seed in range(5):
        rng = np.random.default_rng(seed)
        action_count = 80
        action_order_ids = np.arange(10_000, 10_000 + action_count, dtype=np.int64)
        old_order_ids = np.arange(20_000, 20_000 + action_count, dtype=np.int64)
        event_rows = []
        timestamp = 1_000_000_000
        for event_index in range(120):
            predicate, branch = registered[int(rng.integers(len(registered)))]
            timestamp += int(rng.integers(1_000_000, 30_000_000))
            side = "B" if int(rng.integers(2)) == 0 else "S"
            bid = float(rng.integers(90, 110))
            ask = bid + float(rng.integers(1, 5))
            trigger_values: tuple[int, ...] = ()
            if rng.random() < 0.15:
                action_index = int(rng.integers(action_count))
                trigger_values = (
                    int(
                        action_order_ids[action_index]
                        if rng.random() < 0.5
                        else old_order_ids[action_index]
                    ),
                )
            event_rows.append(
                {
                    "seq": event_index * 2 + 2,
                    "ts_ns": timestamp,
                    "predicate_id": predicate,
                    "branch": branch,
                    "response_side": side,
                    "trigger_order_ids": trigger_values,
                    "prestate": {
                        "best_bid_tick_pre": bid,
                        "best_ask_tick_pre": ask,
                        "action_side": side,
                        "price_tick": bid + 1.0,
                        "qty": float(rng.integers(1, 100)),
                    },
                    "poststate": {
                        "best_bid_tick_pre": bid + float(rng.integers(-1, 2)),
                        "best_ask_tick_pre": ask + float(rng.integers(-1, 2)),
                    },
                }
            )
        action_rows = []
        for action_index, action_order_id in enumerate(action_order_ids):
            anchor = int(rng.integers(5, len(event_rows)))
            side = "B" if int(rng.integers(2)) == 0 else "S"
            replace = rng.random() < 0.8
            profile = {
                "chase": float(rng.random()),
                "priority": float(rng.random()),
                "active_priority": float(rng.random()),
                "retreat": float(rng.random()),
            }
            if rng.random() < 0.1:
                profile[str(rng.choice(["chase", "active_priority", "retreat"]))] = None
            action_rows.append(
                {
                    "action_order_id": int(action_order_id),
                    "old_order_id": int(old_order_ids[action_index]),
                    "side": side,
                    "seq": int(event_rows[anchor]["seq"]) + 1,
                    "ts_ns": int(event_rows[anchor]["ts_ns"]) + int(
                        rng.integers(0, 20_000_000)
                    ),
                    "action_kind": "replace" if replace else "cancel",
                    "profile_values": profile,
                    "pair_quality": float(rng.random()),
                    "old_submit_seq": int(rng.integers(0, event_rows[anchor]["seq"])),
                    "old_terminal_seq": (
                        None
                        if rng.random() < 0.25
                        else int(event_rows[anchor]["seq"]) + int(rng.integers(-5, 8))
                    ),
                    "old_effective_price": float(rng.integers(88, 115)),
                    "new_effective_price": float(rng.integers(88, 115)),
                    "new_qty_ahead": float(rng.integers(0, 100)),
                    "new_is_market": bool(rng.random() < 0.1),
                }
            )
        lifecycle = pd.DataFrame({"order_id": action_order_ids})
        events = pd.DataFrame(event_rows)
        actions = pd.DataFrame(action_rows)
        kwargs = {"theta_wall_seconds": 1.7, "theta_events": 23.0}

        expected_evidence, actual_evidence = [], []
        expected, expected_telemetry = _score_response_factor_bank_reference(
            lifecycle, events, actions, evidence_sink=expected_evidence.append, **kwargs
        )
        actual, actual_telemetry = score_response_factor_bank(
            lifecycle, events, actions, evidence_sink=actual_evidence.append, **kwargs
        )

        pd.testing.assert_frame_equal(actual_evidence[0], expected_evidence[0], check_exact=True)
        assert actual_telemetry == expected_telemetry
        for specification in RESPONSE_TEMPLATE_SPECS:
            np.testing.assert_array_equal(
                actual[specification.factor_id].to_numpy(),
                expected[specification.factor_id].to_numpy(),
            )
