from __future__ import annotations

import pandas as pd

from .incremental import redundancy_matrix, residual_discrimination
from .quasi_labels import consequence_consistency, liquidity_stratum_tests
from .stability import rank_autocorrelation


def score_columns(panel: pd.DataFrame) -> list[str]:
    prefixes = ("ee__", "kx__", "ccp__", "gb__")
    skip = ("gb__seed_",)
    return [c for c in panel.columns if c.startswith(prefixes) and not c.startswith(skip) and pd.api.types.is_numeric_dtype(panel[c])]


def build_scorecard(panel: pd.DataFrame, universe: list[dict], *, lags_days: list[int]) -> pd.DataFrame:
    cols = score_columns(panel)
    rows = pd.DataFrame({"method": cols})
    if rows.empty:
        return rows
    quasi = liquidity_stratum_tests(panel, universe, cols)
    cons = consequence_consistency(panel, cols)
    stab = rank_autocorrelation(panel, cols, lags_days=lags_days)
    red = redundancy_matrix(panel, cols)
    strata = pd.DataFrame(universe)
    residual = pd.DataFrame()
    if not strata.empty:
        level = {"low": 0, "medium": 1, "high": 2}
        tmp = panel.merge(strata[["code", "stratum"]], on="code", how="left")
        tmp["stratum_level"] = tmp["stratum"].map(level)
        residual = residual_discrimination(tmp, cols)
    if not quasi.empty:
        rows = rows.merge(quasi, on="method", how="left")
    if not stab.empty:
        stab_mean = stab.groupby("method", as_index=False)["stability_spearman"].mean()
        rows = rows.merge(stab_mean, on="method", how="left")
    if not red.empty:
        red_mean = red[red["method"] != red["against"]].groupby("method", as_index=False)["redundancy_abs_spearman"].mean()
        rows = rows.merge(red_mean, on="method", how="left")
    if not cons.empty:
        cons_wide = cons.pivot_table(index="method", columns="target", values="hjm_spearman", aggfunc="mean").reset_index()
        cons_wide.columns = ["method", *[f"consequence__{c}" for c in cons_wide.columns[1:]]]
        rows = rows.merge(cons_wide, on="method", how="left")
    if not residual.empty:
        rows = rows.merge(residual, on="method", how="left")
    for col in ["quasi_kendall_stratum", "high_minus_low", "stability_spearman", "redundancy_abs_spearman", "incremental_label_corr"]:
        if col not in rows:
            rows[col] = 0.0
    rows["single_stock_day_seconds"] = 0.0
    return rows.fillna(0.0)
