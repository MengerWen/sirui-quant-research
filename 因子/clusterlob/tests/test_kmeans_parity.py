from __future__ import annotations

import numpy as np
import pytest

from clusterlob.cluster import _fit_kmeans_numpy
from clusterlob.validate import adjusted_rand_index


def test_numpy_kmeans_fallback_matches_sklearn_on_gaussian_blobs() -> None:
    pytest.importorskip("sklearn.cluster")
    from sklearn.cluster import KMeans

    rng = np.random.default_rng(20260701)
    centers = np.array([[-5.0, 0.0], [0.0, 6.0], [5.0, 0.0]])
    x = np.vstack([center + rng.normal(0.0, 0.25, size=(80, 2)) for center in centers])

    fallback = _fit_kmeans_numpy(x, k=3, init="k-means++", n_init=10, random_state=20260701, max_iter=300, tol=1e-4)
    sklearn = KMeans(n_clusters=3, init="k-means++", n_init=10, random_state=20260701).fit(x)

    assert adjusted_rand_index(fallback.labels, sklearn.labels_) > 0.99
