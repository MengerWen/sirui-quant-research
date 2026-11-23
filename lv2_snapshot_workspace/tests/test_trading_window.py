from datetime import date, datetime, timedelta
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import sirui_trading_window as window


@pytest.mark.parametrize("day,expected", [
    (date(2026, 10, 9), True), (date(2026, 10, 10), False),
    (date(2026, 10, 1), False), (date(2025, 1, 29), False),
    (date(2026, 2, 24), True),
])
def test_calendar(day, expected):
    assert window.is_trading_day(day) is expected


def test_unknown_year_warns_and_is_conservative():
    window._unknown_year.cache_clear()
    with pytest.warns(RuntimeWarning, match="no 2030 data"):
        assert window.is_trading_day(date(2030, 1, 1))
    assert not window.is_trading_day(date(2030, 1, 5))


@pytest.mark.parametrize("clock,seconds", [("08:49:59", 0), ("08:50:00", 2700),
                                             ("09:34:59", 1), ("09:35:00", 0)])
def test_boundaries(clock, seconds):
    moment = datetime.fromisoformat("2026-10-09T" + clock).replace(tzinfo=window.BEIJING)
    assert window.seconds_until_allowed(moment) == seconds


@pytest.mark.parametrize("day", ["2026-10-10", "2026-10-01"])
def test_closed_days_allow_queries_with_a_budget(day):
    moment = datetime.fromisoformat(day + "T08:49:59").replace(tzinfo=window.BEIJING)
    assert window.seconds_until_allowed(moment, query_budget_seconds=120) == 0


@pytest.mark.parametrize("clock,budget,seconds", [
    ("08:47:59.999999", 120, 0.0), ("08:48:00", 120, 2820.0),
    ("08:49:59.999999", 0.000001, 2700.000001),
    ("09:34:59.999999", 0, 0.000001), ("09:35:00", 120, 0.0),
])
def test_query_budget_and_window_keep_fractional_boundaries(clock, budget, seconds):
    moment = datetime.fromisoformat("2026-10-09T" + clock).replace(tzinfo=window.BEIJING)
    assert window.seconds_until_allowed(moment, query_budget_seconds=budget) == seconds


def test_matches_accepted_calendar():
    root = Path(__file__).resolve().parents[2]
    accepted = {line.strip() for line in (root / "因子/algobench/configs/open5m_calibration_dates_full_2024_2026q2_v1.txt").read_text().splitlines()
                if "2025-01-02" <= line.strip() <= "2026-06-30"}
    first, last = date(2025, 1, 2), date(2026, 6, 30)
    generated = {(first + timedelta(days=i)).isoformat() for i in range((last-first).days + 1)
                 if window.is_trading_day(first + timedelta(days=i))}
    assert len(accepted) == 359
    assert generated == accepted
