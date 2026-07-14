"""CCP eight-proxy HFT panel.

Paper source: Chakrabarty, Comerton-Forde & Pascual (2023), Section 2,
Appendix A, Table IV and Figure 3.a.
A-share adaptation: all proxies are unscaled; FleetOrd and SResp use the
configured 1s window, IOC is implemented as taker-order intensity.
"""

from __future__ import annotations

import pandas as pd

from ..bars import bucketize, build_l1_series
from ..paths import ensure_reuse_paths


class CCPMethod:
    name = "m3_ccp"

    def __init__(self, params: dict) -> None:
        self.bucket_s = int(params["bucket_s"])
        self.near_bbo_ticks = int(params["near_bbo_ticks"])
        self.fast_window_s = float(params["fast_window_s"])
        self.resp_window_s = float(params["resp_window_s"])
        self.sruns_link_window_ms = int(params["sruns_link_window_ms"])
        self.sruns_qty_tol = float(params.get("sruns_qty_tol", 0.0))
        self.sruns_abs_qty_tol_lots = float(params.get("sruns_abs_qty_tol_lots", 0.0))
        self.sruns_abs_qty_tol_min_lots = float(params.get("sruns_abs_qty_tol_min_lots", 0.0))
        price_band = params.get("sruns_price_band_ticks", None)
        self.sruns_price_band_ticks = None if price_band is None else int(price_band)
        self.sruns_require_same_channel = bool(params.get("sruns_require_same_channel", False))
        self.run_min_len_msg = int(params.get("run_min_len_msg", params.get("run_min_len", 10)))
        self.run_min_len_field = str(params.get("run_min_len_field", "message_count"))
        self.flick_sub_bucket_s = float(params["flick_sub_bucket_s"])
        self._runs_cache: tuple[int, int, pd.DataFrame] | None = None
        self._bucket_cache: tuple[int, int, int, pd.DataFrame] | None = None

    def order_flags(self, ev: pd.DataFrame, life: pd.DataFrame, book: pd.DataFrame | None = None) -> pd.DataFrame:
        runs = self._runs(ev, life)
        order_ids: set[int] = set()
        if not runs.empty:
            for ids in runs.loc[self._run_length(runs).ge(self.run_min_len_msg), "order_ids"]:
                order_ids.update(int(x) for x in ids)
        return pd.DataFrame({"order_id": life["order_id"], "flag_ccp_sruns": life["order_id"].isin(order_ids)})

    def stock_metrics(self, ev: pd.DataFrame, life: pd.DataFrame, book: pd.DataFrame | None, bars: pd.DataFrame | None) -> pd.DataFrame:
        bucket = self.bucket_metrics(ev, life, bars)
        if bucket.empty:
            return pd.DataFrame()
        cols_sum = [
            "ccp__mess",
            "ccp__can",
            "ccp__fleet",
            "ccp__ioc",
            "ccp__sresp",
            "ccp__sruns_all",
            "ccp__sruns",
            "ccp__sruns_msg10",
            "ccp__sruns_wt",
            "ccp__quoteint",
        ]
        cols_mean = ["ccp__flick"]
        row = {"code": bucket["code"].iloc[0], "date": bucket["date"].iloc[0]}
        for col in cols_sum:
            row[col] = float(bucket[col].sum()) if col in bucket else 0.0
        for col in cols_mean:
            row[col] = float(bucket[col].mean()) if col in bucket and len(bucket) else 0.0
        return pd.DataFrame([row])

    def bucket_metrics(self, ev: pd.DataFrame, life: pd.DataFrame, bars: pd.DataFrame | None) -> pd.DataFrame:
        if ev.empty:
            return pd.DataFrame()
        cache_key = (id(ev), id(life), id(bars))
        if (
            self._bucket_cache is not None
            and self._bucket_cache[0] == cache_key[0]
            and self._bucket_cache[1] == cache_key[1]
            and self._bucket_cache[2] == cache_key[2]
        ):
            return self._bucket_cache[3].copy()
        tmp = ev.copy()
        tmp["bucket_ts"] = bucketize(tmp, "ts", seconds=self.bucket_s)
        code = str(tmp["code"].iloc[0])
        date = str(pd.to_datetime(tmp["ts"]).dt.date.iloc[0])
        panel = tmp[["bucket_ts"]].drop_duplicates().sort_values("bucket_ts").reset_index(drop=True)
        panel["code"] = code
        panel["date"] = date
        near = tmp[tmp["etype"].isin(["order", "cancel"])]
        if "best_same_side_tick" in life.columns:
            near_life = life[["order_id", "bbo_diff_ticks"]]
            near = near.merge(near_life, on="order_id", how="left")
            near = near[near["bbo_diff_ticks"].abs().le(self.near_bbo_ticks)]
        panel = _merge_count(panel, near, "ccp__mess", bucket_s=self.bucket_s)
        panel = _merge_count(panel, near[near["etype"] == "cancel"], "ccp__can", bucket_s=self.bucket_s)
        fleet = life[
            life["life_s"].astype(float).lt(self.fast_window_s)
            & life["end_state"].astype(str).isin(["cancelled", "partial_cancelled"])
        ].copy()
        if not fleet.empty:
            fleet["bucket_ts"] = pd.to_datetime(fleet["submit_ts"]).dt.floor(f"{self.bucket_s}s")
        panel = _merge_count(panel, fleet, "ccp__fleet", ts_ready=True, bucket_s=self.bucket_s)
        ioc = life[life["is_taker"].astype(bool)].copy()
        if not ioc.empty:
            ioc["bucket_ts"] = pd.to_datetime(ioc["submit_ts"]).dt.floor(f"{self.bucket_s}s")
        panel = _merge_count(panel, ioc, "ccp__ioc", ts_ready=True, bucket_s=self.bucket_s)
        sresp = self._sresp_events(ev, life)
        panel = _merge_count(panel, sresp, "ccp__sresp", ts_ready=True, bucket_s=self.bucket_s)
        runs = self._runs(ev, life)
        if not runs.empty:
            runs_all = runs.copy()
            runs_all["bucket_ts"] = pd.to_datetime(runs_all["start_ts"]).dt.floor(f"{self.bucket_s}s")
            runs_main = runs_all[self._run_length(runs_all).ge(self.run_min_len_msg)].copy()
            runs_msg10 = runs_all[runs_all["message_count"].astype(int).ge(10)].copy()
            runs_wt = runs_all.copy()
            runs_wt["count"] = (runs_wt["n_orders"].astype(int) - 1).clip(lower=0)
        else:
            runs_all = runs_main = runs_msg10 = runs_wt = runs
        panel = _merge_count(panel, runs_all, "ccp__sruns_all", ts_ready=True, bucket_s=self.bucket_s)
        panel = _merge_count(panel, runs_main, "ccp__sruns", ts_ready=True, bucket_s=self.bucket_s)
        panel = _merge_count(panel, runs_msg10, "ccp__sruns_msg10", ts_ready=True, bucket_s=self.bucket_s)
        panel = _merge_count(panel, runs_wt, "ccp__sruns_wt", ts_ready=True, bucket_s=self.bucket_s)
        quote = tmp.copy()
        if bars is not None and not bars.empty:
            b = bars.copy()
            b["bucket_ts"] = pd.to_datetime(b["bucket_ts"]).dt.floor(f"{self.bucket_s}s")
            b["quote_move"] = b[["bid_1s", "ask_1s", "bidqty_1s", "askqty_1s"]].diff().abs().sum(axis=1).gt(0)
            q = b.groupby("bucket_ts")["quote_move"].sum().rename("ccp__quoteint").reset_index()
            flick = b.groupby("bucket_ts")["mid_1s"].std().fillna(0.0).rename("ccp__flick").reset_index()
            panel = panel.merge(q, on="bucket_ts", how="left").merge(flick, on="bucket_ts", how="left")
        else:
            panel = _merge_count(panel, quote, "ccp__quoteint", bucket_s=self.bucket_s)
            panel["ccp__flick"] = 0.0
        for col in [
            "ccp__mess",
            "ccp__can",
            "ccp__fleet",
            "ccp__ioc",
            "ccp__sresp",
            "ccp__sruns_all",
            "ccp__sruns",
            "ccp__sruns_msg10",
            "ccp__sruns_wt",
            "ccp__quoteint",
            "ccp__flick",
        ]:
            if col not in panel:
                panel[col] = 0.0
            panel[col] = panel[col].fillna(0.0)
        self._bucket_cache = (cache_key[0], cache_key[1], cache_key[2], panel.copy())
        return panel

    def _runs(self, ev: pd.DataFrame, life: pd.DataFrame) -> pd.DataFrame:
        cache_key = (id(ev), id(life))
        if self._runs_cache is not None and self._runs_cache[0] == cache_key[0] and self._runs_cache[1] == cache_key[1]:
            return self._runs_cache[2]
        ensure_reuse_paths()
        from lowlat.runs import build_runs

        runs, _links = build_runs(
            ev,
            life,
            link_window_ms=self.sruns_link_window_ms,
            qty_tol=self.sruns_qty_tol,
            abs_qty_tol_lots=self.sruns_abs_qty_tol_lots,
            abs_qty_tol_min_lots=self.sruns_abs_qty_tol_min_lots,
            price_band_ticks=self.sruns_price_band_ticks,
            require_same_channel=self.sruns_require_same_channel,
        )
        self._runs_cache = (cache_key[0], cache_key[1], runs)
        return runs

    def _run_length(self, runs: pd.DataFrame) -> pd.Series:
        field = self.run_min_len_field if self.run_min_len_field in runs.columns else "message_count"
        return runs[field].astype(int)

    def _sresp_events(self, ev: pd.DataFrame, life: pd.DataFrame) -> pd.DataFrame:
        if ev.empty:
            return pd.DataFrame(columns=["bucket_ts"])
        l1 = build_l1_series(ev)
        if l1.empty:
            return pd.DataFrame(columns=["bucket_ts"])
        l1 = l1.sort_values("event_pos").reset_index(drop=True)
        prev_bid = l1["bid"].shift(1).fillna(0)
        prev_ask = l1["ask"].shift(1).fillna(0)
        bid_improved = l1["bid"].gt(prev_bid) & prev_bid.gt(0)
        ask_improved = l1["ask"].lt(prev_ask) & prev_ask.gt(0) & l1["ask"].gt(0)
        improvements = l1[bid_improved | ask_improved].copy()
        if improvements.empty:
            return pd.DataFrame(columns=["bucket_ts"])
        improvements["improved_side"] = "B"
        improvements.loc[ask_improved, "improved_side"] = "S"
        improvements["improved_price"] = improvements["bid"]
        improvements.loc[ask_improved, "improved_price"] = improvements.loc[ask_improved, "ask"]

        events = ev.sort_values(["ts", "event_pos"]).reset_index(drop=True).copy()
        if len(events) > 20_000:
            return _sresp_events_vectorized(events, improvements, life, self.bucket_s, self.resp_window_s)
        event_times = pd.to_datetime(events["ts"]).to_numpy()
        side_by_order = life.set_index("order_id")["side"].astype(str).to_dict() if "side" in life else {}
        taker_by_order = life.set_index("order_id")["is_taker"].astype(bool).to_dict() if "is_taker" in life else {}
        rows = []
        for imp in improvements.itertuples(index=False):
            t0 = pd.Timestamp(imp.ts)
            end = t0 + pd.to_timedelta(self.resp_window_s, unit="s")
            left = event_times.searchsorted(t0.to_datetime64(), side="left")
            right = event_times.searchsorted(end.to_datetime64(), side="right")
            window = events.iloc[left:right]
            window = window[window["event_pos"].astype(int).gt(int(imp.event_pos))]
            for row in window.itertuples(index=False):
                kind = _response_kind(row, str(imp.improved_side), int(imp.improved_price), side_by_order, taker_by_order)
                if kind:
                    rows.append({"bucket_ts": pd.Timestamp(row.ts).floor(f"{self.bucket_s}s"), "response_kind": kind})
                    break
        if not rows:
            return pd.DataFrame(columns=["bucket_ts", "response_kind"])
        return pd.DataFrame(rows)


