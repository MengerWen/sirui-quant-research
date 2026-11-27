"""Exercise the native E-clock entry and its no-lookahead contract on Windows."""
from datetime import date, timedelta
import json
from pathlib import Path
import struct
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest


ROOT = Path(__file__).resolve().parents[2]
LONG_PEER_NAME = 'fixture_peer_' + 'p' * 145
sys.path.insert(0, str(ROOT / 'scripts'))
from stage1_eclock_pack import BASE_FIELDS, LOAD_FIELDS, quote_prices
from stage1_eclock_sources import safe_date


@pytest.fixture(scope='module')
def native(tmp_path_factory):
    directory = tmp_path_factory.mktemp('stage1-eclock')
    prefix = ['wsl', '-d', 'SiruiGuardA3Local', '--exec'] if sys.platform == 'win32' else []

    def path(value):
        if not prefix:
            return str(value)
        return subprocess.check_output([*prefix, 'wslpath', '-a', value.as_posix()], encoding='utf-8').strip()

    binary = path(directory / 'stage1')
    sources = [path(ROOT / 'scripts/native/stage1_eclock.cpp'),
               path(ROOT / '因子/algobench/native/intraday_ml/evaluation.cpp')]
    command = [*prefix, 'c++', '-std=c++20', '-O2', '-pthread', '-Wall', '-Wextra', '-Werror', *sources, '-o', binary]
    subprocess.run(command, check=True, capture_output=True, timeout=120)

    def run(source, day):
        return subprocess.run([*prefix, '/usr/bin/env', '-i', 'PATH=/nonexistent', binary, path(source), 'sz', day],
                              capture_output=True, text=True, timeout=30)
    return run


def fixture(target, *, perturb_after=None, change_same_day=None, gap_at=None, future_date=False, ordinal=False):
    days = [(date(2024, 7, 1) + timedelta(days=i)).strftime('%Y%m%d') for i in range(29)]
    if future_date:
        days[-1] = '20261102'
    columns = [*BASE_FIELDS, *LOAD_FIELDS]
    with target.open('wb') as output:
        output.write(b'S1EC0001')
        output.write(struct.pack('<III', len(days), len(columns) + int(ordinal), len(columns)))
        for name in [*columns, *([f'ord__{LONG_PEER_NAME}'] if ordinal else [])]:
            output.write(struct.pack('<I', len(name)) + name.encode())
        for step, day in enumerate(days):
            rows = []
            for i in range(24):
                if gap_at == step and i == 0:
                    continue
                move = (i - 11) * .015 + .003 * ((step + i) % 7)
                props = dict(code=1+i, industry=1+i//12, i25=move*.8, f54=move,
                             f70=move*.7, f72=move*1.1, b0_morning=move*i, b0_close=move+i/40,
                             open=10.1, high=10.7, low=9.5, close=10.2+move, prev_close=10.,
                             volume=10000+step*40+i, mid_morning=move/20, mid_close=move/10,
                             ask_entry=10.15, mid_entry=10.14, bid_morning=10.22, bid_close=10.35,
                             entry_fraction=1., morning_fraction=1., close_fraction=1., morning_quote_mark=10.22)
                if change_same_day == step:
                    props.update(close=99., high=120., low=5., volume=900000., mid_close=4.)
                if perturb_after is not None and step > perturb_after:
                    props.update(f54=9., i25=-5., close=50., volume=90000000.)
                for k, name in enumerate(LOAD_FIELDS):
                    cut, metric = divmod(k, 4)
                    props[name] = 100 + (cut+1)*(20+i+metric) + cut*cut*(metric+1)
                rows.append([props[name] for name in columns])
            output.write(struct.pack('<II', int(day), len(rows)))
            output.write(np.array(rows, dtype='<f8').tobytes())
            if ordinal:
                output.write(np.array([65535 if i % 7 == 0 else i for i in range(len(rows))], dtype='<u2').tobytes())
    return days


def result(native, file, date):
    process = native(file, date)
    assert process.returncode == 0, process.stderr
    return json.loads(process.stdout)


