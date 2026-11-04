import json
from pathlib import Path
import sys

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_factor_candidates_batch3b as etf


def test_attempt_ledger_counts_failures_and_enforces_each_ceiling(tmp_path):
    ledger = etf.CallLedger(tmp_path / 'attempts.json', {'revision': 'synthetic'}, {'doris': 2, 'etf': 1})
    ledger.reserve('doris', {'date': '2026-07-03'})
    ledger.reserve('doris', {'date': '2026-07-06'})
    with pytest.raises(ValueError, match='ceiling'):
        ledger.reserve('doris', {'date': '2024-01-02'})
    ledger.reserve('etf', {'api': 'instruments'})
    assert len(json.loads(ledger.path.read_text())['attempts']) == 3
    with pytest.raises(ValueError, match='already exists'):
        etf.CallLedger(ledger.path, {}, {'doris': 10})


@pytest.mark.parametrize('table', list(etf.PROJECTIONS))
def test_derived_projection_uses_single_day_code_range_and_restores_gateway(table):
    from snapshot import io as gateway
    from snapshot.query_plan import QueryPlan
    original = gateway.build_select_sql
    before = dict(gateway.TABLE_COLUMNS)
    day = '2026-07-03'
    with etf.projection(table) as columns:
        plan = QueryPlan.for_research(day, ['510300'], tables=('snapshot',),
            columns_by_table={'snapshot': columns}, data_time_intervals_by_table={'snapshot': (
                gateway.DataTimeInterval(day + ' 09:30:00', day + ' 09:35:00'),)})
        sql = gateway.build_select_sql(plan.code_range_spec('snapshot', ['510300']))
        assert 'FROM l2.' + table in sql
        assert "date = '2026-07-03'" in sql
        assert "code >= '510300' AND code <= '510300'" in sql
        assert "< '2026-07-03 09:35:00'" in sql
        assert not any(word in sql.upper() for word in ('ORDER BY', 'OFFSET', ' IN (', 'CAST('))
    assert gateway.build_select_sql is original
    assert gateway.TABLE_COLUMNS == before


def trades(times, sides, prices=None, quantities=None):
    n = len(times)
    return pd.DataFrame(dict(code=['510300'] * n, data_time=['2026-07-03 ' + x for x in times],
        received_time=['2026-07-03 09:34:59'] * n, side=sides, price=prices or [1] * n,
        qty=quantities or [100] * n, channel_no=[1] * n, seq=list(range(n)), bid_id=list(range(n)), ask_id=list(range(n))))


def test_unknown_directions_remain_unclassified_and_invalid_amounts_are_excluded():
    frame = trades(['09:30:00'] * 5, ['B', 'S', None, 'unknown', 'B'], [1, 1, 1, 1, -1], [100, 100, 100, 100, -100])
    result = etf.trade_summary(frame, '2026-07-03')
    assert result['null_side_rows'] == 1
    assert result['recognized_bs_rows'] == 3
    assert result['positive_amount_rows'] == 4
    assert result['bs_amount_coverage'] == .5
    assert result['duplicate_identity_rows'] == 0


@pytest.mark.parametrize('stamp', ['09:29:59', '09:35:00'])
def test_trade_event_time_must_stay_inside_the_half_open_window(stamp):
    with pytest.raises(ValueError, match='outside'):
        etf.trade_summary(trades([stamp], ['B']), '2026-07-03')


def test_grid_timestamp_does_not_prove_quote_freshness():
    frame = pd.DataFrame(dict(code=['510300'] * 2, snapshot_time=['2026-07-03 09:34:54', '2026-07-03 09:34:57'],
        bid_price_1=['1', '2'], ask_price_1=['2', '1'], bid_qty_1=['100'] * 2, ask_qty_1=['100'] * 2))
    result = etf.quote_summary(frame, 'book_3s')
    assert result['valid_bbo_rows'] == 1
    assert result['observed_interval_seconds'] == {3.: 1}
    assert not result['original_quote_update_timestamp_verified']
    assert not result['freshness_60s_verified']


