from __future__ import annotations

from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import seaborn as sns

from .features import FEATURE_COLUMNS


def apply_factor_style() -> None:
    try:
        from factor_lab.style import apply_style

        apply_style()
    except Exception:
        sns.set_theme(style="whitegrid")


def save_feature_heatmap(profile: pd.DataFrame, path: str | Path, *, stat: str = "mean") -> Path:
    apply_factor_style()
    sub = profile[profile["stat"].eq(stat)].copy()
    cols = [col for col in FEATURE_COLUMNS if col in sub.columns]
    mat = sub.set_index("cluster_id")[cols]
    fig, ax = plt.subplots(figsize=(7, 3.2))
    sns.heatmap(mat, cmap="vlag", center=0, annot=True, fmt=".2f", ax=ax)
    ax.set_title(f"Cluster feature {stat}")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
    return Path(path)


def save_corr_heatmap(corr: pd.DataFrame, path: str | Path) -> Path:
    apply_factor_style()
    sub = corr.copy()
    sub["metric"] = sub["ofi_metric"] + "_" + sub["return_metric"]
    mat = sub.pivot_table(index="cluster_id", columns="metric", values="corr", aggfunc="mean")
    fig, ax = plt.subplots(figsize=(7, 3.2))
    sns.heatmap(mat, cmap="vlag", center=0, annot=True, fmt=".2f", ax=ax)
    ax.set_title("Cluster OFI correlation")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
    return Path(path)


def save_event_composition(composition: pd.DataFrame, path: str | Path) -> Path:
    apply_factor_style()
    mat = composition.pivot_table(index="cluster_id", columns="event_type", values="share", fill_value=0.0)
    fig, ax = plt.subplots(figsize=(6.5, 3.2))
    mat.plot(kind="bar", stacked=True, ax=ax)
    ax.set_title("Cluster event composition")
    ax.set_ylabel("share")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
    return Path(path)


def save_synthetic_confusion(confusion: pd.DataFrame, path: str | Path) -> Path:
    apply_factor_style()
    mat = confusion.set_index(confusion.columns[0])
    fig, ax = plt.subplots(figsize=(5.5, 3.2))
    sns.heatmap(mat, cmap="Blues", annot=True, fmt=".2f", vmin=0, vmax=1, ax=ax)
    ax.set_title("Synthetic recovery confusion")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
    return Path(path)


def save_lifecycle_boxplot(lifecycle: pd.DataFrame, path: str | Path) -> Path:
    apply_factor_style()
    fig, axes = plt.subplots(1, 2, figsize=(8, 3.2))
    sns.boxplot(data=lifecycle, x="cluster_id", y="life_ms", ax=axes[0], showfliers=False)
    sns.boxplot(data=lifecycle, x="cluster_id", y="cancel_ratio", ax=axes[1], showfliers=False)
    axes[0].set_title("Life by cluster")
    axes[1].set_title("Cancel ratio by cluster")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
    return Path(path)


def save_pca_scatter(orders: pd.DataFrame, path: str | Path, *, z_cols: list[str], max_points: int = 8000) -> Path:
    apply_factor_style()
    data = orders.dropna(subset=z_cols + ["cluster_id"]).copy()
    if len(data) > max_points:
        data = data.sample(max_points, random_state=20260701)
    x = data[z_cols].to_numpy(dtype=float)
    x = x - x.mean(axis=0, keepdims=True)
    _, _, vt = np.linalg.svd(x, full_matrices=False)
    coords = x @ vt[:2].T
    plot = pd.DataFrame({"PC1": coords[:, 0], "PC2": coords[:, 1], "cluster_id": data["cluster_id"].astype(str).to_numpy()})
    fig, ax = plt.subplots(figsize=(6.4, 4.2))
    sns.scatterplot(data=plot, x="PC1", y="PC2", hue="cluster_id", s=8, linewidth=0, alpha=0.55, ax=ax)
    ax.set_title("Cluster PCA scatter")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
    return Path(path)


