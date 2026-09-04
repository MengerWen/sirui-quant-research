from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from algobench.order_qty_distribution import (
    build_log_binned_distribution,
    build_qty_summary,
    build_remainder100_distribution,
    period_for_date,
    reduce_exact_counts,
    validate_distribution_bundle,
    weighted_qty_quantiles,
)


REPO_ROOT = Path(__file__).resolve().parents[3]
CONFIG = (
    REPO_ROOT
    / "因子/algobench/configs/open5m_order_qty_distribution_szse_2024_2026q2_v1.yaml"
)


def _daily_counts() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "date": ["2024-01-02", "2024-01-02", "2025-01-02", "2026-04-01"],
            "qty": [100, 200, 100, 500],
            "side": ["B", "S", "B", "S"],
            "ord_type": ["L", "L", "M", "L"],
            "board": ["main", "main", "chi_next", "chi_next"],
            "order_count": pd.Series([3, 2, 2, 3], dtype="int64"),
        }
    )


def test_config_freezes_the_descriptive_actual_only_contract() -> None:
    raw = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))

    assert raw["analysis_mode"] == "actual_only"
    assert raw["research_mode"] == "descriptive_only"
    assert raw["market"] == "mkt_szse"
    assert raw["date_range"] == {
        "start": "2024-01-01",
        "end": "2026-06-30",
        "expected_trading_days": 601,
        "period_date_counts": {"2024": 242, "2025": 243, "2026H1": 116},
    }
    assert raw["window"] == {
        "start": "09:30:00",
        "end_exclusive": "09:35:00",
    }
    assert raw["distribution"]["log10_bin_width"] == 0.05
    assert raw["distribution"]["min_supported_qty"] == 1
    assert raw["distribution"]["max_supported_qty"] == 1_000_000_000
    assert raw["report"]["top_exact_qty"] == 100
    assert raw["report"]["period_top_exact_qty"] == 30


def test_exact_distribution_conserves_counts_and_uses_deterministic_ties() -> None:
    result = reduce_exact_counts(_daily_counts())

    overall = result.loc[result["scope_type"].eq("all")].reset_index(drop=True)
    assert overall[["qty", "order_count", "qty_rank"]].to_dict("records") == [
        {"qty": 100, "order_count": 5, "qty_rank": 1},
        {"qty": 500, "order_count": 3, "qty_rank": 2},
        {"qty": 200, "order_count": 2, "qty_rank": 3},
    ]
    assert overall["order_count"].dtype == np.dtype("int64")
    assert overall["order_count"].sum() == 10
    assert overall["order_mass"].sum() == pytest.approx(1.0)
    assert overall["cumulative_mass"].tolist() == pytest.approx([0.5, 0.8, 1.0])

    for scope_type in ("period", "side", "board", "ord_type"):
        scoped = result.loc[result["scope_type"].eq(scope_type)]
        assert scoped.groupby("scope_value")["order_mass"].sum().eq(1.0).all()


def test_weighted_quantiles_use_order_counts_not_unique_qty_rows() -> None:
    counts = pd.DataFrame(
        {
            "qty": [10, 100, 1_000],
            "order_count": pd.Series([8, 1, 1], dtype="int64"),
        }
    )

    assert weighted_qty_quantiles(counts, [0.5, 0.9, 0.999]) == {
        "p50": 10,
        "p90": 100,
        "p99_9": 1_000,
    }


def test_log_bins_conserve_every_valid_order() -> None:
    counts = pd.DataFrame(
        {
            "date": ["2024-01-02"] * 4,
            "qty": [1, 10, 100, 1_000],
            "side": ["B", "B", "S", "S"],
            "ord_type": ["L"] * 4,
            "board": ["main"] * 4,
            "order_count": pd.Series([4, 3, 2, 1], dtype="int64"),
        }
    )

    result = build_log_binned_distribution(
        counts, np.asarray([1, 10, 100, 1_000, 1_001], dtype=np.int64)
    )
    overall = result.loc[result["scope_type"].eq("all")]

    assert overall["order_count"].sum() == 10
    assert overall["order_mass"].sum() == pytest.approx(1.0)
    assert overall["ccdf"].tolist() == pytest.approx([1.0, 0.6, 0.3, 0.1])
    assert overall.iloc[-1]["ccdf"] == pytest.approx(
        overall.iloc[-1]["order_mass"]
    )


