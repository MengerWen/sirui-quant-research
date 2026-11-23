"""A-share calendar and Beijing quiet-window rules; standard library only."""
from __future__ import annotations

from datetime import date, datetime, time as clock_time, timedelta, timezone
from functools import lru_cache
import json
import os
from pathlib import Path
import time
import threading
import warnings

from sirui_trading_window_native import native_calendar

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
    native = native_calendar(CALENDAR_PATH) if type(day) is date else None
    if native is not None:
        status, _ = native.evaluate(day, 0, 0.0, 0, 0)
        if status == 2:
            _unknown_year(day.year)
        return status != 0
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


@lru_cache(maxsize=8)
def _window_seconds(bounds):
    return tuple(value.hour * 3600 + value.minute * 60 + value.second for value in bounds)


def seconds_until_allowed(now=None, *, query_budget_seconds=0.0):
    moment = (now or now_beijing()).astimezone(BEIJING)
    native = native_calendar(CALENDAR_PATH)
    if native is not None:
        micros = ((moment.hour * 60 + moment.minute) * 60 + moment.second) * 1_000_000 + moment.microsecond
        start, end = _window_seconds(QUIET_WINDOW)
        status, wait = native.evaluate(moment.date(), micros, query_budget_seconds, start, end)
        if status == 2:
            _unknown_year(moment.year)
        return wait
    if not is_trading_day(moment.date()):
        return 0.0
    start, end = window_bounds(moment)
    if start <= moment < end or (moment < start and (start - moment).total_seconds() <= query_budget_seconds):
        return (end - moment).total_seconds()
    return 0.0


def calendar_expression(action):
    value = QUIET_WINDOW[action == "thaw"]
    return f"Mon..Fri {value:%H:%M:%S} Asia/Shanghai"


def pause_intervals(paths, end=None, *, start_event="freeze_requested", bounded=True):
    """Merge overlapping ancestor/child pauses from append-only helper journals."""
    end = time.time() if end is None else end
    intervals = []
    for path in paths:
        opened = None
        limit = None
        request_ended = False
        try:
            lines = Path(path).read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                event = json.loads(line)
                stamp = float(event["epoch"])
            except (ValueError, KeyError, TypeError):
                continue
            kind = event.get("event")
            if kind == "freeze_requested":
                request_ended = False
            if kind == start_event and not (start_event == "frozen" and request_ended):
                try:
                    cap = datetime.fromisoformat(event["planned_thaw_at"]).timestamp() + float(event.get("pause_grace_seconds", 900))
                except (ValueError, KeyError, TypeError, OverflowError):
                    cap = stamp + 3600
                if opened is not None and bounded and stamp >= limit:
                    # An unlogged end already resumed the clock at the earlier cap; start a new pause.
                    intervals.append((opened, max(opened, min(end, limit))))
                    opened = None
                if opened is None:
                    opened, limit = stamp, max(stamp, cap)
                else:
                    limit = min(limit, max(opened, cap))
            elif kind in {"thaw", "thaw_observed", "freeze_cancelled", "scope_missing"}:
                request_ended = True
                if opened is not None:
                    # A late end record must not rewind a clock already resumed at its cap.
                    stop = min(stamp, limit) if bounded else stamp
                    intervals.append((opened, max(opened, min(end, stop))))
                    opened = None
        if opened is not None:
            intervals.append((opened, max(opened, min(end, limit) if bounded else end)))
    merged = []
    for start, stop in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], stop))
        else:
            merged.append((start, stop))
    return merged


def event_log_paths():
    return json.loads(os.environ.get("SIRUI_TRADING_EVENT_LOGS", "[]"))


def active_monotonic(paths=None):
    return time.monotonic() - sum(stop-start for start, stop in pause_intervals(
        event_log_paths() if paths is None else paths))


class ActiveTimer(threading.Thread):
    """A timeout measured in running time, including after cgroup thaw."""
    def __init__(self, interval, callback, *, clock=active_monotonic):
        super().__init__(daemon=True)
        self.clock = clock
        self.deadline = clock() + interval
        self.callback = callback
        self.cancelled = threading.Event()

    def cancel(self):
        self.cancelled.set()

    def run(self):
        while not self.cancelled.is_set():
            remaining = self.deadline - self.clock()
            if remaining <= 0:
                if not self.cancelled.is_set():
                    self.callback()
                return
            self.cancelled.wait(min(0.1, remaining))