def save_umap_scatter(orders: pd.DataFrame, path: str | Path, *, z_cols: list[str], max_points: int = 50000) -> Path | None:
    try:
        import umap  # type: ignore
    except Exception as exc:
        print(f"[clusterlob] WARNING: umap-learn unavailable; skip cluster_umap.png ({exc})", flush=True)
        return None

    apply_factor_style()
    data = orders.dropna(subset=z_cols + ["cluster_id"]).copy()
    if len(data) > max_points:
        data = data.sample(max_points, random_state=20260701)
    x = data[z_cols].to_numpy(dtype=float)
    reducer = umap.UMAP(n_components=2, random_state=20260701, n_neighbors=30, min_dist=0.05)
    coords = reducer.fit_transform(x)
    plot = pd.DataFrame({"UMAP1": coords[:, 0], "UMAP2": coords[:, 1], "cluster_id": data["cluster_id"].astype(str).to_numpy()})
    fig, ax = plt.subplots(figsize=(6.4, 4.2))
    sns.scatterplot(data=plot, x="UMAP1", y="UMAP2", hue="cluster_id", s=5, linewidth=0, alpha=0.45, ax=ax)
    ax.set_title("Cluster UMAP scatter")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
    return Path(path)


def save_ofi_decomp(ofi: pd.DataFrame, path: str | Path) -> Path:
    apply_factor_style()
    sub = ofi[~ofi["event_type"].eq("total")].copy()
    agg = sub.groupby(["cluster_id", "event_type"], sort=True)["ofi_s"].sum().reset_index()
    fig, ax = plt.subplots(figsize=(7, 3.4))
    sns.barplot(data=agg, x="cluster_id", y="ofi_s", hue="event_type", ax=ax)
    ax.axhline(0, color="#444444", lw=0.8)
    ax.set_title("Cluster OFI decomposition")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
    return Path(path)


def save_stability_metrics(stability: pd.DataFrame, path: str | Path) -> Path:
    apply_factor_style()
    fig, axes = plt.subplots(1, 2, figsize=(8.2, 3.4), sharex=True)
    sns.barplot(data=stability, x="split", y="entropy", hue="code", ax=axes[0])
    sns.barplot(data=stability, x="split", y="max_affiliation", hue="code", ax=axes[1])
    axes[0].set_title("Cluster stability entropy")
    axes[1].set_title("Max affiliation")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
    return Path(path)


def save_sample_order_replay_by_cluster(
    orders: pd.DataFrame,
    lifecycle: pd.DataFrame,
    path: str | Path,
    *,
    feature_cols: list[str],
    samples_per_cluster: int = 2,
) -> Path:
    apply_factor_style()
    if not len(orders):
        raise ValueError("orders is empty")
    sort_cols = ["cluster_id"]
    if "cluster_confidence" in orders.columns:
        sort_cols.append("cluster_confidence")
    candidates = orders.sort_values(sort_cols, ascending=[True] + [False] * (len(sort_cols) - 1), kind="mergesort")
    sample = candidates.groupby("cluster_id", sort=True).head(samples_per_cluster).copy()
    merge_cols = ["order_id"]
    life_cols = [c for c in ["order_id", "life_ms", "fill_ratio", "cancel_ratio"] if c in lifecycle.columns]
    if "order_id" in sample.columns and life_cols:
        sample = sample.merge(lifecycle[life_cols].drop_duplicates("order_id"), on=merge_cols, how="left")

    clusters = sorted(sample["cluster_id"].dropna().astype(int).unique())
    fig, axes = plt.subplots(len(clusters), 2, figsize=(10, max(3.2, 2.6 * len(clusters))))
    if len(clusters) == 1:
        axes = np.array([axes])
    for row_idx, cluster_id in enumerate(clusters):
        sub = sample[sample["cluster_id"].astype(int).eq(cluster_id)].copy()
        left = axes[row_idx, 0]
        feat = sub[feature_cols].mean(numeric_only=True)
        feat.plot(kind="bar", ax=left, color="#2f6f9f")
        left.set_title(f"Cluster {cluster_id} arrival features")
        left.tick_params(axis="x", rotation=45)

        right = axes[row_idx, 1]
        metrics = sub[[c for c in ["life_ms", "fill_ratio", "cancel_ratio"] if c in sub.columns]].mean(numeric_only=True)
        metrics.plot(kind="bar", ax=right, color="#d1495b")
        right.set_title(f"Cluster {cluster_id} later fate")
        right.tick_params(axis="x", rotation=45)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
    return Path(path)
