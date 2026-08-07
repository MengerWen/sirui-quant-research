from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from algobench.interday_count_comparison import (
    ComparisonPeriod,
    LABEL_D2_OPEN,
    LABEL_D2_VWAP_3M,
    assemble_interday_labels,
    collapse_l1_boundary_snapshots,
    daily_cross_sectional_ics,
    load_count_factor_metadata,
    next_trading_date_map,
    summarise_daily_ics,
)


REPO_ROOT = Path(__file__).resolve().parents[3]
REGISTRY = REPO_ROOT / "PLAN" / "factor_preregister_2026q2_intraday_feasibility_v4.yaml"


def test_count_registry_selects_all_and_only_c_factors() -> None:
    metadata = load_count_factor_metadata(REGISTRY)

    assert len(metadata) == 55
    assert metadata["record_id"].nunique() == 55
    assert metadata["formal_column"].nunique() == 55
    assert set(metadata["aggregation"]) == {"count"}
    assert metadata["short_alias"].str.endswith("_c").all()
    assert metadata["formal_column"].str.contains("__win_0930_0933__", regex=False).all()
    assert metadata["formal_column"].str.endswith("__count").all()


def test_next_trading_date_uses_exchange_calendar_not_panel_adjacency() -> None:
    mapping = next_trading_date_map(
        ["2026-04-03", "2026-04-08"],
        ["2026-04-03", "2026-04-07", "2026-04-08"],
    )

    assert mapping == {"2026-04-03": "2026-04-07", "2026-04-08": None}


def test_l1_boundary_collapse_differences_cumulative_snapshot_fields() -> None:
    raw = pd.DataFrame(
        {
            "code": ["000001", "000001"],
            "date": ["2026-04-01", "2026-04-01"],
            "boundary": ["start_pre", "end_pre"],
            "last_px": [100000, 102000],
            "open_px": [100000, 100000],
            "cum_vol": [100, 600],
            "cum_amt": [1000.0, 6080.0],
        }
    )

    result = collapse_l1_boundary_snapshots(raw)

    assert len(result) == 1
    assert result.at[0, "code"] == "000001"
    assert result.at[0, "date"] == "2026-04-01"
    assert result.at[0, "price_l1_0933_close_raw"] == pytest.approx(10.2)
    assert result.at[0, "price_l1_open_raw"] == pytest.approx(10.0)
    assert result.at[0, "volume_l1_0930_0933"] == 500
    assert result.at[0, "price_l1_vwap0930_0933_raw"] == pytest.approx(10.16)


def test_interday_labels_adjust_both_l1_intraday_prices() -> None:
    panel_keys = pd.DataFrame(
        {
            "code": ["000001", "000002"],
            "date": ["2026-04-01", "2026-04-01"],
        }
    )
    prices = pd.DataFrame(
        {
            "code": ["000001", "000001", "000002", "000002"],
            "date": ["2026-04-01", "2026-04-02"] * 2,
            "open_adj": [10.0, 10.8, 20.0, 21.0],
            "is_suspended": [False, False, False, True],
            "adjustment_factor": [1.0, 1.2, 2.0, 2.0],
        }
    )
    l1_3m = pd.DataFrame(
        {
            "code": ["000001", "000001", "000002", "000002"],
            "date": ["2026-04-01", "2026-04-02"] * 2,
            "price_l1_0933_close_raw": [10.0, 9.6, 20.0, np.nan],
            "price_l1_open_raw": [10.0, 9.0, 20.0, 10.5],
            "price_l1_vwap0930_0933_raw": [10.1, 9.5, 20.1, 10.5],
        }
    )

    labels = assemble_interday_labels(
        panel_keys,
        prices,
        l1_3m,
        {"2026-04-01": "2026-04-02"},
    ).set_index("code")

    assert labels.at["000001", "price_d1_l1_0933_close"] == pytest.approx(10.0)
    assert labels.at["000001", "price_d2_l1_vwap0930_0933"] == pytest.approx(11.4)
    assert labels.at["000001", LABEL_D2_OPEN] == pytest.approx(0.08)
    assert labels.at["000001", LABEL_D2_VWAP_3M] == pytest.approx(0.14)
    assert np.isnan(labels.at["000002", LABEL_D2_OPEN])
    assert np.isnan(labels.at["000002", LABEL_D2_VWAP_3M])


