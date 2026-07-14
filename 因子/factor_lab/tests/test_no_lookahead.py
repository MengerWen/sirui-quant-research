from __future__ import annotations

import numpy as np
import pandas as pd

from factor_lab.preprocess import preprocess_panel


def test_rolling_zscore_uses_past_only() -> None:
    panel = pd.DataFrame(
        {
            "code": ["000001"] * 4,
            "date": ["2024-01-02"] * 4,
            "dt": pd.to_datetime(
                [
                    "2024-01-02 09:30:00",
                    "2024-01-02 09:30:01",
                    "2024-01-02 09:30:02",
                    "2024-01-02 09:30:03",
                ]
            ),
            "raw_factor": [1.0, 2.0, 3.0, 100.0],
        }
    )
    out = preprocess_panel(panel, winsor=(0.0, 1.0), zscore_window_min=0.02).sort_values("dt")
    expected = (3.0 - 1.5) / np.std([1.0, 2.0], ddof=1)
    assert np.isclose(out["factor_z"].iloc[2], expected)
    assert np.isnan(out["factor_z"].iloc[0])
    assert np.isnan(out["factor_z"].iloc[1])
