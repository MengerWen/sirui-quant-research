from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

sys.path[:0]=[str(Path(__file__).resolve().parents[2]/'因子/algobench/src'),str(Path(__file__).resolve().parents[2]/'lv2_snapshot_workspace/src'),str(Path(__file__).resolve().parents[1])]
from algobench.factor_candidates_gap import last_snapshots,opening_table,calculate_gaps,GAP_COLUMNS


def snapshots():
    return pd.DataFrame(dict(code=['000001','000001','000002','000003','000003'],
        source_event_time=['2026-10-30 09:25:01','2026-10-30 09:35:00','2026-10-30 09:34:59','2026-10-30 09:15:00','2026-10-30 09:34:59'],
        total_volume=['100','999','0',None,'200'],num_trades=['1','8','0',None,'2'],open_price=['10','99','8','0','11']))


def test_last_frame_includes_auction_excludes_boundary_and_preserves_absence():
    f=last_snapshots(snapshots(),'2026-10-30').set_index('code')
    assert f.loc['000001','snapshot_open']==10 and f.loc['000001','open_valid']
    assert not f.loc['000002','open_valid'] and f.loc['000003','snapshot_volume']==200
    pool=pd.DataFrame(dict(code=['000001','000002','000003','000004'],l1_volume=[0,999,0,999]))
    table=opening_table(pool,f.reset_index()).set_index('code')
    assert table.open_valid.tolist()==[True,False,True,False]


def test_deleting_or_shuffling_post_decision_frames_cannot_change_validity():
    raw=snapshots();expected=last_snapshots(raw,'2026-10-30')
    pd.testing.assert_frame_equal(expected,last_snapshots(raw.sample(frac=1,random_state=7),'2026-10-30'))
    pd.testing.assert_frame_equal(expected,last_snapshots(raw.loc[raw.source_event_time.lt('2026-10-30 09:35:00')],'2026-10-30'))


def test_unknown_final_cumulative_state_and_conflicting_terminal_prices_fail():
    raw=snapshots();raw.loc[2,'total_volume']=None
    with pytest.raises(ValueError,match='final cumulative'):last_snapshots(raw,'2026-10-30')
    raw=snapshots();extra=raw.iloc[[0]].copy();extra['open_price']='12'
    with pytest.raises(ValueError,match='ambiguous'):last_snapshots(pd.concat([raw,extra]),'2026-10-30')


def panel(n=100):
    days=pd.bdate_range('2026-01-01',periods=n).strftime('%Y-%m-%d').tolist()
    rows=[]
    for i,d in enumerate(days):
        for code,mult,valid in [('000001',1,True),('600001',2,True),('000002',100,False)]:
            rows.append(dict(date=d,code=code,industry='same',l1_open=10*(1+mult*(i+1)/10000),prev_close=10.,open_valid=valid,l1_volume=0.,close=1.,high=2.,low=.1,total_turnover=3.,num_trades=4.))
    return pd.DataFrame(rows),days


def test_invalid_openings_do_not_enter_industry_market_or_history():
    raw,days=panel();raw.loc[(raw.code=='000001')&raw.date.eq(days[70]),'open_valid']=False
    f,m,c=calculate_gaps(raw,days);g=f.loc[f.date.eq(days[80])].set_index('code')
    assert np.isnan(g.loc['000002',GAP_COLUMNS[0]])
    assert np.isclose(g.loc['000001',GAP_COLUMNS[1]],-81.)
    assert np.isclose(m.loc[m.date.eq(days[80]),'VAR-MARKET-GAP-001-01'].iloc[0],121.5)
    h=np.array([j+1. for j in range(20,80) if j!=70]);expected=(81-h.mean())/h.std(ddof=1)
    assert np.isclose(g.loc['000001',GAP_COLUMNS[2]],expected)
    assert c.valid_stocks.max()==2


def test_daily_post_decision_values_do_not_enter_any_of_five_outputs():
    raw,days=panel();f,m,_=calculate_gaps(raw,days);changed=raw.copy()
    cols=['close','high','low','l1_volume','total_turnover','num_trades']
    changed.loc[changed.date.eq(days[80]),cols]=np.random.default_rng(12).uniform(1,1e10,(3,len(cols)))
    after,am,_=calculate_gaps(changed,days)
    pd.testing.assert_frame_equal(f[['date','code',*GAP_COLUMNS]],after[['date','code',*GAP_COLUMNS]],check_exact=True)
    pd.testing.assert_frame_equal(m,am,check_exact=True)


def test_snapshot_sql_is_single_day_code_bounded_and_uses_event_time():
    from snapshot.external_snapshot import external_gateway
    from snapshot.query_plan import QueryPlan
    from snapshot.io import build_select_sql,DataTimeInterval
    from algobench.factor_candidates_gap import SNAPSHOT_COLUMNS
    with external_gateway('2026-10-30',SNAPSHOT_COLUMNS,history=False,date_column='date',physical={}):
        plan=QueryPlan.for_research('2026-10-30',['000001','000002'],tables=['snapshot'],columns_by_table={'snapshot':SNAPSHOT_COLUMNS},
            data_time_intervals_by_table={'snapshot':(DataTimeInterval('2026-10-30 00:00:00','2026-10-30 09:35:00'),)})
        from snapshot import io as gateway
        sql=gateway.build_select_sql(plan.code_range_spec('snapshot',plan.codes))
    assert "date = '2026-10-30'" in sql and "source_event_time < '2026-10-30 09:35:00'" in sql
    assert 'ORDER BY' not in sql and 'OFFSET' not in sql and ' IN ' not in sql


