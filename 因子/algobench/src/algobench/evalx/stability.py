from __future__ import annotations

import pandas as pd


def rank_autocorrelation(panel: pd.DataFrame, score_cols: list[str], *, lags_days: list[int]) -> pd.DataFrame:
    if panel.empty:
        return pd.DataFrame()
    rows = []
    df = panel.copy()
    df["date"] = pd.to_datetime(df["date"])
    for col in score_cols:
        if col not in df:
            continue
        pivot = df.pivot_table(index="date", columns="code", values=col, aggfunc="mean").sort_index()
        for lag in lags_days:
            vals = []
            for i in range(lag, len(pivot)):
                corr = pivot.iloc[i].corr(pivot.iloc[i - lag], method="spearman")
                if pd.notna(corr):
                    vals.append(float(corr))
            rows.append({"method": col, "lag_days": int(lag), "stability_spearman": float(pd.Series(vals).mean()) if vals else 0.0})
    return pd.DataFrame(rows)
