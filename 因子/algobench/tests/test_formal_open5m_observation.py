from __future__ import annotations

import numpy as np
import pandas as pd

from algobench.formal_structural_calibration import complete_v32
from algobench.formal_open5m_observation import build_open5m_grid


def quote_path(seconds: np.ndarray, *, spread: float = 2.0, units: float = 1.0) -> pd.DataFrame:
    bid = (100.0 + seconds) * units
    return pd.DataFrame({
        "ts": pd.Timestamp("2026-04-22 09:30") + pd.to_timedelta(seconds, unit="s"),
        "event_pos": np.arange(len(seconds)),
        "best_bid_tick_pre": bid,
        "best_ask_tick_pre": bid + spread * units,
        "best_bid_qty_pre": np.full(len(seconds), 100.0),
        "best_ask_qty_pre": np.full(len(seconds), 100.0),
        "microprice_tick_pre": bid + spread * units / 2,
    })


def test_v32_normalizes_each_change_by_its_observed_spread() -> None:
    result = complete_v32(quote_path(np.arange(300)))
    np.testing.assert_allclose(result, np.full(268, 0.25))


def test_v32_does_not_fill_long_unobserved_intervals() -> None:
    assert complete_v32(quote_path(np.array([0, 40, 80]))).size == 0


def test_v32_is_invariant_to_raw_quote_price_units() -> None:
    ticks = complete_v32(quote_path(np.arange(300)))
    raw = complete_v32(quote_path(np.arange(300), units=100.0))
    assert len(raw) == len(ticks) == 268
    np.testing.assert_array_equal(raw, ticks)


def test_grid_keeps_zero_changes_and_observes_exactly_one_second_staleness() -> None:
    grid = build_open5m_grid(quote_path(np.array([0])))
    assert grid.observed[:3].tolist() == [True, True, False]
    assert grid.changes[0] == 0.0
    assert np.isnan(grid.changes[1])


def test_missing_quote_splits_path_without_using_future_or_preopen_state() -> None:
    frame = quote_path(np.arange(-1, 301))
    frame.loc[frame.event_pos == 11, "best_ask_tick_pre"] = np.nan
    grid = build_open5m_grid(frame)
    assert len(grid.microprice) == 300
    assert not grid.observed[10]
    assert not grid.change_observed[9] and not grid.change_observed[10]
    assert grid.microprice[0] == 101.0
    assert grid.microprice[-1] == 400.0
