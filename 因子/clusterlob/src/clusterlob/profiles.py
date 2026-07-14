from __future__ import annotations

import pandas as pd

from .features import FEATURE_COLUMNS


def feature_profile(
    labels: pd.DataFrame,
    *,
    lifecycle: pd.DataFrame | None = None,
    events: pd.DataFrame | None = None,
    feature_cols: list[str] | tuple[str, ...] = FEATURE_COLUMNS,
) -> pd.DataFrame:
    if not len(labels):
        return pd.DataFrame()
    rows = []
    for stat_name, func in [("mean", "mean"), ("median", "median")]:
        prof = labels.groupby("cluster_id", sort=True)[list(feature_cols)].agg(func)
        prof["stat"] = stat_name
        rows.append(prof.reset_index())
    out = pd.concat(rows, ignore_index=True)
    diagnostics = cluster_diagnostics(labels, lifecycle=lifecycle, events=events)
    if len(diagnostics):
        out = out.merge(diagnostics, on="cluster_id", how="left")
    return out


def cluster_diagnostics(
    labels: pd.DataFrame,
    *,
    lifecycle: pd.DataFrame | None = None,
    events: pd.DataFrame | None = None,
) -> pd.DataFrame:
    if not len(labels) or "cluster_id" not in labels.columns:
        return pd.DataFrame()
    base = labels.dropna(subset=["cluster_id"]).copy()
    if not len(base):
        return pd.DataFrame()
    rows = []
    for cluster_id, grp in base.groupby("cluster_id", sort=True):
        row: dict[str, object] = {"cluster_id": int(cluster_id)}
        if "at_best" in grp.columns:
            row["at_best_share"] = float(grp["at_best"].astype(bool).mean())
        if "qty" in grp.columns:
            qty = pd.to_numeric(grp["qty"], errors="coerce")
            row["qty_mean"] = float(qty.mean())
            row["qty_median"] = float(qty.median())
        rows.append(row)
    out = pd.DataFrame(rows)

    if lifecycle is not None and len(lifecycle) and {"cluster_id", "fill_ratio"}.issubset(lifecycle.columns):
        life = lifecycle.dropna(subset=["cluster_id"]).copy()
        life["cluster_id"] = life["cluster_id"].astype(int)
        fill = (
            pd.to_numeric(life["fill_ratio"], errors="coerce")
            .groupby(life["cluster_id"], sort=True)
            .median()
            .rename("fill_ratio_median")
            .reset_index()
        )
        out = out.merge(fill, on="cluster_id", how="left")

    if events is not None and len(events) and {"cluster_id", "event_type"}.issubset(events.columns):
        comp = event_composition(events)
        if len(comp):
            wide = comp.pivot_table(index="cluster_id", columns="event_type", values="share", fill_value=0.0)
            wide = wide.rename(columns={col: f"event_{col}_share" for col in wide.columns}).reset_index()
            wide["cluster_id"] = wide["cluster_id"].astype(int)
            out = out.merge(wide, on="cluster_id", how="left")
    return out


def event_composition(events: pd.DataFrame) -> pd.DataFrame:
    if not len(events) or "cluster_id" not in events.columns:
        return pd.DataFrame()
    tab = (
        events.dropna(subset=["cluster_id"])
        .groupby(["cluster_id", "event_type"], sort=True)
        .size()
        .rename("n")
        .reset_index()
    )
    total = tab.groupby("cluster_id")["n"].transform("sum")
    tab["share"] = tab["n"] / total
    return tab
