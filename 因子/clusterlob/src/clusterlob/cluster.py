from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from importlib import metadata
import sys

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class ClusterFit:
    centroids: np.ndarray
    labels: np.ndarray
    inertia: float
    used_sklearn: bool

    @property
    def centroid_hash(self) -> str:
        return sha256(np.ascontiguousarray(self.centroids).tobytes()).hexdigest()[:16]


def cluster_share_table(labels: pd.Series | np.ndarray, *, k: int = 3) -> pd.DataFrame:
    s = pd.Series(labels).dropna().astype(int)
    counts = s.value_counts().reindex(range(k), fill_value=0).sort_index()
    total = int(counts.sum())
    out = counts.rename("n").reset_index().rename(columns={"index": "cluster_id"})
    out["share"] = out["n"] / total if total else 0.0
    return out


def check_cluster_health(labels: pd.Series | np.ndarray, *, k: int = 3, min_share: float = 0.01) -> pd.DataFrame:
    shares = cluster_share_table(labels, k=k)
    shares["status"] = np.where(shares["n"].eq(0), "empty", np.where(shares["share"].lt(min_share), "small", "ok"))
    return shares


def ensure_cluster_health(labels: pd.Series | np.ndarray, *, k: int = 3, min_share: float = 0.01) -> pd.DataFrame:
    health = check_cluster_health(labels, k=k, min_share=min_share)
    bad = health[~health["status"].eq("ok")]
    if len(bad):
        raise ValueError(f"degenerate clusters detected: {bad.to_dict(orient='records')}")
    return health


def fit_kmeans(
    x: np.ndarray,
    *,
    k: int = 3,
    init: str | np.ndarray = "k-means++",
    n_init: int = 10,
    random_state: int = 20260701,
    max_iter: int = 300,
    tol: float = 1e-4,
    require_sklearn: bool = False,
) -> ClusterFit:
    x = _as_2d_float(x)
    if x.shape[0] < k:
        raise ValueError(f"need at least {k} rows to fit k-means, got {x.shape[0]}")

    try:
        from sklearn.cluster import KMeans  # type: ignore
    except Exception as exc:
        msg = (
            "[clusterlob] WARNING: sklearn.cluster.KMeans is unavailable; "
            "using deterministic numpy k-means++ fallback. "
            "Use --require-sklearn for canonical Phase A runs."
        )
        if require_sklearn:
            raise RuntimeError(msg.replace("WARNING: ", "")) from exc
        print(msg, flush=True)
        return _fit_kmeans_numpy(x, k=k, init=init, n_init=n_init, random_state=random_state, max_iter=max_iter, tol=tol)

    km = KMeans(
        n_clusters=k,
        init=init,
        n_init=n_init,
        random_state=random_state,
        max_iter=max_iter,
    )
    labels = km.fit_predict(x)
    return ClusterFit(km.cluster_centers_.astype(float), labels.astype(int), float(km.inertia_), True)


