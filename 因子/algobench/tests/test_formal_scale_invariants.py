from types import SimpleNamespace
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from algobench.formal_aggregation import HorizonSpec, factor_observability
from algobench.formal_scale_invariants import fast_cancel_scale_invariant
from algobench.formal_evaluation_specs import load_formal_evaluation_specs


def example():
    anchors = pd.Series(pd.to_datetime(["2026-04-22 09:34:50", "2026-04-22 09:30:00"]))
    observed = {}
    scores = {}
    window = load_formal_evaluation_specs(Path(__file__).resolve().parents[1] /
        "configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml").factor_windows["open5m_v1"]
    for seconds in (1, 3):
        name = f"f04_fastcancel_{seconds}s_c"
        observed[name] = factor_observability(anchors,
            HorizonSpec("subhuman_latency_cancel", "submit_ts", float(seconds)), window_spec=window).to_numpy(bool)
        scores[name] = np.exp(-np.array([.5, 1.]) / seconds)
    context = SimpleNamespace(count_base_mask=np.ones(2, bool),
        buy_side_mask=np.ones(2, bool), sell_side_mask=np.zeros(2, bool), window_count=2.)
    return scores, observed, context


def test_individual_horizons_preserve_raw_inequality_and_explain_panel_difference():
    scores, observed, context = example()
    audit = fast_cancel_scale_invariant(scores, observed, context)
    row = audit["by_side"]["buy"]
    assert row["lower_only_observed_orders"] == 1
    assert row["lower_mean"] > row["upper_mean"]
    assert row["lower_mean"] <= row["upper_mean"] + row["lower_only_contribution"]


def test_scale_inequality_still_rejects_wrong_raw_scores():
    scores, observed, context = example()
    scores["f04_fastcancel_3s_c"][0] = 0
    with pytest.raises(ValueError, match="same order"):
        fast_cancel_scale_invariant(scores, observed, context)
