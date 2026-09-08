from __future__ import annotations

import numpy as np
import pandas as pd

from algobench.formal_structural_calibration import StructuralCalibrationParameters, build_f40_candidates


def replenishment_case(units: float = 1.) -> tuple[pd.DataFrame, pd.DataFrame]:
    episodes = pd.DataFrame({"episode_id": [1], "side": ["B"], "end_ts": pd.to_datetime(["2026-04-22 09:30:00"]), "end_seq": [2], "price_tick": [100 * units], "consumed_qty": [100.]})
    orders = pd.DataFrame({"order_id": [20], "ord_type": ["L"], "side": ["B"], "submit_ts": pd.to_datetime(["2026-04-22 09:30:04"]), "submit_seq": [5], "submit_price_tick": [102 * units], "submit_qty": [100.]})
    return episodes, orders


def test_f40_calibration_anchor_is_independent_of_the_estimated_search_cap() -> None:
    episodes, orders = replenishment_case()
    candidates, anchors = build_f40_candidates(episodes, orders, StructuralCalibrationParameters(f40_search_wall_seconds=1.))
    assert candidates.empty
    np.testing.assert_array_equal(anchors["wall"], [4.])
    np.testing.assert_array_equal(anchors["event"], [3.])


def test_f40_price_kernel_and_anchor_use_quote_ticks() -> None:
    params = StructuralCalibrationParameters(f40_search_wall_seconds=5.)
    ticks, tick_anchors = build_f40_candidates(*replenishment_case(), params)
    raw, raw_anchors = build_f40_candidates(*replenishment_case(100.), params, raw_units_per_tick=100.)
    np.testing.assert_array_equal(raw["W"], ticks["W"])
    np.testing.assert_array_equal(raw_anchors["price"], tick_anchors["price"])
