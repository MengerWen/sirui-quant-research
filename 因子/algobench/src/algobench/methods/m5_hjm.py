"""HJM economic consequence measures.

Paper source: Hendershott, Jones & Menkveld (2011), Section II.A-B,
Equations (1)-(4), and Section IV trade-size tables. The reported spread
columns use the half-spread convention q(p-m)/m for cross-paper consistency.
A-share adaptation: trade direction uses order-id taker reconstruction rather
than Lee-Ready; measures are validators, not alpha tests.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


class HJMMethod:
    name = "m5_hjm"

    def __init__(self, params: dict) -> None:
        self.horizon_s = int(params["realized_spread_horizon_s"])

    def order_flags(self, ev: pd.DataFrame, life: pd.DataFrame, book: pd.DataFrame | None = None) -> None:
        return None

    def stock_metrics(self, ev: pd.DataFrame, life: pd.DataFrame, book: pd.DataFrame | None, bars: pd.DataFrame | None) -> pd.DataFrame:
        if ev.empty:
            return pd.DataFrame()
        code = str(ev["code"].iloc[0])
        date = str(pd.to_datetime(ev["ts"]).dt.date.iloc[0])
        trades = ev[ev["etype"] == "trade"].copy()
        if trades.empty or bars is None or bars.empty:
            return pd.DataFrame([_zero_row(code, date)])
        mids = bars[["bucket_ts", "mid_1s"]].copy()
        mids["bucket_ts"] = pd.to_datetime(mids["bucket_ts"]).astype("datetime64[ns]")
        mids = mids[mids["mid_1s"].gt(0)].sort_values("bucket_ts")
        if mids.empty:
            return pd.DataFrame([_zero_row(code, date)])
        taker = life.set_index("order_id")["is_taker"].astype(bool).to_dict()
        trade_frame = trades[["ts", "price_tick", "qty", "bid_id", "ask_id"]].copy()
        trade_frame["ts"] = pd.to_datetime(trade_frame["ts"]).astype("datetime64[ns]")
        trade_frame["target_ts"] = trade_frame["ts"] + pd.to_timedelta(self.horizon_s, unit="s")
        trade_frame["target_ts"] = trade_frame["target_ts"].astype("datetime64[ns]")
        trade_frame["q"] = [
            1 if bool(taker.get(int(row.bid_id), False)) else -1 if bool(taker.get(int(row.ask_id), False)) else 0
            for row in trade_frame.itertuples(index=False)
        ]
        trade_frame = trade_frame[trade_frame["q"].ne(0)].sort_values("ts")
        if trade_frame.empty:
            return pd.DataFrame([_zero_row(code, date)])
        cur = pd.merge_asof(trade_frame, mids.rename(columns={"bucket_ts": "ts", "mid_1s": "mid0"}), on="ts", direction="backward")
        fut = pd.merge_asof(
            cur.sort_values("target_ts"),
            mids.rename(columns={"bucket_ts": "target_ts", "mid_1s": "mid1"}),
            on="target_ts",
            direction="backward",
        ).sort_values("ts")
        fut = fut[fut["mid0"].gt(0) & fut["mid1"].gt(0)].copy()
        if fut.empty:
            return pd.DataFrame([_zero_row(code, date)])
        fut["espread"] = fut["q"] * (fut["price_tick"].astype(float) - fut["mid0"].astype(float)) / fut["mid0"].astype(float)
        fut["rspread"] = fut["q"] * (fut["price_tick"].astype(float) - fut["mid1"].astype(float)) / fut["mid0"].astype(float)
        fut["advsel"] = fut["espread"] - fut["rspread"]
        df = fut
        weights = df["qty"] / max(float(df["qty"].sum()), 1.0)
        row = {
            "code": code,
            "date": date,
            "hjm__espread_bps": float((df["espread"] * weights).sum() * 10000),
            "hjm__rspread_bps": float((df["rspread"] * weights).sum() * 10000),
            "hjm__advsel_bps": float((df["advsel"] * weights).sum() * 10000),
            "hjm__trade_size": float(df["qty"].mean()),
            "hjm__msg_per_volume": float(len(ev) / max(float(trades["qty"].sum()), 1.0)),
        }
        return pd.DataFrame([row])


def _zero_row(code: str, date: str) -> dict[str, float | str]:
    return {
        "code": code,
        "date": date,
        "hjm__espread_bps": 0.0,
        "hjm__rspread_bps": 0.0,
        "hjm__advsel_bps": 0.0,
        "hjm__trade_size": 0.0,
        "hjm__msg_per_volume": 0.0,
    }
