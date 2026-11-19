import numpy as np
import pandas as pd
import pytest

import _bootstrap
from run_intraday_r05_followup_prices import bands, quote_steps, window_vwap


def test_bands_keep_boundary_ties_and_flag_cross_tail_overlap():
    scores = pd.DataFrame({'score': [100., 100., *range(97, 0, -1), -1.]})
    result = bands(scores)
    assert result.tolist()[:2] == [0, 0]
    assert sum(result == 1) == 1
    assert result.tolist()[-1] == 10
    assert bands(pd.DataFrame({'score': [1.] * 20 + [np.nan]})).tolist() == [-2] * 20 + [-1]


def test_short_bridge_uses_actual_sale_denominator_and_buy_fee_on_cover():
    panel = pd.DataFrame(dict(mid=[-.02], short_entry_price=[99.], short_exit_price=[97.],
                              short_entry_fraction=[1.], short_exit_fraction=[.5], quoted=[False]))
    result, steps = quote_steps(panel, pd.Series([98.]), 'short')
    assert result.short_gross.iloc[0] == pytest.approx(2. / 99)
    assert result.short_net.iloc[0] == pytest.approx(2. / 99 - 5.9e-4 - .9e-4 * 97. / 99)
    assert steps.side_mid.iloc[0] == .02
    assert steps.side_entry.iloc[0] == pytest.approx(1. / 99)
    assert pd.isna(steps.four_mid.iloc[0])


def test_vwap_rejects_incomplete_and_duration_mismatched_minutes():
    rows = pd.DataFrame(dict(window_volume=[2., 2., 0.], window_turnover=[10., 10., 0.],
                             window_seconds=[60., 60., 60.], minute_rows=[1, 2, 1]))
    assert window_vwap(rows, 'entry').iloc[0] == 5.
    assert window_vwap(rows, 'entry').iloc[1:].isna().all()
    assert window_vwap(rows, 'close').isna().all()
