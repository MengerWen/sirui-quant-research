from __future__ import annotations

import numpy as np
import pandas as pd


def preprocess_panel(
    panel: pd.DataFrame,
    *,
    winsor: tuple[float, float],
    zscore_window_min: int,
) -> pd.DataFrame:
    out = panel.sort_values(["code", "dt"], kind="mergesort").copy()
    if out["code"].nunique() < 2:
        out["factor_winsor"] = out["raw_factor"].astype(float)
    else:
        out["factor_winsor"] = out.groupby("dt", group_keys=False)["raw_factor"].transform(
            lambda s: s.clip(lower=s.quantile(winsor[0]), upper=s.quantile(winsor[1]))
        )
    z_parts = [_past_grid_zscore(g, window_min=zscore_window_min) for _, g in out.groupby(["code", "date"], sort=False)]
    out["factor_z"] = pd.concat(z_parts).sort_index()
    if out["code"].nunique() < 2:
        out["factor_rank"] = 1.0
    else:
        out["factor_rank"] = out.groupby("dt")["factor_z"].rank(pct=True, method="average")
    return out.sort_values(["dt", "code"], kind="mergesort").reset_index(drop=True)


def _past_grid_zscore(g: pd.DataFrame, *, window_min: int) -> pd.Series:
    ordered = g.sort_values("dt", kind="mergesort")
    s = ordered["factor_winsor"].astype(float)
    hist = s.shift(1)
    dt_diff = ordered["dt"].diff().dt.total_seconds()
    median_step = dt_diff[dt_diff > 0].median()
    if not np.isfinite(median_step) or median_step <= 0:
        window_n = 2
    else:
        window_n = max(2, int(np.ceil(float(window_min) * 60.0 / median_step)))
    rolling = hist.rolling(window=window_n, min_periods=window_n)
    mean = rolling.mean()
    std = rolling.std(ddof=1)
    z = (s - mean) / std.replace(0, np.nan)
    return pd.Series(z.to_numpy(), index=ordered.index).reindex(g.index)
