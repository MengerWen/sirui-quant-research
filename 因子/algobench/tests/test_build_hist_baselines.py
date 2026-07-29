from __future__ import annotations

import gc
import hashlib
import importlib.util
import json
from dataclasses import replace
from pathlib import Path
import sys
import weakref

import pandas as pd
import pytest

import algobench.historical_baselines as historical_baselines
from algobench.historical_baselines import (
    BASELINE_KINDS,
    BaselineBuildConfig,
    build_frozen_hist_baseline_kind,
    build_hist_baseline_kind,
    build_hist_baselines,
    load_hist_baseline_bundle,
    resolve_frozen_hist_baseline,
    validate_hist_baseline_bundle,
    write_frozen_hist_baseline_kind,
    write_frozen_hist_baseline_manifest,
    write_hist_baselines,
)
from algobench.formal_evaluation_specs import load_formal_evaluation_specs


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
        min_stock_activity_distinct_dates=1,
        min_group_activity_distinct_dates=1,
        min_stock_condition_distinct_dates=1,
        min_group_condition_distinct_dates=1,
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
    assert response["calibration"] == "calib_histmed_response"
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


def test_windowed_baselines_preserve_strict_prior_and_reject_cross_window(
    tmp_path,
):
    specs = load_formal_evaluation_specs()
    open3m = specs.factor_windows["open3m_v1"]
    open1h = specs.factor_windows["open1h_v1"]
    result = build_hist_baselines(
        _activity_observations(),
        _cancel_observations(),
        _lifetime_observations(),
        response_observations=_response_observations(),
        config=_config(),
    )
    written = write_hist_baselines(
        result,
        output_root=tmp_path,
        window_spec=open3m,
    )
    assert written
    assert all(open3m.output_token in path.parts for path in written)
    bundle = load_hist_baseline_bundle(
        tmp_path,
        date="2020-01-06",
        code="000001",
        window_spec=open3m,
    )
    validate_hist_baseline_bundle(
        bundle,
        current_date="2020-01-06",
        code="000001",
        window_spec=open3m,
    )
    for frame in bundle.values():
        if not frame.empty:
            assert (
                pd.to_datetime(frame["version_date"])
                < pd.to_datetime(frame["effective_date"])
            ).all()
    with pytest.raises(ValueError, match="factor_window_id mismatch"):
        validate_hist_baseline_bundle(
            bundle,
            current_date="2020-01-06",
            code="000001",
            window_spec=open1h,
        )


