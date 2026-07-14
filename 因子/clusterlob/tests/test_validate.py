from __future__ import annotations

import numpy as np
import pandas as pd

from clusterlob.validate import adjusted_rand_index, generate_synthetic_child_orders, stability_metrics_by_group, synthetic_recovery_summary


def test_adjusted_rand_index_identity_and_permutation() -> None:
    a = pd.Series([0, 0, 1, 1, 2, 2])
    b = pd.Series([2, 2, 0, 0, 1, 1])
    assert np.isclose(adjusted_rand_index(a, b), 1.0)


def test_synthetic_recovery_summary_reports_majority_cluster() -> None:
    assignments = pd.DataFrame(
        {
            "synthetic_agent": ["twap"] * 5,
            "cluster_id": [1, 1, 1, 2, 2],
        }
    )
    out = synthetic_recovery_summary(assignments)
    assert out["best_cluster_id"].iloc[0] == 1
    assert np.isclose(out["recovery_rate"].iloc[0], 0.6)


def test_synthetic_recovery_summary_reports_lift_against_base_rate() -> None:
    assignments = pd.DataFrame(
        {
            "synthetic_agent": ["twap"] * 5,
            "cluster_id": [1, 1, 1, 2, 2],
        }
    )
    base = pd.DataFrame({"cluster_id": [1, 2, 2, 2]})
    out = synthetic_recovery_summary(assignments, base_assignments=base)
    assert np.isclose(out["base_rate"].iloc[0], 0.25)
    assert np.isclose(out["lift"].iloc[0], 2.4)
    assert out["lift_interpretation"].iloc[0] == "enriched"


def test_generate_synthetic_child_orders_has_fixed_cadence() -> None:
    out = generate_synthetic_child_orders(start="2024-01-02 09:30:00", n=3, interval_ms=1000)
    diffs = out["data_time"].diff().dropna().dt.total_seconds().tolist()
    assert diffs == [1.0, 1.0]


def test_stability_metrics_by_group() -> None:
    assignments = pd.DataFrame(
        {
            "split": ["train"] * 4 + ["test"] * 4,
            "code": ["000001"] * 8,
            "date": ["2024-01-02"] * 4 + ["2024-01-03"] * 4,
            "cluster_id": [0, 0, 1, 1, 0, 1, 1, 1],
        }
    )
    out = stability_metrics_by_group(assignments)
    assert len(out) == 2
    assert set(out["split"]) == {"train", "test"}
    assert out["max_affiliation"].max() == 0.75
