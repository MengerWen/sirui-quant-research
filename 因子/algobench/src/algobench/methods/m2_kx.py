"""KX surveillance metrics.

Paper source: Stanton-Cook et al. surveillance white paper, OTR, short-life
cancels, quote stuffing and price fade sections.
A-share adaptation: thresholds are 1s-first and configurable; price fade is
estimated from cancel events after active trades because broker IDs are absent.
"""

from __future__ import annotations

import pandas as pd

from ..bars import bucketize, build_l1_series


class KXMethod:
    name = "m2_kx"

    def __init__(self, params: dict) -> None:
        self.otr_bucket_s = int(params["otr_bucket_s"])
        self.short_thresholds = [float(x) for x in params["short_life_thresholds_s"]]
        self.burst_window_s = int(params["burst_window_s"])
        self.burst_min_moves = int(params["burst_min_moves"])
        self.fade_window_s = float(params["fade_window_s"])
        self.fade_price_band_ticks = float(params.get("fade_price_band_ticks", 0))

    def order_flags(self, ev: pd.DataFrame, life: pd.DataFrame, book: pd.DataFrame | None = None) -> None:
        return None

    def stock_metrics(self, ev: pd.DataFrame, life: pd.DataFrame, book: pd.DataFrame | None, bars: pd.DataFrame | None) -> pd.DataFrame:
        if ev.empty:
            return pd.DataFrame()
        code = str(ev["code"].iloc[0])
        date = str(pd.to_datetime(ev["ts"]).dt.date.iloc[0])
        orders = int((ev["etype"] == "order").sum())
        cancels = int((ev["etype"] == "cancel").sum())
        trades = int((ev["etype"] == "trade").sum())
        burst = _burst_stats(ev, self.burst_window_s, self.burst_min_moves)
        row = {
            "code": code,
            "date": date,
            "kx__otr_day": float((orders + cancels) / max(trades, 1)),
            "kx__burst_count": float(burst["count"]),
            "kx__burst_seconds": float(burst["seconds"]),
            "kx__fade_full_prob": 0.0,
            "kx__fade_partial_prob": 0.0,
        }
        if not life.empty:
            cancelled = life["end_state"].astype(str).isin(["cancelled", "partial_cancelled"])
            for threshold in self.short_thresholds:
                key = f"kx__short_cancel_lt_{threshold:g}s"
                row[key] = float((cancelled & life["life_s"].astype(float).lt(threshold)).mean())
            qs = life["life_s"].astype(float).quantile([0.10, 0.25, 0.50, 0.75, 0.90])
            for q, value in qs.items():
                row[f"kx__life_p{int(q * 100):02d}"] = float(value)
        fade = _price_fade(ev, life, self.fade_window_s, self.fade_price_band_ticks)
        row.update(fade)
        return pd.DataFrame([row])

    def bucket_metrics(self, ev: pd.DataFrame) -> pd.DataFrame:
        if ev.empty:
            return pd.DataFrame()
        tmp = ev.copy()
        tmp["bucket_ts"] = bucketize(tmp, "ts", seconds=self.otr_bucket_s)
        grouped = tmp.groupby("bucket_ts")
        out = grouped["etype"].value_counts().unstack(fill_value=0).reset_index()
        for col in ["order", "cancel", "trade"]:
            if col not in out:
                out[col] = 0
        out["kx__otr"] = (out["order"] + out["cancel"]) / out["trade"].clip(lower=1)
        out["code"] = str(ev["code"].iloc[0])
        out["date"] = str(pd.to_datetime(ev["ts"]).dt.date.iloc[0])
        return out[["code", "date", "bucket_ts", "kx__otr"]]


def _burst_count(ev: pd.DataFrame, window_s: int, min_moves: int) -> int:
    return int(_burst_stats(ev, window_s, min_moves)["count"])


