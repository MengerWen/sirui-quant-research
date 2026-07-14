"""KKST aggregate validation tests.

Paper source: Kirilenko, Kyle, Samadi & Tuzun (2017), Section II.C,
Table V stale-quote sniping and Table II aggressiveness.
A-share adaptation: account classes are replaced by the union of detected
order flow from EE and SRuns; inventory-based tests are intentionally omitted.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from ..bars import build_l1_series


class KKSTMethod:
    name = "m4_kkst"

    def __init__(self, params: dict) -> None:
        self.snipe_k_trades = int(params["snipe_k_trades"])
        self.resp_window_s = float(params["resp_window_s"])
        self.regression_lags_s = int(params["regression_lags_s"])

    def order_flags(self, ev: pd.DataFrame, life: pd.DataFrame, book: pd.DataFrame | None = None) -> None:
        return None

    def stock_metrics(self, ev: pd.DataFrame, life: pd.DataFrame, book: pd.DataFrame | None, bars: pd.DataFrame | None) -> pd.DataFrame:
        if ev.empty:
            return pd.DataFrame()
        code = str(ev["code"].iloc[0])
        date = str(pd.to_datetime(ev["ts"]).dt.date.iloc[0])
        flagged = _flagged_orders(life)
        taker_qty, total_taker_qty = _aggressive_qty(ev, life, flagged)
        snipe = _snipe_lift(ev, life, bars, flagged, self.snipe_k_trades, self.resp_window_s)
        coef = _flow_price_beta(ev, life, bars, flagged, self.regression_lags_s)
        row = {
            "code": code,
            "date": date,
            "kkst__aggressive_ratio_flagged": float(taker_qty / max(total_taker_qty, 1)),
            "kkst__snipe_taker_lift": snipe["kkst__snipe_taker_lift"],
            "kkst__newlevel_maker_lift": snipe["kkst__newlevel_maker_lift"],
        }
        row.update(coef)
        return pd.DataFrame([row])


def _flagged_orders(life: pd.DataFrame) -> set[int]:
    cols = [c for c in life.columns if c.startswith("flag_") and life[c].dtype != object]
    if not cols:
        return set()
    mask = life[cols].fillna(False).any(axis=1)
    return set(life.loc[mask, "order_id"].astype(int))


def _aggressive_qty(ev: pd.DataFrame, life: pd.DataFrame, flagged: set[int]) -> tuple[int, int]:
    if not flagged:
        return 0, 0
    takers = set(life.loc[life["is_taker"].astype(bool), "order_id"].astype(int))
    qty = 0
    total = 0
    for row in ev[ev["etype"] == "trade"].itertuples(index=False):
        active = int(row.bid_id) if int(row.bid_id) in takers else int(row.ask_id) if int(row.ask_id) in takers else 0
        if active:
            total += int(row.qty)
            if active in flagged:
                qty += int(row.qty)
    return qty, total


def _snipe_lift(ev: pd.DataFrame, life: pd.DataFrame, bars: pd.DataFrame | None, flagged: set[int], k: int, resp_window_s: float) -> dict[str, float]:
    if not flagged and life.empty:
        return {"kkst__snipe_taker_lift": 0.0, "kkst__newlevel_maker_lift": 0.0}
    takers = set(life.loc[life["is_taker"].astype(bool), "order_id"].astype(int))
    suspect_takers = _taker_sequence_orders(ev, life) | (flagged & takers)
    trades = ev[ev["etype"] == "trade"].copy()
    if trades.empty:
        return {"kkst__snipe_taker_lift": 0.0, "kkst__newlevel_maker_lift": 0.0}
    trades = trades.sort_values("ts").reset_index(drop=True)
    trade_ts = pd.to_datetime(trades["ts"])
    base = 0
    total = 0
    for row in trades.itertuples(index=False):
        active = int(row.bid_id) if int(row.bid_id) in takers else int(row.ask_id) if int(row.ask_id) in takers else 0
        total += int(row.qty)
        base += int(row.qty) if active in suspect_takers else 0
    base_share = base / max(total, 1)
    l1 = build_l1_series(ev)
    if l1.empty:
        return {"kkst__snipe_taker_lift": 0.0, "kkst__newlevel_maker_lift": 0.0}
    changes = l1[(l1["ask"].diff().gt(0)) | (l1["bid"].diff().lt(0))].copy()
    orders = ev[ev["etype"] == "order"].sort_values("ts").reset_index(drop=True)
    order_ts = pd.to_datetime(orders["ts"]) if len(orders) else pd.Series(dtype="datetime64[ns]")
    lifts = []
    maker_lifts = []
    for change in changes.itertuples(index=False):
        t = pd.Timestamp(change.ts)
        right = trade_ts.searchsorted(t, side="left")
        prev = trades.iloc[max(0, right - k):right]
        if len(prev):
            fqty = 0
            qty = 0
            for row in prev.itertuples(index=False):
                active = int(row.bid_id) if int(row.bid_id) in takers else int(row.ask_id) if int(row.ask_id) in takers else 0
                qty += int(row.qty)
                fqty += int(row.qty) if active in suspect_takers else 0
            lifts.append((fqty / max(qty, 1)) / max(base_share, 1e-12))
        if len(orders):
            end = t + pd.to_timedelta(resp_window_s, unit="s")
            left = order_ts.searchsorted(t, side="left")
            right = order_ts.searchsorted(end, side="right")
            window_orders = orders.iloc[left:right]
            if len(window_orders):
                maker_lifts.append(float(window_orders["order_id"].astype(int).isin(flagged).mean()) / max(len(flagged) / max(len(life), 1), 1e-12))
    return {
        "kkst__snipe_taker_lift": float(np.nanmean(lifts)) if lifts else 0.0,
        "kkst__newlevel_maker_lift": float(np.nanmean(maker_lifts)) if maker_lifts else 0.0,
    }


def _flow_price_beta(ev: pd.DataFrame, life: pd.DataFrame, bars: pd.DataFrame | None, flagged: set[int], max_lag_s: int) -> dict[str, float]:
    if bars is None or bars.empty or not flagged:
        return {"kkst__flow_price_beta0": 0.0}
    trades = ev[ev["etype"] == "trade"].copy()
    if trades.empty:
        return {"kkst__flow_price_beta0": 0.0}
    trades["bucket_ts"] = pd.to_datetime(trades["ts"]).dt.floor("1s")
    trades["signed_qty"] = [
        int(r.qty) * ((1 if int(r.bid_id) in flagged else 0) - (1 if int(r.ask_id) in flagged else 0))
        for r in trades.itertuples(index=False)
    ]
    flow = trades.groupby("bucket_ts")["signed_qty"].sum()
    mid = bars.set_index(pd.to_datetime(bars["bucket_ts"]))["mid_1s"].diff().rename("dmid")
    joined = pd.concat([flow, mid.rename("dmid")], axis=1).dropna()
    if len(joined) < 2 or joined["signed_qty"].var() == 0:
        return {"kkst__flow_price_beta0": 0.0}
    rows: dict[str, float] = {}
    for lag in range(0, min(int(max_lag_s), 5) + 1):
        y = joined["dmid"].shift(-lag)
        x = joined["signed_qty"]
        valid = pd.concat([x, y], axis=1).dropna()
        if len(valid) < 2 or valid["signed_qty"].var() == 0:
            beta = 0.0
        else:
            beta = float(np.cov(valid["signed_qty"], valid["dmid"])[0, 1] / np.var(valid["signed_qty"]))
        rows[f"kkst__flow_price_beta_lag{lag}"] = beta
    rows["kkst__flow_price_beta0"] = rows.get("kkst__flow_price_beta_lag0", 0.0)
    return rows


def _taker_sequence_orders(ev: pd.DataFrame, life: pd.DataFrame, *, max_gap_s: float = 1.0) -> set[int]:
    if life.empty:
        return set()
    takers = life.set_index("order_id")["is_taker"].astype(bool).to_dict()
    side = life.set_index("order_id")["side"].astype(str).to_dict()
    trades = ev[ev["etype"] == "trade"].sort_values("ts")
    suspect: set[int] = set()
    prev_side = ""
    prev_ts: pd.Timestamp | None = None
    prev_oid = 0
    for row in trades.itertuples(index=False):
        oid = int(row.bid_id) if bool(takers.get(int(row.bid_id), False)) else int(row.ask_id) if bool(takers.get(int(row.ask_id), False)) else 0
        cur_side = str(side.get(oid, ""))
        ts = pd.Timestamp(row.ts)
        if oid and prev_oid and cur_side == prev_side and prev_ts is not None and (ts - prev_ts).total_seconds() <= max_gap_s:
            suspect.add(prev_oid)
            suspect.add(oid)
        prev_oid = oid
        prev_side = cur_side
        prev_ts = ts
    return suspect