def test_frozen_calibration_lookup_serves_unseen_q2_event_without_q2_observations(
    tmp_path,
):
    specs = load_formal_evaluation_specs()
    window = specs.factor_windows["open3m_v1"]
    config = BaselineBuildConfig(
        min_stock_activity_days=1,
        min_group_activity_days=1,
        min_stock_condition_observations=1,
        min_group_condition_observations=1,
        min_stock_activity_distinct_dates=1,
        min_group_activity_distinct_dates=1,
        min_stock_condition_distinct_dates=1,
        min_group_condition_distinct_dates=1,
        train_start="2026-03-23",
        train_end="2026-03-27",
        research_start="2026-04-01",
        research_end="2026-06-30",
    )
    dates = ("2026-03-23", "2026-03-24", "2026-03-25")
    condition = {
        "intraday_bucket": 1,
        "side": "B",
        "spread_bucket": 1,
        "size_bucket": 0,
        "bbo_bucket": 0,
        "stock_size_reference_qty": 100.0,
        "group_size_reference_qty": 120.0,
    }
    sources = {
        "activity": pd.DataFrame(
            {
                "date": dates,
                "code": ["000001"] * 3,
                "liquidity_group": ["mid"] * 3,
                "intraday_bucket": [1] * 3,
                "event_count": [60.0, 120.0, 180.0],
                "bucket_seconds": [60.0] * 3,
            }
        ),
        "cancel_intensity": pd.DataFrame(
            [
                {
                    "date": date,
                    "code": "000001",
                    "liquidity_group": "mid",
                    "order_id": 100 + index,
                    "cancel_seq": 200 + index,
                    "cancel_intensity": float(index + 1),
                    **condition,
                }
                for index, date in enumerate(dates)
            ]
        ),
        "lifetime": pd.DataFrame(
            [
                {
                    "date": date,
                    "code": "000001",
                    "liquidity_group": "mid",
                    "order_id": 300 + index,
                    "lifetime_seconds": float(index + 1),
                    **condition,
                }
                for index, date in enumerate(dates)
            ]
        ),
        "response_latency": pd.DataFrame(
            [
                {
                    "date": date,
                    "code": "000001",
                    "liquidity_group": "mid",
                    "order_id": 400 + index,
                    "response_seq": 500 + index,
                    "response_kind": "own_bbo_aggressive",
                    "response_direction": "aggressive",
                    "response_latency_seconds": float(index + 1),
                    "action_consistency": 0.9,
                    **condition,
                }
                for index, date in enumerate(dates)
            ]
        ),
    }
    artifacts = {}
    for kind, observations in sources.items():
        baseline, references = build_frozen_hist_baseline_kind(
            kind, observations, config=config
        )
        assert set(baseline["version_date"]).issubset(set(dates))
        if "order_id" in baseline:
            assert not {999_999}.intersection(
                set(pd.to_numeric(baseline["order_id"], errors="coerce").dropna())
            )
        artifacts[kind] = write_frozen_hist_baseline_kind(
            baseline,
            references,
            kind=kind,
            output_root=tmp_path,
            window_spec=window,
        )
    write_frozen_hist_baseline_manifest(
        output_root=tmp_path,
        window_spec=window,
        config=config,
        artifacts=artifacts,
    )
    mapping = tmp_path / "calibration" / "liquidity"
    mapping.mkdir(parents=True)
    pd.DataFrame(
        {
            "date": ["2026-04-01"],
            "code": ["000001"],
            "liquidity_group": ["mid"],
        }
    ).to_parquet(mapping / "liquidity_group_2026q2_dates_v1.parquet", index=False)

    historical_baselines._load_hist_baseline_day.cache_clear()
    historical_baselines._load_frozen_hist_baseline_store.cache_clear()
    historical_baselines._load_frozen_liquidity_mapping.cache_clear()
    bundle = load_hist_baseline_bundle(
        tmp_path,
        date="2026-04-01",
        code="000001",
        window_spec=window,
    )
    validate_hist_baseline_bundle(
        bundle,
        current_date="2026-04-01",
        code="000001",
        window_spec=window,
    )
    selected = resolve_frozen_hist_baseline(
        bundle["lifetime"],
        {
            "spread_ticks_pre": 1.0,
            "qty": 100.0,
            "price_tick": 100.0,
            "best_bid_tick_pre": 100.0,
            "best_ask_tick_pre": 101.0,
        },
        intraday_bucket=1,
        side="B",
    )
    assert selected is not None
    assert int(selected["fallback_level"]) == 1
    assert selected["lifetime_median_seconds"] == pytest.approx(2.0)
    assert pd.Timestamp(selected["version_date"]) < pd.Timestamp("2026-04-01")


