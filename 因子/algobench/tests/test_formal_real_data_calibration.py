from __future__ import annotations

import numpy as np
import pytest

from algobench.formal_real_data_calibration import (
    CalibrationCoverage,
    _structural_pair_execution_plan,
    _structural_pair_reducer_sink,
    WeightedCalibrationMeasure,
    WeightedEmpiricalCdf,
    WeightedQuantile,
    reject_forbidden_calibration_config,
)
from algobench.formal_structural_calibration import StructuralCalibrationParameters


def test_measure_applies_equal_date_stock_day_and_order_weights() -> None:
    measure = WeightedCalibrationMeasure.from_observations(
        dates=["2026-01-02", "2026-01-02", "2026-01-02", "2026-01-05"],
        codes=["000001", "000001", "000002", "000003"],
        values=[1.0, 2.0, 3.0, 4.0],
        input_identity={"source": "fixture-v1"},
    )

    np.testing.assert_allclose(measure.weights, [0.125, 0.125, 0.25, 0.5])
    assert measure.coverage.date_count == 2
    assert measure.coverage.stock_day_count == 3
    assert measure.coverage.observation_count == 4
    assert measure.input_identity == {"source": "fixture-v1"}


def test_positive_conditional_cdf_maps_zero_to_zero_and_ties_right() -> None:
    cdf = WeightedEmpiricalCdf.fit_positive_conditional(
        values=[0.0, 1.0, 1.0, 3.0],
        weights=[0.4, 0.1, 0.2, 0.3],
        coverage=CalibrationCoverage(
            date_count=1,
            stock_day_count=1,
            observation_count=4,
            positive_observation_count=3,
            total_weight=1.0,
            positive_weight=0.6,
        ),
        input_identity={"source": "fixture-v1"},
    )

    np.testing.assert_allclose(cdf.support, [1.0, 3.0])
    np.testing.assert_allclose(cdf.cumulative_weight, [0.5, 1.0])
    np.testing.assert_allclose(cdf.transform([0.0, 1.0, 2.0, 3.0]), [0.0, 0.5, 0.5, 1.0])
    assert cdf.zero_mass == pytest.approx(0.4)
    assert cdf.positive_mass == pytest.approx(0.6)


def test_full_distribution_cdf_includes_real_zero_mass_for_positive_values() -> None:
    cdf = WeightedEmpiricalCdf.fit_full_distribution(
        values=[0.0, 1.0, 1.0, 3.0],
        weights=[0.4, 0.1, 0.2, 0.3],
        coverage=CalibrationCoverage(
            date_count=1,
            stock_day_count=1,
            observation_count=4,
            positive_observation_count=3,
            total_weight=1.0,
            positive_weight=0.6,
        ),
        input_identity={"source": "fixture-v1"},
    )

    np.testing.assert_allclose(cdf.support, [1.0, 3.0])
    np.testing.assert_allclose(cdf.cumulative_weight, [0.7, 1.0])
    np.testing.assert_allclose(cdf.transform([0.0, 1.0, 2.0, 3.0]), [0.0, 0.7, 0.7, 1.0])


def test_weighted_quantile_uses_right_continuous_generalized_inverse() -> None:
    result = WeightedQuantile.from_sample(
        values=[0.0, 1.0, 1.0, 3.0],
        weights=[0.4, 0.1, 0.2, 0.3],
        probabilities=[0.4, 0.400001, 0.7, 0.700001, 1.0],
        input_identity={"source": "fixture-v1"},
    )

    np.testing.assert_allclose(result.values, [0.0, 1.0, 1.0, 3.0, 3.0])
    assert result.method_id == "weighted_right_continuous_generalized_inverse_v1"


@pytest.mark.parametrize(
    ("values", "weights", "message"),
    [
        ([0.0, 0.0], [0.5, 0.5], "positive samples"),
        ([0.0, 1.0], [0.5, np.nan], "weights must be finite"),
        ([0.0, 1.0], [0.0, 0.0], "weight sum must be positive"),
    ],
)
def test_cdf_fails_closed_for_invalid_samples(
    values: list[float], weights: list[float], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        WeightedEmpiricalCdf.fit_positive_conditional(
            values=values,
            weights=weights,
            coverage=CalibrationCoverage(
                date_count=1,
                stock_day_count=1,
                observation_count=2,
                positive_observation_count=sum(value > 0.0 for value in values),
                total_weight=float(np.nansum(weights)),
                positive_weight=0.0,
            ),
            input_identity={"source": "fixture-v1"},
        )


@pytest.mark.parametrize("key", ["placebo", "permutation", "time_shift", "resample"])
def test_forbidden_randomization_config_is_rejected_at_any_depth(key: str) -> None:
    with pytest.raises(ValueError, match=key):
        reject_forbidden_calibration_config({"runner": {key: False}})


def test_cdf_artifact_contains_sufficient_statistics_not_orders() -> None:
    cdf = WeightedEmpiricalCdf.fit_full_distribution(
        values=[0.0, 1.0],
        weights=[0.25, 0.75],
        coverage=CalibrationCoverage(1, 1, 2, 1, 1.0, 0.75),
        input_identity={"source_sha256": "a" * 64},
    )

    artifact = cdf.to_artifact()

    assert set(artifact) == {
        "method_id",
        "support",
        "cumulative_weight",
        "zero_mass",
        "positive_mass",
        "coverage",
        "input_identity",
    }
    assert artifact["support"] == [1.0]
    assert "orders" not in artifact
    assert "values" not in artifact


def test_structural_pair_reducer_uses_the_exact_f40_score_signature() -> None:
    parameters = StructuralCalibrationParameters(
        theta_wall_seconds=2.0,
        theta_events=300.0,
        theta_qty=0.2,
        theta_price_ticks=6.0,
        p=1.5,
    )

    sink = _structural_pair_reducer_sink(parameters)

    assert sink.response_execution_mode == "optimized"
    assert len(sink.plan.signatures) == 2
    priority = sink.plan.signatures[1]
    assert priority.quantity_component == "residual"
    assert priority.include_price is False and priority.quantity_gate_fraction == .1
    signature = sink.plan.signatures[0]
    assert signature.sequence == "both"
    assert signature.theta_wall_seconds == 2.0
    assert signature.theta_events == 300.0
    assert signature.theta_qty == 0.2
    assert signature.theta_price == 6.0
    assert signature.p == 1.5
    assert (signature.w_t, signature.w_q, signature.w_p) == (1.0, 1.0, 1.0)
    assert signature.quantity_component == "best_of_cancelled_or_residual"
    assert signature.include_price is True


def test_structural_consumer_binds_the_pair_build_only_for_its_own_stock():
    from types import SimpleNamespace
    from algobench.formal_pair_native import current_pair_native_execution
    from algobench.formal_real_data_calibration import StructuralCalibrationConsumer

    consumer = SimpleNamespace(pair_cpu_slot_root=None, pair_native_build="BUILD.json",
                               _consume=lambda item: current_pair_native_execution())
    bound = StructuralCalibrationConsumer.__call__(consumer, object())
    assert bound.build_manifest == "BUILD.json" and bound.production_algorithms and bound.threads == 1
    assert bound.fused_stock is False and bound.maximum_state_bytes == 512 * 1024**2
    assert not current_pair_native_execution().enabled
    consumer.pair_native_build = None
    assert not StructuralCalibrationConsumer.__call__(consumer, object()).enabled


def test_structural_pair_execution_never_materializes_candidate_parquet() -> None:
    execution = _structural_pair_execution_plan()

    assert execution.create_reducer_sink is True
    assert execution.create_parquet_sink is False
    assert execution.persist_full_pairs is False
