from pathlib import Path
import sys

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_factor_candidates_round11 as audit
import factor_candidates_round10_support as support


def transition_fixture():
    days = ['2024-01-02', '2024-01-03', '2024-01-04']
    rows = []
    for code, states, bands in [
        ('000001', [0., 1., 1.], ['10%', '10%', '5%']),
        ('600001', [1., 0., 0.], ['5%', '5%', '10%']),
        ('600002', [1., 1., 1.], ['10%', '10%', '10%']),
    ]:
        for i, day in enumerate(days):
            suspended = i == 1
            rows.append(dict(date=day, code=code, market='sse' if code.startswith('6') else 'szse',
                             is_st=states[i], is_suspended=suspended, volume=0 if suspended else 100,
                             special_type='Normal', **{support.BOARD: '主板', support.LIMIT: bands[i]}))
    reverse = [dict(code='000001', date=days[1], market='szse'),
               *[dict(code='600002', date=day, market='sse') for day in days[:2]]]
    return pd.DataFrame(rows), days, [dict(code='600001', date=days[1])], reverse


def test_suspension_day_changes_preserve_old_band_until_resumption():
    f, days, forward, reverse = transition_fixture()
    result = audit.st_transitions(f, days, forward, reverse)
    assert result['status'] == 'verified_suspension_day_changes'
    assert result['changes'] == result['suspended_changes'] == 2
    assert {r['marker'] for r in result['events']} == {'round10_forward24', 'round10_reverse52'}
    assert all(r['band_pass'] for r in result['main_2023_traces'])
    assert result['retirement_suspended'] == result['retirement_trading'] == 1


def test_trading_day_mismatch_is_listed_without_reclassification():
    f, days, forward, reverse = transition_fixture()
    selected = f.code.eq('000001') & f.date.eq(days[1])
    f.loc[selected, ['is_suspended', 'volume']] = [False, 100]
    result = audit.st_transitions(f, days, forward, reverse)
    assert result['status'] == 'to_check'
    assert [(r['code'], r['date']) for r in result['trading_day_mismatches']] == [('000001', days[1])]
    assert f.loc[selected, support.LIMIT].item() == '10%'


def test_missing_status_is_not_bridged_into_an_event():
    f, days, forward, reverse = transition_fixture()
    f.loc[f.code.eq('000001') & f.date.eq(days[1]), 'is_st'] = float('nan')
    result = audit.st_transitions(f, days, forward, reverse)
    assert result['changes'] == 1
    assert result['adjacent_pairs_with_missing'] == 2
    assert result['formal_st_missing'] == 1
    assert result['missing_target_events'] == [dict(code='000001', date=days[1], marker='round10_reverse52')]


def test_reverse_single_day_segments_allow_repeated_stock_codes():
    f, days, forward, reverse = transition_fixture()
    reverse.extend(dict(code='600001', date=day, market='sse') for day in (days[0], days[2]))
    result = audit.st_transitions(f, days, forward, reverse)
    assert result['target_counts']['reverse52'] == 3
    assert len(result['retirement_rows']) == 2
    assert {r['code'] for r in result['retirement_rows']} == {'600002'}


def test_minute_boundary_ownership_and_closing_auction_exclusion():
    day = '2024-01-02'
    trades = pd.DataFrame(dict(data_time=[day+' '+v for v in ['14:55:57', '14:55:58', '14:56:57', '14:56:58', '15:00:00.170']],
                               qty=[999, 100, 200, 25, 500]))
    snapshots = pd.DataFrame(dict(source_event_time=[day+' 14:55:57', day+' 14:56:57']))
    result = audit.boundary_comparison(trades, snapshots, day, 300, 25)
    assert result['passed'] and result['expected_1457_volume'] == 300 and result['expected_1458_volume'] == 25
    trades.loc[len(trades)] = [day+' 14:57:00', 1]
    result = audit.boundary_comparison(trades, snapshots, day, 300, 25)
    assert not result['passed'] and result['pre_closing_match_trade_rows'] == 1
