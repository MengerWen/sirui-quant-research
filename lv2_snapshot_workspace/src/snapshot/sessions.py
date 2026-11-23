from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Iterable

import pandas as pd


OPEN_CALL_START = time(9, 15) # 开盘集合竞价开始
OPEN_MATCH = time(9, 25) # 开盘集合竞价撮合时间点
CONT_AM_START = time(9, 30) # 上午连续竞价开始
CONT_AM_END = time(11, 30) # 上午连续竞价结束
CONT_PM_START = time(13, 0) # 下午连续竞价开始
CLOSE_CALL_START = time(14, 57) # 收盘集合竞价开始
CLOSE_MATCH = time(15, 0) # 收盘集合竞价撮合时间点


def _as_date(value: str | date | datetime) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


def _combine(day: date, value: time) -> datetime:
    return datetime.combine(day, value)


def iter_time_grid(day: str | date | datetime, grid_ms: int = 100) -> Iterable[datetime]:
    """
    Yield the exact SZSE grid points requested by the plan.
    
    生成的时间段是：
    09:15:00.000 到 09:24:59.900
    09:25:00.000 单独一个点

    09:30:00.000 到 11:30:00.000

    13:00:00.000 到 14:56:59.900
    14:57:00.000 到 14:59:59.900
    15:00:00.000 单独一个点
    """
    if not isinstance(grid_ms, int) or isinstance(grid_ms, bool) or grid_ms <= 0:
        raise ValueError('grid_ms must be a positive integer')
    d = _as_date(day)
    step = timedelta(milliseconds=grid_ms)
    ranges = [
        (_combine(d, OPEN_CALL_START), _combine(d, time(9, 24, 59, 900000))),
        (_combine(d, OPEN_MATCH), _combine(d, OPEN_MATCH)),
        (_combine(d, CONT_AM_START), _combine(d, CONT_AM_END)),
        (_combine(d, CONT_PM_START), _combine(d, time(14, 56, 59, 900000))),
        (_combine(d, CLOSE_CALL_START), _combine(d, time(14, 59, 59, 900000))),
        (_combine(d, CLOSE_MATCH), _combine(d, CLOSE_MATCH)),
    ]
    for start, end in ranges:
        t = start
        while t <= end:
            yield t
            t += step


def trading_grid(day: str | date | datetime, grid_ms: int = 100) -> pd.DatetimeIndex:
    if type(grid_ms) is int and 0 < grid_ms <= 86_400_000:
        from .native_snapshot_grid import grid_offsets

        parsed_day = _as_date(day)
        if parsed_day == date.max:
            return pd.DatetimeIndex(list(iter_time_grid(parsed_day, grid_ms=grid_ms)))
        offsets = grid_offsets(grid_ms)
        if offsets is not None:
            midnight = datetime.combine(parsed_day, time())
            dtype = pd.DatetimeIndex([midnight]).dtype
            return pd.DatetimeIndex(midnight + pd.to_timedelta(offsets, unit="ms"), dtype=dtype)
    return pd.DatetimeIndex(list(iter_time_grid(day, grid_ms=grid_ms)))


def phase_for_time(ts: datetime | pd.Timestamp) -> str:
    # 判断某个时间点属于哪个交易阶段
    # 到撮合点本身，代码已经把它当作普通成交后的状态来看
    t = pd.Timestamp(ts).time()
    if OPEN_CALL_START <= t < OPEN_MATCH:
        return "open_call"
    if CLOSE_CALL_START <= t < CLOSE_MATCH:
        return "close_call"
    if t == OPEN_MATCH or t == CLOSE_MATCH:
        return "cont"
    if CONT_AM_START <= t <= CONT_AM_END:
        return "cont"
    if CONT_PM_START <= t < CLOSE_CALL_START:
        return "cont"
    if OPEN_MATCH < t < CONT_AM_START or CONT_AM_END < t < CONT_PM_START:
        return 'break'
    if CLOSE_MATCH < t:
        return 'closed'
    raise ValueError(f"{ts} is outside the configured trading sessions")


def is_continuous_time(ts) -> bool:
    """消息时钟覆盖上午、下午连续竞价，不把收盘集合算入。"""
    stamp = pd.Timestamp(ts)
    seconds = stamp.hour * 3600 + stamp.minute * 60 + stamp.second
    return 34200 <= seconds <= 41400 or 46800 <= seconds < 53820


def continuous_time_mask(values):
    from .events import datetime_series
    times = datetime_series(values)
    seconds = times.dt.hour * 3600 + times.dt.minute * 60 + times.dt.second
    return seconds.between(34200, 41400) | (seconds.ge(46800) & seconds.lt(53820))
