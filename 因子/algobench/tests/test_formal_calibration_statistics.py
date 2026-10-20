from __future__ import annotations

from dataclasses import replace
import numpy as np
import pytest

from algobench.formal_calibration_statistics import (
    DailyCalibrationStatistics,
    PARAMETER_GROUP_IDS,
    STATISTICS_SCHEMA_VERSION,
    build_daily_calibration_statistics,
    compare_distribution_approximation,
    estimate_calibration_parameters,
    make_shard_receipt,
    merge_calibration_statistics,
)


IDENTITY = {
    "schema_version": STATISTICS_SCHEMA_VERSION,
    "business_revision": "a" * 40,
    "calculation_contract_hash": "b" * 64,
    "config_hash": "c" * 64,
    "universe_hash": "d" * 64,
    "scorer_member_set_hash": "e" * 64,
    "kernel_bundle_hash": "f" * 64,
}


def _daily(
    date: str,
    values: list[float],
    *,
    mode: str = "exact",
    histogram_edges: list[float] | None = None,
    tail_moments: dict[str, object] | None = None,
):
    return build_daily_calibration_statistics(
        **IDENTITY,
        date=date,
        input_fingerprints={"orders": f"orders-{date}", "quotes": f"quotes-{date}"},
        distributions={"metric": (values, [1.0 / len(values)] * len(values))},
        tail_moments=tail_moments or {},
        coverage={"orders": len(values), "stock_days": 1},
        fallback_counts={"z12": 0},
        right_censored_counts={"f40": 0},
        stage_telemetry={"statistics_seconds": 0.01},
        mode=mode,
        histogram_edges=histogram_edges,
    )


def test_exact_shards_merge_like_one_pass_weighted_support() -> None:
    first = _daily("2026-01-02", [0.0, 1.0])
    second = _daily("2026-01-05", [1.0, 3.0])

    merged = merge_calibration_statistics(
        [first, second],
        receipts={
            first.date: make_shard_receipt(first),
            second.date: make_shard_receipt(second),
        },
    )

    distribution = merged.distributions["metric"]
    assert distribution.mode == "exact"
    assert distribution.support == (1.0, 3.0)
    assert distribution.weight == pytest.approx((1.0, 0.5))
    assert distribution.zero_weight == pytest.approx(0.5)
    assert merged.dates == ("2026-01-02", "2026-01-05")
    assert merged.coverage == {"orders": 4, "stock_days": 2}


def test_histogram_shards_merge_and_meet_declared_error_gate() -> None:
    values = np.arange(1_000, dtype=np.float64) / 1_000.0
    edges = np.linspace(0.0, 1.0, 101).tolist()
    first = _daily(
        "2026-01-02", values[:500].tolist(), mode="histogram", histogram_edges=edges
    )
    second = _daily(
        "2026-01-05", values[500:].tolist(), mode="histogram", histogram_edges=edges
    )
    merged = merge_calibration_statistics(
        [first, second],
        receipts={
            first.date: make_shard_receipt(first),
            second.date: make_shard_receipt(second),
        },
    )
    exact = build_daily_calibration_statistics(
        **IDENTITY,
        date="2026-01-06",
        input_fingerprints={"orders": "pooled", "quotes": "pooled"},
        distributions={"metric": (values, np.full(1_000, 0.002))},
        tail_moments={},
        coverage={"orders": 1_000, "stock_days": 1},
        fallback_counts={"z12": 0},
        right_censored_counts={"f40": 0},
        stage_telemetry={"statistics_seconds": 0.01},
        mode="exact",
    ).distributions["metric"]

    histogram = merged.distributions["metric"]
    report = compare_distribution_approximation(
        exact=exact,
        approximate=histogram,
        target_probabilities=[0.05, 0.5, 0.75, 0.999],
    )

    assert histogram.mode == "histogram"
    assert histogram.total_weight == pytest.approx(2.0)
    assert report.max_cdf_absolute_error <= 0.0111
    assert report.max_quantile_absolute_error <= 0.0111


