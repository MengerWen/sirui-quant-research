"""Open5m统一盘口采样、标准化变化与连续窗口。"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
from .formal_datetime import to_datetime


OBSERVATION_SCHEMA = "open5m_spread_normalized_observation_v1"
MIN_PATH_COVERAGE = 0.8
MIN_MOMENT_CHANGES = 30
MOMENT_VARIANCE_FLOOR = 64.0 * np.finfo(np.float64).eps
MIN_P35_COVERAGE = 0.8


@dataclass(frozen=True)
class Open5mGrid:
    timestamps_ns: np.ndarray
    microprice: np.ndarray
    spread_price: np.ndarray
    observed: np.ndarray
    changes: np.ndarray
    change_observed: np.ndarray

    @property
    def coverage(self) -> float:
        return float(np.mean(self.change_observed)) if len(self.change_observed) else 0.0


def causal_quote_rows(frame: pd.DataFrame) -> pd.DataFrame:
    if frame.empty:
        return frame
    sort = tuple(name for name in ("ts", "event_pos", "seq") if name in frame)
    return first_event_rows(frame, sort)


def first_event_rows(frame: pd.DataFrame, sort: tuple[str, ...]) -> pd.DataFrame:
    """Keep the first stable occurrence of each event position on the requested axis."""
    arrays = [frame[name].to_numpy(copy=False) for name in sort]
    if len(frame) and arrays and all(values.dtype.kind in 'iuM' for values in arrays):
        positions = frame.event_pos.to_numpy(copy=False) if "event_pos" in frame else None
        positions_ordered = positions is None or (
            positions.dtype.kind in 'iu' and not np.any(positions[1:] < positions[:-1]))
        if positions_ordered and all(not np.isnat(values).any()
                for values in arrays if values.dtype.kind == 'M'):
            tied = np.ones(len(frame)-1, dtype=bool)
            for values in arrays:
                if np.any(tied & (values[1:] < values[:-1])):
                    break
                tied &= values[1:] == values[:-1]
            else:
                if positions is not None:
                    repeated = positions[1:] == positions[:-1]
                    if repeated.any():
                        frame = frame.iloc[np.r_[True, ~repeated]]
                return frame.reset_index(drop=True)
    rows = frame.sort_values(list(sort), kind="stable")
    if "event_pos" in rows:
        rows = rows.drop_duplicates("event_pos", keep="first")
    return rows.reset_index(drop=True)


def quote_microprice_spread(frame: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    def column(name: str) -> np.ndarray:
        if name not in frame:
            return np.full(len(frame), np.nan)
        return pd.to_numeric(frame[name], errors="coerce").to_numpy(dtype=float, na_value=np.nan)

    bid, ask = column("best_bid_tick_pre"), column("best_ask_tick_pre")
    bq, aq = column("best_bid_qty_pre"), column("best_ask_qty_pre")
    total = bq + aq
    valid = np.isfinite(bid) & np.isfinite(ask) & np.isfinite(bq) & np.isfinite(aq)
    valid &= (bid > 0) & (ask > bid) & (bq >= 0) & (aq >= 0) & (total > 0)
    micro = np.full(len(frame), np.nan)
    spread = np.full(len(frame), np.nan)
    # 用bid加权价差，避免两个大价格乘数量后相加带来的舍入放大。
    micro[valid] = bid[valid] + (ask[valid] - bid[valid]) * bq[valid] / total[valid]
    spread[valid] = ask[valid] - bid[valid]
    return micro, spread, valid


def build_open5m_grid(frame: pd.DataFrame, *, raw_units_per_tick: float = 1.0) -> Open5mGrid:
    return grid_from_causal_quote_rows(causal_quote_rows(frame), raw_units_per_tick=raw_units_per_tick)


def grid_from_causal_quote_rows(rows: pd.DataFrame, *, raw_units_per_tick: float = 1.0) -> Open5mGrid:
    """Build a grid from rows already normalized by causal_quote_rows."""
    from .replay_options import temporal_quote_frame
    post = temporal_quote_frame(rows, columns=("ts", "event_pos", "best_bid_tick_pre",
        "best_ask_tick_pre", "best_bid_qty_pre", "best_ask_qty_pre"))
    if post is not None and not rows.empty:
        rows = post.drop_duplicates("event_pos").set_index("event_pos").loc[rows.event_pos].reset_index()
    if not np.isfinite(raw_units_per_tick) or raw_units_per_tick <= 0:
        raise ValueError("raw_units_per_tick must be positive and finite")
    timestamps = pd.DatetimeIndex(to_datetime(rows.get("ts", pd.Series(dtype="datetime64[ns]")), errors="coerce"))
    present = ~timestamps.isna()
    if not np.any(present):
        empty = np.empty(0)
        return Open5mGrid(empty.astype(np.int64), empty, empty, empty.astype(bool), empty, empty.astype(bool))
    dates = timestamps[present].normalize().unique()
    if len(dates) != 1:
        raise ValueError("Open5m grid requires exactly one trading date")
    start = dates[0] + pd.Timedelta(hours=9, minutes=30)
    ticks = start.value + np.arange(300, dtype=np.int64) * 1_000_000_000
    inside = present & (timestamps >= start) & (timestamps < start + pd.Timedelta(minutes=5))
    rows = rows.loc[inside].reset_index(drop=True)
    source_ns = timestamps[inside].to_numpy(dtype="datetime64[ns]").astype(np.int64)
    mu, spread, valid = quote_microprice_spread(rows)
    micro_grid, spread_grid = np.full(300, np.nan), np.full(300, np.nan)
    observed = np.zeros(300, dtype=bool)
    if len(rows):
        positions = np.searchsorted(source_ns, ticks, side="right") - 1
        safe = np.maximum(positions, 0)
        observed = (positions >= 0) & (ticks - source_ns[safe] <= 1_000_000_000) & valid[safe]
        micro_grid[observed] = mu[safe[observed]]
        spread_grid[observed] = spread[safe[observed]]
    change_observed = observed[1:] & observed[:-1]
    changes = np.full(299, np.nan)
    # tick * max(spread/tick, 1) 与 max(spread, tick) 在同一价格单位下等价。
    denominator = np.maximum(spread_grid[1:], raw_units_per_tick)
    changes[change_observed] = np.diff(micro_grid)[change_observed] / denominator[change_observed]
    return Open5mGrid(ticks, micro_grid, spread_grid, observed, changes, change_observed)


def complete_rolling_energy(changes: np.ndarray, width: int = 32) -> np.ndarray:
    values = np.asarray(changes, dtype=np.float64)
    if width < 1:
        raise ValueError("width must be positive")
    if len(values) < width:
        return np.empty(0)
    # 每日只有299个变化，直接归约固定小窗口避免prefix相减抹掉低能量窗口。
    windows = np.lib.stride_tricks.sliding_window_view(values, width)
    valid = np.isfinite(windows).all(axis=1)
    result = np.full(len(windows), np.nan)
    result[valid] = np.mean(windows[valid] ** 2, axis=1)
    return result
