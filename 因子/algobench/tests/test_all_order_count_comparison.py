from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from algobench.all_order_count_comparison import (
    comparison_by_denominator,
    coverage_weighted_moments,
    daily_coverage_statistics,
    derive_all_order_count_panel,
    derived_column_names,
    diagnostic_prefix,
    q2_coverage_attribution,
    required_source_columns,
    summarise_coverage_statistics,
    variant_factor_metadata,
)


def _metadata() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "record_id": "f01_default_v1_count",
                "base_factor_id": "f01",
                "specification_id": "default_v1",
                "short_alias": "f01_cancel_c",
                "aggregation": "count",
                "formal_column": "formal_f01",
                "source_formal_column": "source_f01",
            },
            {
                "record_id": "f52_default_v1_count",
                "base_factor_id": "f52",
                "specification_id": "default_v1",
                "short_alias": "f52_long_c",
                "aggregation": "count",
                "formal_column": "formal_f52",
                "source_formal_column": "source_f52",
            },
        ]
    )


def _panel() -> pd.DataFrame:
    frame = pd.DataFrame(
        {
            "code": ["000001", "000002", "000003"],
            "date": ["2026-04-01"] * 3,
            "formal_f01": [0.5, 0.25, np.nan],
            "formal_f52": [0.5, 0.25, 0.0],
        }
    )
    values = {
        "f01_default_v1": {
            "share_count": [0.5, 0.25, np.nan],
            "coverage_count": [0.8, 0.5, 0.0],
            "activity_count": [4.0, 1.0, 0.0],
            "determinable_total_count": [8.0, 4.0, 0.0],
            "window_total_count": [10.0, 8.0, 5.0],
        },
        "f52_default_v1": {
            "share_count": [0.5, 0.25, 0.0],
            "coverage_count": [0.2, 0.25, 0.4],
            "activity_count": [1.0, 0.5, 0.0],
            "determinable_total_count": [2.0, 2.0, 2.0],
            "window_total_count": [10.0, 8.0, 5.0],
        },
    }
    for prefix, diagnostics in values.items():
        for suffix, column in diagnostics.items():
            frame[f"diag__{prefix}__{suffix}"] = column
    return frame


def test_column_rendering_and_minimal_sources() -> None:
    assert diagnostic_prefix("f01_default_v1_count") == "diag__f01_default_v1"
    assert derived_column_names("f01_cancel_c") == {
        "c_cond": "f01_cancel_c_cond",
        "c_all": "f01_cancel_c_all",
        "coverage_count": "f01_cancel_coverage_count",
    }
    columns = required_source_columns(_metadata())
    assert "formal_f01" in columns
    assert "diag__f52_default_v1__window_total_count" in columns
    assert len(columns) == 14


def test_derivation_preserves_cond_and_uses_unified_all_order_denominator() -> None:
    result, audit = derive_all_order_count_panel(_panel(), _metadata())

    assert result["f01_cancel_c_cond"].tolist()[:2] == [0.5, 0.25]
    np.testing.assert_allclose(
        result["f01_cancel_c_all"], [0.4, 0.125, 0.0], equal_nan=True
    )
    np.testing.assert_allclose(
        result["f52_long_c_all"], [0.1, 0.0625, 0.0], equal_nan=True
    )
    np.testing.assert_allclose(
        result["f52_long_c_cond"] * result["f52_long_coverage_count"],
        result["f52_long_c_all"],
        equal_nan=True,
    )
    assert result["window_total_count"].tolist() == [10.0, 8.0, 5.0]
    assert audit["window_total_count_unified"] is True
    assert audit["factor_count"] == 2
    assert audit["zero_determinable_positive_window_factor_rows"] == 1


def test_derivation_rejects_factor_specific_window_denominator() -> None:
    panel = _panel()
    panel.loc[0, "diag__f52_default_v1__window_total_count"] = 11.0
    panel.loc[0, "diag__f52_default_v1__coverage_count"] = 2.0 / 11.0

    with pytest.raises(ValueError, match="unified window_total_count differs"):
        derive_all_order_count_panel(panel, _metadata())