def test_tail_moments_merge_and_reconstruct_dependence_with_constant_rule() -> None:
    first = _daily(
        "2026-01-02",
        [1.0],
        tail_moments={
            "within_family.L": {
                "member_names": ["duplicate_a", "duplicate_b", "constant_zero"],
                "values": [[1.0, 1.0, 0.0], [0.0, 0.0, 0.0]],
                "weights": [0.5, 0.5],
                "threshold": 0.8,
            }
        },
    )
    second = _daily(
        "2026-01-05",
        [1.0],
        tail_moments={
            "within_family.L": {
                "member_names": ["duplicate_a", "duplicate_b", "constant_zero"],
                "values": [[1.0, 1.0, 0.0], [0.0, 0.0, 0.0]],
                "weights": [0.5, 0.5],
                "threshold": 0.8,
            }
        },
    )

    merged = merge_calibration_statistics(
        [first, second],
        receipts={first.date: make_shard_receipt(first), second.date: make_shard_receipt(second)},
    )
    moment = merged.tail_moments["within_family.L"]

    np.testing.assert_allclose(
        moment.correlation_matrix(),
        [[1.0, 1.0, 0.0], [1.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
    )
    assert moment.constant_members == {"constant_zero": "all_zero"}
    assert moment.effective_dimension() == pytest.approx(1.8)


def test_estimator_consumes_statistics_and_emits_exactly_nine_parameter_groups() -> None:
    distributions = {
        "f16.queue_improvement_ratio": ([1.0, 2.0, 3.0, 4.0], [0.25] * 4),
        "f16.price_priority_ticks": ([1.0, 2.0, 3.0, 4.0], [0.25] * 4),
        "f31.bottleneck_quality": ([1.0, 2.0, 3.0, 4.0], [0.25] * 4),
        "f40.episode_gap_seconds": ([1.0, 2.0, 3.0, 4.0], [0.25] * 4),
        "f40.episode_gap_events": ([1.0, 2.0, 3.0, 4.0], [0.25] * 4),
        "f40.search_gap_seconds": ([1.0, 2.0, 3.0, 4.0], [0.25] * 4),
        "f40.search_gap_events": ([1.0, 2.0, 3.0, 4.0], [0.25] * 4),
        "f40.price_distance_ticks": ([1.0, 2.0, 3.0, 4.0], [0.25] * 4),
        "f40.path_transitions": ([1.0, 2.0, 3.0, 4.0], [0.25] * 4),
        "lambda40.best_W": ([0.1, 0.2, 0.3, 0.4], [0.25] * 4),
        "lambda42.best_R": ([0.1, 0.2, 0.3, 0.4], [0.25] * 4),
        "f85.two_sided_best_depth.global": ([1.0, 2.0, 3.0, 4.0], [0.25] * 4),
        "lambda_RV.v32": ([1.0, 2.0, 3.0, 4.0], [0.25] * 4),
        "z12.bid_depth.global": ([1.0, 2.0, 3.0, 4.0], [0.25] * 4),
        "z12.ask_depth.global": ([1.0, 2.0, 3.0, 4.0], [0.25] * 4),
        "p03.depletion": ([1.0, 2.0, 3.0, 4.0], [0.25] * 4),
    }
    shard = build_daily_calibration_statistics(
        **IDENTITY,
        date="2026-01-02",
        input_fingerprints={"orders": "orders", "quotes": "quotes"},
        distributions=distributions,
        tail_moments={},
        coverage={"orders": 100, "stock_days": 10},
        fallback_counts={"f85.global": 1, "z12.bid.global": 2, "z12.ask.global": 3},
        right_censored_counts={"f40": 4},
        stage_telemetry={"statistics_seconds": 0.1},
    )
    merged = merge_calibration_statistics(
        [shard], receipts={shard.date: make_shard_receipt(shard)}
    )

    result = estimate_calibration_parameters(merged)

    assert tuple(result.parameter_groups) == PARAMETER_GROUP_IDS
    assert len(result.parameter_groups) == 9
    assert result.parameter_groups["f16_priority_scales"].values["c_queue"] == pytest.approx(
        2.0 / np.log(2.0)
    )
    assert result.parameter_groups["f31_bottleneck_threshold"].values["tau_hc"] == 3.0
    assert result.parameter_groups["lambda40"].values["lambda40"] == 0.1
    assert result.parameter_groups["lambda42"].values["lambda42"] == 0.1
    from algobench.formal_parameter_contracts import PARAMETER_CONTRACTS
    f85 = result.parameter_groups["f85_depth_scale"].values["theta_D_f85"]["global"]
    z12 = result.parameter_groups["z12_depth_scales"].values["depth_scale"]["bid_depth.global"]
    assert f85 == z12 == 2.0
    assert -np.expm1(-2.0 / f85) == pytest.approx(1.0 - np.exp(-1.0))
    assert z12 / (z12 + 2.0) == 0.5
    assert PARAMETER_CONTRACTS["f85_depth_scale"]["estimator"] == "positive_median_group_fallback"
    assert PARAMETER_CONTRACTS["z12_depth_scales"]["estimator"] == "positive_median_stock_group_fallback"
    for group in result.parameter_groups.values():
        assert group.method_id
        assert group.sample_quality
        assert group.coverage == {"date_count": 1, "stock_day_count": 10}
        assert isinstance(group.fallback_counts, dict)


def test_empty_required_group_fails_closed_with_coverage() -> None:
    shard = build_daily_calibration_statistics(
        **IDENTITY,
        date="2026-01-02",
        input_fingerprints={"orders": "orders"},
        distributions={"f16.queue_improvement_ratio": ([1.0], [1.0])},
        tail_moments={},
        coverage={"orders": 1, "stock_days": 1},
        fallback_counts={},
        right_censored_counts={},
        stage_telemetry={},
    )
    merged = merge_calibration_statistics(
        [shard], receipts={shard.date: make_shard_receipt(shard)}
    )
    with pytest.raises(ValueError, match="missing calibration distribution"):
        estimate_calibration_parameters(merged)


def test_daily_shard_artifact_binds_required_identity_and_statistics() -> None:
    shard = _daily("2026-01-02", [0.0, 1.0])

    artifact = shard.to_artifact()

    assert {
        "schema_version",
        "business_revision",
        "calculation_contract_hash",
        "config_hash",
        "date",
        "universe_hash",
        "input_fingerprints",
        "scorer_member_set_hash",
        "kernel_bundle_hash",
        "statistics",
        "coverage",
        "stage_telemetry",
    } <= set(artifact)


def test_daily_shard_artifact_round_trips_and_rejects_invalid_statistics() -> None:
    shard = _daily("2026-01-02", [0.0, 1.0])

    restored = DailyCalibrationStatistics.from_artifact(shard.to_artifact())

    assert restored.to_artifact() == shard.to_artifact()
    invalid = shard.to_artifact()
    invalid["statistics"]["distributions"]["metric"]["weight"] = [-1.0]
    with pytest.raises(ValueError, match="artifact"):
        DailyCalibrationStatistics.from_artifact(invalid)


def test_merge_rejects_duplicate_dates_and_missing_or_invalid_receipts() -> None:
    shard = _daily("2026-01-02", [0.0, 1.0])

    with pytest.raises(ValueError, match="duplicate"):
        merge_calibration_statistics(
            [shard, shard], receipts={shard.date: make_shard_receipt(shard)}
        )
    with pytest.raises(ValueError, match="missing receipt"):
        merge_calibration_statistics([shard], receipts={})
    with pytest.raises(ValueError, match="hash mismatch"):
        merge_calibration_statistics(
            [shard],
            receipts={
                shard.date: {
                    **make_shard_receipt(shard),
                    "shard_sha256": "0" * 64,
                }
            },
        )


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("schema_version", "open5m-real-data-calibration-statistics-v1", "schema_version"),
        ("calculation_contract_hash", "1" * 64, "calculation_contract_hash"),
    ],
)
def test_merge_rejects_schema_or_contract_mismatch(
    field: str, value: str, message: str
) -> None:
    first = _daily("2026-01-02", [0.0, 1.0])
    second = replace(_daily("2026-01-05", [0.0, 1.0]), **{field: value})

    with pytest.raises(ValueError, match=message):
        merge_calibration_statistics(
            [first, second],
            receipts={
                first.date: make_shard_receipt(first),
                second.date: make_shard_receipt(second),
            },
        )
