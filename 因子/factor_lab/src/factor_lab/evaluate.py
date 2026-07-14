from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy.stats import pearsonr, spearmanr


@dataclass
class EvalArtifacts:
    metrics: pd.DataFrame
    ic_series: dict[tuple[int, str], pd.DataFrame]
    group_returns: dict[tuple[int, str, int], pd.DataFrame]
    long_short: dict[tuple[int, str, int], pd.DataFrame]
    decay: pd.DataFrame


def evaluate_panel(
    panel: pd.DataFrame,
    *,
    horizons_s: list[int],
    labels: list[str],
    min_xs_names: int,
    n_groups: list[int],
    round_trip_cost_bps: float,
    delta_s: int,
) -> EvalArtifacts:
    metrics_rows: list[dict[str, object]] = []
    ic_series: dict[tuple[int, str], pd.DataFrame] = {}
    group_returns: dict[tuple[int, str, int], pd.DataFrame] = {}
    long_short: dict[tuple[int, str, int], pd.DataFrame] = {}
    for h in horizons_s:
        for label in labels:
            ret_col = f"ret_{label}_{h}"
            data = panel.dropna(subset=["factor_z", "factor_rank", ret_col]).copy()
            data = data[np.isfinite(data["factor_z"]) & np.isfinite(data[ret_col])]
            xs = _cross_section_ic(data, ret_col=ret_col, min_xs_names=min_xs_names)
            ic_series[(h, label)] = xs
            pooled_ic, pooled_rank_ic = _pooled_ic(data, ret_col=ret_col)
            ts = _time_series_ic(data, ret_col=ret_col)
            for mode in ("cross_section", "pooled", "time_series"):
                if mode == "cross_section":
                    row = _series_metrics(xs, ic_col="IC", rank_col="Rank_IC")
                elif mode == "pooled":
                    row = _scalar_metrics(pooled_ic, pooled_rank_ic, len(data))
                else:
                    row = _series_metrics(ts, ic_col="IC", rank_col="Rank_IC")
                row.update(
                    {
                        "factor": data["factor_name"].iloc[0] if len(data) else "OFI_L1",
                        "delta_s": int(delta_s),
                        "W_s": int(panel["W_s"].iloc[0]) if "W_s" in panel and len(panel) else np.nan,
                        "h_s": int(h),
                        "label": label,
                        "ic_mode": mode,
                    }
                )
                group10 = _group_return(data, ret_col=ret_col, n=10)
                row.update(_group_summary(group10, round_trip_cost_bps=round_trip_cost_bps))
                metrics_rows.append(row)
            for n in n_groups:
                gr = _group_return(data, ret_col=ret_col, n=int(n))
                group_returns[(h, label, int(n))] = gr
                long_short[(h, label, int(n))] = _long_short_by_time(data, ret_col=ret_col, n=int(n))
    metrics = pd.DataFrame(metrics_rows)
    if not metrics.empty:
        order = [
            "factor",
            "delta_s",
            "W_s",
            "h_s",
            "label",
            "ic_mode",
            "IC",
            "Rank_IC",
            "ICIR_raw",
            "daily_ICIR",
            "positive_IC_ratio",
            "Newey_West_t",
            "n_obs",
            "LS_ret_bps",
            "net_LS_bps",
            "turnover",
            "monotonic",
        ]
        metrics = metrics[[c for c in order if c in metrics.columns]]
    decay = _decay_table(metrics)
    return EvalArtifacts(metrics=metrics, ic_series=ic_series, group_returns=group_returns, long_short=long_short, decay=decay)


def _safe_corr(x: pd.Series, y: pd.Series, *, rank: bool = False) -> float:
    valid = pd.concat([x, y], axis=1).dropna()
    if len(valid) < 2 or valid.iloc[:, 0].nunique() < 2 or valid.iloc[:, 1].nunique() < 2:
        return np.nan
    corr = spearmanr(valid.iloc[:, 0], valid.iloc[:, 1]).correlation if rank else pearsonr(valid.iloc[:, 0], valid.iloc[:, 1])[0]
    return float(corr) if np.isfinite(corr) else np.nan


