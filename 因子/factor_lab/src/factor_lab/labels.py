from __future__ import annotations

import numpy as np
import pandas as pd


def attach_labels(
    panel: pd.DataFrame,
    snap: pd.DataFrame,
    *,
    horizons_s: list[int],
    delta_s: int,
    label_base_shift: bool,
) -> pd.DataFrame:
    out = panel.copy()
    if "segment_id" not in snap.columns:
        snap = _with_segments(snap)
    prices = snap[["code", "dt", "segment_id", "mid_price", "micro_price"]].copy()
    prices = prices.drop_duplicates(["code", "dt"], keep="last").set_index(["code", "dt"]).sort_index()
    base_offset = pd.to_timedelta(delta_s if label_base_shift else 0, unit="s")
    base_dt = out["dt"] + base_offset
    if label_base_shift:
        base = _lookup(prices, out["code"], base_dt)
        base_mid = base["mid_price"]
        base_micro = base["micro_price"]
        base_segment = base["segment_id"]
    else:
        if {"mid_price", "micro_price", "segment_id"}.issubset(out.columns):
            base_mid = out["mid_price"]
            base_micro = out["micro_price"]
            base_segment = out["segment_id"]
        else:
            base = _lookup(prices, out["code"], base_dt)
            base_mid = base["mid_price"]
            base_micro = base["micro_price"]
            base_segment = base["segment_id"]
    for h in horizons_s:
        target = _lookup(prices, out["code"], base_dt + pd.to_timedelta(h, unit="s"))
        same_segment = base_segment.to_numpy() == target["segment_id"].to_numpy()
        out[f"ret_mid_{h}"] = np.where(
            same_segment & (base_mid.to_numpy() > 0) & (target["mid_price"].to_numpy() > 0),
            np.log(target["mid_price"].to_numpy() / base_mid.to_numpy()),
            np.nan,
        )
        out[f"ret_micro_{h}"] = np.where(
            same_segment & (base_micro.to_numpy() > 0) & (target["micro_price"].to_numpy() > 0),
            np.log(target["micro_price"].to_numpy() / base_micro.to_numpy()),
            np.nan,
        )
    return out


def _lookup(prices: pd.DataFrame, codes: pd.Series, dts: pd.Series) -> pd.DataFrame:
    idx = pd.MultiIndex.from_arrays([codes.to_numpy(), pd.to_datetime(dts).to_numpy()], names=["code", "dt"])
    return prices.reindex(idx).reset_index(drop=True)


def _with_segments(snap: pd.DataFrame) -> pd.DataFrame:
    frames: list[pd.DataFrame] = []
    for (_, _), grp in snap.groupby(["code", "date"], sort=True):
        g = grp.sort_values("dt", kind="mergesort").copy()
        prev_dt = g["dt"].shift(1)
        dt_ms = (g["dt"] - prev_dt).dt.total_seconds() * 1000.0
        same_100ms_segment = dt_ms.between(50, 150, inclusive="both")
        g["segment_id"] = (~same_100ms_segment.fillna(False)).cumsum().astype(int)
        frames.append(g)
    return pd.concat(frames, ignore_index=True)