def assign_clusters(x: np.ndarray, centroids: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    x = _as_2d_float(x)
    centroids = _as_2d_float(centroids)
    dist2 = ((x[:, None, :] - centroids[None, :, :]) ** 2).sum(axis=2)
    labels = dist2.argmin(axis=1).astype(int)
    confidence = _distance_confidence(dist2)
    return labels, confidence


def assign_dataframe(df: pd.DataFrame, centroids: np.ndarray, *, z_cols: list[str]) -> pd.DataFrame:
    out = df.copy()
    labels, confidence = assign_clusters(out[z_cols].to_numpy(dtype=float), centroids)
    out["cluster_id"] = labels
    out["cluster_confidence"] = confidence
    return out


def fit_reference_and_base(
    panels: dict[str, np.ndarray],
    *,
    reference_stock: str,
    k: int = 3,
    random_state: int = 20260701,
    n_init_reference: int = 10,
    require_sklearn: bool = False,
) -> dict[str, ClusterFit]:
    if reference_stock not in panels:
        raise KeyError(f"reference_stock {reference_stock} not present")
    ref = fit_kmeans(
        panels[reference_stock],
        k=k,
        init="k-means++",
        n_init=n_init_reference,
        random_state=random_state,
        require_sklearn=require_sklearn,
    )
    out = {reference_stock: ref}
    for code, x in panels.items():
        if code == reference_stock:
            continue
        out[code] = fit_kmeans(x, k=k, init=ref.centroids, n_init=1, random_state=random_state, require_sklearn=require_sklearn)
    return out


def env_versions() -> dict[str, str | None]:
    versions: dict[str, str | None] = {"python": sys.version.split()[0], "numpy": np.__version__, "pandas": pd.__version__}
    package_names = {"scipy": "scipy", "sklearn": "scikit-learn", "pyarrow": "pyarrow"}
    for key, package in package_names.items():
        try:
            versions[key] = metadata.version(package)
        except metadata.PackageNotFoundError:
            versions[key] = None
    return versions


def _fit_kmeans_numpy(
    x: np.ndarray,
    *,
    k: int,
    init: str | np.ndarray,
    n_init: int,
    random_state: int,
    max_iter: int,
    tol: float,
) -> ClusterFit:
    rng = np.random.default_rng(random_state)
    x = x.astype(np.float32, copy=False)
    best: ClusterFit | None = None
    runs = 1 if not isinstance(init, str) else int(n_init)
    for _ in range(runs):
        centroids = _initial_centroids(x, k=k, init=init, rng=rng)
        labels = np.zeros(x.shape[0], dtype=int)
        for _iter in range(max_iter):
            labels, closest = _nearest_labels_and_dist2(x, centroids)
            new_centroids = _centroids_from_labels(x, labels, k=k, fallback=centroids, closest_dist2=closest)
            shift = float(np.sqrt(((new_centroids - centroids) ** 2).sum()))
            scale = float(np.sqrt((centroids**2).sum())) + 1e-12
            for j in range(k):
                if not np.any(labels == j):
                    new_centroids[j] = x[int(np.argmax(closest))]
            if shift <= tol * scale:
                centroids = new_centroids
                break
            centroids = new_centroids
        labels, closest = _nearest_labels_and_dist2(x, centroids)
        inertia = float(closest.sum())
        fit = ClusterFit(centroids=centroids, labels=labels, inertia=inertia, used_sklearn=False)
        if best is None or fit.inertia < best.inertia:
            best = fit
    assert best is not None
    return best


def _nearest_labels_and_dist2(x: np.ndarray, centroids: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    dist2 = ((x[:, None, :] - centroids[None, :, :]) ** 2).sum(axis=2)
    labels = dist2.argmin(axis=1).astype(np.int32)
    closest = dist2[np.arange(x.shape[0]), labels]
    return labels, closest


def _centroids_from_labels(
    x: np.ndarray,
    labels: np.ndarray,
    *,
    k: int,
    fallback: np.ndarray,
    closest_dist2: np.ndarray,
) -> np.ndarray:
    counts = np.bincount(labels, minlength=k).astype(np.float32)
    sums = np.vstack([np.bincount(labels, weights=x[:, col], minlength=k) for col in range(x.shape[1])]).T
    centroids = fallback.copy()
    nonempty = counts > 0
    centroids[nonempty] = (sums[nonempty] / counts[nonempty, None]).astype(centroids.dtype, copy=False)
    if not np.all(nonempty):
        farthest = int(np.argmax(closest_dist2))
        centroids[~nonempty] = x[farthest]
    return centroids


def _initial_centroids(x: np.ndarray, *, k: int, init: str | np.ndarray, rng: np.random.Generator) -> np.ndarray:
    if not isinstance(init, str):
        centroids = _as_2d_float(init)
        if centroids.shape != (k, x.shape[1]):
            raise ValueError(f"init centroids must have shape {(k, x.shape[1])}, got {centroids.shape}")
        return centroids.copy()
    if init != "k-means++":
        raise ValueError("numpy fallback supports only k-means++ or explicit centroids")

    centroids = np.empty((k, x.shape[1]), dtype=float)
    centroids[0] = x[rng.integers(0, x.shape[0])]
    closest = ((x - centroids[0]) ** 2).sum(axis=1)
    for j in range(1, k):
        total = closest.sum()
        if total <= 0:
            centroids[j] = x[rng.integers(0, x.shape[0])]
        else:
            centroids[j] = x[rng.choice(x.shape[0], p=closest / total)]
        closest = np.minimum(closest, ((x - centroids[j]) ** 2).sum(axis=1))
    return centroids


def _distance_confidence(dist2: np.ndarray) -> np.ndarray:
    if dist2.shape[1] == 1:
        return np.ones(dist2.shape[0])
    sorted_d = np.sort(dist2, axis=1)
    best = sorted_d[:, 0]
    second = sorted_d[:, 1]
    denom = np.maximum(second, 1e-12)
    return np.clip((second - best) / denom, 0.0, 1.0)


def _as_2d_float(x: np.ndarray) -> np.ndarray:
    arr = np.asarray(x, dtype=float)
    if arr.ndim != 2:
        raise ValueError(f"expected 2D array, got {arr.ndim}D")
    if not np.isfinite(arr).all():
        raise ValueError("k-means input contains non-finite values")
    return arr