def _cross_section_ic(data: pd.DataFrame, *, ret_col: str, min_xs_names: int) -> pd.DataFrame:
    if data.empty or data["code"].nunique() < min_xs_names:
        return pd.DataFrame(columns=["date", "dt", "IC", "Rank_IC", "n"])
    rows: list[dict[str, object]] = []
    for dt, g in data.groupby("dt", sort=True):
        if g["code"].nunique() < min_xs_names:
            continue
        rows.append(
            {
                "date": g["date"].iloc[0],
                "dt": dt,
                "IC": _safe_corr(g["factor_z"], g[ret_col]),
                "Rank_IC": _safe_corr(g["factor_rank"], g[ret_col], rank=True),
                "n": int(g["code"].nunique()),
            }
        )
    return pd.DataFrame(rows)


def _pooled_ic(data: pd.DataFrame, *, ret_col: str) -> tuple[float, float]:
    rank_source = data["factor_rank"] if data["factor_rank"].nunique(dropna=True) >= 2 else data["factor_z"]
    return _safe_corr(data["factor_z"], data[ret_col]), _safe_corr(rank_source, data[ret_col], rank=True)


def _time_series_ic(data: pd.DataFrame, *, ret_col: str) -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    for code, g in data.groupby("code", sort=True):
        rank_source = g["factor_rank"] if g["factor_rank"].nunique(dropna=True) >= 2 else g["factor_z"]
        rows.append(
            {
                "code": code,
                "date": "ALL",
                "dt": pd.NaT,
                "IC": _safe_corr(g["factor_z"], g[ret_col]),
                "Rank_IC": _safe_corr(rank_source, g[ret_col], rank=True),
                "n": len(g),
            }
        )
    return pd.DataFrame(rows)


def _series_metrics(df: pd.DataFrame, *, ic_col: str, rank_col: str) -> dict[str, float]:
    if df.empty:
        return _scalar_metrics(np.nan, np.nan, 0)
    ic = pd.to_numeric(df[ic_col], errors="coerce").dropna()
    rank = pd.to_numeric(df[rank_col], errors="coerce").dropna()
    daily_ic = df.dropna(subset=[ic_col]).groupby("date")[ic_col].mean() if "date" in df else pd.Series(dtype=float)
    return {
        "IC": float(ic.mean()) if len(ic) else np.nan,
        "Rank_IC": float(rank.mean()) if len(rank) else np.nan,
        "ICIR_raw": _ir(ic),
        "daily_ICIR": _ir(daily_ic),
        "positive_IC_ratio": float((ic > 0).mean()) if len(ic) else np.nan,
        "Newey_West_t": _newey_west_t(ic),
        "n_obs": int(len(ic)),
    }


def _scalar_metrics(ic: float, rank_ic: float, n_obs: int) -> dict[str, float]:
    return {
        "IC": ic,
        "Rank_IC": rank_ic,
        "ICIR_raw": np.nan,
        "daily_ICIR": np.nan,
        "positive_IC_ratio": float(ic > 0) if np.isfinite(ic) else np.nan,
        "Newey_West_t": np.nan,
        "n_obs": int(n_obs),
    }


def _ir(s: pd.Series) -> float:
    s = pd.to_numeric(s, errors="coerce").dropna()
    if len(s) < 2:
        return np.nan
    std = s.std(ddof=1)
    return float(s.mean() / std) if std > 0 else np.nan


def _newey_west_t(s: pd.Series) -> float:
    s = pd.to_numeric(s, errors="coerce").dropna()
    if len(s) < 5:
        return np.nan
    try:
        import statsmodels.api as sm

        y = s.to_numpy()
        x = np.ones((len(y), 1))
        lag = max(1, min(50, int(np.sqrt(len(y)))))
        res = sm.OLS(y, x).fit(cov_type="HAC", cov_kwds={"maxlags": lag})
        return float(res.tvalues[0])
    except Exception:
        return np.nan


