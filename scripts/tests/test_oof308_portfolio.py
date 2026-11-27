import csv
import os
from pathlib import Path
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest
from scipy.stats import spearmanr

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run_oof308_portfolio as c3


def test_weights_ignore_validation_late_carry_and_both_diagnostic_segments(native, tmp_path):
    dates = [20240701, 20240702, 20240703, 20240704, 20240705, 20240801, 20240802,
             20240902, 20250930, 20251009, 20260701]
    net = pd.DataFrame({0: 0., 2: .002, -5: -.001}, index=dates)
    base = net * 0.
    ready = pd.Series(dates, index=dates)
    ready.loc[20240705] = 20240802
    ready.loc[20250930] = 20251009

    input_path, output_path = tmp_path / 'cal.bin', tmp_path / 'cal.csv'

    def fit(net, base, ready, dates, minimum):
        part = pd.concat({'net': net.stack(), 'base': base.stack()}, axis=1).reset_index(names=['date', 'setting'])
        part['mature'] = part['date'].map(ready)
        c3.calibration_wire(input_path, dates, [part], minimum)
        result = native(input_path, output_path, mode='calibrate')
        assert result.returncode == 0, result.stderr
        return pd.read_csv(output_path)

    before = fit(net, base, ready, dates, 3).set_index('month').loc[202408]
    assert (before.setting, before.samples) == (2, 4)
    net.loc[20240705, -5] = 100.
    net.loc[20240801:, -5] = 100.
    next_plan = fit(net, base, ready, dates, 3)
    pd.testing.assert_series_equal(next_plan.set_index('month').loc[202408], before)

    long_dates = pd.date_range('2024-07-01', periods=120)
    days = [c3.day_number(d.date()) for d in long_dates] + [20250930, 20251009, 20260701]
    net = pd.DataFrame({0: 0., 2: .002, -5: -.001}, index=days)
    ready = pd.Series(days, index=days)
    base = net * 0.
    ready.loc[20250930] = 20251009
    original, audit = c3.apply_calibration(fit(net, base, ready, days, 30), np.array(days))
    net.loc[20250930:, -5] = 100.
    shifted, second = c3.apply_calibration(fit(net, base, ready, days, 30), np.array(days))
    pd.testing.assert_series_equal(original, shifted)
    assert audit == second
    assert second['frozen_setting'] == 2
    assert original.loc[20240701] == 0
    assert original.loc[20240801] == 2


@pytest.mark.parametrize('value', ['2026-11-01', 20261102, '2026-10-31', '2024-06-28', 20260931])
def test_calendar_fails_closed(value):
    with pytest.raises(ValueError):
        c3.day_number(value)


def test_stagger_places_cost_and_marks_on_actual_days():
    cohorts = pd.DataFrame(dict(setting=[1, 1, 0, 1, 0, 0, 0],
                                mature=[4., 4., np.nan, 7., np.nan, np.nan, np.nan],
                                leg0=[-.00009, -.00009, np.nan, -.00009, np.nan, np.nan, np.nan],
                                leg1=[.03, .02, np.nan, np.nan, np.nan, np.nan, np.nan],
                                leg2=[.01, -.01, np.nan, .01, np.nan, np.nan, np.nan],
                                leg3=[.02, .03, np.nan, .01, np.nan, np.nan, np.nan]))
    pnl = c3.stagger(cohorts, np.array([0, 0, 0, 0, 0, 0, 0]), 3)
    expected = [-.00009, .03-.00009, .03, .02-.01-.00009, np.nan, .01, .01]
    np.testing.assert_allclose(pnl, np.array(expected)/3, equal_nan=True)


def test_signed_fills_charge_notional_and_bar_late_exit():
    raw = pd.DataFrame(
        [('2026-10-30', 'close', '600001', 1., .5, 10., 1., 12.),
         ('2026-10-30', 'close', '600002', 2., .5, 10., .4, 12.),
         ('2026-10-30', 'close', '600003', 3., .5, 10., .4, 12.)],
        columns=c3.FILL_COLUMNS)
    stamp = pd.Timestamp('2026-10-30 15:00', tz='Asia/Shanghai').value
    late = pd.Timestamp('2026-11-02 09:32', tz='Asia/Shanghai').value
    carry = pd.DataFrame(
        [('2026-10-30', 'close', '600002', 'long', .5, 10., 1., '', 0, 0., [stamp]*2, [.4, .6], [12., 11.]),
         ('2026-10-30', 'close', '600003', 'long', .5, 10., 1., '', 0, 0., [stamp, late], [.4, .6], [12., 11.])],
        columns=[*c3.KEYS, 'side', 'entry_fraction', 'entry_price', 'realized_fraction', 'terminal',
                 'terminal_stamp', 'terminal_price', 'exit_stamp', 'exit_fraction', 'exit_price'])
    result, censored = c3.signed_fills(raw, carry)
    assert censored == 1
    assert result.net.iloc[0] == pytest.approx(.1 - .5*c3.BUY_FEE - .6*c3.SELL_FEE)
    assert result.net.iloc[1] == pytest.approx(.07 - .5*c3.BUY_FEE - .57*c3.SELL_FEE)
    assert pd.isna(result.net.iloc[2])


@pytest.fixture(scope='module')
def native():
    binary = os.environ.get('C3_NATIVE_ENGINE')
    assert binary, 'C3_NATIVE_ENGINE must point at the C++ evaluator'
    distro = os.environ.get('C3_NATIVE_WSL')

    def convert(path):
        if distro:
            return subprocess.check_output(['wsl', '-d', distro, '--', 'wslpath', '-a', str(path).replace(
                '\\', '/')], text=True).strip()
        return str(path)

    def run(input_path, output_path, *, spec=None, mode='dedup'):
        prefix = ['wsl', '-d', distro, '--'] if distro else []
        mode = 'grid' if spec else mode
        extra = [convert(spec)] if spec else []
        return subprocess.run([*prefix, convert(binary), mode, convert(input_path), convert(output_path), '2', *extra],
                              capture_output=True, text=True, check=False)
    return run


