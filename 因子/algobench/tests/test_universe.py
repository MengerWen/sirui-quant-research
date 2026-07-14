from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from algobench.universe import build_calendar_from_events, build_universe_from_static, load_calendar_file


def test_calendar_manifest_covers_enabled_events_plus_10_trading_days():
    trading_dates = pd.bdate_range("2024-01-01", "2024-02-15").strftime("%Y-%m-%d").tolist()
    events = [{"id": "event_a", "date": "2024-01-19", "enabled": True, "window_days": 10}]

    calendar = build_calendar_from_events(trading_dates, events, event_window_days=10, baseline_days_per_month=4)
    selected = set(calendar["date"])
    center = trading_dates.index("2024-01-19")

    assert set(trading_dates[center - 10 : center + 11]).issubset(selected)


def test_universe_excludes_st_recent_listing_and_non_szse():
    static = pd.DataFrame(
        [
            {"code": "000001", "is_st": 0, "list_date": "2020-01-01"},
            {"code": "300001", "is_st": 1, "list_date": "2020-01-01"},
            {"code": "300002", "is_st": 0, "list_date": "2024-01-20"},
            {"code": "600001", "is_st": 0, "list_date": "2020-01-01"},
        ]
    )

    universe = build_universe_from_static(static, as_of="2024-03-01", min_listing_age_days=60)

    assert universe["code"].tolist() == ["000001"]


def test_missing_manifest_file_fails_loudly():
    missing = Path(__file__).with_name("_tmp_missing_calendar") / "calendar_wide.csv"

    with pytest.raises(FileNotFoundError, match="required manifest file is missing"):
        load_calendar_file(missing, base=missing.parent)
