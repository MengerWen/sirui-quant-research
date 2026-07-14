from __future__ import annotations

import numpy as np
import pandas as pd

from factor_lab.labels import attach_labels


def test_labels_do_not_cross_non_contiguous_segment() -> None:
    snap = pd.DataFrame(
        {
            "code": ["000001", "000001"],
            "date": ["2024-01-02", "2024-01-02"],
            "dt": pd.to_datetime(["2024-01-02 09:30:00", "2024-01-02 09:30:02"]),
            "mid_price": [10.0, 10.1],
            "micro_price": [10.0, 10.1],
        }
    )
    panel = pd.DataFrame(
        {
            "code": ["000001"],
            "date": ["2024-01-02"],
            "dt": pd.to_datetime(["2024-01-02 09:30:00"]),
            "segment_id": [1],
            "raw_factor": [1.0],
        }
    )
    out = attach_labels(panel, snap, horizons_s=[2], delta_s=1, label_base_shift=False)
    assert np.isnan(out["ret_mid_2"].iloc[0])
    assert np.isnan(out["ret_micro_2"].iloc[0])


def test_mid_and_micro_labels_are_log_returns() -> None:
    snap = pd.DataFrame(
        {
            "code": ["000001", "000001"],
            "date": ["2024-01-02", "2024-01-02"],
            "dt": pd.to_datetime(["2024-01-02 09:30:00.000", "2024-01-02 09:30:00.100"]),
            "segment_id": [1, 1],
            "mid_price": [10.0, 10.1],
            "micro_price": [9.9, 10.0],
        }
    )
    panel = snap.iloc[[0]][["code", "date", "dt", "segment_id", "mid_price", "micro_price"]].copy()
    out = attach_labels(panel, snap, horizons_s=[0], delta_s=1, label_base_shift=False)
    assert out["ret_mid_0"].iloc[0] == 0
    assert out["ret_micro_0"].iloc[0] == 0
