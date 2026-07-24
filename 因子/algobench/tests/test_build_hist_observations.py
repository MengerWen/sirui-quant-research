from __future__ import annotations

from datetime import time
import importlib.util
import json
from pathlib import Path
import sys

import pandas as pd
import pytest

from algobench.formal_evaluation_specs import (
    FactorWindowSpec,
    load_formal_evaluation_specs,
)
from algobench.historical_baselines import (
    HIST_OBSERVATION_SCHEMA_VERSION,
    build_hist_observations,
    build_hist_observation_primitives,
    empty_hist_observation_primitives,
    window_bucket_boundaries,
    write_hist_observations,
)
from algobench.formal_day_buckets import merge_day_fragments
from algobench.formal_derived_fragments import write_hist_observation_fragments
from algobench.paths import DEFAULT_FORMAL_EVALUATION_CONFIG


def _sources() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    event_rows: list[dict[str, object]] = []
    life_rows: list[dict[str, object]] = []
    impact_rows: list[dict[str, object]] = []
    dates = pd.date_range("2026-03-23", periods=5, freq="D")
    for day_index, day in enumerate(dates):
        date = day.date().isoformat()
        for minute in range(60):
            ts = day + pd.Timedelta(hours=9, minutes=30 + minute)
            order_id = day_index * 1000 + minute + 1
            event_rows.append(
                {
                    "date": date,
                    "code": "000001",
                    "seq": minute * 2 + 1,
                    "ts": ts,
                    "event_leg": "order",
                    "action_order_id": order_id,
                    "action_side": "B",
                    "price_tick": 100,
                    "qty": 100 + minute,
                    "spread_ticks_pre": 2,
                    "best_bid_tick_pre": 99,
                    "best_ask_tick_pre": 101,
                }
            )
            life_rows.append(
                {
                    "date": date,
                    "code": "000001",
                    "order_id": order_id,
                    "submit_ts": ts,
                    "terminal_ts": ts + pd.Timedelta(seconds=10),
                    "observable_for_lifecycle": True,
                }
            )
        # One causal response wholly inside the first minute.
        event_rows.append(
            {
                "date": date,
                "code": "000001",
                "seq": 2,
                "ts": day + pd.Timedelta(hours=9, minutes=30, seconds=5),
                "event_leg": "cancel",
                "action_order_id": day_index * 1000 + 1,
                "action_side": "B",
                "price_tick": 100,
                "qty": 25,
                "spread_ticks_pre": 2,
                "best_bid_tick_pre": 99,
                "best_ask_tick_pre": 101,
            }
        )
        impact_rows.append(
            {
                "date": date,
                "code": "000001",
                "shock_seq": 1,
                "shock_ts": day + pd.Timedelta(hours=9, minutes=30),
                "response_side": "B",
                "own_bbo_aggressive_strength": 0.8,
            }
        )
    membership = pd.DataFrame(
        {"code": ["000001"], "liquidity_group": ["mid"]}
    )
    return (
        pd.DataFrame(event_rows),
        pd.DataFrame(life_rows),
        pd.DataFrame(impact_rows),
        membership,
    )


def _window(window_id: str):
    return load_formal_evaluation_specs(
        DEFAULT_FORMAL_EVALUATION_CONFIG
    ).factor_windows[window_id]


def test_five_day_activity_and_placebo_buckets_are_clipped_to_each_window():
    events, lifecycle, impacts, membership = _sources()
    one_hour = build_hist_observations(
        events, lifecycle, impacts, membership, window_spec=_window("open1h_v1")
    )
    three_minutes = build_hist_observations(
        events, lifecycle, impacts, membership, window_spec=_window("open3m_v1")
    )

    assert one_hour.activity.groupby("date").size().unique().tolist() == [60]
    assert three_minutes.activity.groupby("date").size().unique().tolist() == [3]
    assert len(one_hour.activity) == 5 * 60
    assert len(three_minutes.activity) == 5 * 3
    assert set(three_minutes.activity["intraday_bucket"]) == {0, 1, 2}

    one_hour_placebo = window_bucket_boundaries(
        _window("open1h_v1"), bucket_seconds=300
    )
    three_minute_placebo = window_bucket_boundaries(
        _window("open3m_v1"), bucket_seconds=300
    )
    assert len(one_hour_placebo) == 12
    assert three_minute_placebo == ((time(9, 30), time(9, 33)),)


def test_observation_rows_are_explicitly_typed_and_window_bound():
    sources = _sources()
    result = build_hist_observations(
        *sources, window_spec=_window("open3m_v1")
    )

    assert len(result.activity) == 15  # stock-date-minute rows, including zeroes
    assert len(result.cancel_intensity) == 5  # cancellation event rows
    assert len(result.lifetime) == 15  # lifecycle event rows
    assert len(result.response_latency) == 5  # causal response event rows
    for frame in result.frames().values():
        assert set(frame["window"]) == {"open3m_v1"}
        assert {
            "date",
            "code",
            "window",
            "side",
            "spread_bucket",
            "size_bucket",
            "bbo_bucket",
            "liquidity_group",
        }.issubset(frame.columns)
    assert {
        "response_kind",
        "response_direction",
        "action_consistency",
    }.issubset(result.response_latency.columns)
    assert result.response_latency["response_kind"].eq(
        "own_bbo_aggressive"
    ).all()


