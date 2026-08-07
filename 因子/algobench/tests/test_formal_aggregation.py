from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from algobench.formal_aggregation import (
    AggregationContext,
    CoverageThresholds,
    EvidenceAssignment,
    HorizonSpec,
    aggregate_order_scores,
    assign_evidence_scores,
    build_horizon_registry,
    factor_observability,
    kernel_horizon_seconds,
    with_factor_observability,
)
from algobench.formal_evaluation_specs import load_formal_evaluation_specs


def test_direct_pair_and_chain_evidence_fall_back_by_order_max():
    scores = assign_evidence_scores(
        order_ids=[1, 2, 3, 4, 5],
        evidence=[
            EvidenceAssignment(order_ids=(1,), score=0.2, source="direct"),
            EvidenceAssignment(order_ids=(1,), score=0.7, source="direct_stronger"),
            EvidenceAssignment(order_ids=(1, 2), score=0.8, source="pair"),
            EvidenceAssignment(order_ids=(2, 3, 4), score=0.6, source="chain"),
        ],
    )

    assert scores.to_dict() == {1: 0.8, 2: 0.8, 3: 0.6, 4: 0.6, 5: 0.0}
    with pytest.raises(ValueError, match=r"\[0, 1\]"):
        assign_evidence_scores([1], [EvidenceAssignment((1,), 1.01)])
    with pytest.raises(KeyError, match="unknown order"):
        assign_evidence_scores([1], [EvidenceAssignment((2,), 0.5)])


def _known_answer_lifecycle() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "order_id": [1, 2, 3, 4],
            "side": ["B", "S", "B", "S"],
            "submit_qty": [100, 200, 300, 400],
            "amount_reference_price_tick_pre": pd.array([10, 20, 30, pd.NA], dtype="Int64"),
            "count_eligible_pre": [True, True, True, True],
            "qty_eligible_pre": [True, True, True, True],
            "amount_eligible_pre": [True, True, True, False],
            "observable_for_lifecycle": [True, True, True, True],
            "observable_for_soft_test": [True, True, False, True],
        }
    )


def test_aggregator_known_answers_for_shares_coverage_activity_and_totals():
    result = aggregate_order_scores(
        _known_answer_lifecycle(),
        {1: 0.2, 2: 0.8, 3: 0.5, 4: 1.0},
        observable_column="observable_for_soft_test",
        coverage_thresholds=CoverageThresholds(count=0.0, qty=0.0, amount=0.0),
        price_tick_scale=1.0,
    )

    assert result.share_count == pytest.approx(2.0 / 3.0)
    assert result.share_qty == pytest.approx(580.0 / 700.0)
    assert result.share_amount == pytest.approx(3400.0 / 5000.0)
    assert result.coverage_count == pytest.approx(3.0 / 4.0)
    assert result.coverage_qty == pytest.approx(700.0 / 1000.0)
    assert result.coverage_amount == pytest.approx(5000.0 / 14000.0)
    assert result.activity_count == pytest.approx(2.0)
    assert result.activity_count_buy == pytest.approx(0.2)
    assert result.activity_count_sell == pytest.approx(1.8)
    assert result.activity_count_unknown_side == 0.0
    assert result.positive_activity_order_count_buy == 1.0
    assert result.positive_activity_order_count_sell == 2.0
    assert result.positive_activity_order_count_unknown_side == 0.0
    assert result.activity_qty == pytest.approx(580.0)
    assert result.activity_amount == pytest.approx(3400.0)
    assert result.determinable_total_count == 3.0
    assert result.determinable_total_count_buy == 1.0
    assert result.determinable_total_count_sell == 2.0
    assert result.determinable_total_count_unknown_side == 0.0
    assert result.determinable_total_qty == 700.0
    assert result.determinable_total_amount == 5000.0
    assert result.window_total_count == 4.0
    assert result.window_total_count_buy == 2.0
    assert result.window_total_count_sell == 2.0
    assert result.window_total_count_unknown_side == 0.0
    assert result.window_total_qty == 1000.0
    assert result.window_total_amount == 14000.0


def test_each_low_coverage_gate_sets_only_its_share_to_nan_not_zero():
    result = aggregate_order_scores(
        _known_answer_lifecycle(),
        {1: 0.2, 2: 0.8, 3: 0.5, 4: 1.0},
        observable_column="observable_for_soft_test",
        coverage_thresholds=CoverageThresholds(count=0.8, qty=0.6, amount=0.4),
        price_tick_scale=1.0,
    )

    assert math.isnan(result.share_count)
    assert result.share_qty == pytest.approx(580.0 / 700.0)
    assert math.isnan(result.share_amount)
    assert result.coverage_count == pytest.approx(0.75)
    assert result.coverage_qty == pytest.approx(0.7)
    assert result.coverage_amount == pytest.approx(5.0 / 14.0)
    assert result.activity_count == pytest.approx(2.0)
    assert result.activity_amount == pytest.approx(3400.0)


def test_missing_score_and_bad_lifecycle_are_unobservable_not_silent_zeroes():
    lifecycle = _known_answer_lifecycle()
    lifecycle.loc[lifecycle["order_id"].eq(2), "observable_for_lifecycle"] = False
    result = aggregate_order_scores(
        lifecycle,
        {1: 0.2, 3: 0.5, 4: 1.0},
        observable_column="observable_for_soft_test",
        coverage_thresholds=CoverageThresholds(count=0.0, qty=0.0, amount=0.0),
        price_tick_scale=1.0,
    )

    assert result.coverage_count == pytest.approx(2.0 / 4.0)
    assert result.coverage_qty == pytest.approx(500.0 / 1000.0)
    assert result.coverage_amount == pytest.approx(1000.0 / 14000.0)


