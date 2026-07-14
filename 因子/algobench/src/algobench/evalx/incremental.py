from __future__ import annotations

import numpy as np
import pandas as pd


def redundancy_matrix(panel: pd.DataFrame, score_cols: list[str]) -> pd.DataFrame:
    cols = [c for c in score_cols if c in panel]
    if len(cols) < 2:
        return pd.DataFrame()
    corr = panel[cols].corr(method="spearman").fillna(0.0)
    rows = []
    for left in cols:
        for right in cols:
            rows.append({"method": left, "against": right, "redundancy_abs_spearman": float(abs(corr.loc[left, right]))})
    return pd.DataFrame(rows)


def residual_discrimination(panel: pd.DataFrame, score_cols: list[str], label_col: str = "stratum_level") -> pd.DataFrame:
    if label_col not in panel:
        return pd.DataFrame()
    rows = []
    for col in [c for c in score_cols if c in panel]:
        others = [c for c in score_cols if c in panel and c != col]
        x = panel[col].fillna(0.0).to_numpy(float)
        y = panel[label_col].fillna(0.0).to_numpy(float)
        if len(x) < 3 or np.var(x) == 0:
            score = 0.0
        else:
            if others:
                design = panel[others].fillna(0.0).to_numpy(float)
                design = np.column_stack([np.ones(len(design)), design])
                beta, *_ = np.linalg.lstsq(design, x, rcond=None)
                resid = x - design @ beta
            else:
                resid = x - x.mean()
            score = float(np.corrcoef(resid, y)[0, 1]) if np.std(resid) > 0 and np.std(y) > 0 else 0.0
        rows.append({"method": col, "incremental_label_corr": score})
    return pd.DataFrame(rows)
