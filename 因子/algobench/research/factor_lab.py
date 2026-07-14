# -*- coding: utf-8 -*-
"""Notebook-facing factor evaluation lab.

Exploratory layer on top of the frozen PLAN 13 outputs: reads the daily panel
shards and the adjusted price cache, and evaluates any (code, date, value)
factor panel against the nine preregistered forward-return labels.

This module never writes to outputs/ and never touches pipeline code; results
produced here are exploratory and sit outside the preregistered PLAN 13
report unless promoted through the formal registry.

Typical notebook usage::

    import factor_lab as fl

    panel = fl.load_panel()                      # 27 frozen factors + aux cols
    fac = panel[["code", "date"]].copy()
    fac["value"] = panel["attn__cancel_any_qty_share"] - panel["attn__taker_qty_share"]
    res = fl.evaluate(fac, name="cancel_minus_taker")
    res["summary"]
"""
from __future__ import annotations

import glob
from pathlib import Path

import numpy as np
import pandas as pd
import matplotlib.pyplot as plt

ALGOBENCH_ROOT = Path(__file__).resolve().parents[1]
SHARD_DIR = ALGOBENCH_ROOT / "outputs" / "attention" / "panel" / "shards"
PRICE_GLOB = str(ALGOBENCH_ROOT / "outputs" / "attention" / "prices" / "adjusted_daily" / "**" / "*.parquet")

HORIZONS = (1, 2, 3)
FAMILIES = ("cc", "co", "oc")
MIN_NAMES = 30
GROUPS = 10

_PRICE_CACHE: dict[str, pd.DataFrame] = {}


def load_panel(start: str | None = None, end: str | None = None) -> pd.DataFrame:
    """Load ok-status rows of all completed daily shards (optionally date-bounded)."""
    files = sorted(glob.glob(str(SHARD_DIR / "date=*.parquet")))
    if not files:
        raise FileNotFoundError(f"no shards under {SHARD_DIR}")
    frames = []
    for f in files:
        day = Path(f).stem.split("=", 1)[1]
        if (start and day < start) or (end and day > end):
            continue
        frames.append(pd.read_parquet(f))
    panel = pd.concat(frames, ignore_index=True)
    panel = panel[panel["factor_status"] == "ok"].copy()
    panel["date"] = panel["date"].astype(str)
    panel["code"] = panel["code"].astype(str)
    # drop legacy smoke shards / partial days that cannot form a cross-section
    day_counts = panel.groupby("date")["code"].size()
    panel = panel[panel["date"].isin(day_counts[day_counts >= MIN_NAMES].index)]
    return panel.reset_index(drop=True)


def factor_columns(panel: pd.DataFrame) -> list[str]:
    return sorted(c for c in panel.columns if c.startswith("attn__") and c.endswith("_share"))


def _price_mats() -> dict[str, pd.DataFrame]:
    """date x code matrices for close/open/suspended, cached per kernel."""
    if _PRICE_CACHE:
        return _PRICE_CACHE
    files = sorted(glob.glob(PRICE_GLOB, recursive=True))
    px = pd.concat(
        [pd.read_parquet(f, columns=["code", "date", "open_adj", "close_adj", "is_suspended"]) for f in files],
        ignore_index=True,
    )
    px["date"] = px["date"].astype(str)
    px = px.drop_duplicates(subset=["code", "date"], keep="last")
    _PRICE_CACHE["close"] = px.pivot(index="date", columns="code", values="close_adj").sort_index()
    _PRICE_CACHE["open"] = px.pivot(index="date", columns="code", values="open_adj").sort_index()
    susp = px.pivot(index="date", columns="code", values="is_suspended").sort_index()
    _PRICE_CACHE["susp"] = susp.astype(object).fillna(True).astype(bool)
    return _PRICE_CACHE


