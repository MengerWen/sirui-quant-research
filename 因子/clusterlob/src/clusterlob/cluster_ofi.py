from __future__ import annotations

import numpy as np
import pandas as pd

from .returns import add_buckets


def propagate_event_clusters(events: pd.DataFrame, labels: pd.DataFrame) -> pd.DataFrame:
    label_map = labels.set_index("order_id")[["cluster_id", "cluster_confidence"]].to_dict("index")
    out = events.copy()
    clusters: list[float] = []
    confidence: list[float] = []
    for row in out.itertuples(index=False):
        order_id = int(getattr(row, "order_id", 0) or 0)
        if order_id == 0:
            maker_id = int(getattr(row, "maker_order_id", 0) or 0)
            order_id = maker_id
        item = label_map.get(order_id)
        clusters.append(float(item["cluster_id"]) if item else np.nan)
        confidence.append(float(item["cluster_confidence"]) if item else np.nan)
    out["cluster_id"] = clusters
    out["cluster_confidence"] = confidence
    return out


def compute_cluster_ofi(
    events: pd.DataFrame,
    *,
    bucket_minutes: int = 30,
    time_col: str = "data_time",
) -> pd.DataFrame:
    if not len(events):
        return pd.DataFrame()
    df = add_buckets(events, time_col=time_col, bucket_minutes=bucket_minutes)
    df = df[df["cluster_id"].notna()].copy()
    if not len(df):
        return pd.DataFrame()

    df["signed_qty"] = df.apply(_signed_qty, axis=1)
    df["signed_count"] = np.sign(df["signed_qty"]).astype(float)
    df.loc[df["signed_qty"].eq(0), "signed_count"] = 0.0
    keys = ["code", "date", "session", "bucket_start", "cluster_id", "event_type"]
    decomp = (
        df.groupby(keys, sort=True)
        .agg(ofi_s=("signed_qty", "sum"), ofi_c=("signed_count", "sum"), n_events=("event_type", "size"))
        .reset_index()
    )
    total = (
        decomp.groupby(["code", "date", "session", "bucket_start", "cluster_id"], sort=True)
        .agg(ofi_s=("ofi_s", "sum"), ofi_c=("ofi_c", "sum"), n_events=("n_events", "sum"))
        .reset_index()
    )
    total["event_type"] = "total"
    return pd.concat([decomp, total], ignore_index=True).sort_values(
        ["code", "date", "session", "bucket_start", "cluster_id", "event_type"],
        kind="mergesort",
    )


def _signed_qty(row: pd.Series) -> float:
    side = str(row.get("side", "")).upper()
    qty = float(row.get("qty", 0.0))
    event_type = str(row.get("event_type", "")).lower()
    at_best = bool(row.get("at_best", True))
    if not at_best:
        return 0.0
    if event_type == "add":
        return qty if side == "B" else -qty
    if event_type == "cancel":
        return -qty if side == "B" else qty
    if event_type == "trade":
        return qty if side == "B" else -qty
    return 0.0
