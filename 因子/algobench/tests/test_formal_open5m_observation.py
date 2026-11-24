from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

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


@pytest.mark.parametrize('case',['sorted','reversed','duplicate','missing','tie','nullable'])
def test_causal_rows_preserve_lexical_order_duplicates_dtypes_and_source(case):
    from algobench.formal_open5m_observation import causal_quote_rows, first_event_rows
    frame=quote_path(np.array([0,1,1,2]))
    frame['seq']=np.array([2**54+1,2**54+2,2**54+3,2**54+4],dtype=np.int64)
    frame.index=[9,8,7,6]
    if case=='reversed':frame=frame.iloc[::-1]
    if case=='duplicate':frame=pd.concat([frame,frame.iloc[[1]]])
    if case=='missing':frame.loc[8,'ts']=pd.NaT
    if case=='tie':frame.loc[7,'event_pos']=frame.loc[8,'event_pos']
    if case=='nullable':frame['event_pos']=pd.array(frame.event_pos,dtype='Int64')
    original=frame.copy(deep=True)
    expected=frame.sort_values(['ts','event_pos','seq'],kind='stable').drop_duplicates('event_pos',keep='first').reset_index(drop=True)
    actual=causal_quote_rows(frame)
    pd.testing.assert_frame_equal(actual,expected,check_exact=True)
    by_position=frame.sort_values(['event_pos','seq'],kind='stable').drop_duplicates('event_pos',keep='first').reset_index(drop=True)
    pd.testing.assert_frame_equal(first_event_rows(frame, ('event_pos', 'seq')), by_position, check_exact=True)
    actual.iloc[0,actual.columns.get_loc('best_bid_tick_pre')]=999.
    pd.testing.assert_frame_equal(frame,original,check_exact=True)


def test_structural_quote_projections_preserve_v32_and_recovery_arrays():
    pytest.importorskip('numba')
    from algobench.formal_open5m_observation import complete_rolling_energy
    from algobench.formal_structural_calibration import p03_depletions,positive_values
    from algobench.formal_recovery import build_recovery_primitives
    from test_formal_recovery import recovery_case
    quotes=quote_path(np.arange(300))
    quotes['unrelated']=np.arange(300)*17
    expected=positive_values(complete_rolling_energy(build_open5m_grid(quotes).changes))
    assert complete_v32(quotes).tobytes()==expected.tobytes()
    frame,shocks=recovery_case()
    frame['unrelated']=np.arange(len(frame))*17
    raw=build_recovery_primitives(frame,shocks)
    expected=positive_values(raw.depletion[raw.observed])
    assert p03_depletions(frame,market_impacts=shocks).tobytes()==expected.tobytes()
