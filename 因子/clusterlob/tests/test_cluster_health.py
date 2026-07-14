from __future__ import annotations

import pytest

from clusterlob.cluster import check_cluster_health, ensure_cluster_health


def test_cluster_health_flags_empty_and_small_clusters() -> None:
    health = check_cluster_health([0] * 98 + [1] * 2, k=3, min_share=0.05)
    assert health["status"].tolist() == ["ok", "small", "empty"]


def test_ensure_cluster_health_raises_on_degenerate_cluster() -> None:
    with pytest.raises(ValueError, match="degenerate clusters"):
        ensure_cluster_health([0] * 99 + [1], k=3, min_share=0.01)