def test_default_price_tick_scale_converts_amount_activity_to_price_units():
    lifecycle = _known_answer_lifecycle().iloc[[0]].copy()
    lifecycle["amount_reference_price_tick_pre"] = pd.array([100000], dtype="Int64")
    result = aggregate_order_scores(
        lifecycle,
        {1: 1.0},
        observable_column="observable_for_soft_test",
        coverage_thresholds=CoverageThresholds(count=0.0, qty=0.0, amount=0.0),
    )

    assert result.activity_amount == 1000.0
    assert result.window_total_amount == 1000.0


def test_aggregation_context_freezes_reused_stock_day_arrays():
    lifecycle = _known_answer_lifecycle()
    context = AggregationContext.from_lifecycle(
        lifecycle,
        price_tick_scale=1.0,
    )

    assert context.order_id.tolist() == [1, 2, 3, 4]
    assert context.window_count == 4.0
    assert context.window_count_buy == 2.0
    assert context.window_count_sell == 2.0
    assert context.window_count_unknown_side == 0.0
    assert context.window_qty == 1000.0
    assert context.window_amount == 14000.0
    assert not context.order_id.flags.writeable
    assert not context.submit_qty.flags.writeable
    assert not context.amount_weight.flags.writeable
    assert not context.count_base_mask.flags.writeable
    assert not context.lifecycle_quality_mask.flags.writeable
    assert dict(context.order_position) == {1: 0, 2: 1, 3: 2, 4: 3}
    with pytest.raises(TypeError):
        context.order_position[1] = 3

    aligned = context.aligned_scores({1: 0.2, 4: 1.0})
    assert not aligned.flags.writeable
    assert aligned[0] == pytest.approx(0.2)
    assert np.isnan(aligned[1:3]).all()
    assert aligned[3] == pytest.approx(1.0)
    direct = context.reduce_aligned(
        aligned,
        horizon_observable_mask=np.ones(4, dtype=bool),
        coverage_thresholds=CoverageThresholds(
            count=0.0,
            qty=0.0,
            amount=0.0,
        ),
    )
    wrapped = context.reduce(
        {1: 0.2, 4: 1.0},
        horizon_observable_mask=np.ones(4, dtype=bool),
        coverage_thresholds=CoverageThresholds(
            count=0.0,
            qty=0.0,
            amount=0.0,
        ),
    )
    assert direct == wrapped


def test_aligned_lifecycle_series_bypasses_generic_series_normalization(
    monkeypatch,
):
    import algobench.formal_aggregation as module

    context = AggregationContext.from_lifecycle(
        _known_answer_lifecycle(),
        price_tick_scale=1.0,
    )
    scores = pd.Series(
        [0.2, pd.NA, 0.5, 1.0],
        index=pd.Index([1, 2, 3, 4], name="order_id"),
        dtype="Float64",
    )

    monkeypatch.setattr(
        module,
        "_score_series",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("aligned scorer output used generic normalization")
        ),
    )

    aligned = context.aligned_scores(scores)

    assert aligned.tolist()[:1] == [pytest.approx(0.2)]
    assert np.isnan(aligned[1])
    assert aligned[2:].tolist() == [pytest.approx(0.5), pytest.approx(1.0)]
    assert not aligned.flags.writeable


def test_horizon_is_kernel_floor_duration_and_observability_stops_at_1030():
    expected = 10.0 * (-math.log(0.01))
    assert kernel_horizon_seconds(theta_wall_seconds=10.0, p=1.0) == pytest.approx(expected)

    spec = HorizonSpec(
        logic="soft_test",
        anchor_column="submit_ts",
        theta_wall_seconds=10.0,
        p=1.0,
    )
    end = pd.Timestamp("2024-01-02 10:30:00")
    exact_anchor = end - pd.Timedelta(seconds=spec.horizon_seconds)
    frame = pd.DataFrame(
        {
            "submit_ts": [
                pd.Timestamp("2024-01-02 09:29:59.999"),
                exact_anchor,
                exact_anchor + pd.Timedelta(microseconds=1),
                pd.Timestamp("2024-01-02 10:30:00"),
            ]
        }
    )

    flags = factor_observability(frame["submit_ts"], spec)
    assert flags.name == "observable_for_soft_test"
    assert flags.tolist() == [False, True, False, False]
    enriched = with_factor_observability(frame, spec)
    assert enriched is not frame
    assert enriched["observable_for_soft_test"].tolist() == flags.tolist()


def test_horizon_registry_is_explicit_and_rejects_duplicate_factor_logic():
    first = HorizonSpec("soft_test", "submit_ts", theta_wall_seconds=10.0)
    second = HorizonSpec("soft_link", "cancel_ts", theta_wall_seconds=20.0, p=2.0)
    registry = build_horizon_registry([first, second])

    assert list(registry) == ["soft_test", "soft_link"]
    assert registry["soft_link"].anchor_column == "cancel_ts"
    with pytest.raises(ValueError, match="duplicate"):
        build_horizon_registry([first, first])


def test_open3m_factor_observability_stops_exactly_at_0933() -> None:
    window = load_formal_evaluation_specs().factor_windows["open3m_v1"]
    spec = HorizonSpec(
        logic="soft_open3m",
        anchor_column="submit_ts",
        theta_wall_seconds=1.0,
    )
    end = pd.Timestamp("2024-01-02 09:33:00")
    exact_anchor = end - pd.Timedelta(seconds=spec.horizon_seconds)
    anchors = pd.Series(
        [
            exact_anchor,
            exact_anchor + pd.Timedelta(microseconds=1),
            end,
        ]
    )

    assert factor_observability(anchors, spec, window_spec=window).tolist() == [
        True,
        False,
        False,
    ]
