from __future__ import annotations

import numpy as np

from clusterlob.cluster import assign_clusters, fit_reference_and_base


def test_base_init_reuses_reference_centroids() -> None:
    rng = np.random.default_rng(7)
    centers = np.array([[-3.0, 0.0], [0.0, 3.0], [3.0, 0.0]])
    x1 = np.vstack([c + rng.normal(scale=0.05, size=(20, 2)) for c in centers])
    x2 = x1 + rng.normal(scale=0.02, size=x1.shape)

    fits = fit_reference_and_base({"000001": x1, "000002": x2}, reference_stock="000001", random_state=11)
    assert fits["000001"].centroids.shape == (3, 2)
    assert fits["000002"].centroids.shape == (3, 2)
    labels1, _ = assign_clusters(centers, fits["000001"].centroids)
    labels2, _ = assign_clusters(centers, fits["000002"].centroids)
    assert labels1.tolist() == labels2.tolist()
