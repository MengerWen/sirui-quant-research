from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from .auction import indicative_auction
from .events import build_event_stream
from .io import read_day_code
from .orderbook import BUY, SELL, OrderBook
from .sessions import phase_for_time, trading_grid
from .storage_policy import assert_allowed_derived_artifact


@dataclass
class TradeStats:
    prev_close_i: int = 0
    last_px: int = 0 # 最新成交价
    open_px: int = 0 # 开盘价
    high_px: int = 0 # 最高价
    low_px: int = 0 # 最低价
    cum_vol: int = 0 # 累计成交量
    cum_amt: float = 0.0 # 累计成交额
    n_trades: int = 0 # 成交次数
    price_scale: int = 10000

    def apply_trade(self, price_i: int, qty: int) -> None:
        if price_i <= 0:
            return
        self.last_px = int(price_i)
        if self.open_px == 0:
            self.open_px = int(price_i)
        self.high_px = int(price_i) if self.high_px == 0 else max(self.high_px, int(price_i))
        self.low_px = int(price_i) if self.low_px == 0 else min(self.low_px, int(price_i))
        self.cum_vol += int(qty)
        self.cum_amt += int(qty) * int(price_i) / self.price_scale
        self.n_trades += 1

    def row_values(self) -> dict[str, int | float]:
        return {
            "last_px": self.last_px or self.prev_close_i,
            "open_px": self.open_px,
            "high_px": self.high_px,
            "low_px": self.low_px,
            "cum_vol": self.cum_vol,
            "cum_amt": self.cum_amt,
            "n_trades": self.n_trades,
        }


def build_snapshots(
    events: pd.DataFrame,
    *,
    code: str,
    date: str,
    prev_close_i: int = 0,
    price_scale: int = 10000,
    grid_ms: int = 100,
    top_n: int = 5,
    strict: bool = True,
) -> pd.DataFrame:
    
    events = events.sort_values(["channel_no", "seq"], kind="mergesort").reset_index(drop=True)
    if len(events) and not pd.Series(events["ts"]).is_monotonic_increasing:
        raise ValueError("events are not monotonic by ts after channel_no/seq ordering")
    # 排序，检查事件时间是否单调递增
    
    grid = trading_grid(date, grid_ms=grid_ms) # 今天所有要拍照的时间点
    book = OrderBook(strict=strict) # 当前盘口状态
    stats = TradeStats(prev_close_i=prev_close_i, last_px=prev_close_i, price_scale=price_scale) # 当前成交统计
    
    rows: list[dict[str, object]] = []
    idx = 0
    n_events = len(events)

    for t in grid:
        while idx < n_events and pd.Timestamp(events.at[idx, "ts"]) <= t:
            evtype = events.at[idx, "evtype"]
            if evtype == "order":
                book.apply_order(events.at[idx, "order_id"], events.at[idx, "side"], events.at[idx, "price_i"], events.at[idx, "qty"], events.at[idx, "ord_type"])
            elif evtype == "trade":
                book.apply_trade(events.at[idx, "bid_id"], events.at[idx, "ask_id"], events.at[idx, "qty"])
                stats.apply_trade(events.at[idx, "price_i"], events.at[idx, "qty"])
            elif evtype == "cancel":
                book.apply_cancel(events.at[idx, "order_id"], events.at[idx, "qty"])
            else:
                raise ValueError(f"unknown evtype={evtype!r}")
            # 订单和撤单只影响盘口；成交既影响盘口，也影响成交统计
            idx += 1
        rows.append(_snapshot_row(book, stats, code=code, t=t, top_n=top_n))
    return pd.DataFrame(rows)


def build_trade_stat_boundary_snapshots(
    trades: pd.DataFrame,
    *,
    code: str,
    date: str,
    start: str = "09:30:00",
    end: str = "09:33:00",
    prev_close_i: int = 0,
    price_scale: int = 10000,
) -> pd.DataFrame:
    """Build the two L1 trade-stat states needed by a half-open VWAP window.

    This is the minimal projection of :func:`build_snapshots`: order-book
    depth is deliberately omitted because ``last/open/cum_vol/cum_amt`` only
    depend on trades.  Both cuts are *pre-boundary* states, so their difference
    represents exactly ``[start, end)`` and an event timestamped at ``end`` is
    never included.
    """

    start_ts = pd.Timestamp(f"{date} {start}")
    end_ts = pd.Timestamp(f"{date} {end}")
    if start_ts >= end_ts:
        raise ValueError("boundary snapshot start must precede end")
    required = {"seq", "channel_no", "code", "qty", "price", "data_time"}
    missing = sorted(required.difference(trades.columns))
    if missing:
        raise ValueError(f"trade frame missing columns: {missing}")
    events = trades.loc[:, sorted(required)].copy().sort_values(
        ["channel_no", "seq"], kind="mergesort"
    ).reset_index(drop=True)
    timestamps = pd.to_datetime(events["data_time"], errors="coerce")
    if isinstance(timestamps.dtype, pd.DatetimeTZDtype):
        timestamps = timestamps.dt.tz_convert("Asia/Shanghai").dt.tz_localize(None)
    if timestamps.isna().any():
        raise ValueError("trade frame contains invalid data_time values")
    if len(events) and not timestamps.is_monotonic_increasing:
        raise ValueError("trade events are not monotonic after channel_no/seq ordering")
    price_i = (
        pd.to_numeric(events["price"], errors="coerce").fillna(0).mul(price_scale).round()
        .to_numpy(dtype="int64")
    )
    qty = pd.to_numeric(events["qty"], errors="coerce").fillna(0).to_numpy(dtype="int64")
    valid = (price_i > 0) & (qty >= 0)

    def state_at(cut: pd.Timestamp, boundary: str) -> dict[str, object]:
        selected = valid & timestamps.lt(cut).to_numpy()
        positions = selected.nonzero()[0]
        selected_price = price_i[selected]
        selected_qty = qty[selected]
        return {
            "code": str(code),
            "date": str(date),
            "boundary": boundary,
            "dt": cut,
            "last_px": int(selected_price[-1]) if len(selected_price) else int(prev_close_i),
            "open_px": int(selected_price[0]) if len(selected_price) else 0,
            "high_px": int(selected_price.max()) if len(selected_price) else 0,
            "low_px": int(selected_price.min()) if len(selected_price) else 0,
            "cum_vol": int(selected_qty.sum(dtype="int64")),
            "cum_amt": float(
                np.dot(selected_qty.astype("float64"), selected_price.astype("float64"))
                / price_scale
            ),
            "n_trades": int(len(positions)),
        }

    return pd.DataFrame(
        [state_at(start_ts, "start_pre"), state_at(end_ts, "end_pre")]
    )


