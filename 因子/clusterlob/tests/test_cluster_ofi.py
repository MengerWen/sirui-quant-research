from __future__ import annotations

import pandas as pd

from clusterlob.cluster_ofi import compute_cluster_ofi


def test_cluster_ofi_decomposition_conserves_total() -> None:
    events = pd.DataFrame(
        {
            "code": ["000001"] * 6,
            "data_time": pd.to_datetime(["2024-01-02 09:30:01"] * 6),
            "cluster_id": [0] * 6,
            "event_type": ["add", "add", "cancel", "cancel", "trade", "trade"],
            "side": ["B", "S", "B", "S", "B", "S"],
            "qty": [100, 30, 10, 5, 20, 7],
            "at_best": [True] * 6,
        }
    )
    out = compute_cluster_ofi(events, bucket_minutes=30)
    total = out[out["event_type"].eq("total")].iloc[0]
    assert total["ofi_s"] == 78
    assert total["ofi_c"] == 0
