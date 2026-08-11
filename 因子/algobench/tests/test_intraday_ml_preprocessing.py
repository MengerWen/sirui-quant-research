from __future__ import annotations

import numpy as np
import pytest

from algobench.ml.contracts import ContractError
from algobench.ml.preprocessing import (
    aggregate_concentration,
    robust_transform_1d,
    tail_diagnostics,
    transform_feature_day,
    transform_target_day,
)


def test_mad_primary_missing_zero_and_clip() -> None:
    raw = np.array([-1000.0, -1.0, 0.0, 1.0, 1000.0, np.nan, np.inf])
    result = robust_transform_1d(raw, min_finite_count=5, clip=10.0)
    assert result.telemetry.scale_source == "mad"
    assert result.telemetry.clip_count == 2
    assert result.values[-2:].tolist() == [0.0, 0.0]
    assert np.max(np.abs(result.values)) == 10.0


def test_iqr_and_std_fallback_and_true_constant() -> None:
    iqr = robust_transform_1d([0, 0, 0, 0, 1, 2], min_finite_count=1)
    assert iqr.telemetry.scale_source == "iqr"
    assert iqr.telemetry.fallback_flag
    # IQR also degenerates here, leaving std as the first positive scale.
    std = robust_transform_1d([0, 0, 0, 0, 0, 1], min_finite_count=1)
    assert std.telemetry.scale_source == "std"
    constant = robust_transform_1d([4, 4, 4, np.nan], min_finite_count=3)
    assert constant.telemetry.constant_flag
    assert np.array_equal(constant.values, np.zeros(4))


def test_insufficient_factor_and_all_constant_invalidate_whole_day() -> None:
    x = np.tile(np.arange(127, dtype=float), (6, 1))
    x[:, 0] = np.arange(6)
    x[:4, 1] = np.nan
    day = transform_feature_day(x, min_finite_count=3)
    assert day.factor_telemetry[1].insufficient_flag
    assert day.invalid_feature_cross_section
    assert not day.all_constant_factors
    all_constant = transform_feature_day(np.ones((5, 127)), min_finite_count=3)
    assert all_constant.all_constant_factors
    assert all_constant.invalid_feature_cross_section


def test_prediction_mask_uses_raw_all_missing_semantics() -> None:
    x = np.ones((3, 127))
    x[0, :] = np.nan
    x[1, 0] = np.nan
    day = transform_feature_day(x, min_finite_count=2)
    assert day.raw_prediction_mask.tolist() == [False, True, True]
    assert np.isfinite(day.values).all()


def test_target_threshold_constant_and_row_count() -> None:
    y = np.arange(1000, dtype=float)
    valid = transform_target_day(y, n_source_x_rows=1000)
    assert not valid.telemetry.insufficient_flag
    constant = transform_target_day(np.ones(1000), n_source_x_rows=1000)
    assert constant.telemetry.insufficient_flag
    with pytest.raises(ContractError, match="row counts differ"):
        transform_target_day(y[:-1], n_source_x_rows=1000)


def test_no_clipping_is_development_only_explicit_mode() -> None:
    x = np.tile(np.linspace(-1, 1, 1001)[:, None], (1, 127))
    x[-1, 0] = 1e9
    main = transform_feature_day(x, mode="same_day_robust_z_clip10")
    sensitivity = transform_feature_day(x, mode="no_clipping_development_only")
    assert main.values[-1, 0] == 10.0
    assert sensitivity.values[-1, 0] > 10.0
    with pytest.raises(ContractError, match="unknown preprocessing mode"):
        transform_feature_day(x, mode="global_scaler")


def test_each_day_is_independent_of_other_days() -> None:
    day_a = np.tile(np.linspace(-2, 2, 1001)[:, None], (1, 127))
    before = transform_feature_day(day_a).values.copy()
    _ = transform_feature_day(day_a * 1e6 + 7)
    after = transform_feature_day(day_a).values
    np.testing.assert_array_equal(before, after)


def test_tail_diagnostics_fractional_ties_and_degenerate_denominator() -> None:
    diag = tail_diagnostics([0, 0, 1, 1, 10, 10, np.nan])
    assert diag["finite_count"] == 6
    assert diag["quantiles"]["q50"] == 1.0
    assert diag["robust_z_exceedance"]["5.0"]["count"] == 2
    assert diag["industry_concentration_status"] == "not_run_source_contract_absent"
    degenerate = tail_diagnostics(np.ones(20))
    assert degenerate["tail_contribution"]["top_0.001"]["status"] == "degenerate_denominator"


def test_concentration_summary() -> None:
    result = aggregate_concentration({"a": 2.0, "b": 1.0, "c": 1.0})
    assert result["hhi"] == pytest.approx(0.375)
    assert result["effective_n"] == pytest.approx(8 / 3)
    assert result["top1_share"] == 0.5
    assert result["top5_share"] == 1.0