def test_forbidden_future_or_label_columns_fail_closed():
    events, lifecycle, impacts, membership = _sources()
    events["future_return"] = 0.1
    with pytest.raises(ValueError, match="forbidden"):
        build_hist_observations(
            events,
            lifecycle,
            impacts,
            membership,
            window_spec=_window("open3m_v1"),
        )


def test_manifest_records_schema_hash_counts_and_window_boundary(tmp_path):
    result = build_hist_observations(
        *_sources(), window_spec=_window("open3m_v1")
    )
    written = write_hist_observations(
        result,
        tmp_path,
        source_revision="abc123",
        liquidity_membership_hash="f" * 64,
    )

    assert len(written) == 5
    manifest = json.loads((tmp_path / "MANIFEST.json").read_text(encoding="utf-8"))
    assert manifest["schema_version"] == HIST_OBSERVATION_SCHEMA_VERSION
    assert manifest["return_labels_read"] is False
    assert manifest["factor_window_id"] == "open3m_v1"
    assert manifest["minute_bucket_count"] == 3
    assert manifest["placebo_bucket_count"] == 1
    assert manifest["placebo_bucket_end_exclusive"] == ["09:33:00"]
    assert manifest["tables"]["activity"]["row_count"] == 15
    assert len(manifest["tables"]["activity"]["sha256"]) == 64
    assert len(manifest["observation_bundle_hash"]) == 64


def test_q2_subset_builds_and_publishes_only_activity_observations(
    tmp_path,
    monkeypatch,
):
    import algobench.historical_baselines as module

    for name in (
        "_build_cancel_observations",
        "_build_lifetime_observations",
        "_build_response_observations",
    ):
        monkeypatch.setattr(
            module,
            name,
            lambda *args, _name=name, **kwargs: (_ for _ in ()).throw(
                AssertionError(f"{_name} must not run")
            ),
        )
    events, lifecycle, impacts, membership = _sources()
    included = ("activity",)
    result = build_hist_observations(
        events,
        lifecycle,
        impacts,
        membership,
        window_spec=_window("open3m_v1"),
        included_kinds=included,
    )

    assert tuple(result.frames()) == included
    written = write_hist_observations(result, tmp_path / "observations")
    assert len(written) == 2
    for kind in ("cancel_intensity", "lifetime", "response_latency"):
        assert not (tmp_path / "observations" / f"{kind}.parquet").exists()
    manifest = json.loads(
        (tmp_path / "observations" / "MANIFEST.json").read_text(
            encoding="utf-8"
        )
    )
    assert manifest["baseline_kinds"] == list(included)
    assert manifest["excluded_baseline_kinds"] == [
        "cancel_intensity", "lifetime", "response_latency"
    ]
    assert manifest["baseline_kind_status"]["cancel_intensity"] == {
        "status": "omitted",
        "reason": "no_active_study_consumer",
    }
    assert set(manifest["tables"]) == set(included)

    day = "2026-03-23"
    primitives = build_hist_observation_primitives(
        events.loc[events["date"].eq(day)],
        lifecycle.loc[lifecycle["date"].eq(day)],
        impacts.loc[impacts["date"].eq(day)],
        window_spec=_window("open3m_v1"),
        included_kinds=included,
    )
    fragments = write_hist_observation_fragments(
        tmp_path / "scratch",
        run_id="q2-no-response",
        date=day,
        code="000001",
        primitives=primitives,
    )
    assert {fragment.kind for fragment in fragments} == {
        "hist_activity_observations",
    }


def test_non_divisible_window_clips_final_bucket_without_crossing_end():
    spec = FactorWindowSpec(
        window_id="synthetic",
        market="SZSE",
        output_token="win_synthetic",
        evidence_start=time(9, 30),
        evidence_end_exclusive=time(9, 33, 30),
        preopen_context="none",
        spec_hash="synthetic-hash",
    )
    buckets = window_bucket_boundaries(spec, bucket_seconds=300)
    assert buckets == ((time(9, 30), time(9, 33, 30)),)