def build_day_snapshots(
    code: str,
    date: str,
    *,
    prev_close_i: int = 0,
    price_scale: int = 10000,
    grid_ms: int = 100,
    top_n: int = 5,
    strict: bool = True,
) -> pd.DataFrame:
    # Single-stock debugging compatibility. Batch callers must preload one day
    # through snapshot.query_plan and call build_snapshots_from_tables instead.
    order, trade, cancel = read_day_code(date, code)
    return build_snapshots_from_tables(
        order,
        trade,
        cancel,
        code=code,
        date=date,
        prev_close_i=prev_close_i,
        price_scale=price_scale,
        grid_ms=grid_ms,
        top_n=top_n,
        strict=strict,
    )


def build_snapshots_from_tables(
    order: pd.DataFrame,
    trade: pd.DataFrame,
    cancel: pd.DataFrame,
    *,
    code: str,
    date: str,
    prev_close_i: int = 0,
    price_scale: int = 10000,
    grid_ms: int = 100,
    top_n: int = 5,
    strict: bool = True,
) -> pd.DataFrame:
    """Build snapshots from an already-loaded in-memory day slice."""
    events = build_event_stream(order, trade, cancel, price_scale=price_scale)
    return build_snapshots(events, code=code, date=date, prev_close_i=prev_close_i, price_scale=price_scale, grid_ms=grid_ms, top_n=top_n, strict=strict)


def _snapshot_row(book: OrderBook, stats: TradeStats, *, code: str, t: pd.Timestamp, top_n: int) -> dict[str, object]:
    phase = phase_for_time(t)
    bid_px, bid_sz = book.depth(BUY)
    ask_px, ask_sz = book.depth(SELL)
    total_bid_sz, total_ask_sz = book.totals()
    row: dict[str, object] = {
        "code": code,
        "dt": t,
        "phase": phase,
        "bid_px": bid_px, # 买价
        "bid_sz": bid_sz, # 买量
        "ask_px": ask_px, # 卖价
        "ask_sz": ask_sz, # 卖量
        "total_bid_sz": total_bid_sz,
        "total_ask_sz": total_ask_sz,
        "indic_px": 0,
        "indic_matched_vol": 0,
        "indic_imbalance": 0,
    }
    row.update(stats.row_values())

    # 两种输出形式
    if phase in {"open_call", "close_call"}:
        # 全深度列表，保留了所有价位
        indic = indicative_auction(book, reference_price_i=int(row["last_px"]) if row["last_px"] else stats.prev_close_i)
        row["indic_px"] = indic.price_i
        row["indic_matched_vol"] = indic.matched_vol
        row["indic_imbalance"] = indic.imbalance
        _fill_call_auction_wide(row, indic.price_i, indic.matched_vol, indic.imbalance, top_n=top_n)
    else:
        # 宽表字段，为了和米筐前 5 档快照对比
        _fill_book_wide(row, bid_px, bid_sz, ask_px, ask_sz, top_n=top_n)
    return row


def _fill_book_wide(row: dict[str, object], bid_px: list[int], bid_sz: list[int], ask_px: list[int], ask_sz: list[int], *, top_n: int) -> None:
    # 把盘口前 top_n 档展开
    for i in range(top_n):
        row[f"b{i + 1}"] = bid_px[i] if i < len(bid_px) else 0
        row[f"b{i + 1}_v"] = bid_sz[i] if i < len(bid_sz) else 0
        row[f"a{i + 1}"] = ask_px[i] if i < len(ask_px) else 0
        row[f"a{i + 1}_v"] = ask_sz[i] if i < len(ask_sz) else 0


def _fill_call_auction_wide(row: dict[str, object], price_i: int, matched_vol: int, imbalance: int, *, top_n: int) -> None:
    for i in range(top_n):
        row[f"b{i + 1}"] = 0
        row[f"b{i + 1}_v"] = 0
        row[f"a{i + 1}"] = 0
        row[f"a{i + 1}_v"] = 0
    if top_n >= 1:
        row["b1"] = price_i
        row["a1"] = price_i
        row["b1_v"] = matched_vol
        row["a1_v"] = matched_vol
    if top_n >= 2 and imbalance > 0:
        row["b2_v"] = imbalance
    elif top_n >= 2 and imbalance < 0:
        row["a2_v"] = -imbalance


def write_snapshots(df: pd.DataFrame, path: str | Path) -> None:
    target = assert_allowed_derived_artifact(path, kind="snapshot")
    target.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(target, index=False)