def dedup_fixture(path, *, count=340, final=20250930):
    prefix = ['code', *(f'pad_{i}' for i in range(23))]
    columns = [*prefix, 'cand:x', *(f'old:peer_{j}' for j in range(count))]
    days = [c3.day_number(d.date()) for d in pd.date_range('2024-07-01', periods=307)] + [final]
    frame = pd.DataFrame({'code': [600002, 600003, 600018, 600031, 600036],
                          'cand:x': [1., 1., 3., np.nan, 8.],
                          'old:peer_0': [3., np.nan, 4., 1., 8.],
                          'old:peer_1': [-1., -1., -3., np.nan, -8.]})
    with path.open('wb') as stream:
        c3.panel_header(stream, 308, columns, 24)
        for d in days[:-1]:
            c3.panel_day(stream, d, frame, columns)
        if final <= c3.END:
            c3.panel_day(stream, final, frame, columns)
        else:
            import struct
            stream.write(struct.pack('<I', final))
    return frame


def test_native_exact_340_pairwise_and_spearman_with_ties(native, tmp_path):
    panel, metrics = tmp_path / 'panel.bin', tmp_path / 'metrics.csv'
    fixture = dedup_fixture(panel)
    execution = native(panel, metrics)
    assert execution.returncode == 0, execution.stderr
    rows = list(csv.DictReader(metrics.open()))
    assert len(rows) == 340
    assert int(rows[0]['pairs']) == 308*3
    common = fixture[['cand:x','old:peer_0']].dropna()
    assert float(rows[0]['pearson']) == pytest.approx(common.corr().iloc[0, 1])
    assert float(rows[0]['spearman']) == pytest.approx(spearmanr(*common.to_numpy().T).statistic)
    result = c3.dedup_summary(metrics)['x']
    assert result['maxima']['pearson']['peer'] == 'peer_1'
    assert result['maxima']['pearson']['value'] == pytest.approx(-1)
    assert result['state'] == 'duplicate'


@pytest.mark.parametrize(('count', 'final', 'message'), [
    (339, 20250930, 'exact 308-session x 340-column'),
    (340, 20261102, 'date outside signed span'),
])
def test_native_rejects_missing_legacy_or_november(native, tmp_path, count, final, message):
    panel, metrics = tmp_path / 'panel.bin', tmp_path / 'metrics.csv'
    dedup_fixture(panel, count=count, final=final)
    execution = native(panel, metrics)
    assert execution.returncode != 0
    assert message in execution.stderr
    assert not metrics.exists() or metrics.stat().st_size == 0


def test_native_grid_through_frozen_portfolio_summary(native, tmp_path):
    panel, spec, output = [tmp_path / file for file in ('panel.bin', 'spec.txt', 'trials.csv')]
    segments = [('2024-07-01', '2025-09-30', 308), ('2025-10-09', '2026-06-30', 176),
                ('2026-07-01', '2026-10-30', 82)]
    dates = np.array([c3.day_number(d.date()) for start, end, n in segments
                      for d in list(pd.bdate_range(start, end)[:n-1]) + [pd.Timestamp(end)]])
    fields = ['code', 'industry', 'i25', 'f54', 'f70', 'f72', 'b0_morning', 'b0_close',
              'open', 'high', 'low', 'close', 'prev_close', 'volume', 'mid_morning', 'mid_close',
              'ask_entry', 'mid_entry', 'bid_morning', 'bid_close', 'entry_fraction', 'morning_fraction',
              'close_fraction', 'morning_quote_mark', 'cand:x']
    raw = np.arange(80)
    values = dict(code=600000+raw, close=100.+raw, prev_close=100.+raw*.99,
                  volume=1000., cand__x=raw)
    frame = pd.DataFrame(values).rename(columns={'cand__x': 'cand:x'})
    for horizon in ('morning', 'close'):
        frame[f'b0_{horizon}'] = 79-raw
        frame[f'turn_{horizon}'] = 1.9
        frame[f'fail_{horizon}'] = raw < 2
        fields.extend(f'{k}_{horizon}' for k in ('net', 'turn', 'fail', 'mature'))
    with panel.open('wb') as stream:
        c3.panel_header(stream, len(dates), fields, 24)
        for i, d in enumerate(dates):
            for horizon in ('morning', 'close'):
                frame[f'mature_{horizon}'] = d
                frame[f'net_{horizon}'] = -.002 + raw/80*.004 + (i%7-3)*.0002
            c3.panel_day(stream, d, frame, fields)
    spec.write_text('x ABC cand:x\n', encoding='ascii')
    result = native(panel, output, spec=spec)
    assert result.returncode == 0, result.stderr
    def calibrate(source, target):
        run = native(source, target, mode='calibrate')
        assert run.returncode == 0, run.stderr
    summary = list(c3.summarize_grid(output, 'sh', dates, calibrate))
    assert {r['role'] for r in summary} == {'A', 'B', 'C'}
    exit_gate, = [r for r in summary if r['role'] == 'C' and r['budget_bps'] == 500]
    assert exit_gate['calibration']['frozen_setting'] == 0  # floor(.2 * 4) deletes no slot
    overnight, = [r for r in summary if r['horizon'] == 't1']
    assert overnight['calibration']['frozen_setting'] == 1
    assert overnight['segments']['seen']['sleeve_bp'] > 0
