"""A-share calendar and Beijing quiet-window rules; standard library only."""
from __future__ import annotations

from datetime import date, datetime, time as clock_time, timedelta, timezone
from functools import lru_cache
import json
from pathlib import Path
import warnings

BEIJING = timezone(timedelta(hours=8))
QUIET_WINDOW = (clock_time(8, 50), clock_time(9, 35))
MYSQL_DRAIN_END = clock_time(8, 55)
FREEZE_WARNING_TIME = clock_time(8, 58)
CALENDAR_PATH = Path(__file__).with_name("trading_holidays.json")


@lru_cache(maxsize=1)
def calendar():
    return json.loads(CALENDAR_PATH.read_text(encoding="utf-8"))["years"]


@lru_cache(maxsize=None)
def _unknown_year(year):
    warnings.warn(f"A-share calendar has no {year} data; treating every weekday as a trading day",
                  RuntimeWarning, stacklevel=3)


def is_trading_day(day: date) -> bool:
    if day.weekday() >= 5:
        return False
    entry = calendar().get(str(day.year))
    if entry is None:
        _unknown_year(day.year)
        return True
    text = day.isoformat()
    return not any(start <= text <= end for start, end in entry["closed_ranges"])


def now_beijing():
    return datetime.now(BEIJING)


def window_bounds(moment):
    moment = moment.astimezone(BEIJING)
    return tuple(moment.replace(hour=value.hour, minute=value.minute, second=value.second,
                                microsecond=0) for value in QUIET_WINDOW)


def seconds_until_allowed(now=None, *, query_budget_seconds=0.0):
    moment = (now or now_beijing()).astimezone(BEIJING)
    if not is_trading_day(moment.date()):
        return 0.0
    start, end = window_bounds(moment)
    if start <= moment < end or (moment < start and (start - moment).total_seconds() <= query_budget_seconds):
        return (end - moment).total_seconds()
    return 0.0


def calendar_expression(action):
    value = QUIET_WINDOW[action == "thaw"]
    return f"Mon..Fri {value:%H:%M:%S} Asia/Shanghai"
