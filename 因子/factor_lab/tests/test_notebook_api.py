from __future__ import annotations

import pandas as pd

from factor_lab.notebook_api import normalize_factor_output


def test_normalize_factor_output_fills_snapshot_metadata() -> None:
    snap = pd.DataFrame(
        {
            "code": ["000001"],
            "date": ["2024-01-02"],
            "dt": pd.to_datetime(["2024-01-02 09:30:00"]),
            "segment_id": [1],
            "mid_price": [10.0],
            "micro_price": [10.1],
        }
    )
    raw = pd.DataFrame(
        {
            "code": ["000001"],
            "dt": pd.to_datetime(["2024-01-02 09:30:00"]),
            "raw_factor": [123.0],
        }
    )
    out = normalize_factor_output(raw, snap=snap, factor_name="X01", delta_s=1, W_s=10)
    assert out["factor_name"].iloc[0] == "X01"
    assert out["segment_id"].iloc[0] == 1
    assert out["mid_price"].iloc[0] == 10.0