def build_labels(days: list[str]) -> pd.DataFrame:
    """Nine forward-return labels (PLAN 13 3.1) for the given factor dates."""
    m = _price_mats()
    close, open_, susp = m["close"], m["open"], m["susp"]
    out = {}
    for h in HORIZONS:
        bad_t = susp
        bad_h = susp.shift(-h).astype(object).fillna(True).astype(bool)
        bad_1 = susp.shift(-1).astype(object).fillna(True).astype(bool)
        out[f"ret_cc_{h}d"] = (close.shift(-h) / close - 1.0).mask(bad_t | bad_h)
        out[f"ret_co_{h}d"] = (open_.shift(-h) / close - 1.0).mask(bad_t | bad_h)
        out[f"ret_oc_{h}d"] = (close.shift(-h) / open_.shift(-1) - 1.0).mask(bad_1 | bad_h)
    cols = []
    for name, mat in out.items():
        s = mat.loc[mat.index.isin(days)].stack(future_stack=True)
        s.name = name
        cols.append(s)
    lab = pd.concat(cols, axis=1).reset_index()
    lab.columns = ["date", "code"] + list(out.keys())
    lab["date"] = lab["date"].astype(str)
    lab["code"] = lab["code"].astype(str)
    return lab


def _normalise_factor(factor: pd.DataFrame | pd.Series) -> pd.DataFrame:
    if isinstance(factor, pd.Series):
        df = factor.reset_index()
        df.columns = ["code", "date", "value"] if df.shape[1] == 3 else df.columns
    else:
        df = factor.copy()
    missing = {"code", "date", "value"} - set(df.columns)
    if missing:
        raise ValueError(f"factor needs columns code/date/value, missing {missing}")
    df["code"] = df["code"].astype(str)
    df["date"] = df["date"].astype(str)
    return df[["code", "date", "value"]].dropna(subset=["value"])


NW_LAGS = {1: 1, 2: 2, 3: 4}  # PLAN 13: fixed Newey-West lags per horizon
EW_BINS = 100


def _nw_tstat(ics: pd.Series, lag: int) -> float:
    """Newey-West t-stat of the mean of a daily IC series (Bartlett kernel)."""
    x = ics.dropna().to_numpy(dtype=float)
    n = len(x)
    if n < 3:
        return np.nan
    mu = x.mean()
    e = x - mu
    s = float(e @ e) / n
    for j in range(1, min(lag, n - 1) + 1):
        gamma = float(e[j:] @ e[:-j]) / n
        s += 2.0 * (1.0 - j / (lag + 1.0)) * gamma
    if s <= 0:
        return np.nan
    return mu / np.sqrt(s / n)


def _label_lag(label: str) -> int:
    return NW_LAGS[int(label.rsplit("_", 1)[1][0])]