def _response_kind(row: object, improved_side: str, improved_price: int, side_by_order: dict[int, str], taker_by_order: dict[int, bool]) -> str:
    if row.etype == "order":
        side = str(row.side)
        price = int(row.price_tick)
        if side == improved_side and ((side == "B" and price > improved_price) or (side == "S" and 0 < price < improved_price)):
            return "same_side_more_aggressive_repost"
        if side == improved_side:
            return "same_side_order"
    if row.etype == "cancel":
        side = str(side_by_order.get(int(row.order_id), ""))
        if side == improved_side:
            return "same_side_cancel"
        if side and side != improved_side:
            return "opposite_side_cancel"
    if row.etype == "trade" and int(row.price_tick) == int(improved_price):
        bid_taker = bool(taker_by_order.get(int(row.bid_id), False))
        ask_taker = bool(taker_by_order.get(int(row.ask_id), False))
        taker_side = "B" if bid_taker else "S" if ask_taker else ""
        if (improved_side == "B" and taker_side == "S") or (improved_side == "S" and taker_side == "B"):
            return "trade_against_improved_quote"
    return ""


def _sresp_events_vectorized(events: pd.DataFrame, improvements: pd.DataFrame, life: pd.DataFrame, bucket_s: int, resp_window_s: float) -> pd.DataFrame:
    side_by_order = life.set_index("order_id")["side"].astype(str).to_dict() if "side" in life else {}
    taker_by_order = life.set_index("order_id")["is_taker"].astype(bool).to_dict() if "is_taker" in life else {}
    order_candidates: dict[str, dict[str, object]] = {}
    orders = events[events["etype"].eq("order") & events["side"].astype(str).isin(["B", "S"])].copy()
    for side, part in orders.groupby(orders["side"].astype(str), sort=False):
        order_candidates[str(side)] = _candidate_arrays(part, bucket_s)

    cancels = events[events["etype"].eq("cancel")].copy()
    if not cancels.empty:
        cancel_side = cancels["order_id"].astype(int).map(side_by_order).fillna("")
        cancels = cancels[cancel_side.isin(["B", "S"])]
    cancel_candidates = _candidate_arrays(cancels, bucket_s)

    trades = events[events["etype"].eq("trade")].copy()
    trade_candidates: dict[tuple[str, int], dict[str, object]] = {}
    if not trades.empty:
        bid_taker = pd.Series([bool(taker_by_order.get(int(order_id), False)) for order_id in trades["bid_id"]], index=trades.index)
        ask_taker = pd.Series([bool(taker_by_order.get(int(order_id), False)) for order_id in trades["ask_id"]], index=trades.index)
        trades = trades.copy()
        trades["improved_side"] = ""
        trades.loc[ask_taker & ~bid_taker, "improved_side"] = "B"
        trades.loc[bid_taker & ~ask_taker, "improved_side"] = "S"
        trades = trades[trades["improved_side"].isin(["B", "S"])]
        for key, part in trades.groupby(["improved_side", "price_tick"], sort=False):
            trade_candidates[(str(key[0]), int(key[1]))] = _candidate_arrays(part, bucket_s)

    rows: list[dict[str, object]] = []
    for imp in improvements.itertuples(index=False):
        t0 = pd.Timestamp(imp.ts)
        end = t0 + pd.to_timedelta(resp_window_s, unit="s")
        side = str(imp.improved_side)
        price = int(imp.improved_price)
        pos = int(imp.event_pos)
        hits = [
            _first_window_hit(order_candidates.get(side), t0, end, pos, "same_side_order"),
            _first_window_hit(cancel_candidates, t0, end, pos, "cancel_response"),
            _first_window_hit(trade_candidates.get((side, price)), t0, end, pos, "trade_against_improved_quote"),
        ]
        hits = [hit for hit in hits if hit is not None]
        if hits:
            hit = min(hits, key=lambda item: (item["ts"], item["event_pos"]))
            rows.append({"bucket_ts": hit["bucket_ts"], "response_kind": hit["response_kind"], "count": 1})
    if not rows:
        return pd.DataFrame(columns=["bucket_ts", "response_kind", "count"])
    return pd.DataFrame(rows)


