from hashlib import sha256

import numpy as np
import pandas as pd
import pytest

import _bootstrap
from r05_followup_inputs import SHANGHAI_ROOT, TransferredShanghai
from run_intraday_r05_followup_prices import bands, day_window, quote_steps, summarize, window_vwap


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


def test_main_window_reduces_both_legs_and_keeps_inventory_distinct():
    day = '2026-07-01'
    codes = pd.Index([str(i) for i in range(20)], name='code')
    frame = pd.DataFrame({'score': range(20)}, index=codes)
    for side, entry, exit_ in (('long', 11., 12.), ('short', 10., 13.)):
        frame[f'{side}_entry_price'], frame[f'{side}_exit_price'] = entry, exit_
        frame[f'{side}_entry_fraction'], frame[f'{side}_exit_fraction'] = 1., 1.
    quotes = pd.concat({
        'entry': pd.DataFrame({'mid_mean': 10.5}, index=codes),
        'morning': pd.DataFrame({'mid_mean': 12.5}, index=codes),
    }, names=['window'])
    controls = tuple(pd.DataFrame([range(1, 21)], index=[day], columns=codes) for _ in range(3))
    state = pd.Series({day: 1.})
    daily, labels = day_window(day, 'morning', 'morning', frame, quotes, (*controls, state, state),
                               pd.Series('industry', index=codes), pd.Series(dtype=float), None, {'19'})
    assert daily['legs']['long']['values']['short_gross'][1] == pytest.approx(-3000)
    assert daily['legs']['short']['values']['long_gross'][1] == pytest.approx(1e4 / 11)
    assert labels.loc[labels.old_inventory_positive, 'code'].tolist() == ['19']
    statistics = summarize([daily, dict(daily, date='2026-07-02')])
    full = next(row for row in statistics if row['phase'] == 'all')
    assert full['long']['values']['long_gross']['mean'] == pytest.approx(1e4 / 11)
    assert full['long']['values']['vwap']['n'] == 0


def test_import_requires_original_byte_identity(tmp_path):
    source = SHANGHAI_ROOT / 'r05-test' / 'manifest.json'
    data = b'{"frozen": true}'
    digest = sha256(data).hexdigest()
    directory = tmp_path / 'shanghai-sources'
    directory.mkdir()
    staged = directory / digest
    staged.write_bytes(data)
    transfer = TransferredShanghai(tmp_path)
    assert transfer.json(source, digest) == {'frozen': True}
    staged.write_bytes(b'{"frozen":false}')
    with pytest.raises(ValueError, match='object differs'):
        transfer.json(source, digest)
