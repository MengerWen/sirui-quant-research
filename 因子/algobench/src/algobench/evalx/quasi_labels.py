from __future__ import annotations

import pandas as pd


def liquidity_stratum_tests(panel: pd.DataFrame, universe: list[dict], score_cols: list[str]) -> pd.DataFrame:
    if panel.empty:
        return pd.DataFrame()
    strata = pd.DataFrame(universe)
    if strata.empty:
        return pd.DataFrame()
    strata["code"] = strata["code"].astype(str).str.zfill(6)
    level = {"low": 0, "medium": 1, "high": 2}
    df = panel.merge(strata[["code", "stratum"]], on="code", how="left")
    df["stratum_level"] = df["stratum"].map(level)
    rows = []
    for col in score_cols:
        if col not in df:
            continue
        valid = df[[col, "stratum_level"]].dropna()
        tau = valid[col].corr(valid["stratum_level"], method="kendall") if len(valid) > 1 else 0.0
        high = df[df["stratum"] == "high"][col].mean()
        low = df[df["stratum"] == "low"][col].mean()
        rows.append({"method": col, "quasi_kendall_stratum": float(tau) if pd.notna(tau) else 0.0, "high_minus_low": float((high or 0) - (low or 0))})
    return pd.DataFrame(rows)


def consequence_consistency(panel: pd.DataFrame, score_cols: list[str]) -> pd.DataFrame:
    rows = []
    for col in score_cols:
        if col not in panel:
            continue
        for target in ["hjm__advsel_bps", "hjm__trade_size"]:
            if target in panel:
                corr = panel[col].corr(panel[target], method="spearman")
                rows.append({"method": col, "target": target, "hjm_spearman": float(corr) if pd.notna(corr) else 0.0})
    return pd.DataFrame(rows)
