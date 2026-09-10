"""Frozen daily-equal groups and fixed-domain shape statistics for raw-bank factors."""

import numpy as np
import pandas as pd


def mean_uncertainty(values, *, nw_lag=1):
    """Ordinary daily SE and the existing Bartlett Newey-West convention."""
    x = np.asarray(values, dtype=float)
    x = x[np.isfinite(x)]
    n = len(x)
    mean = float(x.mean()) if n else np.nan
    se = float(x.std(ddof=1) / np.sqrt(n)) if n >= 2 else np.nan
    nw = np.nan
    if n >= 3:
        e = x - mean
        variance = float(e @ e) / n
        for offset in range(1, min(nw_lag, n - 1) + 1):
            variance += 2 * (1 - offset / (nw_lag + 1)) * float(e[offset:] @ e[:-offset]) / n
        if variance >= 0:
            nw = float(np.sqrt(variance / n))
    return dict(mean=mean, standard_error=se, newey_west_standard_error=nw,
        interval_low=mean - 2 * se, interval_high=mean + 2 * se, effective_date_count=n)


def quantile_groups(values, group_count):
    if group_count not in (10, 40):
        raise ValueError("formal group count must be 10 or 40")
    values = np.asarray(values, dtype=float)
    if not np.isfinite(values).all():
        raise ValueError("group input must use the finite factor/return mask")
    ranks = pd.Series(values).rank(method="average", pct=True).to_numpy()
    return np.minimum(group_count - 1, np.ceil(group_count * ranks).astype(int) - 1)


def shape_bins(values, domain):
    left, right = map(float, domain)
    if not np.isfinite([left, right]).all() or left >= right:
        raise ValueError("shape domain must have ordered finite bounds")
    edges = np.linspace(left, right, 101)
    values = np.asarray(values, dtype=float)
    valid = np.isfinite(values) & (values >= left) & (values <= right)
    ids = np.full(len(values), -1, dtype=int)
    ids[valid] = np.minimum(99, np.searchsorted(edges, values[valid], side="right") - 1)
    return ids, edges


def interval_overlaps(summary):
    lower = summary["interval_low"].to_numpy(float)
    upper = summary["interval_high"].to_numpy(float)
    widths = upper - lower
    length = np.maximum(0, np.minimum(upper[:, None], upper) - np.maximum(lower[:, None], lower))
    denominator = np.minimum(widths[:, None], widths)
    valid = np.isfinite(denominator) & (widths[:, None] > 0) & (widths > 0)
    ratio = np.divide(length, denominator, out=np.full_like(length, np.nan), where=valid)
    a, b = np.indices(ratio.shape)
    return pd.DataFrame(dict(group_a=a.ravel(), group_b=b.ravel(),
        overlap_length=length.ravel(), overlap_ratio=ratio.ravel()))


