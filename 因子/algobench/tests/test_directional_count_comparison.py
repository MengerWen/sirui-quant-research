from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from algobench.directional_count_comparison import (
    daily_side_statistics,
    derive_directional_count_panel,
    directional_factor_metadata,
    required_directional_source_columns,
)


def _metadata() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "record_id": "f01_default_v1_count",
                "base_factor_id": "f01",
                "specification_id": "f01_default_v1",
                "short_alias": "f01_cancel_c",
                "aggregation": "count",
                "formal_column": "factor_source_count",
                "source_formal_column": "factor_source_count",
            }
        ]
    )


def _panel() -> pd.DataFrame:
    prefix = "diag__f01_default_v1"
    return pd.DataFrame(
        {
            "code": ["000001", "000002", "000003"],
            "date": ["2026-04-01"] * 3,
            "factor_source_count": [0.5, 0.25, 0.0],
            f"{prefix}__share_count": [0.5, 0.25, 0.0],
            f"{prefix}__coverage_count": [0.8, 0.5, 1.0],
            f"{prefix}__activity_count": [4.0, 1.0, 0.0],
            f"{prefix}__activity_count_buy": [3.0, 0.25, 0.0],
            f"{prefix}__activity_count_sell": [1.0, 0.75, 0.0],
            f"{prefix}__activity_count_unknown_side": [0.0, 0.0, 0.0],
            f"{prefix}__positive_activity_order_count_buy": [3.0, 1.0, 0.0],
            f"{prefix}__positive_activity_order_count_sell": [1.0, 1.0, 0.0],
            f"{prefix}__positive_activity_order_count_unknown_side": [0.0, 0.0, 0.0],
            f"{prefix}__determinable_total_count": [8.0, 4.0, 5.0],
            f"{prefix}__determinable_total_count_buy": [5.0, 2.0, 2.0],
            f"{prefix}__determinable_total_count_sell": [3.0, 2.0, 3.0],
            f"{prefix}__determinable_total_count_unknown_side": [0.0, 0.0, 0.0],
            f"{prefix}__window_total_count": [10.0, 8.0, 5.0],
            f"{prefix}__window_total_count_buy": [6.0, 3.0, 2.0],
            f"{prefix}__window_total_count_sell": [4.0, 5.0, 3.0],
            f"{prefix}__window_total_count_unknown_side": [0.0, 0.0, 0.0],
        }
    )


def test_directional_panel_known_answers_and_identities() -> None:
    result, audit = derive_directional_count_panel(_panel(), _metadata())

    assert result["f01_cancel_c_all"].tolist() == pytest.approx([0.4, 0.125, 0.0])
    assert result["f01_cancel_c_buy_all"].tolist() == pytest.approx(
        [0.3, 0.03125, 0.0]
    )
    assert result["f01_cancel_c_sell_all"].tolist() == pytest.approx(
        [0.1, 0.09375, 0.0]
    )
    assert result["f01_cancel_c_signed_trace_all"].tolist() == pytest.approx(
        [0.2, -0.0625, 0.0]
    )
    one = result["f01_cancel_c_one_sidedness"]
    assert one.iloc[:2].tolist() == pytest.approx([0.5, 0.5])
    assert np.isnan(one.iloc[2])
    assert result["ordinary_order_side_imbalance"].tolist() == pytest.approx(
        [0.2, -0.25, -0.2]
    )
    assert audit["unknown_activity_sum_across_factors"] == 0.0
    assert max(audit["max_abs_identity_error"].values()) < 1e-12


def test_directional_metadata_and_required_columns() -> None:
    variants = directional_factor_metadata(_metadata())
    assert variants["factor_variant"].tolist() == [
        "total",
        "buy",
        "sell",
        "signed_trace",
        "one_sidedness",
    ]
    columns = required_directional_source_columns(_metadata())
    assert "diag__f01_default_v1__activity_count_buy" in columns
    assert "diag__f01_default_v1__window_total_count_sell" in columns


def test_directional_metadata_must_be_nonempty_count_records() -> None:
    with pytest.raises(ValueError, match="factor metadata is empty"):
        directional_factor_metadata(_metadata().iloc[0:0])

    metadata = _metadata()
    metadata.loc[0, "aggregation"] = "sum"
    with pytest.raises(ValueError, match="non-count"):
        directional_factor_metadata(metadata)


def test_directional_derivation_rejects_unknown_side_and_broken_identity() -> None:
    panel = _panel()
    panel.loc[0, "diag__f01_default_v1__activity_count_unknown_side"] = 0.5
    with pytest.raises(ValueError, match="activity side sum"):
        derive_directional_count_panel(panel, _metadata())