def test_summary_places_ic_rank_ic_icir_together_and_keeps_aliases() -> None:
    dates = ["2026-04-01", "2026-04-02", "2026-04-03"]
    daily = pd.DataFrame(
        {
            "date": dates,
            "label": [LABEL_D2_OPEN] * 3,
            "record_id": ["f01_default_v1_count"] * 3,
            "short_alias": ["f01_cancel_c"] * 3,
            "formal_column": ["factor__count"] * 3,
            "aggregation": ["count"] * 3,
            "factor_count": [100, 100, 100],
            "n": [90, 80, 70],
            "pearson_ic": [0.10, 0.20, 0.30],
            "rank_ic": [0.05, 0.10, 0.15],
        }
    )

    summary = summarise_daily_ics(
        daily,
        [ComparisonPeriod("test", "2026-04-01", "2026-04-03")],
    )

    columns = summary.columns.tolist()
    start = columns.index("IC")
    assert columns[start : start + 3] == ["IC", "Rank_IC", "ICIR"]
    assert summary.at[0, "IC"] == pytest.approx(0.2)
    assert summary.at[0, "mean_pearson"] == pytest.approx(summary.at[0, "IC"])
    assert summary.at[0, "Rank_IC"] == pytest.approx(0.1)
    assert summary.at[0, "ICIR"] == pytest.approx(2.0)
    assert summary.at[0, "icir_raw"] == pytest.approx(summary.at[0, "ICIR"])
    assert summary.at[0, "aggregation"] == "count"


def test_daily_ic_uses_pearson_for_ic_and_spearman_for_rank_ic() -> None:
    codes = [f"{value:06d}" for value in range(1, 31)]
    factor = np.arange(30, dtype=float)
    nonlinear = factor**3
    panel = pd.DataFrame(
        {"code": codes, "date": "2026-04-01", "factor__count": factor}
    )
    labels = pd.DataFrame(
        {
            "code": codes,
            "date": "2026-04-01",
            LABEL_D2_OPEN: nonlinear,
            LABEL_D2_VWAP_3M: -nonlinear,
        }
    )
    metadata = pd.DataFrame(
        {
            "record_id": ["f01_default_v1_count"],
            "short_alias": ["f01_cancel_c"],
            "formal_column": ["factor__count"],
            "aggregation": ["count"],
        }
    )

    daily = daily_cross_sectional_ics(panel, labels, metadata)
    opened = daily.set_index("label").loc[LABEL_D2_OPEN]
    assert opened["rank_ic"] == pytest.approx(1.0)
    assert 0.8 < opened["pearson_ic"] < 1.0


def test_daily_ic_accepts_an_existing_third_target_without_rebuilding_labels() -> None:
    third = "ret_intraday_vwap_0944_0945_from_d1_0933_last"
    codes = [f"{value:06d}" for value in range(1, 31)]
    factor = np.arange(30, dtype=float)
    panel = pd.DataFrame(
        {"code": codes, "date": "2026-04-01", "factor__count": factor}
    )
    labels = pd.DataFrame(
        {
            "code": codes,
            "date": "2026-04-01",
            LABEL_D2_OPEN: factor,
            LABEL_D2_VWAP_3M: -factor,
            third: factor[::-1],
        }
    )
    metadata = pd.DataFrame(
        {
            "record_id": ["f01_default_v1_count"],
            "short_alias": ["f01_cancel_c"],
            "formal_column": ["factor__count"],
            "aggregation": ["count"],
        }
    )

    daily = daily_cross_sectional_ics(
        panel,
        labels,
        metadata,
        label_columns=(LABEL_D2_OPEN, LABEL_D2_VWAP_3M, third),
    )

    assert set(daily["label"]) == {LABEL_D2_OPEN, LABEL_D2_VWAP_3M, third}
    assert daily.set_index("label").at[third, "rank_ic"] == pytest.approx(-1.0)