def test_quote_with_unknown_side_quantity_is_not_a_valid_two_sided_quote():
    frame = pd.DataFrame(dict(code=['510300'], snapshot_time=['2026-07-03 09:34:57'],
        bid_price_1=pd.Series(['1'], dtype='string'), ask_price_1=pd.Series(['2'], dtype='string'),
        bid_qty_1=pd.Series([pd.NA], dtype='string'), ask_qty_1=pd.Series(['100'], dtype='string')))
    result = etf.quote_summary(frame, 'book_3s')
    assert result['non_null']['bid_qty_1'] == 0
    assert result['valid_bbo_rows'] == 0


def test_announcement_field_precision_and_content_comparison_include_index():
    frame = pd.DataFrame(dict(info_date=pd.to_datetime(['2026-04-30', '2026-04-30']),
        create_tm=pd.to_datetime(['2026-04-30 09:35:00', '2026-04-29 18:00:00']),
        id=[1, 2], title=['合成公告一', '合成公告二']), index=['000001.XSHE', '600000.XSHG'])
    result = etf.announcement_summary(frame)
    assert result['fields']['info_date']['non_midnight'] == 0
    assert result['fields']['create_tm']['non_midnight'] == 2
    assert result['explicit_id_fields'] == ['id']
    assert etf.announcement_summary(frame.iloc[::-1])['row_sha256'] == result['row_sha256']
    frame.loc['000001.XSHE', 'title'] = '合成变更'
    assert etf.announcement_summary(frame)['row_sha256'] != result['row_sha256']