def _candidate_arrays(part: pd.DataFrame, bucket_s: int) -> dict[str, object]:
    if part is None or part.empty:
        return {}
    tmp = part.sort_values(["ts", "event_pos"]).copy()
    return {
        "times": pd.to_datetime(tmp["ts"]).to_numpy(),
        "pos": tmp["event_pos"].astype(int).to_numpy(),
        "bucket": pd.to_datetime(tmp["ts"]).dt.floor(f"{int(bucket_s)}s").to_numpy(),
    }


def _first_window_hit(candidates: dict[str, object] | None, start: pd.Timestamp, end: pd.Timestamp, event_pos: int, kind: str) -> dict[str, object] | None:
    if not candidates:
        return None
    times = candidates["times"]
    left = times.searchsorted(start.to_datetime64(), side="left")
    right = times.searchsorted(end.to_datetime64(), side="right")
    if right <= left:
        return None
    pos = candidates["pos"][left:right]
    mask = pos > event_pos
    if not mask.any():
        return None
    offset = int(mask.argmax())
    idx = left + offset
    return {
        "ts": pd.Timestamp(times[idx]),
        "event_pos": int(candidates["pos"][idx]),
        "bucket_ts": pd.Timestamp(candidates["bucket"][idx]),
        "response_kind": kind,
    }


def _merge_count(panel: pd.DataFrame, source: pd.DataFrame, col: str, *, ts_ready: bool = False, bucket_s: int = 60) -> pd.DataFrame:
    if source is None or source.empty:
        panel[col] = 0
        return panel
    tmp = source.copy()
    if not ts_ready and "bucket_ts" not in tmp:
        tmp["bucket_ts"] = pd.to_datetime(tmp["ts"]).dt.floor(f"{int(bucket_s)}s")
    if "count" in tmp:
        counts = tmp.groupby("bucket_ts")["count"].sum().rename(col).reset_index()
    else:
        counts = tmp.groupby("bucket_ts").size().rename(col).reset_index()
    return panel.merge(counts, on="bucket_ts", how="left")