def test_future_perturbations_and_same_day_close_are_not_features(native, tmp_path):
    original, newer, same_day = [tmp_path / name for name in ('original', 'newer', 'same-day')]
    days = fixture(original)
    fixture(newer, perturb_after=23)
    fixture(same_day, change_same_day=23)
    normal = result(native, original, days[23])
    future = result(native, newer, days[23])
    same = result(native, same_day, days[23])
    assert all(all(v is not None for v in row) for row in normal['rows'])
    assert [r[:-4] for r in normal['rows']] == [r[:-4] for r in future['rows']] == [r[:-4] for r in same['rows']]
    assert [r[-2:] for r in normal['rows']] != [r[-2:] for r in future['rows']]
    assert [r[-3:] for r in normal['rows']] != [r[-3:] for r in same['rows']]


def test_relay_requires_canonical_lags_and_last_outcomes_are_censored(native, tmp_path):
    source = tmp_path / 'missing'
    days = fixture(source, gap_at=22)
    observed = result(native, source, days[23])
    position = observed['names'].index('relay_lag') + 1
    assert observed['rows'][0][position] is None
    assert observed['rows'][1][position] is not None
    last = result(native, source, days[-1])
    assert all(row[-2:] == [None, None] for row in last['rows'])
    recent = result(native, source, days[-2])
    assert all(row[-2] is not None and row[-1] is None for row in recent['rows'])


def test_november_data_rejected(native, tmp_path):
    source = tmp_path / 'invalid'
    days = fixture(source, future_date=True)
    assert 'date outside signed span' in native(source, days[23]).stderr
    with pytest.raises(ValueError, match='outside authorized'):
        safe_date('2026-11-02')


def test_fixture_screen_pairs_scores_costs_and_null_outcome_dates(native, tmp_path):
    source = tmp_path / 'metrics'
    fixture(source, ordinal=True)
    document = result(native, source, '--fixture-screen')
    assert document['legacy_names'] == [LONG_PEER_NAME]
    outcome = document['groups']['szse']['full']['candidates']
    assert outcome['relay_lag']['overlap'][LONG_PEER_NAME] == [26, 1.0]
    relay = outcome['relay_lag']['quality']
    audit = relay['close']['heads'][2]
    assert relay['close']['rank'][0] == 26
    assert audit['delta'][0] == 26
    assert audit['base'][1] == pytest.approx((10.35 / 10.15 * (1 - .00059) - 1.00009) * 10000)
    assert audit['delta'][1] == pytest.approx(0.)
    assert relay['t1']['rank'][0] == 25
    assert relay['t3']['rank'][0] == 23
    gate = outcome['crowd_market']['quality']['close']['heads'][2]
    assert gate['delta'][0] == 0  # ceil(24 × 5%) leaves too few slots to remove 20%.


def test_quote_prices_recover_partial_side_and_preserve_missing_coverage():
    indices = pd.MultiIndex.from_product([('entry', 'morning', 'close'), ('000001', '000002')])
    frame = pd.DataFrame(list(indices), columns=['window', 'code'])
    frame = frame.assign(no_ask_seconds=0, no_bid_seconds=0, bid_mean=10., ask_mean=10.01,
                         missing_quote=False, uncovered_seconds=0, window_seconds=2, snapshot_count=2)
    frame.loc[1, 'no_ask_seconds'] = 1
    frame.loc[1, 'ask_mean'] = 10.51
    frame.loc[2, 'no_bid_seconds'] = 2
    frame.loc[3, 'uncovered_seconds'] = 5
    limits = pd.DataFrame({'limit_up': [11., 11.], 'limit_down': [9., 9.]}, index=['000001', '000002'])
    result = quote_prices(frame, limits)
    assert result['ask_entry']['000001'] == 10.01
    assert result['mid_entry']['000001'] == pytest.approx(10.005)
    assert result['ask_entry']['000002'] == pytest.approx(10.02)
    assert result['entry_fraction']['000002'] == .5
    assert np.isnan(result['bid_morning']['000002'])
    assert np.isnan(result['bid_morning']['000001'])
    assert result['morning_quote_mark']['000001'] == 10.01
    assert result['bid_close']['000002'] == 10.