def test_rqdata_requests_stay_bounded_and_one_index_failure_does_not_skip_announcements(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from algobench.anchors import rqdata_network as network
    import fetch_factor_candidates_references as references
    calls = []

    class Client:
        def instruments(self, codes):
            calls.append(('instruments', codes))
            return [SimpleNamespace(order_book_id=code, underlying_order_book_id=index)
                    for code, index in zip(codes, etf.INDICES)]

        def index_weights(self, code, date):
            calls.append(('index_weights', date))
            if code == etf.INDICES[0]:
                raise RuntimeError('synthetic vendor failure')
            return pd.Series([100.], index=['000001.XSHE'])

        def get_announcement(self, codes, start_date, end_date):
            assert start_date == end_date and len(codes) == 4
            calls.append(('get_announcement', start_date))
            return pd.DataFrame({'info_date': [pd.Timestamp(start_date)]})

    proof = tmp_path / 'completion.json'
    proof.write_text('{}')
    monkeypatch.setattr(etf, 'require_wenjie_completion', lambda *a: None)
    monkeypatch.setattr(references, 'active_rqdata_peers', lambda: [])
    monkeypatch.setattr(network, 'load_paced_client', lambda budget: Client())
    import importlib.metadata
    monkeypatch.setattr(importlib.metadata, 'version', lambda name: 'synthetic-client')
    output = tmp_path / 'calls.json'
    etf.rqdata(SimpleNamespace(revision='synthetic', output=output, sse_completion_evidence=proof))
    receipt = json.loads(output.read_text())
    assert len([r for r in receipt['attempts'] if r['category'] == 'etf']) == 11
    assert len([r for r in receipt['attempts'] if r['category'] == 'announcement']) == 5
    assert len([r for r in receipt['results'] if r.get('status') == 'request_failed']) == 1
    assert len([r for r in calls if r[0] == 'get_announcement']) == 5


def test_announcement_date_index_is_included_in_precision_evidence():
    frame = pd.DataFrame({'rice_create_tm': pd.to_datetime(['2026-04-29 18:00:01'])},
        index=pd.MultiIndex.from_tuples([('000001.XSHE', pd.Timestamp('2026-04-30'))],
                                       names=['order_book_id', 'info_date']))
    result = etf.announcement_summary(frame)
    assert result['index_fields']['info_date']['non_midnight'] == 0
    assert result['index_fields']['info_date']['parseable'] == 1
    assert result['fields']['rice_create_tm']['non_midnight'] == 1


def test_positional_index_changes_do_not_count_as_announcement_content_changes():
    frame = pd.DataFrame({'title': ['合成一', '合成二'], 'create_tm': [123456, 123457]})
    result = etf.announcement_summary(frame)
    assert result['fields']['create_tm']['numeric_time_unit_unverified']
    assert result['row_sha256'] == etf.announcement_summary(frame.iloc[::-1].reset_index(drop=True))['row_sha256']


def test_sse_completion_gate_tracks_producer_scopes_and_keeps_the_account_budget_separate():
    assert etf.production_scope('guard-sse683-incremental-a-w034-run-000-tk12.scope')
    assert etf.production_scope('guard-sse-latest-finalize.scope')
    assert not etf.production_scope('guard-sse683-labels-01a1a07e.scope')
    assert not etf.production_scope('guard-fc-round13-batch3b.scope')
def test_pressure_panel_retains_calendar_windows_and_causal_prefix():
    import numpy as np
    from factor_candidates_batch3b import pressure_panel
    days = pd.bdate_range('2024-01-01', periods=70).strftime('%Y-%m-%d').tolist()
    pool = pd.DataFrame([(d,c,'sse','I') for d in days for c in ('600000','600001')],
                        columns=['date','code','market','industry'])
    raw = pool[['date','code']].assign(total_turnover=100.,volume=1.)
    flows = pd.DataFrame(dict(date=days,etf='510300',net_flow=np.arange(70,dtype=float)))
    weights = pd.DataFrame(dict(date=['2023-06-30'],etf=['510300'],code=['600000'],weight=[1.]))
    full = pressure_panel(flows,weights,raw,days,pool,['510300'])
    a = full.loc[full.code.eq('600000')].reset_index(drop=True)
    assert np.isnan(a.loc[54,'VAR-ETF-PRESSURE-001-03'])
    assert np.isfinite(a.loc[55,'VAR-ETF-PRESSURE-001-03'])
    assert full.loc[full.code.eq('600001'),'VAR-ETF-PRESSURE-001-01'].eq(0).all()
    prefix = pressure_panel(flows.iloc[:61],weights,raw.loc[raw.date.le(days[60])],days[:61],
                            pool.loc[pool.date.le(days[60])],['510300'])
    pd.testing.assert_frame_equal(prefix,full.loc[full.date.le(days[60])].reset_index(drop=True))


def test_lead_panel_uses_selected_etfs_own_previous_history():
    from factor_candidates_batch3b import lead_panel
    days = pd.bdate_range('2024-01-01',periods=70).strftime('%Y-%m-%d').tolist()
    pool = pd.DataFrame(dict(date=days,code='600000',market='sse'))
    stock = pd.DataFrame(dict(date=days,code='600000',ret=.005))
    rows=[]
    for i,d in enumerate(days):
        for etf,r,amount in [('510300',.01+i*.00001,100.),('510500',.03+i*.00002,1000. if i>=50 else 10.)]:
            rows.append(dict(date=d,code=etf,ret=r,early_amount=amount))
    etf = pd.DataFrame(rows)
    weights = pd.DataFrame(dict(date=['2023-06-30']*2,etf=['510300','510500'],code=['600000']*2,weight=[1.,1.]))
    result,selection,delta = lead_panel(stock,etf,weights,days,pool,['510300','510500'])
    assert selection.iloc[-1].selected_etf=='510500'
    assert result.iloc[-1]['VAR-ETF-LEAD-001-01']==delta.iloc[-1]['510500']
    assert result.iloc[-1]['VAR-ETF-LEAD-001-03']==delta.iloc[-1]['510500']-delta.iloc[-2]['510500']
