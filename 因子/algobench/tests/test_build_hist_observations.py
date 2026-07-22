from __future__ import annotations

from datetime import time
import json

import pandas as pd
import pytest

from algobench.formal_evaluation_specs import (
    FactorWindowSpec,
    load_formal_evaluation_specs,
)
from algobench.historical_baselines import (
    HIST_OBSERVATION_SCHEMA_VERSION,
    build_hist_observations,
    window_bucket_boundaries,
    write_hist_observations,
)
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
