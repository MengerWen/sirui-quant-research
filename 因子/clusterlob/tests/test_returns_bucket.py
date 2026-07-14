from __future__ import annotations

import pandas as pd
import numpy as np

from clusterlob.returns import compute_returns


def test_returns_do_not_cross_lunch_break() -> None:
    mid = pd.DataFrame(
        {
            "code": ["000001"] * 4,
            "data_time": pd.to_datetime(
                [
                    "2024-01-02 09:30:01",
                    "2024-01-02 10:00:01",
                    "2024-01-02 13:00:01",
                    "2024-01-02 13:30:01",
                ]
            ),
            "mid_tick": [100.0, 101.0, 110.0, 111.0],
        }
    )
    out = compute_returns(mid, bucket_minutes=30)
    am = out[out["session"].eq("am")].sort_values("bucket_start")
    pm = out[out["session"].eq("pm")].sort_values("bucket_start")
    assert pd.isna(am["FRNB"].iloc[-1])
    assert pd.isna(pm["CONR"].iloc[0])


def test_returns_do_not_cross_days() -> None:
    mid = pd.DataFrame(
        {
            "code": ["000001", "000001"],
            "data_time": pd.to_datetime(["2024-01-02 14:30:01", "2024-01-03 09:30:01"]),
            "mid_tick": [100.0, 200.0],
        }
    )
    out = compute_returns(mid, bucket_minutes=30)
    assert out["CONR"].isna().all()
    assert out["FRNB"].isna().all()


def test_freb_uses_full_day_last_bucket_not_session_last_bucket() -> None:
    mid = pd.DataFrame(
        {
            "code": ["000001"] * 4,
            "data_time": pd.to_datetime(
                [
                    "2024-01-02 09:30:01",
                    "2024-01-02 10:00:01",
                    "2024-01-02 13:00:01",
                    "2024-01-02 14:30:01",
                ]
            ),
            "mid_tick": [100.0, 101.0, 110.0, 120.0],
        }
    )
    out = compute_returns(mid, bucket_minutes=30)
    first_am = out[out["bucket_start"].eq(pd.Timestamp("2024-01-02 09:30:00"))].iloc[0]
    assert np.isclose(first_am["FREB"], np.log(120.0 / 100.0))
