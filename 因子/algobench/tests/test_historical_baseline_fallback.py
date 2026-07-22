from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from algobench.historical_baselines import (
    GENERAL_FALLBACK_LADDER,
    RESPONSE_FALLBACK_LADDER,
    BaselineBuildConfig,
    build_hist_baseline_kind,
)


TARGET_DATE = "2026-04-01"
BASE = {
    "liquidity_group": "mid",
    "intraday_bucket": 11,
    "side": "B",
    "spread_bucket": 1,
    "size_bucket": 0,
    "bbo_bucket": 1,
}


def _config(**overrides) -> BaselineBuildConfig:
    values = {
        "min_stock_activity_days": 3,
        "min_group_activity_days": 100,
        "min_stock_condition_observations": 3,
        "min_group_condition_observations": 3,
        "min_stock_activity_distinct_dates": 3,
        "min_group_activity_distinct_dates": 3,
        "min_stock_condition_distinct_dates": 1,
        "min_group_condition_distinct_dates": 1,
        "train_start": "2026-03-23",
        "train_end": "2026-03-27",
        "research_start": "2026-03-23",
        "research_end": "2026-06-30",
    }
    values.update(overrides)
    return BaselineBuildConfig(**values)


def _lifetime_row(
    *,
    date: str,
    order_id: int,
    code: str = "000001",
    **conditions,
) -> dict[str, object]:
    return {
        "date": date,
        "code": code,
        "order_id": order_id,
        "lifetime_seconds": float(order_id % 17 + 1),
        **BASE,
        **conditions,
    }


def _target_lifetime() -> dict[str, object]:
    return _lifetime_row(
        date=TARGET_DATE, order_id=999_999, code="000099"
    )


def _resolved_lifetime(training: list[dict[str, object]], config=None) -> pd.Series:
    frame = pd.DataFrame([*training, _target_lifetime()])
    result = build_hist_baseline_kind(
        "lifetime", frame, config=config or _config()
    )
    return result.loc[result["effective_date"].eq(TARGET_DATE)].iloc[0]


@pytest.mark.parametrize(
    ("level", "training"),
    [
        (
            1,
            [
                _lifetime_row(
                    date="2026-03-23", order_id=index, code="000099"
                )
                for index in range(1, 4)
            ],
        ),
        (
            2,
            [
                _lifetime_row(date="2026-03-23", order_id=index)
                for index in range(1, 4)
            ],
        ),
        (
            3,
            [
                _lifetime_row(
                    date="2026-03-23",
                    order_id=index,
                    size_bucket=index,
                    bbo_bucket=index,
                )
                for index in range(1, 4)
            ],
        ),
        (
            4,
            [
                _lifetime_row(
                    date="2026-03-23",
                    order_id=index,
                    intraday_bucket=10 + index,
                    spread_bucket=index,
                )
                for index in range(1, 4)
            ],
        ),
        (
            5,
            [
                _lifetime_row(
                    date="2026-03-23",
                    order_id=index,
                    intraday_bucket=index * 6,
                    spread_bucket=index,
                )
                for index in range(1, 4)
            ],
        ),
        (
            6,
            [
                _lifetime_row(date="2026-03-23", order_id=index)
                for index in range(1, 3)
            ],
        ),
    ],
)
def test_general_fallback_hits_each_preregistered_level(level, training):
    resolved = _resolved_lifetime(training)
    assert int(resolved["fallback_level"]) == level
    assert int(resolved["n_distinct_dates"]) == 1
    assert int(resolved["n_events"]) == len(training)
    key = json.loads(resolved["fallback_key_json"])
    assert key["identity"] == GENERAL_FALLBACK_LADDER[level - 1][1]
    if level == 6:
        assert np.isnan(resolved["baseline_value"])
        assert np.isnan(resolved["lifetime_median_seconds"])
    else:
        assert resolved["baseline_value"] == resolved["lifetime_median_seconds"]


def _response_row(
    *,
    date: str,
    order_id: int,
    response_kind: str = "own_bbo_aggressive",
    response_direction: str = "aggressive",
    consistency: float = 0.9,
    code: str = "000001",
    **conditions,
) -> dict[str, object]:
    return {
        "date": date,
        "code": code,
        "order_id": order_id,
        "response_seq": order_id + 10_000,
        "response_kind": response_kind,
        "response_direction": response_direction,
        "response_latency_seconds": float(order_id % 13 + 1),
        "action_consistency": consistency,
        **BASE,
        **conditions,
    }


def _resolved_response(training: list[dict[str, object]]) -> pd.Series:
    target = _response_row(
        date=TARGET_DATE,
        order_id=999_999,
        code="000099",
    )
    result = build_hist_baseline_kind(
        "response_latency", pd.DataFrame([*training, target]), config=_config()
    )
    return result.loc[result["effective_date"].eq(TARGET_DATE)].iloc[0]


