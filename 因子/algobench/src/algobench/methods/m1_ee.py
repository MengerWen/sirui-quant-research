"""EE two-step order-level HFT detection.

Paper source: Ersan & Ekinci (2017), Section 3, Table 3 and Tables 4-5.
A-share adaptation: no modify messages, so order-internal evidence is
submit-cancel or partial-fill-cancel; step 2 uses same code, side, qty and,
by default, same channel within the configured 1s window.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


class EEMethod:
    name = "m1_ee"

    def __init__(self, params: dict) -> None:
        self.fast_window_s = float(params["fast_window_s"])
        self.link_window_s = float(params["link_window_s"])
        self.require_same_channel = bool(params.get("require_same_channel", True))

    def order_flags(self, ev: pd.DataFrame, life: pd.DataFrame, book: pd.DataFrame | None = None) -> pd.DataFrame:
        if life.empty:
            return pd.DataFrame(columns=["order_id", "flag_ee_step1", "flag_ee_step2", "flag_ee"])
        out = life[["order_id", "code", "side", "submit_ts", "submit_qty", "submit_channel"]].copy()
        cancel_ts = pd.to_datetime(life["cancel_ts"], errors="coerce")
        submit_ts = pd.to_datetime(life["submit_ts"], errors="coerce")
        lag_s = (cancel_ts - submit_ts).dt.total_seconds()
        out["flag_ee_step1"] = cancel_ts.notna() & lag_s.ge(0) & lag_s.lt(self.fast_window_s)
        out["flag_ee_step2"] = False
        seeds = out[out["flag_ee_step1"]]
        if not seeds.empty:
            events = _order_event_times(life)
            group_cols = ["code", "side", "submit_qty"]
            if self.require_same_channel:
                group_cols.append("submit_channel")
            event_groups = {}
            for key, grp in events.groupby(group_cols, sort=False):
                grp = grp.sort_values("_ts")
                event_groups[key] = (grp["_ts"].to_numpy(), grp["order_id"].astype("int64").to_numpy())
            hit_ids: set[int] = set()
            seed_events = events[events["order_id"].isin(seeds["order_id"])]
            for _, seed in seed_events.iterrows():
                key = (seed["code"], seed["side"], seed["submit_qty"], seed["submit_channel"]) if self.require_same_channel else (seed["code"], seed["side"], seed["submit_qty"])
                group = event_groups.get(key)
                if group is None:
                    continue
                times, ids = group
                center = pd.Timestamp(seed["_ts"])
                start = center - pd.to_timedelta(self.link_window_s, unit="s")
                end = center + pd.to_timedelta(self.link_window_s, unit="s")
                left = times.searchsorted(np.datetime64(start), side="left")
                right = times.searchsorted(np.datetime64(end), side="right")
                for oid in ids[left:right]:
                    if int(oid) != int(seed["order_id"]):
                        hit_ids.add(int(oid))
            if hit_ids:
                out.loc[out["order_id"].isin(hit_ids), "flag_ee_step2"] = True
        out["flag_ee"] = out["flag_ee_step1"] | out["flag_ee_step2"]
        return out[["order_id", "flag_ee_step1", "flag_ee_step2", "flag_ee"]]

    def stock_metrics(
        self,
        ev: pd.DataFrame,
        life: pd.DataFrame,
        book: pd.DataFrame | None = None,
        bars: pd.DataFrame | None = None,
    ) -> pd.DataFrame:
        if life.empty:
            code = str(ev["code"].iloc[0]) if len(ev) and "code" in ev.columns else ""
            date = str(pd.to_datetime(ev["ts"]).dt.date.iloc[0]) if len(ev) else ""
            return pd.DataFrame([{"code": code, "date": date, "ee__hft_ratio": 0.0, "ee__step1_share": 0.0, "ee__flag_qty_share": 0.0}])
        if {"flag_ee_step1", "flag_ee_step2", "flag_ee"}.issubset(life.columns):
            merged = life.copy()
        else:
            flags = self.order_flags(ev, life, book)
            merged = life.merge(flags, on="order_id", how="left")
        total = max(len(merged), 1)
        qty_total = max(float(merged["submit_qty"].sum()), 1.0)
        return pd.DataFrame(
            [
                {
                    "code": str(merged["code"].iloc[0]),
                    "date": str(pd.to_datetime(merged["submit_ts"]).dt.date.iloc[0]),
                    "ee__hft_ratio": float(merged["flag_ee"].mean()),
                    "ee__step1_share": float(merged["flag_ee_step1"].sum() / total),
                    "ee__flag_qty_share": float(np.where(merged["flag_ee"], merged["submit_qty"], 0).sum() / qty_total),
                }
            ]
        )


def concentration_curve(panel: pd.DataFrame, value_col: str = "ee__hft_ratio") -> pd.DataFrame:
    if panel.empty or value_col not in panel:
        return pd.DataFrame(columns=["rank", "code", "cum_share"])
    by_code = panel.groupby("code", as_index=False)[value_col].sum().sort_values(value_col, ascending=False)
    denom = float(by_code[value_col].sum()) or 1.0
    by_code["cum_share"] = by_code[value_col].cumsum() / denom
    by_code.insert(0, "rank", range(1, len(by_code) + 1))
    return by_code[["rank", "code", value_col, "cum_share"]]


def _order_event_times(life: pd.DataFrame) -> pd.DataFrame:
    base_cols = ["order_id", "code", "side", "submit_qty", "submit_channel"]
    submit = life[base_cols + ["submit_ts"]].rename(columns={"submit_ts": "_ts"}).copy()
    submit["event_kind"] = "submit"
    cancel = life.loc[pd.to_datetime(life["cancel_ts"], errors="coerce").notna(), base_cols + ["cancel_ts"]].rename(columns={"cancel_ts": "_ts"}).copy()
    cancel["event_kind"] = "cancel"
    events = pd.concat([submit, cancel], ignore_index=True)
    events["_ts"] = pd.to_datetime(events["_ts"])
    return events.dropna(subset=["_ts"])
