from __future__ import annotations

import matplotlib.pyplot as plt
import pandas as pd


def plot_correlation_matrix(panel: pd.DataFrame, cols: list[str], ax=None):
    ax = ax or plt.gca()
    corr = panel[cols].corr().fillna(0.0) if cols else pd.DataFrame()
    im = ax.imshow(corr, vmin=-1, vmax=1, cmap="coolwarm")
    ax.set_xticks(range(len(corr.columns)), corr.columns, rotation=90)
    ax.set_yticks(range(len(corr.index)), corr.index)
    ax.figure.colorbar(im, ax=ax, fraction=0.046, pad=0.04)
    return ax


def plot_scorecard(scorecard: pd.DataFrame, ax=None):
    ax = ax or plt.gca()
    if scorecard.empty:
        ax.text(0.5, 0.5, "No scorecard cache", ha="center", va="center")
        return ax
    view = scorecard.set_index("method")[[c for c in scorecard.columns if c != "method" and pd.api.types.is_numeric_dtype(scorecard[c])]]
    im = ax.imshow(view.fillna(0.0), aspect="auto", cmap="viridis")
    ax.set_xticks(range(len(view.columns)), view.columns, rotation=90)
    ax.set_yticks(range(len(view.index)), view.index)
    ax.figure.colorbar(im, ax=ax, fraction=0.046, pad=0.04)
    return ax


def plot_fuse_scatter(fused: pd.DataFrame, universe: pd.DataFrame | None = None, ax=None):
    ax = ax or plt.gca()
    data = fused.copy()
    if universe is not None and not universe.empty:
        data = data.merge(universe[["code", "stratum"]], on="code", how="left")
    for label, part in data.groupby("stratum" if "stratum" in data else "code"):
        ax.scatter(part["fuse__pc1"], part["fuse__pc2"], label=str(label), s=24)
    ax.set_xlabel("fuse__pc1")
    ax.set_ylabel("fuse__pc2")
    ax.legend(loc="best", fontsize=8)
    return ax