def evaluate(
    factor: pd.DataFrame | pd.Series,
    name: str = "factor",
    plots: bool = True,
    groups: int = 40,
    dist_label: str = "ret_cc_1d",
    daily_label: str = "ret_co_1d",
    save_dir: str | Path | None = None,
) -> dict[str, pd.DataFrame]:
    """Full PLAN-13-style evaluation of one factor against the nine labels.

    Returns a dict of tables:
      summary      per label: mean/ICIR/pos-share of daily Spearman RankIC,
                   Newey-West t (fixed lag 1/2/4 by horizon), naive t, Pearson mean
      daily        per date x label: n, rank_ic, pearson_ic
      weekly       ISO-week stability: mean RankIC, pos-day share, n_days
      groups       40 average-rank quantile groups: avg size, factor mean,
                   mean forward return (bps) and label NA rate for all 9 labels
      bins         100 equal-width bins (fixed [0,1] for share factors, else
                   min-max), pooled: count and mean returns; empty bins kept
      diagnostics  per-day cross-section health: zero share, unique values,
                   max tie share (summarised mean/min/max over days)
      availability label NA rate per label over the factor's stock-days
    RankIC is primary; nothing is annualised. Exploratory output — outside the
    preregistered PLAN 13 report.
    """
    fac = _normalise_factor(factor)
    days = sorted(fac["date"].unique())
    lab = build_labels(days)
    merged = fac.merge(lab, on=["code", "date"], how="left", validate="one_to_one")
    label_cols = [c for c in lab.columns if c.startswith("ret_")]
    label_order = [f"ret_{f}_{h}d" for f in FAMILIES for h in HORIZONS]

    # ---- daily cross-sectional IC (Spearman primary, Pearson auxiliary) ----
    rows = []
    diag_rows = []
    for day, g in merged.groupby("date"):
        x = g["value"]
        xn = x.dropna()
        if len(xn):
            vc_max = xn.value_counts().iloc[0]
            diag_rows.append((day, len(xn), float((xn == 0).mean()), int(xn.nunique()), float(vc_max / len(xn))))
        for lc in label_cols:
            y = g[lc]
            ok = x.notna() & y.notna()
            n = int(ok.sum())
            if n >= MIN_NAMES:
                r_ic = x[ok].corr(y[ok], method="spearman")
                p_ic = x[ok].corr(y[ok], method="pearson")
            else:
                r_ic, p_ic = np.nan, np.nan
            rows.append((day, lc, n, r_ic, p_ic))
    daily = pd.DataFrame(rows, columns=["date", "label", "n", "rank_ic", "pearson_ic"])
    diagnostics_daily = pd.DataFrame(
        diag_rows, columns=["date", "n", "zero_share", "n_unique", "max_tie_share"]
    )
    diagnostics = diagnostics_daily[["n", "zero_share", "n_unique", "max_tie_share"]].agg(["mean", "min", "max"]).T
    diagnostics.index.name = "metric"

    # ---- per-label summary ----
    def _summ(g: pd.DataFrame) -> pd.Series:
        ics = g["rank_ic"].dropna()
        std = ics.std(ddof=1)
        ok = len(ics) > 1 and std > 0
        return pd.Series({
            "n_days": len(ics),
            "mean_ic": ics.mean(),
            "std_ic": std,
            "icir_raw": ics.mean() / std if ok else np.nan,
            "pos_share": (ics > 0).mean() if len(ics) else np.nan,
            "t_naive": ics.mean() / std * np.sqrt(len(ics)) if ok else np.nan,
            "t_nw": _nw_tstat(g.set_index("date")["rank_ic"].sort_index(), _label_lag(g.name)),
            "mean_pearson": g["pearson_ic"].mean(),
        })

    summary = daily.groupby("label").apply(_summ, include_groups=False).reset_index()
    summary["label"] = pd.Categorical(summary["label"], label_order)
    summary = summary.sort_values("label").reset_index(drop=True)

    # ---- ISO-week stability ----
    dd = daily.copy()
    iso = pd.to_datetime(dd["date"]).dt.isocalendar()
    dd["iso_week"] = iso["year"].astype(str) + "-W" + iso["week"].astype(str).str.zfill(2)
    weekly = (
        dd.dropna(subset=["rank_ic"])
        .groupby(["iso_week", "label"])
        .agg(mean_ic=("rank_ic", "mean"), pos_share=("rank_ic", lambda s: (s > 0).mean()), n_days=("rank_ic", "size"))
        .reset_index()
    )

    # ---- 40 average-rank quantile groups (grouping precedes label dropna) ----
    merged["grp"] = merged.groupby("date")["value"].transform(
        lambda s: pd.qcut(s.rank(method="average"), groups, labels=False, duplicates="drop")
    )
    n_days = merged["date"].nunique()
    g_size = merged.groupby("grp")["code"].size() / n_days
    g_fac = merged.groupby("grp")["value"].mean()
    grp = pd.DataFrame({"avg_size": g_size, "factor_mean": g_fac})
    for lc in label_order:
        grp[f"{lc}_bps"] = merged.groupby("grp")[lc].mean() * 1e4
        grp[f"{lc}_na"] = merged.groupby("grp")[lc].apply(lambda s: s.isna().mean())
    grp.index.name = "group_id"

    # ---- 100 equal-width bins, pooled, empty bins kept ----
    v = merged["value"]
    in_unit = bool(v.min() >= 0 and v.max() <= 1)
    lo, hi = (0.0, 1.0) if in_unit else (float(v.min()), float(v.max()))
    edges = np.linspace(lo, hi, EW_BINS + 1)
    merged["bin"] = np.clip(np.digitize(v, edges[1:-1]), 0, EW_BINS - 1)
    bins = pd.DataFrame(index=pd.RangeIndex(EW_BINS, name="bin_id"))
    bins["left_edge"] = edges[:-1]
    counts = merged.groupby("bin")["code"].size()
    bins["count"] = counts.reindex(bins.index).fillna(0).astype(int)
    for lc in label_order:
        bins[f"{lc}_bps"] = (merged.groupby("bin")[lc].mean() * 1e4).reindex(bins.index)

    # ---- label availability audit ----
    availability = pd.DataFrame({
        "na_share": merged[label_order].isna().mean(),
        "n_obs": merged[label_order].notna().sum(),
    })
    availability.index.name = "label"

    out = {
        "summary": summary, "daily": daily, "weekly": weekly, "groups": grp,
        "bins": bins, "diagnostics": diagnostics, "availability": availability,
    }
    if plots:
        _charts(name, out, merged, dist_label, daily_label, save_dir)
    return out


