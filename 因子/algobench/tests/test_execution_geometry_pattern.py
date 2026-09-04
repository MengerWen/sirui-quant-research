from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from algobench.execution_geometry_pattern import (
    add_quantity_relation,
    build_exact_quantity_frequencies,
    build_joint_relation_execution,
    build_order_type_price_reach_table,
    validate_pattern_bundle,
)


def _geometry() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "date": ["2024-01-02"] * 5,
            "submit_ts": pd.to_datetime(
                [f"2024-01-02 09:3{i}:00" for i in range(5)]
            ),
            "side": ["B", "B", "S", "S", "B"],
            "ord_type": ["L", "L", "M", "U", "L"],
            "price_reach": ["best_only", "second_or_deeper", "second_or_deeper", "unknown", "best_only"],
            "submit_qty": [101, 200, 300, 400, 999_999_999_999],
            "opponent_best_qty_pre": [100, 200, 400, 400, 999_999_999_998],
            "geometry_status": [
                "exact_best_depletion",
                "exact_best_depletion",
                "blocked_by_best",
                "penetrated_next_level",
                "exact_best_depletion",
            ],
            "trade_message_count": [1, 1, 1, 1, 1],
        }
    )


def test_q_relation_uses_exact_int64_comparison_not_float_ratio() -> None:
    result = add_quantity_relation(_geometry())
    assert result["q_relation"].tolist() == ["Q>D", "Q=D", "Q<D", "Q=D", "Q>D"]


def test_joint_table_conserves_every_determinable_order() -> None:
    result = build_joint_relation_execution(_geometry())
    all_rows = result.query("scope_type == 'all' and scope_value == 'all'")
    assert all_rows["order_count"].sum() == 5
    assert all_rows["order_mass"].sum() == pytest.approx(1.0)


def test_exact_qty_frequency_keeps_every_observed_quantity() -> None:
    result = build_exact_quantity_frequencies(_geometry())
    selected = result.query(
        "scope_type == 'all' and event_subset == 'all_joint_orders_submit_qty'"
    )
    assert set(selected["qty"]) == {101, 200, 300, 400, 999_999_999_999}


def test_qty_frequency_has_no_top_n_filter() -> None:
    frame = pd.concat([_geometry()] * 40, ignore_index=True)
    frame["submit_qty"] = range(1, len(frame) + 1)
    frame["opponent_best_qty_pre"] = frame["submit_qty"]
    result = build_exact_quantity_frequencies(frame)
    selected = result.query(
        "scope_type == 'all' and event_subset == 'all_joint_orders_submit_qty'"
    )
    assert len(selected) == len(frame)


def test_each_frequency_scope_sums_to_its_event_subset() -> None:
    result = build_exact_quantity_frequencies(_geometry())
    sums = result.groupby(
        ["scope_type", "scope_value", "event_subset", "quantity_role"]
    )["order_mass"].sum()
    assert all(value == pytest.approx(1.0) for value in sums)


def test_result_schema_forbids_null_factor_and_return_fields() -> None:
    bundle = {
        "joint_relation_execution": build_joint_relation_execution(_geometry()),
        "qty_frequency_exact": build_exact_quantity_frequencies(_geometry()),
        "order_type_price_reach": build_order_type_price_reach_table(_geometry()),
    }
    validate_pattern_bundle(bundle)
    with pytest.raises(ValueError, match="forbidden"):
        validate_pattern_bundle({"bad": pd.DataFrame({"factor_value": [1.0]})})


def test_frozen_config_is_actual_descriptive_only() -> None:
    text = (
        Path(__file__).parents[1]
        / "configs"
        / "c7_exact_depth_pattern_szse_2024_2026q2_v1.yaml"
    ).read_text(encoding="utf-8")
    assert "analysis_mode: actual_only" in text
    assert "research_mode: descriptive_only" in text
    assert "expected_trading_days: 601" in text