def test_derivation_rejects_broken_activity_identity() -> None:
    panel = _panel()
    panel.loc[0, "diag__f01_default_v1__activity_count"] = 3.0

    with pytest.raises(ValueError, match="c_cond != activity_count"):
        derive_all_order_count_panel(panel, _metadata())


def test_derivation_rejects_infinite_diagnostics() -> None:
    panel = _panel()
    panel.loc[0, "diag__f01_default_v1__activity_count"] = np.inf

    with pytest.raises(ValueError, match="infinite values"):
        derive_all_order_count_panel(panel, _metadata())


def test_variant_metadata_and_coverage_summaries() -> None:
    metadata = _metadata()
    variants = variant_factor_metadata(
        metadata, variants=("c_cond", "c_all", "coverage_count")
    )
    assert len(variants) == 6
    assert set(variants["factor_variant"]) == {
        "c_cond",
        "c_all",
        "coverage_count",
    }
    derived, _ = derive_all_order_count_panel(_panel(), metadata)
    daily = daily_coverage_statistics(derived, metadata)
    summary = summarise_coverage_statistics(daily)
    assert len(summary) == 6
    q2_f01 = summary.loc[
        summary["period"].eq("2026q2")
        & summary["base_record_id"].eq("f01_default_v1_count")
    ].iloc[0]
    assert q2_f01["coverage_mean"] == pytest.approx((0.8 + 0.5 + 0.0) / 3)


def test_coverage_weighting_distinguishes_stock_days_from_orders() -> None:
    derived, _ = derive_all_order_count_panel(_panel(), _metadata())
    moments = coverage_weighted_moments(derived, _metadata()).set_index(
        "base_short_alias"
    )

    f01 = moments.loc["f01_cancel_c"]
    assert f01["coverage_stockday_sum"] / f01["coverage_stockday_n"] == pytest.approx(
        (0.8 + 0.5 + 0.0) / 3
    )
    assert f01["determinable_order_sum"] / f01["window_order_sum"] == pytest.approx(
        12.0 / 23.0
    )
    f52 = moments.loc["f52_long_c"]
    assert f52["determinable_order_sum"] / f52["window_order_sum"] == pytest.approx(
        6.0 / 23.0
    )


def test_denominator_comparison_keeps_ic_fields_and_q2_attribution() -> None:
    rows = []
    periods = ("2026q2", "2026_to_20260731", "2025_to_20260731")
    for period_index, period in enumerate(periods):
        for variant_index, variant in enumerate(("c_cond", "c_all")):
            rows.append(
                {
                    "period": period,
                    "label": "ret_d2_open_from_d1_l1_0933_close",
                    "base_record_id": "f01_default_v1_count",
                    "base_short_alias": "f01_cancel_c",
                    "factor_variant": variant,
                    "IC": 0.01 * (period_index + variant_index),
                    "Rank_IC": 0.02 * (period_index + variant_index),
                    "ICIR": 0.03 * (period_index + variant_index),
                    "n_days": 60,
                }
            )
    coverage = pd.DataFrame(
        [
            {
                "period": period,
                "base_record_id": "f01_default_v1_count",
                "coverage_mean": 0.8 - 0.1 * index,
                "coverage_std": 0.1,
                "coverage_observations": 100,
            }
            for index, period in enumerate(periods)
        ]
    )
    comparison = comparison_by_denominator(pd.DataFrame(rows), coverage)
    assert len(comparison) == 3
    np.testing.assert_allclose(
        comparison["delta_Rank_IC_all_minus_cond"], 0.02
    )
    attribution = q2_coverage_attribution(comparison)
    assert len(attribution) == 1
    assert attribution.iloc[0]["coverage_mean_q2_minus_full"] == pytest.approx(0.2)