def _burst_stats(ev: pd.DataFrame, window_s: int, min_moves: int) -> dict[str, float]:
    l1 = build_l1_series(ev)
    if l1.empty:
        return {"count": 0.0, "seconds": 0.0}
    changed = l1[["bid", "ask"]].diff().fillna(0).abs().sum(axis=1).gt(0).astype(int)
    indexed = pd.Series(changed.to_numpy(), index=pd.to_datetime(l1["ts"]))
    counts = indexed.rolling(f"{int(window_s)}s", min_periods=1).sum()
    active = counts.ge(int(min_moves))
    starts = active & ~active.shift(1, fill_value=False)
    times = pd.Series(pd.to_datetime(l1["ts"]).to_numpy())
    seconds_to_next = times.shift(-1).sub(times).dt.total_seconds().fillna(0.0).clip(lower=0.0)
    return {"count": float(starts.sum()), "seconds": float(seconds_to_next[active.to_numpy()].sum())}


def _price_fade(ev: pd.DataFrame, life: pd.DataFrame, window_s: float, price_band_ticks: float = 0.0) -> dict[str, float]:
    trades = ev[ev["etype"] == "trade"].copy()
    cancels = ev[ev["etype"] == "cancel"].copy()
    if trades.empty or cancels.empty or life.empty:
        return {"kx__fade_full_prob": 0.0, "kx__fade_partial_prob": 0.0}
    side_by_order = life.set_index("order_id")["side"].astype(str).to_dict()
    taker_by_order = life.set_index("order_id")["is_taker"].astype(bool).to_dict()
    price_by_order = life.set_index("order_id")["submit_price_tick"].astype(int).to_dict()
    pos_by_order = life.set_index("order_id")["submit_pos"].astype(int).to_dict()
    cancel_side = cancels["order_id"].astype(int).map(side_by_order).fillna("")
    cancel_price = cancels["order_id"].astype(int).map(price_by_order).fillna(0).astype(int)
    cancel_times = pd.to_datetime(cancels["ts"])
    cancel_qty = cancels["qty"].astype(int)
    side_windows: dict[str, pd.DataFrame] = {}
    for side in ["B", "S"]:
        part = pd.DataFrame(
            {"ts": cancel_times[cancel_side == side], "qty": cancel_qty[cancel_side == side], "price_tick": cancel_price[cancel_side == side]}
        ).sort_values("ts")
        side_windows[side] = part.reset_index(drop=True)
    full = 0
    partial = 0
    for trade in trades.itertuples(index=False):
        t0 = pd.Timestamp(trade.ts)
        end = t0 + pd.to_timedelta(window_s, unit="s")
        bid_taker = bool(taker_by_order.get(int(trade.bid_id), False))
        ask_taker = bool(taker_by_order.get(int(trade.ask_id), False))
        if bid_taker and not ask_taker:
            maker_id = int(trade.ask_id)
        elif ask_taker and not bid_taker:
            maker_id = int(trade.bid_id)
        else:
            bid_newer = int(pos_by_order.get(int(trade.bid_id), -1)) >= int(pos_by_order.get(int(trade.ask_id), -1))
            maker_id = int(trade.ask_id) if bid_newer else int(trade.bid_id)
        same_side = side_by_order.get(maker_id, "")
        part = side_windows.get(same_side, pd.DataFrame())
        if len(part):
            times = part["ts"]
            left = times.searchsorted(t0, side="left")
            right = times.searchsorted(end, side="right")
            window = part.iloc[left:right]
            if price_band_ticks <= 0:
                window = window[window["price_tick"].eq(int(trade.price_tick))]
            else:
                window = window[(window["price_tick"] - int(trade.price_tick)).abs().le(price_band_ticks)]
            qty = int(window["qty"].sum()) if len(window) else 0
        else:
            qty = 0
        partial += int(qty > 0)
        full += int(qty >= int(trade.qty))
    denom = max(len(trades), 1)
    return {"kx__fade_full_prob": full / denom, "kx__fade_partial_prob": partial / denom}
