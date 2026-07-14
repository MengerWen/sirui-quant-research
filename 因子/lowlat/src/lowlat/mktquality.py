from __future__ import annotations

import pandas as pd


def descriptive_rip_correlations(panel: pd.DataFrame) -> pd.DataFrame:
    """HS7 placeholder: descriptive correlations only, never IC/backtest."""
    cols = [c for c in ["spread", "eff_sprd", "near_depth", "high_low"] if c in panel.columns]
    rows: list[dict[str, object]] = []
    for col in cols:
        sample = panel[["runs_in_process", col]].dropna()
        rows.append(
            {
                "metric": col,
                "n": int(len(sample)),
                "corr_with_runs_in_process": float(sample["runs_in_process"].corr(sample[col])) if len(sample) > 1 else 0.0,
            }
        )
    return pd.DataFrame(rows)
