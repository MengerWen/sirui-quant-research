from __future__ import annotations

from dataclasses import dataclass
from datetime import time

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class SessionSpec:
    name: str
    start: time
    end: time


SESSIONS = (
    SessionSpec("am", time(9, 30), time(11, 30)),
    SessionSpec("pm", time(13, 0), time(14, 57)),
)


def session_name(ts: pd.Timestamp) -> str | None:
    t = pd.Timestamp(ts).time()
    for sess in SESSIONS:
        if sess.start <= t < sess.end or (sess.name == "am" and t == sess.end):
            return sess.name
    return None


def bucket_start(ts: pd.Timestamp, *, bucket_minutes: int = 30) -> pd.Timestamp | pd.NaT:
    ts = pd.Timestamp(ts)
    sess = session_name(ts)
    if sess is None:
        return pd.NaT
    base_time = time(9, 30) if sess == "am" else time(13, 0)
    base = pd.Timestamp.combine(ts.date(), base_time)
    elapsed_min = int((ts - base).total_seconds() // 60)
    bucket_idx = int(max(elapsed_min // int(bucket_minutes), 0))
    return base + pd.Timedelta(int(bucket_idx * int(bucket_minutes)), unit="m")


def add_buckets(df: pd.DataFrame, *, time_col: str = "data_time", bucket_minutes: int = 30) -> pd.DataFrame:
    out = df.copy()
    out["session"] = out[time_col].map(session_name)
    out["bucket_start"] = out[time_col].map(lambda x: bucket_start(pd.Timestamp(x), bucket_minutes=bucket_minutes))
    out = out[out["session"].notna() & out["bucket_start"].notna()].copy()
    out["date"] = out[time_col].dt.strftime("%Y-%m-%d") if pd.api.types.is_datetime64_any_dtype(out[time_col]) else pd.to_datetime(out[time_col]).dt.strftime("%Y-%m-%d")
    return out


def bucket_midpoints(
    midpoints: pd.DataFrame,
    *,
    price_col: str = "mid_tick",
    time_col: str = "data_time",
    bucket_minutes: int = 30,
) -> pd.DataFrame:
    g = add_buckets(midpoints, time_col=time_col, bucket_minutes=bucket_minutes)
    if not len(g):
        return pd.DataFrame(columns=["code", "date", "session", "bucket_start", "mid"])
    keys = [c for c in ["code", "date", "session", "bucket_start"] if c in g.columns]
    out = (
        g.sort_values(time_col, kind="mergesort")
        .groupby(keys, sort=True)
        .agg(mid=(price_col, "last"))
        .reset_index()
    )
    out = out[pd.to_numeric(out["mid"], errors="coerce").gt(0)].copy()
    return out


def compute_returns(
    midpoints: pd.DataFrame,
    *,
    price_col: str = "mid_tick",
    time_col: str = "data_time",
    bucket_minutes: int = 30,
) -> pd.DataFrame:
    buckets = bucket_midpoints(midpoints, price_col=price_col, time_col=time_col, bucket_minutes=bucket_minutes)
    if not len(buckets):
        return buckets.assign(CONR=[], FRNB=[], FREB=[])

    day_last_mid = (
        buckets.sort_values("bucket_start", kind="mergesort")
        .groupby([c for c in ["code", "date"] if c in buckets.columns], sort=True)["mid"]
        .last()
        .to_dict()
    )
    rows: list[pd.DataFrame] = []
    for _, grp in buckets.groupby([c for c in ["code", "date", "session"] if c in buckets.columns], sort=True):
        g = grp.sort_values("bucket_start", kind="mergesort").copy()
        mid = pd.to_numeric(g["mid"], errors="coerce").astype(float)
        g["CONR"] = np.log(mid / mid.shift(1))
        g["FRNB"] = np.log(mid.shift(-1) / mid)
        day_key_cols = [c for c in ["code", "date"] if c in g.columns]
        day_key = tuple(g.iloc[0][day_key_cols]) if len(day_key_cols) > 1 else g.iloc[0][day_key_cols[0]]
        last = float(day_last_mid[day_key])
        g["FREB"] = np.log(last / mid)
        rows.append(g)
    return pd.concat(rows, ignore_index=True)