def test_committed_stock_day_primitives_are_loaded_without_second_l2_replay(
    tmp_path,
):
    events, lifecycle, impacts, _ = _sources()
    day = "2026-03-23"
    window = _window("open3m_v1")
    primitives = build_hist_observation_primitives(
        events.loc[events["date"].eq(day)],
        lifecycle.loc[lifecycle["date"].eq(day)],
        impacts.loc[impacts["date"].eq(day)],
        window_spec=window,
    )
    scratch = tmp_path / "scratch"
    output = tmp_path / "output"
    fragments = write_hist_observation_fragments(
        scratch,
        run_id="hist-observation-test",
        date=day,
        code="000001",
        primitives=primitives,
        artifact_metadata={
            "factor_window_id": window.window_id,
            "factor_window_token": window.output_token,
            "factor_window_spec_hash": window.spec_hash,
            "return_labels_read": False,
        },
    )
    merge_day_fragments(
        fragments,
        output_root=output,
        scratch_root=scratch,
        date=day,
        window_token=window.output_token,
        window_id=window.window_id,
        window_spec_hash=window.spec_hash,
    )

    script = (
        Path(__file__).resolve().parents[3]
        / "scripts"
        / "build_hist_observations.py"
    )
    spec = importlib.util.spec_from_file_location("build_hist_observations_test", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    loaded = module.load_committed_observation_primitives(
        output, window_spec=window
    )
    for kind, expected in primitives.frames().items():
        pd.testing.assert_frame_equal(
            loaded.frames()[kind].reset_index(drop=True),
            expected.reset_index(drop=True),
            check_dtype=False,
        )


def test_production_builder_reads_source_root_and_writes_only_target_root(
    tmp_path,
    monkeypatch,
):
    events, lifecycle, impacts, membership = _sources()
    day = "2026-03-23"
    window = _window("open3m_v1")
    primitives = build_hist_observation_primitives(
        events.loc[events["date"].eq(day)],
        lifecycle.loc[lifecycle["date"].eq(day)],
        impacts.loc[impacts["date"].eq(day)],
        window_spec=window,
        included_kinds=("activity",),
    )
    source = tmp_path / "source"
    scratch = tmp_path / "scratch"
    fragments = write_hist_observation_fragments(
        scratch,
        run_id="hist-source-output-separation",
        date=day,
        code="000001",
        primitives=primitives,
        artifact_metadata={
            "factor_window_id": window.window_id,
            "factor_window_token": window.output_token,
            "factor_window_spec_hash": window.spec_hash,
            "return_labels_read": False,
        },
    )
    merge_day_fragments(
        fragments,
        output_root=source,
        scratch_root=scratch,
        date=day,
        window_token=window.output_token,
        window_id=window.window_id,
        window_spec_hash=window.spec_hash,
    )
    source_inventory_before = {
        path.relative_to(source).as_posix(): path.read_bytes()
        for path in source.rglob("*")
        if path.is_file()
    }
    liquidity = tmp_path / "liquidity.parquet"
    membership.to_parquet(liquidity, index=False)
    target = tmp_path / "target"

    script = (
        Path(__file__).resolve().parents[3]
        / "scripts"
        / "build_hist_observations.py"
    )
    spec = importlib.util.spec_from_file_location(
        "build_hist_observations_source_test",
        script,
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    monkeypatch.setattr(
        module,
        "required_historical_baseline_kinds",
        lambda *_args, **_kwargs: ("activity",),
    )

    assert module.main(
        [
            "--source-output-root",
            str(source),
            "--output-root",
            str(target),
            "--evaluation-config",
            str(DEFAULT_FORMAL_EVALUATION_CONFIG),
            "--window-id",
            window.window_id,
            "--liquidity-membership",
            str(liquidity),
        ]
    ) == 0

    observation_root = (
        target
        / "calibration"
        / window.window_id
        / "historical"
        / "observations"
    )
    assert (observation_root / "activity.parquet").is_file()
    assert (observation_root / "MANIFEST.json").is_file()
    assert not (target / "derived_day_buckets").exists()
    assert {
        path.relative_to(source).as_posix(): path.read_bytes()
        for path in source.rglob("*")
        if path.is_file()
    } == source_inventory_before


def test_production_builder_rejects_empty_committed_observation_bundle(
    tmp_path,
    monkeypatch,
    capsys,
):
    script = Path(__file__).resolve().parents[3] / "scripts" / "build_hist_observations.py"
    spec = importlib.util.spec_from_file_location(
        "build_hist_observations_empty_test", script
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)

    window = _window("open3m_v1")
    monkeypatch.setattr(
        module,
        "load_committed_observation_primitives",
        lambda *args, **kwargs: empty_hist_observation_primitives(window),
    )
    liquidity = tmp_path / "liquidity.parquet"
    pd.DataFrame(
        {
            "code": pd.Series(dtype="object"),
            "liquidity_group": pd.Series(dtype="object"),
        }
    ).to_parquet(liquidity, index=False)

    assert module.main(
        [
            "--output-root",
            str(tmp_path / "output"),
            "--evaluation-config",
            str(DEFAULT_FORMAL_EVALUATION_CONFIG),
            "--window-id",
            window.window_id,
            "--liquidity-membership",
            str(liquidity),
        ]
    ) == 1
    assert (
        "committed historical observations are empty for"
        in capsys.readouterr().err
    )
