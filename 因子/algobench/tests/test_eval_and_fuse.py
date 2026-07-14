from __future__ import annotations

import pandas as pd

from algobench.evalx.scorecard import build_scorecard, score_columns
from algobench.fuse import pca_fuse


def test_scorecard_and_fuse_on_panel():
    panel = pd.DataFrame(
        {
            "code": ["000001", "000002", "300001", "000001"],
            "date": ["2024-01-02", "2024-01-02", "2024-01-02", "2024-01-03"],
            "ee__hft_ratio": [0.3, 0.2, 0.1, 0.4],
            "ccp__sruns_all": [12, 7, 3, 13],
            "ccp__sruns": [10, 5, 1, 11],
            "ccp__sruns_msg10": [8, 4, 0, 9],
            "ccp__sruns_wt": [30, 12, 2, 31],
            "gb__sum_p": [100, 80, 20, 110],
            "hjm__advsel_bps": [1.0, 2.0, 3.0, 1.5],
        }
    )
    universe = [
        {"code": "000001", "stratum": "high"},
        {"code": "000002", "stratum": "medium"},
        {"code": "300001", "stratum": "low"},
    ]
    assert "ee__hft_ratio" in score_columns(panel)
    scorecard = build_scorecard(panel, universe, lags_days=[1])
    fused, loadings = pca_fuse(panel)
    assert not scorecard.empty
    assert {"fuse__pc1", "fuse__pc2"}.issubset(fused.columns)
    assert not loadings.empty