def test_remainder100_splits_buy_and_sell_without_dropping_zero() -> None:
    counts = pd.DataFrame(
        {
            "date": ["2024-01-02"] * 4,
            "qty": [100, 150, 99, 200],
            "side": ["B", "B", "S", "S"],
            "ord_type": ["L"] * 4,
            "board": ["main"] * 4,
            "order_count": pd.Series([3, 1, 2, 4], dtype="int64"),
        }
    )

    result = build_remainder100_distribution(counts)

    assert result["order_count"].sum() == 10
    assert result.groupby("side")["order_mass"].sum().eq(1.0).all()
    assert result.loc[
        result["side"].eq("B") & result["remainder100"].eq(0), "order_count"
    ].item() == 3
    assert result.loc[
        result["side"].eq("S") & result["remainder100"].eq(0), "order_count"
    ].item() == 4


@pytest.mark.parametrize("bad_qty", [0, -1, 1.5, np.nan, 1_000_000_001])
def test_invalid_or_out_of_range_qty_fails_closed(bad_qty: float) -> None:
    counts = _daily_counts()
    counts["qty"] = counts["qty"].astype(object)
    counts.loc[0, "qty"] = bad_qty

    if bad_qty == 1_000_000_001:
        with pytest.raises(ValueError, match="cover"):
            build_log_binned_distribution(
                counts, np.asarray([1, 10, 1_000_000_001], dtype=np.int64)
            )
    else:
        with pytest.raises(ValueError, match="positive int64"):
            reduce_exact_counts(counts)


def test_period_boundaries_are_2024_2025_2026h1() -> None:
    assert period_for_date("2024-01-01") == "2024"
    assert period_for_date("2024-12-31") == "2024"
    assert period_for_date("2025-01-01") == "2025"
    assert period_for_date("2025-12-31") == "2025"
    assert period_for_date("2026-01-01") == "2026H1"
    assert period_for_date("2026-06-30") == "2026H1"
    for day in ("2023-12-31", "2026-07-01", "not-a-date"):
        with pytest.raises(ValueError, match="outside"):
            period_for_date(day)


def test_qty_summary_uses_frozen_weighted_statistics() -> None:
    summary = build_qty_summary(_daily_counts())
    overall = summary.loc[
        summary["scope_type"].eq("all") & summary["scope_value"].eq("all")
    ].iloc[0]

    assert overall["valid_order_count"] == 10
    assert overall["invalid_order_count"] == 0
    assert overall["unique_qty_count"] == 3
    assert overall["min_qty"] == 100
    assert overall["max_qty"] == 500
    assert overall["p50_qty"] == 100
    assert overall["p75_qty"] == 500
    assert overall["p99_9_qty"] == 500
    assert overall["divisible_100_mass"] == pytest.approx(1.0)
    assert overall["exact_100_mass"] == pytest.approx(0.5)
    assert overall["top_10_mass"] == pytest.approx(1.0)


def test_distribution_bundle_rejects_mass_loss() -> None:
    counts = _daily_counts()
    exact = reduce_exact_counts(counts)
    edges = np.asarray([1, 100, 200, 500, 501], dtype=np.int64)
    bundle = {
        "exact": exact,
        "log_bins": build_log_binned_distribution(counts, edges),
        "remainder100": build_remainder100_distribution(counts),
        "summary": build_qty_summary(exact),
    }

    assert validate_distribution_bundle(bundle) is None

    broken = {key: value.copy() for key, value in bundle.items()}
    broken["log_bins"].loc[
        broken["log_bins"]["scope_type"].eq("all").idxmax(), "order_count"
    ] -= 1
    with pytest.raises(ValueError, match="conservation"):
        validate_distribution_bundle(broken)