def test_directional_derivation_rejects_infinite_and_impossible_counts() -> None:
    prefix = "diag__f01_default_v1"
    panel = _panel()
    panel.loc[0, f"{prefix}__activity_count"] = np.inf
    with pytest.raises(ValueError, match="infinite values"):
        derive_directional_count_panel(panel, _metadata())

    panel = _panel()
    panel.loc[0, "factor_source_count"] = 4.5 / 8.0
    panel.loc[0, f"{prefix}__share_count"] = 4.5 / 8.0
    panel.loc[0, f"{prefix}__activity_count"] = 4.5
    panel.loc[0, f"{prefix}__activity_count_buy"] = 3.5
    with pytest.raises(ValueError, match="activity exceeds positive-order count"):
        derive_directional_count_panel(panel, _metadata())

    panel = _panel()
    panel.loc[0, f"{prefix}__positive_activity_order_count_buy"] = 6.0
    with pytest.raises(ValueError, match="buy positive-order count exceeds determinable"):
        derive_directional_count_panel(panel, _metadata())

    panel = _panel()
    panel.loc[0, "diag__f01_default_v1__window_total_count_unknown_side"] = 1.0
    panel.loc[0, "diag__f01_default_v1__window_total_count_sell"] = 3.0
    with pytest.raises(ValueError, match="unknown-side"):
        derive_directional_count_panel(panel, _metadata())


def test_directional_derivation_coalesces_window_when_one_factor_is_unavailable() -> None:
    metadata = _metadata()
    second = metadata.iloc[0].copy()
    second["record_id"] = "f02_default_v1_count"
    second["base_factor_id"] = "f02"
    second["specification_id"] = "f02_default_v1"
    second["short_alias"] = "f02_unavailable_c"
    second["formal_column"] = "factor_source_count_f02"
    metadata = pd.concat([metadata, second.to_frame().T], ignore_index=True)
    panel = _panel()
    panel["factor_source_count_f02"] = np.nan
    for column in list(panel.columns):
        if column.startswith("diag__f01_default_v1__"):
            panel[column.replace("f01_default_v1", "f02_default_v1")] = np.nan

    result, audit = derive_directional_count_panel(panel, metadata)

    assert result["window_total_count"].tolist() == [10.0, 8.0, 5.0]
    assert result["f02_unavailable_c_all"].isna().all()
    assert audit["window_side_totals_unified"] is True


def test_directional_derivation_allows_machine_scale_sum_order_error() -> None:
    panel = _panel()
    prefix = "diag__f01_default_v1"
    panel.loc[0, "factor_source_count"] = 1.0000000000005
    panel.loc[0, f"{prefix}__share_count"] = 1.0000000000005
    panel.loc[0, f"{prefix}__coverage_count"] = 1.0
    panel.loc[0, f"{prefix}__activity_count"] = 1000.0000000005
    panel.loc[0, f"{prefix}__activity_count_buy"] = 600.0
    panel.loc[0, f"{prefix}__activity_count_sell"] = 400.0
    panel.loc[0, f"{prefix}__positive_activity_order_count_buy"] = 600.0
    panel.loc[0, f"{prefix}__positive_activity_order_count_sell"] = 400.0
    panel.loc[0, f"{prefix}__determinable_total_count"] = 1000.0
    panel.loc[0, f"{prefix}__determinable_total_count_buy"] = 600.0
    panel.loc[0, f"{prefix}__determinable_total_count_sell"] = 400.0
    panel.loc[0, f"{prefix}__window_total_count"] = 1000.0
    panel.loc[0, f"{prefix}__window_total_count_buy"] = 600.0
    panel.loc[0, f"{prefix}__window_total_count_sell"] = 400.0

    result, _ = derive_directional_count_panel(panel, _metadata())

    assert result.loc[0, "f01_cancel_c_all"] == pytest.approx(1.0)


def test_directional_derivation_preserves_fully_unobservable_rows_as_nan() -> None:
    panel = _panel()
    diagnostic_columns = [column for column in panel if column.startswith("diag__")]
    panel.loc[0, ["factor_source_count", *diagnostic_columns]] = np.nan

    result, audit = derive_directional_count_panel(panel, _metadata())

    assert result.loc[0, "f01_cancel_c_all"] != result.loc[0, "f01_cancel_c_all"]
    assert np.isnan(result.loc[0, "ordinary_order_side_imbalance"])
    assert audit["recoverable_source_rows"] == 2
    assert audit["unrecoverable_source_rows"] == 1


def test_directional_derivation_rejects_evidence_without_window_denominator() -> None:
    panel = _panel()
    window_columns = [column for column in panel if "__window_total_count" in column]
    panel.loc[0, window_columns] = np.nan

    with pytest.raises(ValueError, match="coverage != determinable / window"):
        derive_directional_count_panel(panel, _metadata())


def test_daily_side_statistics_known_answers() -> None:
    result = daily_side_statistics(_panel(), _metadata()).iloc[0]
    assert result["activity_count_buy_sum"] == pytest.approx(3.25)
    assert result["activity_count_sell_sum"] == pytest.approx(1.75)
    assert result["coverage_buy_order_weighted"] == pytest.approx(9.0 / 11.0)
    assert result["coverage_sell_order_weighted"] == pytest.approx(8.0 / 12.0)
