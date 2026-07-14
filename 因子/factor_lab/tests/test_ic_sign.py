from __future__ import annotations

import pandas as pd

from factor_lab.evaluate import evaluate_panel


def test_perfect_predictor_has_positive_pooled_ic() -> None:
    panel = pd.DataFrame(
        {
            "date": ["2024-01-02"] * 6,
            "dt": pd.to_datetime(["2024-01-02 09:30:00"] * 3 + ["2024-01-02 09:30:01"] * 3),
            "code": ["000001", "000002", "000003"] * 2,
            "factor_name": ["OFI_L1"] * 6,
            "delta_s": [1] * 6,
            "W_s": [10] * 6,
            "factor_z": [1.0, 2.0, 3.0, 1.0, 2.0, 3.0],
            "factor_rank": [1 / 3, 2 / 3, 1.0, 1 / 3, 2 / 3, 1.0],
            "ret_mid_10": [0.01, 0.02, 0.03, 0.01, 0.02, 0.03],
            "ret_micro_10": [0.01, 0.02, 0.03, 0.01, 0.02, 0.03],
        }
    )
    artifacts = evaluate_panel(
        panel,
        horizons_s=[10],
        labels=["mid"],
        min_xs_names=2,
        n_groups=[10],
        round_trip_cost_bps=20,
        delta_s=1,
    )
    pooled = artifacts.metrics[artifacts.metrics["ic_mode"].eq("pooled")].iloc[0]
    xs = artifacts.metrics[artifacts.metrics["ic_mode"].eq("cross_section")].iloc[0]
    assert pooled["IC"] > 0.999
    assert xs["IC"] > 0.999