def evaluate_factor(frame, *, domain, nw_lag=1):
    """Consume date/code/value/return rows, retaining all factor coverage counts."""
    if frame.duplicated(["date", "code"]).any():
        raise ValueError("evaluation contains duplicate stock-days")
    if int(nw_lag) < 1:
        raise ValueError("NW lag must come from the positive frozen label binding")
    daily_groups, daily_bins, daily_pairs, health, daily_ic = [], [], [], [], []
    values = frame["value"].to_numpy(float)
    bins, edges = shape_bins(values, domain)
    data = frame.copy()
    data["bin"] = bins
    counts = np.bincount(bins[bins >= 0], minlength=100)
    under = int(np.sum(np.isfinite(values) & (values < domain[0])))
    over = int(np.sum(np.isfinite(values) & (values > domain[1])))
    missing = int(np.sum(~np.isfinite(values)))
    if counts.sum() + under + over + missing != len(data):
        raise ValueError("shape observation accounting is not conserved")
    for day, source in data.groupby("date", sort=True):
        valid = np.isfinite(source["value"]) & np.isfinite(source["return"])
        usable = source.loc[valid].copy()
        n = len(usable)
        health.append(dict(date=day, stock_count=len(source), valid_pair_count=n,
            missing_factor_count=int((~np.isfinite(source["value"])).sum()),
            missing_return_count=int((~np.isfinite(source["return"])).sum()),
            zero_count=int(source["value"].eq(0).sum()),
            unique_factor_count=source.loc[np.isfinite(source["value"]), "value"].nunique()))
        if not n:
            daily_ic.append(dict(date=day, n=0, pearson_ic=np.nan, rank_ic=np.nan))
            daily_pairs.extend(dict(date=day, group_count=k, comparison=name, value=np.nan)
                for k, name in ((10, "top_minus_bottom"), (40, "top_minus_bottom"),
                                (5, "top20_minus_bottom20")))
            for k in (10, 40):
                daily_groups.extend(dict(date=day, group_count=k, group_id=g,
                    stock_count=0, raw_return=np.nan, excess_return=np.nan) for g in range(k))
            continue
        usable["excess"] = usable["return"] - usable["return"].mean()
        unique = usable["value"].nunique() > 1 and usable["return"].nunique() > 1
        daily_ic.append(dict(date=day, n=n,
            pearson_ic=usable["value"].corr(usable["return"]) if n >= 30 and unique else np.nan,
            rank_ic=usable["value"].corr(usable["return"], method="spearman") if n >= 30 and unique else np.nan))
        for k in (10, 40):
            usable["group_id"] = quantile_groups(usable["value"], k)
            groups = usable.groupby("group_id").agg(stock_count=("code", "size"),
                raw_return=("return", "mean"), excess_return=("excess", "mean"))
            groups = groups.reindex(range(k))
            groups["stock_count"] = groups["stock_count"].fillna(0).astype(int)
            for group_id, row in groups.iterrows():
                daily_groups.append(dict(date=day, group_count=k, group_id=group_id, **row.to_dict()))
            daily_pairs.append(dict(date=day, group_count=k, comparison="top_minus_bottom",
                value=groups.loc[k-1, "raw_return"] - groups.loc[0, "raw_return"]))
        pct = usable["value"].rank(method="average", pct=True)
        daily_pairs.append(dict(date=day, group_count=5, comparison="top20_minus_bottom20",
            value=usable.loc[pct > .8, "return"].mean() - usable.loc[pct <= .2, "return"].mean()))
        for bin_id, group in usable.loc[usable["bin"] >= 0].groupby("bin"):
            daily_bins.append(dict(date=day, bin_id=bin_id, stock_count=len(group),
                raw_return=group["return"].mean(), excess_return=group["excess"].mean()))
    group_daily = pd.DataFrame(daily_groups, columns=["date", "group_count", "group_id", "stock_count", "raw_return", "excess_return"])
    bin_daily = pd.DataFrame(daily_bins, columns=["date", "bin_id", "stock_count", "raw_return", "excess_return"])
    group_summary, overlaps = [], []
    for k in (10, 40):
        for kind in ("raw", "excess"):
            rows = []
            for group_id in range(k):
                selected = group_daily.loc[(group_daily["group_count"] == k) & (group_daily["group_id"] == group_id)]
                size = selected["stock_count"]
                rows.append(dict(group_count=k, group_id=group_id, return_kind=kind,
                    mean_daily_stock_count=size.mean(), median_daily_stock_count=size.median(),
                    min_daily_stock_count=size.min(), empty_date_count=int(size.eq(0).sum()),
                    **mean_uncertainty(selected[f"{kind}_return"], nw_lag=nw_lag)))
            summary = pd.DataFrame(rows)
            group_summary.extend(rows)
            overlap = interval_overlaps(summary)
            overlap["group_count"], overlap["return_kind"] = k, kind
            overlaps.append(overlap)
    shape = []
    for bin_id in range(100):
        selected = bin_daily.loc[bin_daily["bin_id"] == bin_id]
        raw = mean_uncertainty(selected["raw_return"], nw_lag=nw_lag)
        excess = mean_uncertainty(selected["excess_return"], nw_lag=nw_lag)
        shape.append(dict(bin_id=bin_id, bin_left=edges[bin_id], bin_right=edges[bin_id+1],
            bin_center=(edges[bin_id]+edges[bin_id+1])/2,
            observation_count=int(counts[bin_id]), observation_share=counts[bin_id]/len(data) if len(data) else np.nan,
            mean_daily_stock_count=selected["stock_count"].mean(),
            mean_forward_return_daily_equal=raw.pop("mean"),
            mean_excess_forward_return_daily_equal=excess["mean"],
            low_coverage=raw["effective_date_count"] < 2,
            excess_standard_error=excess["standard_error"],
            excess_newey_west_standard_error=excess["newey_west_standard_error"],
            underflow_count=under, overflow_count=over, missing_factor_count=missing,
            missing_return_count=int((~np.isfinite(data["return"])).sum()), **raw))
    pair_daily = pd.DataFrame(daily_pairs, columns=["date", "group_count", "comparison", "value"])
    pair_summary = [dict(group_count=k, comparison=name, **mean_uncertainty(group["value"], nw_lag=nw_lag))
        for (k, name), group in pair_daily.groupby(["group_count", "comparison"])]
    return dict(group_daily=group_daily, group_summary=pd.DataFrame(group_summary),
        overlaps=pd.concat(overlaps, ignore_index=True), shape=pd.DataFrame(shape),
        shape_daily=bin_daily, pair_daily=pair_daily, pair_summary=pd.DataFrame(pair_summary),
        coverage=pd.DataFrame(health), daily_ic=pd.DataFrame(daily_ic, columns=["date", "n", "pearson_ic", "rank_ic"]))