@pytest.mark.parametrize(
    ("level", "changes"),
    [
        (1, [{}, {}, {}]),
        (2, [{"consistency": 0.1}, {"consistency": 0.5}, {"consistency": 0.9}]),
        (3, [{"bbo_bucket": 2}, {"bbo_bucket": 3}, {"bbo_bucket": 4}]),
        (4, [{"size_bucket": 1}, {"size_bucket": 2}, {"size_bucket": 3}]),
        (
            6,
            [
                {"intraday_bucket": 10, "spread_bucket": 2},
                {"intraday_bucket": 11, "spread_bucket": 3},
                {"intraday_bucket": 12, "spread_bucket": 4},
            ],
        ),
        (
            7,
            [
                {"intraday_bucket": 1, "spread_bucket": 2},
                {"intraday_bucket": 11, "spread_bucket": 3},
                {"intraday_bucket": 21, "spread_bucket": 4},
            ],
        ),
    ],
)
def test_response_fallback_levels_never_drop_kind_or_direction(level, changes):
    training = [
        _response_row(date="2026-03-23", order_id=index + 1, **change)
        for index, change in enumerate(changes)
    ]
    # These abundant rows must never contaminate the selected distribution.
    training.extend(
        _response_row(
            date="2026-03-23",
            order_id=100 + index,
            response_kind="spread_widening",
            response_direction="retreat",
        )
        for index in range(20)
    )
    resolved = _resolved_response(training)
    assert int(resolved["fallback_level"]) == level
    key = json.loads(resolved["fallback_key_json"])
    assert "kind_direction" in key["identity"]
    assert "own_bbo_aggressive" in key["values"]
    assert "aggressive" in key["values"]
    assert int(resolved["n_events"]) == 3


def test_response_unavailable_does_not_borrow_other_kind_or_direction():
    training = [
        _response_row(date="2026-03-23", order_id=index + 1)
        for index in range(2)
    ]
    training.extend(
        _response_row(
            date="2026-03-23",
            order_id=100 + index,
            response_kind="spread_widening",
            response_direction="retreat",
        )
        for index in range(20)
    )
    resolved = _resolved_response(training)
    assert int(resolved["fallback_level"]) == 8
    assert int(resolved["n_events"]) == 2
    assert np.isnan(resolved["baseline_value"])
    assert RESPONSE_FALLBACK_LADDER[4][1] == RESPONSE_FALLBACK_LADDER[3][1]


def test_event_threshold_requires_distinct_dates_in_addition_to_row_count():
    one_day = [
        _lifetime_row(date="2026-03-23", order_id=index)
        for index in range(1, 201)
    ]
    config = _config(
        min_stock_condition_observations=50,
        min_group_condition_observations=200,
        min_stock_condition_distinct_dates=3,
        min_group_condition_distinct_dates=3,
    )
    unavailable = _resolved_lifetime(one_day, config=config)
    assert int(unavailable["fallback_level"]) == 6

    three_days = [
        _lifetime_row(
            date=(pd.Timestamp("2026-03-23") + pd.Timedelta(days=index % 3)).date().isoformat(),
            order_id=index,
        )
        for index in range(1, 202)
    ]
    available = _resolved_lifetime(three_days, config=config)
    assert int(available["fallback_level"]) == 2
    assert int(available["n_distinct_dates"]) == 3


def test_activity_uses_stock_dates_then_group_stock_days():
    exact_training = [
        {
            "date": date,
            "code": "000099",
            "liquidity_group": "mid",
            "intraday_bucket": 1,
            "event_count": 60,
            "bucket_seconds": 60,
        }
        for date in ("2026-03-23", "2026-03-24", "2026-03-25")
    ]
    target = {
        **exact_training[0],
        "date": TARGET_DATE,
        "event_count": 999,
    }
    exact = build_hist_baseline_kind(
        "activity", pd.DataFrame([*exact_training, target]), config=_config()
    )
    row = exact.loc[exact["effective_date"].eq(TARGET_DATE)].iloc[0]
    assert int(row["fallback_level"]) == 1
    assert int(row["n_distinct_dates"]) == 3
    assert int(row["n_stock_days"]) == 3

    group_training = []
    for index in range(102):
        group_training.append(
            {
                "date": (
                    pd.Timestamp("2026-03-23") + pd.Timedelta(days=index % 3)
                ).date().isoformat(),
                "code": f"{index + 1:06d}",
                "liquidity_group": "mid",
                "intraday_bucket": 1,
                "event_count": 60,
                "bucket_seconds": 60,
            }
        )
    fallback = build_hist_baseline_kind(
        "activity", pd.DataFrame([*group_training, target]), config=_config()
    )
    row = fallback.loc[fallback["effective_date"].eq(TARGET_DATE)].iloc[0]
    assert int(row["fallback_level"]) == 2
    assert int(row["n_stock_days"]) == 102
    assert int(row["n_distinct_dates"]) == 3


def test_evaluation_rows_cannot_change_frozen_ladder_or_target_resolution():
    training = [
        _lifetime_row(date="2026-03-23", order_id=index)
        for index in range(1, 4)
    ]
    base_frame = pd.DataFrame([*training, _target_lifetime()])
    evaluation_noise = [
        _lifetime_row(
            date="2026-05-01",
            order_id=10_000 + index,
            lifetime_seconds=1_000_000.0,
            spread_bucket=99,
            size_bucket=3,
            bbo_bucket=99,
        )
        for index in range(100)
    ]
    before = build_hist_baseline_kind("lifetime", base_frame, config=_config())
    after = build_hist_baseline_kind(
        "lifetime",
        pd.concat([base_frame, pd.DataFrame(evaluation_noise)], ignore_index=True),
        config=_config(),
    )
    columns = [
        "fallback_level",
        "fallback_key_json",
        "n_events",
        "n_distinct_dates",
        "baseline_value",
    ]
    pd.testing.assert_series_equal(
        before.loc[before["effective_date"].eq(TARGET_DATE), columns].iloc[0],
        after.loc[after["effective_date"].eq(TARGET_DATE), columns].iloc[0],
    )
    assert tuple(level for level, _ in GENERAL_FALLBACK_LADDER) == tuple(range(1, 7))
    assert tuple(level for level, _ in RESPONSE_FALLBACK_LADDER) == tuple(range(1, 9))
