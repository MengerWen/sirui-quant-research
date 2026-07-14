from __future__ import annotations

import pandas as pd

from clusterlob.naming import name_clusters


def test_mechanical_cluster_without_profile_basis_remains_indistinguishable() -> None:
    corr = pd.DataFrame(
        [
            {"cluster_id": 0, "return_metric": "FREB", "corr": 0.20, "corr_with_total_ofi": 0.10, "n": 20},
            {"cluster_id": 1, "return_metric": "CONR", "corr": 0.30, "corr_with_total_ofi": 0.20, "n": 20},
            {"cluster_id": 2, "return_metric": "CONR", "corr": 0.80, "corr_with_total_ofi": 0.95, "n": 20},
        ]
    )

    names = name_clusters(corr, min_abs_corr=0.10)

    assert names[2]["name"] == "indistinguishable"
    assert names[2]["mechanical_flag"] is True