def test_source_clock_normalization_preserves_official_and_restores_vendor_events():
    from algobench.factor_candidates_gap import normalized_snapshots,TIME_BASES
    raw=pd.concat([snapshots().iloc[[0]]]*3,ignore_index=True)
    raw['source_time_basis']=list(TIME_BASES[:3]);raw['run_id']='verified'
    rules={basis+'|verified':hours for basis,hours in zip(TIME_BASES[:3],[0,8,8])}
    raw['source_event_time']=['2026-10-30 09:25:01','2026-10-30 17:25:01','2026-10-30 17:25:01']
    assert normalized_snapshots(raw,rules).source_event_time.eq(pd.Timestamp('2026-10-30 09:25:01')).all()
    raw.loc[0,'source_time_basis']='UNCONFIRMED'
    with pytest.raises(ValueError,match='unknown snapshot event time basis'):normalized_snapshots(raw,rules)


def test_native_clock_sql_filters_each_known_basis_and_returns_unknown_for_rejection():
    from run_factor_candidates_gap import event_time_gateway
    from algobench.factor_candidates_gap import SNAPSHOT_SOURCE_COLUMNS
    from snapshot import io as gateway
    from snapshot.query_plan import QueryPlan
    rules={'OFFICIAL_MDDATE_MDTIME|official':0,'SZ_VENDOR_EVENT_TIMESTAMP_AND_RECEIVE_TIMESTAMP|vendor':8}
    with event_time_gateway('2026-10-30',rules):
        plan=QueryPlan.for_research('2026-10-30',['000001'],tables=['snapshot'],columns_by_table={'snapshot':SNAPSHOT_SOURCE_COLUMNS},
            data_time_intervals_by_table={'snapshot':(gateway.DataTimeInterval('2026-10-30 09:34:55','2026-10-30 09:35:00'),)})
        sql=gateway.build_select_sql(plan.code_range_spec('snapshot',plan.codes))
    assert "date = '2026-10-30'" in sql and "code >= '000001'" in sql
    assert "source_event_time < '2026-10-30 09:35:00'" in sql
    assert "source_event_time >= '2026-10-30 17:34:55'" in sql and "source_event_time < '2026-10-30 17:35:00'" in sql
    assert 'source_time_basis IS NULL' in sql and 'NOT (' in sql and "run_id = 'vendor'" in sql
    assert not any(x in sql for x in ['COUNT(', 'MAX(', 'OFFSET', 'ORDER BY'])


def test_minute_window_restores_auction_only_and_absent_stocks(monkeypatch):
    import run_factor_candidates_gap as runner
    raw=snapshots();pool=pd.DataFrame(dict(date=['2026-10-30']*3,code=['000001','000002','000004']))
    calls=[]
    def fetch(day,codes,start,end,**kwargs):
        calls.append((tuple(codes),start,end))
        f=raw.loc[raw.code.isin(codes)&raw.source_event_time.ge(day+' '+start)&raw.source_event_time.lt(day+' '+end)]
        return last_snapshots(f,day),dict(read_rows=len(f),bytes_read=0,query_count=1)
    monkeypatch.setattr(runner,'_POOL',pool.set_index('date',drop=False));monkeypatch.setattr(runner,'fetch_window',fetch)
    full,_=runner.fetch_day('2026-10-30','full');calls.clear()
    minute,_=runner.fetch_day('2026-10-30','minute')
    pd.testing.assert_frame_equal(full,minute,check_exact=True)
    assert calls==[(('000001','000002','000004'),'09:34:00','09:35:00'),(('000001','000004'),'00:00:00','09:34:00')]


def test_extra_batch_clock_requires_a_bounded_raw_clock_confirmation(monkeypatch,tmp_path):
    import json
    import run_factor_candidates_gap as runner
    import algobench.audits.server_inputs as gateway
    basis='xtp_data_time;receiver_unavailable';identity=basis+'|zt_batch'
    monkeypatch.setattr(runner,'_CLOCK_OFFSETS',{});monkeypatch.setattr(runner,'_CLOCK_DAY_RULES',{})
    monkeypatch.setattr(runner,'_PROGRESS_ROOT',tmp_path)
    def query(sql,columns,budget,**kw):
        assert "date = '2026-10-30'" in sql and "code >= '600001'" in sql and 'LIMIT 5' in sql
        return pd.DataFrame([dict(code='600001',source_event_time='2026-10-30 09:25:01',source_time_basis=basis,run_id='zt_batch',raw_fields_json='NULL',decoded_json=json.dumps({'sdk':{'data_time':20261030092501000}}))])
    monkeypatch.setattr(gateway,'bounded_snapshot_sql',query)
    frame=pd.DataFrame(dict(code=['600001'],source_time_basis=[basis],run_id=['zt_batch']))
    proof=runner.verify_page_clocks(frame,'2026-10-30')
    assert proof[0]['offset_hours']==0 and runner._CLOCK_OFFSETS[identity]==0
    assert runner.verify_page_clocks(frame,'2026-10-30')==[]
