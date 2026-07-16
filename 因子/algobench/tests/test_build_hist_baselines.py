from __future__ import annotations

import json

import pandas as pd
import pytest

from algobench.historical_baselines import (
    BaselineBuildConfig,
    build_hist_baselines,
    write_hist_baselines,
)


CONDITION = {
    "intraday_bucket": 0,
    "side": "B",
    "spread_bucket": "spread_1",
    "size_bucket": "size_small",
    "bbo_bucket": "bbo_touch",
}


def _activity_observations() -> pd.DataFrame:
    rows = []
    for date, code, rate in (
        ("2020-01-02", "000001", 1.0),
        ("2020-01-03", "000001", 3.0),
        ("2020-01-02", "000002", 5.0),
        ("2020-01-03", "000002", 7.0),
        # These target-day values must never enter their own baseline.
        ("2020-01-06", "000001", 999.0),
        ("2020-01-06", "000003", 999.0),
    ):
        rows.append(
            {
                "date": date,
                "code": code,
                "liquidity_group": "liq_1",
                "intraday_bucket": 0,
                "event_count": rate * 60.0,
                "bucket_seconds": 60.0,
            }
        )
    return pd.DataFrame(rows)


def _cancel_observations() -> pd.DataFrame:
    rows = []
    for date, seq, intensity in (
        ("2020-01-02", 11, 1.0),
        ("2020-01-03", 12, 3.0),
        ("2020-01-06", 13, 999.0),
    ):
        rows.append(
            {
                "date": date,
                "code": "000001",
                "liquidity_group": "liq_1",
                "order_id": 1,
                "cancel_seq": seq,
                "cancel_intensity": intensity,
                **CONDITION,
            }
        )
    return pd.DataFrame(rows)


def _lifetime_observations() -> pd.DataFrame:
    rows = []
    for order_id, lifetime in enumerate((1.0, 2.0, 3.0), start=1):
        rows.append(
            {
                "date": "2020-01-02",
                "code": "000001",
                "liquidity_group": "liq_1",
                "order_id": order_id,
                "lifetime_seconds": lifetime,
                **CONDITION,
            }
        )
    rows.append(
        {
            "date": "2020-01-03",
            "code": "000001",
            "liquidity_group": "liq_1",
            "order_id": 10,
            "lifetime_seconds": 1000.0,
            **CONDITION,
        }
    )
    return pd.DataFrame(rows)


def _response_observations() -> pd.DataFrame:
    rows = []
    for date, code, order_id, response_seq, latency in (
        ("2020-01-02", "000001", 20, 21, 10.0),
        ("2020-01-03", "000002", 30, 31, 20.0),
        ("2020-01-06", "000001", 40, 41, 0.5),
    ):
        rows.append(
            {
                "date": date,
                "code": code,
                "liquidity_group": "liq_1",
                "order_id": order_id,
                "response_seq": response_seq,
                "response_kind": "own_bbo_aggressive",
                "response_direction": "aggressive",
                "response_latency_seconds": latency,
                "action_consistency": 0.85,
                **CONDITION,
            }
        )
    return pd.DataFrame(rows)


def _config() -> BaselineBuildConfig:
    return BaselineBuildConfig(
        min_stock_activity_days=2,
        min_group_activity_days=2,
        min_stock_condition_observations=2,
        min_group_condition_observations=2,
    )


def test_known_medians_strict_prior_day_and_liquidity_fallback():
    result = build_hist_baselines(
        _activity_observations(),
        _cancel_observations(),
        _lifetime_observations(),
        response_observations=_response_observations(),
        config=_config(),
    )

    activity = result.activity.set_index(["effective_date", "code"])
    exact = activity.loc[("2020-01-06", "000001")]
    fallback = activity.loc[("2020-01-06", "000003")]
    assert exact["activity_rate_median"] == pytest.approx(2.0)
    assert exact["calibration"] == "calib_histmed_stock"
    assert fallback["activity_rate_median"] == pytest.approx(4.0)
    assert fallback["calibration"] == "calib_histmed_liqfallback"
    assert exact["version_date"] == "2020-01-03"
    assert fallback["version_date"] == "2020-01-03"

    cancel = result.cancel_intensity.query(
        "effective_date == '2020-01-06' and code == '000001'"
    ).iloc[0]
    assert cancel["cancel_intensity_mean"] == pytest.approx(2.0)
    assert cancel["cancel_intensity_std"] == pytest.approx(1.0)
    assert cancel["version_date"] == "2020-01-03"

    lifetime = result.lifetime.query(
        "effective_date == '2020-01-03' and code == '000001'"
    ).iloc[0]
    assert lifetime["lifetime_median_seconds"] == pytest.approx(2.0)
    assert lifetime["history_observations"] == 3
    assert lifetime["version_date"] == "2020-01-02"
    counts = json.loads(lifetime["lifetime_hist_counts_json"])
    assert sum(counts) == 3

    response = result.response_latency.query(
        "effective_date == '2020-01-06' and code == '000001'"
    ).iloc[0]
    assert response["calibration"] == "calib_placebo"
    assert response["response_latency_median_seconds"] == pytest.approx(15.0)
    assert response["consistency_bucket"] == 4
    assert response["history_observations"] == 2
    assert response["version_date"] == "2020-01-03"
    response_counts = json.loads(response["response_latency_hist_counts_json"])
    assert sum(response_counts) == 2

    for frame in (
        result.activity,
        result.cancel_intensity,
        result.lifetime,
        result.response_latency,
    ):
        assert (
            pd.to_datetime(frame["version_date"])
            < pd.to_datetime(frame["effective_date"])
        ).all()


def test_writes_date_versioned_baseline_artifacts_and_manifest(tmp_path):
    result = build_hist_baselines(
        _activity_observations(),
        _cancel_observations(),
        _lifetime_observations(),
        response_observations=_response_observations(),
        config=_config(),
    )

    written = write_hist_baselines(result, output_root=tmp_path)

    day_root = tmp_path / "hist_baselines" / "hist_baseline_v1" / "date=2020-01-06"
    assert day_root / "activity.parquet" in written
    assert day_root / "cancel_intensity.parquet" in written
    assert day_root / "response_latency.parquet" in written
    manifest_path = day_root / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["strict_prior_day"] is True
    assert manifest["train_start"] == "2020-01-02"
    assert manifest["schema_version"] == "hist_baseline_v1"
