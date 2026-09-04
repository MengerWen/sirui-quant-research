from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts/select_l1_calibration_dates_by_regime.py"
DATE_SET = (
    REPO_ROOT
    / "因子"
    / "algobench"
    / "configs"
    / "open5m_calibration_dates_l1_regime_2024_2026q2_v1.txt"
)


def _load():
    spec = importlib.util.spec_from_file_location("l1_regime_selector", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _daily_metrics(start: str = "2023-09-01", periods: int = 420) -> pd.DataFrame:
    dates = pd.bdate_range(start, periods=periods)
    phase = np.linspace(0.0, 12.0 * np.pi, periods)
    returns = 0.002 * np.sin(phase) + 0.001 * np.cos(phase * 0.37)
    return pd.DataFrame(
        {
            "date": dates.strftime("%Y-%m-%d"),
            "stock_rows": 2800,
            "valid_stock_count": 2750,
            "ew_return": returns,
            "advance_share": np.clip(0.5 + 25.0 * returns, 0.05, 0.95),
            "return_dispersion": 0.015 + 0.006 * (1.0 + np.sin(phase * 0.61)),
            "mean_intraday_range": 0.02 + 0.008 * (1.0 + np.cos(phase * 0.43)),
            "total_turnover": 2.0e11 * (1.0 + 0.25 * np.sin(phase * 0.29)),
            "total_num_trades": 1.2e7 * (1.0 + 0.20 * np.cos(phase * 0.31)),
            "total_volume": 3.0e10 * (1.0 + 0.15 * np.sin(phase * 0.23)),
        }
    )


def test_hamilton_quotas_match_frozen_601_day_quarter_contract() -> None:
    selector = _load()
    counts = {
        "2024Q1": 58,
        "2024Q2": 59,
        "2024Q3": 64,
        "2024Q4": 61,
        "2025Q1": 57,
        "2025Q2": 60,
        "2025Q3": 66,
        "2025Q4": 60,
        "2026Q1": 56,
        "2026Q2": 60,
    }

    quotas = selector.hamilton_quotas(counts, target=200)

    assert quotas == {
        "2024Q1": 19,
        "2024Q2": 20,
        "2024Q3": 21,
        "2024Q4": 20,
        "2025Q1": 19,
        "2025Q2": 20,
        "2025Q3": 22,
        "2025Q4": 20,
        "2026Q1": 19,
        "2026Q2": 20,
    }


def test_regime_features_use_only_prior_dates() -> None:
    selector = _load()
    metrics = _daily_metrics()
    target_start = metrics.loc[100, "date"]
    target_end = metrics.loc[300, "date"]

    baseline = selector.derive_regime_features(
        metrics, target_start=target_start, target_end=target_end
    )
    changed = metrics.copy()
    current_index = 180
    current_date = changed.loc[current_index, "date"]
    next_date = changed.loc[current_index + 1, "date"]
    changed.loc[current_index, "ew_return"] = 0.50
    changed.loc[current_index, "advance_share"] = 1.0
    changed.loc[current_index, "total_turnover"] *= 100.0
    revised = selector.derive_regime_features(
        changed, target_start=target_start, target_end=target_end
    )

    columns = selector.STATE_FEATURES
    pd.testing.assert_series_equal(
        baseline.set_index("date").loc[current_date, list(columns)],
        revised.set_index("date").loc[current_date, list(columns)],
    )
    assert not np.allclose(
        baseline.set_index("date").loc[next_date, list(columns)].to_numpy(float),
        revised.set_index("date").loc[next_date, list(columns)].to_numpy(float),
    )


def test_selector_returns_exact_balanced_count_and_reproducible_dates() -> None:
    selector = _load()
    metrics = _daily_metrics(periods=500)
    features = selector.derive_regime_features(
        metrics,
        target_start=metrics.loc[120, "date"],
        target_end=metrics.loc[479, "date"],
    )
    target = len(features) // 3

    first = selector.select_market_regime_dates(features, target_count=target)
    second = selector.select_market_regime_dates(features, target_count=target)

    json.dumps(first, ensure_ascii=False, allow_nan=False)
    assert first["selected_dates"] == second["selected_dates"]
    assert len(first["selected_dates"]) == target
    assert len(set(first["selected_dates"])) == target
    selected = pd.DataFrame(first["selected_rows"])
    assert selected["date"].min() >= features["date"].min()
    assert selected["date"].max() <= features["date"].max()
    assert selected.groupby("quarter").size().to_dict() == first["quarter_quotas"]
    assert selected.groupby("month").size().to_dict() == first["month_quotas"]
    for dimension in selector.STATE_DIMENSIONS:
        assert set(features[f"{dimension}_state"]) == set(
            selected[f"{dimension}_state"]
        )


def test_query_contract_reads_only_xshe_l1_daily_aggregates() -> None:
    selector = _load()

    sql = selector.sql_daily_market_metrics(start="2023-09-01", end="2026-06-30")

    assert "FROM daily_bar" in sql
    assert "exchange = 'XSHE'" in sql
    assert "GROUP BY `date`" in sql
    assert (
        "order_book_id REGEXP "
        "'^(000|001|002|003|300|301)[0-9]{3}[.]XSHE$'"
    ) in sql
    assert "factor" not in sql.lower()
    assert "return_label" not in sql.lower()


def test_frozen_real_l1_date_set_is_complete_and_identified() -> None:
    payload = DATE_SET.read_bytes()
    dates = payload.decode("utf-8").splitlines()

    assert len(dates) == 200
    assert len(set(dates)) == 200
    assert dates == sorted(dates)
    assert dates[0] == "2024-01-03"
    assert dates[-1] == "2026-06-30"
    assert hashlib.sha256(payload).hexdigest() == (
        "1ec2a1bfb58b51d02d8b3a707dad761ff56c505201bd85d9abec5f7a0b0cbf39"
    )