def test_frozen_manifest_and_loader_support_q2_activity_only_inventory(
    tmp_path,
):
    window = load_formal_evaluation_specs().factor_windows["open3m_v1"]
    included = ("activity",)
    sources = {
        "activity": _activity_observations(),
    }
    config = replace(
        _config(),
        train_start="2020-01-02",
        train_end="2022-12-31",
        research_start="2026-04-01",
        research_end="2026-06-30",
    )
    artifacts = {}
    for kind in included:
        baseline, references = build_frozen_hist_baseline_kind(
            kind, sources[kind], config=config
        )
        artifacts[kind] = write_frozen_hist_baseline_kind(
            baseline,
            references,
            kind=kind,
            output_root=tmp_path,
            window_spec=window,
        )
    manifest_path = write_frozen_hist_baseline_manifest(
        output_root=tmp_path,
        window_spec=window,
        config=config,
        artifacts=artifacts,
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["baseline_kinds"] == list(included)
    assert manifest["excluded_baseline_kinds"] == [
        "cancel_intensity", "lifetime", "response_latency"
    ]
    for kind in ("cancel_intensity", "lifetime", "response_latency"):
        assert manifest["baseline_kind_status"][kind] == {
            "status": "omitted",
            "reason": "no_active_study_consumer",
        }
    assert set(manifest["tables"]) == set(included)
    assert "response" not in manifest["fallback_ladders"]
    for kind in ("cancel_intensity", "lifetime", "response_latency"):
        assert not (manifest_path.parent / f"{kind}.parquet").exists()
        assert not (
            manifest_path.parent / f"{kind}_size_references.parquet"
        ).exists()

    mapping = tmp_path / "calibration" / "liquidity"
    mapping.mkdir(parents=True)
    pd.DataFrame(
        {
            "date": ["2020-01-06"],
            "code": ["000001"],
            "liquidity_group": ["liq_1"],
        }
    ).to_parquet(
        mapping / "liquidity_group_2026q2_dates_v1.parquet", index=False
    )
    historical_baselines._load_hist_baseline_day.cache_clear()
    historical_baselines._load_frozen_hist_baseline_store.cache_clear()
    historical_baselines._load_frozen_liquidity_mapping.cache_clear()
    bundle = load_hist_baseline_bundle(
        tmp_path,
        date="2020-01-06",
        code="000001",
        window_spec=window,
        required_kinds=included,
    )
    assert tuple(bundle) == included


def test_frozen_liquidity_group_marks_post_calibration_stock_unobservable(
    tmp_path,
):
    mapping = tmp_path / "calibration" / "liquidity"
    mapping.mkdir(parents=True)
    pd.DataFrame(
        {
            "date": ["2026-04-01"],
            "code": ["000001"],
            "liquidity_group": ["mid"],
        }
    ).to_parquet(
        mapping / "liquidity_group_2026q2_dates_v1.parquet", index=False
    )
    historical_baselines._load_frozen_liquidity_mapping.cache_clear()

    assert (
        historical_baselines._frozen_liquidity_group(
            str(tmp_path), "2026-04-01", "001257"
        )
        == "unobservable"
    )


def test_frozen_liquidity_group_uses_membership_for_calibration_replay(
    tmp_path,
):
    mapping = tmp_path / "calibration" / "liquidity"
    mapping.mkdir(parents=True)
    pd.DataFrame(
        {
            "date": ["2026-04-01"],
            "code": ["000001"],
            "liquidity_group": ["mid"],
        }
    ).to_parquet(
        mapping / "liquidity_group_2026q2_dates_v1.parquet", index=False
    )
    pd.DataFrame(
        {
            "code": ["000001"],
            "liquidity_group": ["high"],
        }
    ).to_parquet(
        mapping / "liquidity_group_2026q2_calibweek_v1.parquet", index=False
    )
    historical_baselines._load_frozen_liquidity_mapping.cache_clear()
    historical_baselines._load_frozen_liquidity_membership.cache_clear()

    assert (
        historical_baselines._frozen_liquidity_group(
            str(tmp_path), "2026-03-25", "000001"
        )
        == "high"
    )


def test_frozen_liquidity_group_rejects_missing_day_for_known_stock(
    tmp_path,
):
    mapping = tmp_path / "calibration" / "liquidity"
    mapping.mkdir(parents=True)
    pd.DataFrame(
        {
            "date": ["2026-04-02"],
            "code": ["000001"],
            "liquidity_group": ["mid"],
        }
    ).to_parquet(
        mapping / "liquidity_group_2026q2_dates_v1.parquet", index=False
    )
    historical_baselines._load_frozen_liquidity_mapping.cache_clear()

    with pytest.raises(
        ValueError,
        match="missing frozen liquidity group for evaluation target "
        "2026-04-01/000001",
    ):
        historical_baselines._frozen_liquidity_group(
            str(tmp_path), "2026-04-01", "000001"
        )


def test_baseline_validation_allows_only_explicit_bounded_frozen_replay():
    frame = pd.DataFrame(
        {
            "baseline_schema_version": [
                historical_baselines.HIST_BASELINE_SCHEMA_VERSION
            ],
            "lookup_mode": [historical_baselines.FROZEN_LOOKUP_MODE],
            "effective_date": ["2026-03-25"],
            "version_date": ["2026-03-27"],
            "code": ["000001"],
            "calibration": ["calib_histmed_liqfallback"],
        }
    )
    bundle = {"activity": frame}

    with pytest.raises(
        ValueError,
        match="requires version_date < current date",
    ):
        validate_hist_baseline_bundle(
            bundle,
            current_date="2026-03-25",
            code="000001",
        )

    validate_hist_baseline_bundle(
        bundle,
        current_date="2026-03-25",
        code="000001",
        frozen_calibration_replay_through_date="2026-03-27",
    )

    with pytest.raises(ValueError, match="exceeds bound"):
        validate_hist_baseline_bundle(
            {
                "activity": frame.assign(version_date="2026-03-28"),
            },
            current_date="2026-03-25",
            code="000001",
            frozen_calibration_replay_through_date="2026-03-27",
        )

    with pytest.raises(ValueError, match="requires a frozen lookup table"):
        validate_hist_baseline_bundle(
            {
                "activity": frame.assign(lookup_mode="date_versioned"),
            },
            current_date="2026-03-25",
            code="000001",
            frozen_calibration_replay_through_date="2026-03-27",
        )


def test_baseline_builder_rejects_forbidden_future_column():
    observations = _activity_observations().assign(future_return=0.01)
    with pytest.raises(ValueError, match="forbidden outcome/future columns"):
        build_hist_baseline_kind("activity", observations, config=_config())


def test_effective_day_files_build_one_reused_stock_index(tmp_path):
    result = build_hist_baselines(
        _activity_observations(),
        _cancel_observations(),
        _lifetime_observations(),
        response_observations=_response_observations(),
        config=_config(),
    )
    write_hist_baselines(result, output_root=tmp_path)
    historical_baselines._load_hist_baseline_day.cache_clear()

    first = load_hist_baseline_bundle(
        tmp_path,
        date="2020-01-06",
        code="000001",
    )
    third = load_hist_baseline_bundle(
        tmp_path,
        date="2020-01-06",
        code="000003",
    )

    assert first["activity"]["code"].unique().tolist() == ["000001"]
    assert third["activity"]["code"].unique().tolist() == ["000003"]
    assert third["cancel_intensity"].empty
    cache = historical_baselines._load_hist_baseline_day.cache_info()
    assert cache.misses == 1
    assert cache.hits == 1


def test_per_kind_build_matches_frozen_interleaved_output_hashes():
    sources = {
        "activity": _activity_observations(),
        "cancel_intensity": _cancel_observations(),
        "lifetime": _lifetime_observations(),
        "response_latency": _response_observations(),
    }
    expected_hashes = {
        "activity": "ca175478a485a800ec524265cedc40f6c418be97aa95ac7bdce84ecf1366d468",
        "cancel_intensity": "c6849fa984f7b9759946e248d42d3b9da32f2ce4144cf33dec133d69b295e94b",
        "lifetime": "37ed8faaa0ffb3a1e51f041bc89bf801f6808d6c33e2dfc926a3d322ddd12d88",
        "response_latency": "e874d752416fc3b895ac83d8aeafc5c646c5177ae15a85395dcc5d1ddac86fd5",
    }

    for kind in BASELINE_KINDS:
        frame = build_hist_baseline_kind(
            kind,
            sources[kind],
            config=_config(),
        )
        payload = frame.to_json(
            orient="split",
            date_format="iso",
            double_precision=15,
            index=False,
        )
        assert hashlib.sha256(payload.encode()).hexdigest() == expected_hashes[kind]


def _load_build_script():
    script = Path(__file__).resolve().parents[3] / "scripts" / "build_hist_baselines.py"
    spec = importlib.util.spec_from_file_location(
        "build_hist_baselines_script_test", script
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot import {script}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_cli_releases_each_kind_and_matches_compatibility_artifacts(
    tmp_path,
    monkeypatch,
    capsys,
):
    observation_root = tmp_path / "observations"
    observation_root.mkdir()
    sources = {
        "activity": _activity_observations(),
        "cancel_intensity": _cancel_observations(),
        "lifetime": _lifetime_observations(),
        "response_latency": _response_observations(),
    }
    for kind, frame in sources.items():
        frame.to_parquet(observation_root / f"{kind}.parquet", index=False)

    expected_root = tmp_path / "expected"
    expected_result = build_hist_baselines(
        sources["activity"],
        sources["cancel_intensity"],
        sources["lifetime"],
        response_observations=sources["response_latency"],
        config=_config(),
    )
    write_hist_baselines(expected_result, output_root=expected_root)

    module = _load_build_script()
    real_load = module.load_observation_kind
    real_build = module.build_hist_baseline_kind
    input_refs: list[weakref.ReferenceType[pd.DataFrame]] = []
    output_refs: list[weakref.ReferenceType[pd.DataFrame]] = []
    call_order: list[str] = []

    def observed_load(root, kind):
        if input_refs:
            assert input_refs[-1]() is None
        frame = real_load(root, kind)
        input_refs.append(weakref.ref(frame))
        call_order.append(f"load:{kind}")
        return frame

    def observed_build(kind, observations, *, config):
        if output_refs:
            assert output_refs[-1]() is None
        frame = real_build(kind, observations, config=config)
        output_refs.append(weakref.ref(frame))
        call_order.append(f"build:{kind}")
        return frame

    monkeypatch.setattr(module, "load_observation_kind", observed_load)
    monkeypatch.setattr(module, "build_hist_baseline_kind", observed_build)
    actual_root = tmp_path / "actual"
    returncode = module.main(
        [
            "--observation-root",
            str(observation_root),
            "--output-root",
            str(actual_root),
            "--min-stock-activity-days",
            "2",
            "--min-group-activity-days",
            "2",
            "--min-stock-condition-observations",
            "2",
            "--min-group-condition-observations",
            "2",
            "--min-stock-activity-distinct-dates",
            "1",
            "--min-group-activity-distinct-dates",
            "1",
            "--min-stock-condition-distinct-dates",
            "1",
            "--min-group-condition-distinct-dates",
            "1",
        ]
    )

    assert returncode == 0
    assert call_order == [
        action
        for kind in BASELINE_KINDS
        for action in (f"load:{kind}", f"build:{kind}")
    ]
    gc.collect()
    assert all(reference() is None for reference in input_refs)
    assert all(reference() is None for reference in output_refs)
    summary = json.loads(capsys.readouterr().out)
    assert summary["written_paths"] > 0

    expected_files = sorted(
        path.relative_to(expected_root)
        for path in expected_root.rglob("*")
        if path.is_file()
    )
    actual_files = sorted(
        path.relative_to(actual_root)
        for path in actual_root.rglob("*")
        if path.is_file()
    )
    assert actual_files == expected_files
    for relative in expected_files:
        expected = expected_root / relative
        actual = actual_root / relative
        if relative.suffix == ".parquet":
            pd.testing.assert_frame_equal(
                pd.read_parquet(actual),
                pd.read_parquet(expected),
            )
        else:
            assert json.loads(actual.read_text(encoding="utf-8")) == json.loads(
                expected.read_text(encoding="utf-8")
            )