def _group_return(data: pd.DataFrame, *, ret_col: str, n: int) -> pd.DataFrame:
    if data.empty:
        return pd.DataFrame(columns=["group", "ret"])
    if data["code"].nunique() < 2:
        pooled = _assign_groups(data, n=n)
        if pooled is None:
            return pd.DataFrame(columns=["group", "ret"])
        return pooled[["group", ret_col]].rename(columns={ret_col: "ret"}).groupby("group", as_index=False)["ret"].mean()
    pieces: list[pd.DataFrame] = []
    for _, g in data.groupby("dt", sort=True):
        assigned = _assign_groups(g, n=n)
        if assigned is not None:
            pieces.append(assigned[["group", ret_col]].rename(columns={ret_col: "ret"}))
    if not pieces:
        pooled = _assign_groups(data, n=n)
        if pooled is None:
            return pd.DataFrame(columns=["group", "ret"])
        pieces.append(pooled[["group", ret_col]].rename(columns={ret_col: "ret"}))
    return pd.concat(pieces, ignore_index=True).groupby("group", as_index=False)["ret"].mean()


def _assign_groups(g: pd.DataFrame, *, n: int) -> pd.DataFrame | None:
    valid = g.dropna(subset=["factor_z"]).copy()
    if len(valid) < 2 or valid["factor_z"].nunique() < 2:
        return None
    bins = min(n, valid["factor_z"].nunique(), len(valid))
    try:
        valid["group"] = pd.qcut(valid["factor_z"].rank(method="first"), q=bins, labels=False, duplicates="drop") + 1
    except ValueError:
        return None
    scale = n / max(int(valid["group"].max()), 1)
    valid["group"] = np.ceil(valid["group"].astype(float) * scale).astype(int)
    return valid


def _group_summary(groups: pd.DataFrame, *, round_trip_cost_bps: float) -> dict[str, float]:
    if groups.empty or groups["group"].nunique() < 2:
        return {"LS_ret_bps": np.nan, "net_LS_bps": np.nan, "turnover": np.nan, "monotonic": np.nan}
    ordered = groups.sort_values("group")
    low = ordered["ret"].iloc[0]
    high = ordered["ret"].iloc[-1]
    ls_bps = float((high - low) * 10000.0)
    mono = spearmanr(ordered["group"], ordered["ret"]).correlation
    return {
        "LS_ret_bps": ls_bps,
        "net_LS_bps": ls_bps - float(round_trip_cost_bps),
        "turnover": np.nan,
        "monotonic": float(mono) if np.isfinite(mono) else np.nan,
    }


def _long_short_by_time(data: pd.DataFrame, *, ret_col: str, n: int) -> pd.DataFrame:
    if data.empty or data["code"].nunique() < 2:
        return pd.DataFrame(columns=["dt", "long_short", "turnover", "n_names"])
    rows: list[dict[str, object]] = []
    prev_top: set[str] | None = None
    prev_bottom: set[str] | None = None
    for dt, g in data.groupby("dt", sort=True):
        assigned = _assign_groups(g, n=n)
        if assigned is None or assigned["group"].nunique() < 2:
            continue
        top_n = int(assigned["group"].max())
        top = assigned[assigned["group"].eq(top_n)]
        bottom = assigned[assigned["group"].eq(1)]
        top_set = set(top["code"])
        bottom_set = set(bottom["code"])
        denom = max(len(top_set | bottom_set), 1)
        if prev_top is None or prev_bottom is None:
            turnover = np.nan
        else:
            turnover = 1.0 - (len(top_set & prev_top) + len(bottom_set & prev_bottom)) / max(len(top_set) + len(bottom_set), 1)
        rows.append(
            {
                "dt": dt,
                "long_short": float(top[ret_col].mean() - bottom[ret_col].mean()),
                "turnover": turnover,
                "n_names": denom,
            }
        )
        prev_top, prev_bottom = top_set, bottom_set
    return pd.DataFrame(rows)


def _decay_table(metrics: pd.DataFrame) -> pd.DataFrame:
    if metrics.empty:
        return pd.DataFrame()
    keep = metrics[metrics["ic_mode"].isin(["cross_section", "pooled", "time_series"])].copy()
    return keep[["h_s", "label", "ic_mode", "IC", "Rank_IC", "ICIR_raw", "LS_ret_bps"]]
