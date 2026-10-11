import sys
from pathlib import Path
import pandas as pd

sys.path.insert(0,str(Path(__file__).resolve().parents[3]/'scripts'))
import sse_stage1_common as common
from compare_sse_stage1_integrity import cumulative, references
from snapshot.io import build_select_sql
from refine_sse_stage1_timeline import comparison_pair, transitions
from diagnose_sse_snapshot_boundaries import boundary_diagnostic

def test_range_collector_retains_actual_members_and_one_exclusive_cutoff(monkeypatch,tmp_path):
    specs=[]
    def reader(spec,**kw):
        specs.append(spec)
        return {'600003':pd.DataFrame({'seq':[1],'channel_no':[1],'code':['600003']})}
    monkeypatch.setattr(common,'load_table_code_range',reader)
    common.collect('2026-06-30',tmp_path,{t:('seq','channel_no','code') for t in common.TABLES},
                   selected=['600000','600005'],bounds=(600000,600005))
    assert len(specs)==3
    for s in specs:
        sql=build_select_sql(s)
        assert sql.count('09:35:00')==1 and s.code_range==('600000','600005')
        assert '600003' in s.codes
    assert common.load_raw(tmp_path,'order').code.tolist()==['600003']

def test_snapshot_decimal_totals_and_passive_reference_causality():
    assert cumulative({'num_trades':'12','total_volume':'1000.000000','total_buy_count':'8',
                       'total_sell_count':'7','cancel_buy_count':'2','cancel_sell_count':'3'}) == {
                           'trades':12,'volume':1000,'orders':15,'cancels':5}
    o=pd.DataFrame({'seq':[1,10],'order_id':[100,200]})
    t=pd.DataFrame({'seq':[2,3],'side':['B','S'],'bid_id':[999,200],'ask_id':[100,999]})
    c=pd.DataFrame({'seq':[4],'order_id':[100]})
    result=references(o,t,c)
    assert result['trade_missing_A']==1 and result['cancel_missing_A']==0
    assert result['total_references']==3
    assert cumulative({'num_trades':r'\N','total_volume':'1000.000000'})=={'volume':1000}


def test_timeline_keeps_single_channel_anomaly_and_selects_broad_decline():
    dates=['2024-07-01','2024-10-08','2025-01-02','2026-01-05','2026-04-01']
    rows=[dict(date=d,channel_no=ch,completeness=.99 if
               (d=='2024-10-08' and ch==6) or d=='2026-04-01' else 1.)
          for d in dates for ch in range(1,7)]
    intervals=transitions(rows,dates)
    assert [(r['before'],r['after']) for r in intervals]==[
        ('2024-07-01','2024-10-08'),('2026-01-05','2026-04-01')]
    assert comparison_pair(rows)==('2026-01-05','2026-04-01')


def test_boundary_attribution_preserves_strict_snapshot_gate():
    row=dict(date='2026-06-30',code='600000',exact_match=False,snapshot_time='2026-06-30 09:34:57',
             snapshot_totals=dict(trades=2,volume=300))
    trade=pd.DataFrame(dict(seq=[1,2,3],qty=[100,200,400],data_time=[
        '2026-06-30 09:34:56','2026-06-30 09:34:57','2026-06-30 09:34:58']))
    result=boundary_diagnostic(row,trade)
    assert result['classification']=='equal_timestamp' and result['exact_match'] is False
    trade.loc[1,'data_time']='2026-06-30 09:34:57.500'
    assert boundary_diagnostic(row,trade)['classification']=='subsecond_snapshot_boundary'
    trade.loc[1,'qty']=201
    assert boundary_diagnostic(row,trade)['classification']=='unresolved_cumulative_difference'
