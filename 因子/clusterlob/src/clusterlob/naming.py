from __future__ import annotations

from collections import Counter

import numpy as np
import pandas as pd


CLUSTER_NAMES = {
    "directional": "directional",
    "opportunistic": "opportunistic",
    "market_making": "market_making",
}


def correlation_table(ofi: pd.DataFrame, returns: pd.DataFrame) -> pd.DataFrame:
    total = ofi[ofi["event_type"].eq("total")].copy()
    if not len(total) or not len(returns):
        return pd.DataFrame(columns=["cluster_id", "ofi_metric", "return_metric", "corr", "corr_with_total_ofi", "n"])
    keys = [c for c in ["code", "date", "session", "bucket_start"] if c in total.columns and c in returns.columns]
    merged = total.merge(returns, on=keys, how="inner")
    for ofi_metric in ["ofi_s", "ofi_c"]:
        merged[f"total_{ofi_metric}"] = merged.groupby(keys, sort=False)[ofi_metric].transform("sum")
    rows: list[dict[str, object]] = []
    for cluster_id, grp in merged.groupby("cluster_id", sort=True):
        for ofi_metric in ["ofi_s", "ofi_c"]:
            total_x = pd.to_numeric(grp[f"total_{ofi_metric}"], errors="coerce")
            cluster_x = pd.to_numeric(grp[ofi_metric], errors="coerce")
            total_mask = cluster_x.notna() & total_x.notna()
            corr_with_total = float(cluster_x[total_mask].corr(total_x[total_mask])) if total_mask.sum() >= 3 else np.nan
            for ret_metric in ["CONR", "FRNB", "FREB"]:
                x = cluster_x
                y = pd.to_numeric(grp[ret_metric], errors="coerce")
                mask = x.notna() & y.notna()
                corr = float(x[mask].corr(y[mask])) if mask.sum() >= 3 else np.nan
                rows.append(
                    {
                        "cluster_id": int(cluster_id),
                        "ofi_metric": ofi_metric,
                        "return_metric": ret_metric,
                        "corr": corr,
                        "corr_with_total_ofi": corr_with_total,
                        "n": int(mask.sum()),
                    }
                )
    return pd.DataFrame(rows)


def name_clusters(
    corr: pd.DataFrame,
    profile: pd.DataFrame | None = None,
    *,
    min_abs_corr: float = 0.10,
    min_n: int = 3,
    mechanical_corr_threshold: float = 0.90,
) -> dict[int, dict[str, object]]:
    clusters = sorted(int(x) for x in corr["cluster_id"].dropna().unique())
    if profile is not None and len(profile) and "cluster_id" in profile.columns:
        clusters = sorted(set(clusters) | {int(x) for x in profile["cluster_id"].dropna().unique()})
    if not clusters:
        return {}
    profile_names = profile_based_names(profile) if profile is not None and len(profile) else {}
    corr_names, corr_values, mechanical = _correlation_based_names(
        corr,
        clusters,
        min_abs_corr=min_abs_corr,
        min_n=min_n,
        mechanical_corr_threshold=mechanical_corr_threshold,
    )

    out: dict[int, dict[str, object]] = {}
    for cluster_id in clusters:
        p_name = profile_names.get(cluster_id, "indistinguishable")
        c_name = corr_names.get(cluster_id, "indistinguishable")
        if p_name != "indistinguishable":
            final = p_name
            basis = "both" if p_name == c_name else "profile"
        elif c_name != "indistinguishable":
            final = c_name
            basis = "correlation"
        else:
            final = "indistinguishable"
            basis = "none"
        out[int(cluster_id)] = {
            "name": final,
            "basis": basis,
            "profile_name": p_name,
            "correlation_name": c_name,
            "naming_agreement": bool(p_name != "indistinguishable" and p_name == c_name),
            "corr_value": corr_values.get(cluster_id),
            "mechanical_flag": bool(mechanical.get(cluster_id, False)),
        }
    return out


def profile_based_names(profile: pd.DataFrame) -> dict[int, str]:
    if profile is None or not len(profile):
        return {}
    prof = profile[profile["stat"].eq("median")].copy() if "stat" in profile.columns else profile.copy()
    if not len(prof):
        return {}
    prof = prof.set_index("cluster_id")
    out = {int(cluster_id): "indistinguishable" for cluster_id in prof.index}

    required = {"SBS", "OBS", "Tprev"}
    if required.issubset(prof.columns):
        max_mask = prof[list(required)].rank(method="min", ascending=False).eq(1).all(axis=1)
        for cluster_id in prof.index[max_mask]:
            out[int(cluster_id)] = CLUSTER_NAMES["market_making"]

    if {"Tm", "V"}.issubset(prof.columns):
        tm_min = prof["Tm"].rank(method="min", ascending=True).eq(1)
        v_max = prof["V"].rank(method="min", ascending=False).eq(1)
        for cluster_id in prof.index[tm_min & v_max]:
            if out[int(cluster_id)] == "indistinguishable":
                out[int(cluster_id)] = CLUSTER_NAMES["directional"]

    if {"Tm", "at_best_share"}.issubset(prof.columns):
        tm_min = prof["Tm"].rank(method="min", ascending=True).eq(1)
        at_best_max = prof["at_best_share"].rank(method="min", ascending=False).eq(1)
        for cluster_id in prof.index[tm_min & at_best_max]:
            if out[int(cluster_id)] == "indistinguishable":
                out[int(cluster_id)] = CLUSTER_NAMES["directional"]
    return out


