from __future__ import annotations

import numpy as np
import pandas as pd

from clusterlob.standardize import rolling_zscore


def _frame(values: list[float]) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "code": ["000001"] * len(values),
            "date": ["2024-01-02"] * len(values),
            "data_time": pd.date_range("2024-01-02 09:30:00", periods=len(values), freq="s"),
            "seq": range(len(values)),
            "channel_no": [1] * len(values),
            "V": values,
            "Tm": values,
            "T1": values,
            "Tprev": values,
            "SBS": values,
            "OBS": values,
        }
    )


def test_rolling_zscore_include_current_is_causal() -> None:
    out, stats = rolling_zscore(
        _frame([1.0, 2.0, 3.0, 100.0]),
        window=3,
        min_window=3,
        include_current=True,
        transform="none",
    )
    expected = (3.0 - 2.0) / np.std([1.0, 2.0, 3.0], ddof=0)
    assert out["insufficient_window"].tolist() == [True, True, False, False]
    assert np.isclose(out["z_V"].iloc[2], expected)
    assert stats.insufficient_rows == 2


def test_rolling_zscore_exclude_current_and_degenerate_std() -> None:
    out, stats = rolling_zscore(
        _frame([5.0, 5.0, 5.0, 7.0]),
        window=3,
        min_window=3,
        include_current=False,
        transform="none",
    )
    assert out["z_V"].iloc[3] == 0.0
    assert stats.degenerate_std["V"] == 1


def test_log1p_transform_reduces_heavy_tail_zscore_pressure() -> None:
    values = [float(2**i) for i in range(1, 31)]
    raw, _ = rolling_zscore(_frame(values), window=10, min_window=10, include_current=True, transform="none")
    logged, stats = rolling_zscore(_frame(values), window=10, min_window=10, include_current=True, transform="log1p")

    raw_share = raw["z_V"].abs().gt(2.0).mean()
    logged_share = logged["z_V"].abs().gt(2.0).mean()
    assert logged_share < raw_share
    assert stats.transform == "log1p"
