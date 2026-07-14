from __future__ import annotations

import pandas as pd

from .evalx.scorecard import score_columns


def pca_fuse(panel: pd.DataFrame, *, n_components: int = 2) -> tuple[pd.DataFrame, pd.DataFrame]:
    cols = score_columns(panel)
    if panel.empty or len(panel) < 2 or len(cols) < 2:
        out = panel[["code", "date"]].copy() if {"code", "date"}.issubset(panel.columns) else pd.DataFrame()
        out["fuse__pc1"] = 0.0
        out["fuse__pc2"] = 0.0
        return out, pd.DataFrame()
    from sklearn.decomposition import PCA
    from sklearn.preprocessing import StandardScaler

    x = panel[cols].fillna(0.0)
    # Plan asks for stock-wise z-score before PCA.
    x = x.groupby(panel["code"]).transform(lambda s: (s - s.mean()) / (s.std(ddof=0) or 1.0)).fillna(0.0)
    if float(x.var(ddof=0).sum()) == 0.0:
        out = panel[["code", "date"]].copy()
        out["fuse__pc1"] = 0.0
        out["fuse__pc2"] = 0.0
        return out, pd.DataFrame()
    z = StandardScaler().fit_transform(x)
    pca = PCA(n_components=min(n_components, len(cols), len(panel)))
    scores = pca.fit_transform(z)
    out = panel[["code", "date"]].copy()
    out["fuse__pc1"] = scores[:, 0] if scores.shape[1] >= 1 else 0.0
    out["fuse__pc2"] = scores[:, 1] if scores.shape[1] >= 2 else 0.0
    loadings = pd.DataFrame(pca.components_.T, index=cols, columns=[f"pc{i+1}" for i in range(pca.components_.shape[0])]).reset_index(names="metric")
    return out, loadings
