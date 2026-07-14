from __future__ import annotations

import numpy as np
import pandas as pd

from factor_lab.factors.ofi import _with_ofi_increment


def test_ofi_increment_formula_and_sign() -> None:
    df = pd.DataFrame(
        {
            "code": ["000001"] * 4,
            "date": ["2024-01-02"] * 4,
            "dt": pd.to_datetime(
                [
                    "2024-01-02 09:30:00.000",
                    "2024-01-02 09:30:00.100",
                    "2024-01-02 09:30:00.200",
                    "2024-01-02 09:30:00.300",
                ]
            ),
            "b1": [10000, 10100, 10100, 10000],
            "b1_v": [100, 120, 150, 90],
            "a1": [10200, 10200, 10100, 10200],
            "a1_v": [80, 70, 60, 50],
            "mid_price": [1.01, 1.015, 1.01, 1.01],
            "micro_price": [1.01, 1.015, 1.01, 1.01],
        }
    )
    out = _with_ofi_increment(df)
    assert np.isnan(out["ofi_e"].iloc[0])
    assert out["ofi_e"].iloc[1] == 130
    assert out["ofi_e"].iloc[2] == -30
    assert out["ofi_e"].iloc[3] == -90


def test_ofi_resets_on_gap() -> None:
    df = pd.DataFrame(
        {
            "code": ["000001"] * 2,
            "date": ["2024-01-02"] * 2,
            "dt": pd.to_datetime(["2024-01-02 09:30:00", "2024-01-02 09:30:01"]),
            "b1": [10000, 10100],
            "b1_v": [100, 120],
            "a1": [10200, 10200],
            "a1_v": [80, 70],
            "mid_price": [1.01, 1.015],
            "micro_price": [1.01, 1.015],
        }
    )
    out = _with_ofi_increment(df)
    assert out["segment_id"].tolist() == [1, 2]
    assert np.isnan(out["ofi_e"].iloc[1])