# ---- chart styling: colour = label family, linestyle = horizon --------------
FAMILY_COLORS = {"cc": "#31629f", "co": "#e08214", "oc": "#2f9e63"}
HZ_LS = {1: "-", 2: "--", 3: ":"}


def _label_parts(label: str) -> tuple[str, int]:
    _, fam, hz = label.split("_")
    return fam, int(hz[0])


def _finish(fig, save_dir, name: str, chart: str) -> None:
    fig.tight_layout()
    if save_dir is not None:
        d = Path(save_dir)
        d.mkdir(parents=True, exist_ok=True)
        fig.savefig(d / f"{name}__{chart}.png", dpi=120)
    plt.show()


def _charts(name, out, merged, dist_label, daily_label, save_dir) -> None:
    summary, daily = out["summary"], out["daily"]
    grp, bins, av = out["groups"], out["bins"], out["availability"]
    label_order = [f"ret_{f}_{h}d" for f in FAMILIES for h in HORIZONS]
    dates = sorted(daily["date"].unique())
    xpos = list(range(len(dates)))

    # 1) quantile-group mean forward return, all nine labels
    fig, ax = plt.subplots(figsize=(10, 5))
    for lc in label_order:
        fam, hz = _label_parts(lc)
        ax.plot(grp.index, grp[f"{lc}_bps"], color=FAMILY_COLORS[fam], ls=HZ_LS[hz], lw=1.5, label=lc)
    ax.axhline(0, color="#999", lw=0.5)
    ax.legend(ncol=3, fontsize=8, framealpha=0.9)
    ax.set_xlabel("factor quantile group (low → high)")
    ax.set_ylabel("mean forward return (bps)")
    ax.set_title(f"{name}: {len(grp)}-group mean forward return, all 9 labels", fontsize=10)
    _finish(fig, save_dir, name, "group_returns_all_labels")

    # 2) factor distribution + mean return by factor value (shared factor-value axis)
    width = float(bins["left_edge"].iloc[1] - bins["left_edge"].iloc[0])
    centers = bins["left_edge"].to_numpy() + width / 2.0
    occupied = bins["count"].to_numpy() >= 5  # ignore stray outlier bins when framing
    if not occupied.any():
        occupied = bins["count"].to_numpy() > 0
    lo_x = centers[occupied].min() - 2 * width
    hi_x = centers[occupied].max() + 2 * width
    fig, (ax1, ax2) = plt.subplots(
        2, 1, figsize=(10, 8), sharex=True, gridspec_kw={"height_ratios": [1.0, 1.5]}
    )
    hist_kw = dict(
        width=width, edgecolor="#31629f", linewidth=0.8,
        facecolor=(0.192, 0.384, 0.624, 0.15), align="center",
    )
    ax1.bar(centers, bins["count"], **hist_kw)
    ax1.set_ylabel("stock-day count")
    ax1.set_title(f"{name}: factor distribution (top) and mean {dist_label} by factor value (bottom)", fontsize=10)
    shown = bins["count"] >= 5  # tiny bins give wild means; full table remains in res["bins"]
    ax2.bar(centers[shown.to_numpy()], bins.loc[shown, f"{dist_label}_bps"], **hist_kw)
    ax2.axhline(0, color="#999", lw=0.6)
    ax2.set_xlim(lo_x, hi_x)
    ax2.set_xlabel("factor value")
    ax2.set_ylabel(f"{dist_label} (bps)")
    _finish(fig, save_dir, name, "distribution_and_bins")

    # 3) daily RankIC (primary label) above all-9 cumulative, shared date axis
    fig, (ax1, ax2) = plt.subplots(
        2, 1, figsize=(10, 8), sharex=True, gridspec_kw={"height_ratios": [1.0, 1.2]}
    )
    d = daily[daily["label"] == daily_label].set_index("date")["rank_ic"].reindex(dates).fillna(0)
    ax1.bar(xpos, d.values, color=["#c44" if v < 0 else "#2a7" for v in d.values])
    ax1.plot(xpos, d.cumsum().values, color="#333", lw=1.5)
    ax1.axhline(0, color="#999", lw=0.5)
    ax1.set_ylabel(f"daily RankIC ({daily_label})")
    ax1.set_title(
        f"{name}: daily RankIC vs {daily_label} + cumulative (top); "
        "cumulative RankIC all 9 labels (bottom)", fontsize=10,
    )
    for lc in label_order:
        fam, hz = _label_parts(lc)
        s = daily[daily["label"] == lc].set_index("date")["rank_ic"].reindex(dates).fillna(0).cumsum()
        ax2.plot(xpos, s.values, color=FAMILY_COLORS[fam], ls=HZ_LS[hz], lw=1.6, label=lc)
    ax2.axhline(0, color="#999", lw=0.5)
    ax2.legend(ncol=3, fontsize=8, framealpha=0.9)
    ax2.set_ylabel("cumulative RankIC")
    ax2.set_xticks(xpos)
    ax2.set_xticklabels([s[5:] for s in dates], rotation=90, fontsize=7)
    _finish(fig, save_dir, name, "daily_and_cumulative_ic")

    # 4) label summaries, 2x2: mean IC / NW t / overnight-vs-intraday / NA share
    fig, axes = plt.subplots(2, 2, figsize=(13, 8))

    ax = axes[0, 0]
    s = summary.set_index("label")["mean_ic"]
    ax.bar(range(len(s)), s.values, color=[FAMILY_COLORS[_label_parts(str(l))[0]] for l in s.index])
    ax.set_xticks(range(len(s)))
    ax.set_xticklabels(s.index, rotation=45, ha="right", fontsize=8)
    ax.axhline(0, color="#999", lw=0.5)
    ax.set_title("mean RankIC by label", fontsize=10)

    ax = axes[0, 1]
    t = summary.set_index("label")["t_nw"]
    ax.bar(range(len(t)), t.values, color=[FAMILY_COLORS[_label_parts(str(l))[0]] for l in t.index])
    ax.set_xticks(range(len(t)))
    ax.set_xticklabels(t.index, rotation=45, ha="right", fontsize=8)
    ax.axhline(2, color="#999", lw=0.7, ls="--")
    ax.axhline(-2, color="#999", lw=0.7, ls="--")
    ax.axhline(0, color="#999", lw=0.5)
    ax.set_title("Newey-West t by label (lag 1/2/4)", fontsize=10)

    ax = axes[1, 0]
    co = summary[summary["label"].astype(str).str.startswith("ret_co")]["mean_ic"].to_numpy()
    oc = summary[summary["label"].astype(str).str.startswith("ret_oc")]["mean_ic"].to_numpy()
    xh = np.arange(len(HORIZONS))
    ax.bar(xh - 0.18, co, width=0.36, label="overnight (co)", color=FAMILY_COLORS["co"])
    ax.bar(xh + 0.18, oc, width=0.36, label="intraday (oc)", color=FAMILY_COLORS["oc"])
    ax.set_xticks(xh)
    ax.set_xticklabels([f"{h}d" for h in HORIZONS])
    ax.axhline(0, color="#999", lw=0.5)
    ax.legend(fontsize=9)
    ax.set_title("overnight vs intraday mean RankIC", fontsize=10)

    ax = axes[1, 1]
    ax.bar(range(len(av)), av["na_share"].values, color="#a55")
    ax.set_xticks(range(len(av)))
    ax.set_xticklabels(av.index, rotation=45, ha="right", fontsize=8)
    ax.set_title("label NA share", fontsize=10)

    fig.suptitle(f"{name}: label summaries", fontsize=11)
    _finish(fig, save_dir, name, "label_summaries")
