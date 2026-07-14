from __future__ import annotations

import numpy as np
import pandas as pd
from scipy import stats

import algobench.evalv2.timescale as timescale_module
from algobench.evalv2.registry import FactorEntry
from algobench.evalv2.report import _l3_pass
from algobench.evalv2.timescale import (
    allowed_timescale_evidence,
    dist_distance,
    interarrival_distribution,
    lifetime_distribution,
    placebo_pvalue,
    timescale_profile,
)


def test_lifetime_distribution_captures_short_vs_long_difference():
    high = _orders([0, 100, 200, 300, 400], life_ms=[100, 120, 90, 110, 80], start_id=0)
    base = _orders([500, 600, 700, 800, 900], life_ms=[5000, 5200, 5100, 5300, 5400], start_id=10)

    result = dist_distance(lifetime_distribution(high), lifetime_distribution(base), log_scale=True)

    assert float(result["ks"]) > 0.9
    assert result["median_high"] < result["median_base"]


def test_identical_lifetime_distribution_is_not_significant_under_permutation():
    all_orders = _orders(list(range(0, 20_000, 200)), life_ms=[1000] * 100)
    high = all_orders.iloc[::2].copy()

    result = placebo_pvalue(
        all_orders,
        high,
        dimension="lifetime",
        observed=0.0,
        params={"ts_permutation_n": 40, "ts_log_scale": True},
        rng=np.random.default_rng(7),
    )

    assert result["placebo_n"] > 0
    assert float(result["ts_pvalue"]) > 0.5


def test_ks_and_wasserstein_match_scipy_wrapper():
    high = np.array([0.1, 0.2, 0.3, 0.4])
    base = np.array([1.0, 1.2, 1.4, 1.6])

    result = dist_distance(high, base, log_scale=False)

    assert float(result["ks"]) == float(stats.ks_2samp(high, base).statistic)
    assert float(result["wasserstein"]) == float(stats.wasserstein_distance(high, base))


def test_log_scale_changes_wasserstein_not_ks_for_positive_values():
    high = np.array([0.1, 0.2, 0.3, 0.4])
    base = np.array([10.0, 20.0, 30.0, 40.0])

    raw = dist_distance(high, base, log_scale=False)
    logged = dist_distance(high, base, log_scale=True)

    assert float(raw["ks"]) == float(logged["ks"])
    assert float(raw["wasserstein"]) != float(logged["wasserstein"])


def test_permutation_detects_large_within_day_lifetime_split():
    high = _orders(list(range(0, 10_000, 200)), life_ms=[100] * 50, start_id=0)
    base = _orders(list(range(10_000, 20_000, 200)), life_ms=[5000] * 50, start_id=100)
    all_orders = pd.concat([high, base], ignore_index=True)
    observed = dist_distance(lifetime_distribution(high), lifetime_distribution(base), log_scale=True)["ks"]

    result = placebo_pvalue(
        all_orders,
        high,
        dimension="lifetime",
        observed=float(observed),
        params={"ts_permutation_n": 80, "ts_log_scale": True},
        rng=np.random.default_rng(9),
    )

    assert 0.0 <= float(result["ts_pvalue"]) <= 1.0
    assert float(result["ts_pvalue"]) < 0.05


def test_cancel_lifetime_feature_disables_lifetime_dimension():
    entry = _entry(features_used=("cancel_lifetime",))

    allowed = allowed_timescale_evidence(entry)

    assert "lifetime" not in allowed
    assert "interarrival" in allowed


def test_both_timescale_dimensions_can_be_excluded_by_circularity():
    entry = _entry(features_used=("cancel_lifetime", "interarrival_time"))

    allowed = allowed_timescale_evidence(entry)

    assert allowed == set()


def test_interarrival_distribution_stays_within_stock_day_groups():
    day1 = _orders([0, 1000, 2000], start_id=0)
    day2 = _orders([0, 10_000], date="2024-01-03", start_id=10)
    values = interarrival_distribution(pd.concat([day1, day2], ignore_index=True))

    assert sorted(values.tolist()) == [1.0, 1.0, 10.0]


def test_empty_orderflow_returns_na_profile_not_crash():
    profile = timescale_profile(pd.DataFrame(), params={})

    assert profile["n_orders"] == 0
    assert profile["life_values_json"] == "[]"


def test_summary_uses_significant_interarrival_pvalue_for_l3(monkeypatch):
    row = _summary_with_pvalues(monkeypatch, life_pvalue=0.317, intarr_pvalue=0.024)

    assert row["ts_pvalue"] == 0.024
    assert row["ts_distinguishable"] is True
    assert _l3_pass(pd.Series(row), 0.05) is True


def test_summary_uses_smaller_nonsignificant_pvalue_without_passing_l3(monkeypatch):
    row = _summary_with_pvalues(monkeypatch, life_pvalue=0.317, intarr_pvalue=0.124)

    assert row["ts_pvalue"] == 0.124
    assert row["ts_distinguishable"] is False
    assert _l3_pass(pd.Series(row), 0.05) is False


def test_summary_primary_pvalue_excludes_blocked_dimension(monkeypatch):
    allowed = allowed_timescale_evidence(_entry(features_used=("cancel_lifetime",)))
    row = _summary_with_pvalues(
        monkeypatch,
        life_pvalue=0.001,
        intarr_pvalue=0.04,
        allowed=allowed,
    )

    assert allowed == {"interarrival"}
    assert row["ts_pvalue"] == 0.04
    assert row["ts_distinguishable"] is True


def _summary_with_pvalues(
    monkeypatch,
    *,
    life_pvalue: float,
    intarr_pvalue: float,
    allowed: set[str] | None = None,
) -> dict[str, object]:
    pvalues = {"lifetime": life_pvalue, "interarrival": intarr_pvalue}

    def fake_dimension_summary(prefix, dimension, *_args, **_kwargs):
        return {f"ts_{prefix}_pvalue": pvalues[dimension]}

    monkeypatch.setattr(timescale_module, "_dimension_summary", fake_dimension_summary)
    high = _orders(list(range(30)), start_id=0)
    base = _orders(list(range(30, 60)), start_id=100)
    return timescale_module._summary_row(
        _entry(features_used=()),
        high,
        base,
        {},
        {},
        allowed if allowed is not None else {"lifetime", "interarrival"},
        params={"ts_min_orders_each_side": 30, "ts_distinct_pvalue": 0.05},
        rng=np.random.default_rng(13),
    )


def _entry(features_used: tuple[str, ...]) -> FactorEntry:
    return FactorEntry(
        name="fixture",
        method_family="fixture",
        claimed_class="generic",
        claimed_mechanism="fixture",
        scale="stock_day",
        direction="high_is_more",
        features_used=features_used,
        cost_tier="lite",
    )


def _orders(
    offsets_ms: list[int],
    *,
    life_ms: list[int] | None = None,
    date: str = "2024-01-02",
    start_id: int = 0,
) -> pd.DataFrame:
    base = pd.Timestamp(f"{date} 09:30:00")
    if life_ms is None:
        life_ms = [500] * len(offsets_ms)
    return pd.DataFrame(
        {
            "code": "000001",
            "date": date,
            "order_id": range(start_id, start_id + len(offsets_ms)),
            "side": ["B"] * len(offsets_ms),
            "submit_ts": [base + pd.Timedelta(milliseconds=ms) for ms in offsets_ms],
            "life_ms": life_ms,
            "submit_qty": [100] * len(offsets_ms),
        }
    )