def mode_name_mapping(mappings: list[dict[int, str]]) -> dict[int, str]:
    if not mappings:
        return {}
    clusters = sorted({cluster for mapping in mappings for cluster in mapping})
    out: dict[int, str] = {}
    for cluster in clusters:
        votes = [mapping[cluster] for mapping in mappings if cluster in mapping]
        out[cluster] = Counter(votes).most_common(1)[0][0]
    return out


def _correlation_based_names(
    corr: pd.DataFrame,
    clusters: list[int],
    *,
    min_abs_corr: float,
    min_n: int,
    mechanical_corr_threshold: float,
) -> tuple[dict[int, str], dict[int, float | None], dict[int, bool]]:
    names: dict[int, str] = {}
    values: dict[int, float | None] = {cluster_id: None for cluster_id in clusters}
    mechanical = _mechanical_flags(corr, threshold=mechanical_corr_threshold)

    conr_scores = _metric_scores(corr, "CONR", min_abs_corr=min_abs_corr, min_n=min_n, exclude_mechanical=mechanical)
    freb_scores = _metric_scores(corr, "FREB", min_abs_corr=min_abs_corr, min_n=min_n)
    directional = _argmax_available(conr_scores, set(clusters)) if conr_scores else None
    if directional is not None:
        names[int(directional)] = CLUSTER_NAMES["directional"]
        values[int(directional)] = conr_scores[int(directional)]

    remaining = set(clusters) - ({directional} if directional is not None else set())
    opportunistic = _argmax_available(freb_scores, remaining) if remaining and freb_scores else None
    if opportunistic is not None:
        names[int(opportunistic)] = CLUSTER_NAMES["opportunistic"]
        values[int(opportunistic)] = freb_scores[int(opportunistic)]

    market_remaining = {
        cluster_id
        for cluster_id in set(clusters) - set(names)
        if not mechanical.get(cluster_id, False) and _is_weak_return_corr(corr, cluster_id, min_abs_corr=min_abs_corr, min_n=min_n)
    }
    if market_remaining and (directional is not None or opportunistic is not None):
        market = sorted(market_remaining)[0]
        names[int(market)] = CLUSTER_NAMES["market_making"]
    return names, values, mechanical


def _metric_scores(
    corr: pd.DataFrame,
    return_metric: str,
    *,
    min_abs_corr: float = 0.0,
    min_n: int = 3,
    exclude_mechanical: dict[int, bool] | None = None,
) -> dict[int, float]:
    sub = corr[corr["return_metric"].eq(return_metric)].copy()
    if "n" in sub.columns:
        sub = sub[pd.to_numeric(sub["n"], errors="coerce").ge(min_n)].copy()
    rows: dict[int, float] = {}
    for cluster_id, grp in sub.groupby("cluster_id", sort=True):
        cid = int(cluster_id)
        if exclude_mechanical and exclude_mechanical.get(cid, False):
            continue
        value = float(pd.to_numeric(grp["corr"], errors="coerce").abs().max(skipna=True))
        if np.isfinite(value) and value >= min_abs_corr:
            rows[cid] = value
    return rows


def _argmax_available(scores: dict[int, float], available: set[int]) -> int:
    if not available:
        raise ValueError("no available cluster labels")
    return max(available, key=lambda k: scores.get(k, -np.inf))


def _mechanical_flags(corr: pd.DataFrame, *, threshold: float) -> dict[int, bool]:
    if "corr_with_total_ofi" not in corr.columns:
        return {}
    flags = {}
    for cluster_id, grp in corr.groupby("cluster_id", sort=True):
        max_corr = pd.to_numeric(grp["corr_with_total_ofi"], errors="coerce").abs().max(skipna=True)
        flags[int(cluster_id)] = bool(np.isfinite(max_corr) and float(max_corr) > threshold)
    return flags


def _is_weak_return_corr(corr: pd.DataFrame, cluster_id: int, *, min_abs_corr: float, min_n: int) -> bool:
    sub = corr[corr["cluster_id"].eq(cluster_id)].copy()
    if "n" in sub.columns:
        sub = sub[pd.to_numeric(sub["n"], errors="coerce").ge(min_n)].copy()
    if not len(sub):
        return False
    value = pd.to_numeric(sub["corr"], errors="coerce").abs().max(skipna=True)
    return bool(np.isfinite(value) and float(value) < min_abs_corr)
