import json
from pathlib import Path
import sys
import numpy as np
import pandas as pd
import pytest

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'因子/algobench/src'))
sys.path.insert(0,str(Path(__file__).parent))
from collect_inputs import sha,write
from diagnose_sse import diagnostic,quantiles,opening_publication_gaps
from audit_coverage_gaps import gap_summary

def test_recorded_opening_gap_and_missing_v2_are_described(tmp_path):
    day='2026-06-30';raw=tmp_path/'raw';raw.mkdir();out=tmp_path/'out'
    order=pd.DataFrame(dict(seq=[1,5],channel_no=[1,1],code=['600000','600000'],order_id=[11,12],
        data_time=pd.to_datetime([day+' 09:29:58',day+' 09:30:03'])))
    trade=pd.DataFrame(dict(seq=[4],channel_no=[1],code=['600000'],side=['B'],bid_id=[12],ask_id=[11],
        data_time=pd.to_datetime([day+' 09:30:02'])))
    cancel=pd.DataFrame(columns=['seq','channel_no','code','data_time'])
    for table,f in [('order',order),('trade',trade),('cancel',cancel)]:
        p=raw/(table+'.parquet');f.to_parquet(p,index=False)
        write(raw/(table+'-complete.json'),dict(files=[dict(path=str(p),sha256=sha(p))]))
    write(raw/'receipt.json',dict(reference_seed_codes=['600000']))
    diagnostic(day,raw,out)
    result=json.loads((out/'diagnostic.json').read_text())
    ch=result['channels'][0]
    assert ch['observed_fraction']==3/5
    assert ch['births_window']==1 and ch['residuals_window']==1
    assert ch['reconstructed_window_messages']==2
    assert result['opening_gaps'][0]['gap_seconds']==2
    assert result['v2_query_count']==0 and result['v2_config_path'] is None
    opening=[r for r in result['distance_ratios'] if r['wall_time_bin']=='opening_gap'][0]
    assert opening['event_pairs']==1 and opening['strict_distance_ratio']['count']==0
    assert result['segments'][0]['birth_ratio']==.5
    catalog=tmp_path/'catalog';catalog.mkdir()
    for table in ['order','trade','cancel']:
        f=pd.DataFrame(dict(code=['000001'],channel_no=[2011]))
        p=catalog/(table+'.parquet');f.to_parquet(p,index=False)
        write(catalog/(table+'-complete.json'),dict(files=[dict(path=str(p),sha256=sha(p))]))
    write(catalog/'receipt.json',dict(bounds=[0,399999]))
    diagnostic(day,raw,tmp_path/'covered',coverage_catalog=catalog)
    proof=json.loads((tmp_path/'covered/diagnostic.json').read_text())['coverage_catalog']
    assert proof['target_channel_lower_members']==[] and proof['bounds']==[0,399999]
    f=pd.DataFrame(dict(code=['100001'],channel_no=[1]));f.to_parquet(catalog/'order.parquet',index=False)
    with pytest.raises(ValueError,match='supplemental narrow fields'):
        diagnostic(day,raw,tmp_path/'incomplete',coverage_catalog=catalog)

def test_quantiles_keep_zero_and_exclude_nonfinite_values():
    assert quantiles([0,2,np.nan,np.inf])['median']==1


def test_gap_locations_preserve_recorded_time_order():
    day='2026-06-30'
    events=pd.DataFrame(dict(seq=[4,6,7,10],code=['600000','600001','600001','600001'],
        table=['order','order','trade','trade'],data_time=pd.to_datetime([
            day+' 09:25:00',day+' 09:15:00',day+' 09:29:59',day+' 09:30:02'])))
    result=gap_summary(events,np.array([4,6,7,10]),day)
    assert result['positions_before_first_observed']==3
    assert result['missing_positions']==3 and result['missing_runs']==2
    assert result['gap_length_counts']=={'1':1,'2':1}
    assert result['missing_positions_by_bracket']=={'cross_open':2,'preopen':1}
    assert result['backward_time_brackets']==1
    assert result['same_security_brackets']==1


def test_opening_gap_after_first_record_is_identified():
    lo=pd.Timestamp('2026-06-30 09:30:00');hi=lo+pd.Timedelta(minutes=5)
    points=[lo,lo+pd.Timedelta(seconds=.55),lo+pd.Timedelta(seconds=2.31),
            lo+pd.Timedelta(seconds=2.31),lo+pd.Timedelta(seconds=20)]
    gaps=opening_publication_gaps(points,lo,hi)
    assert gaps==[(lo,lo+pd.Timedelta(seconds=.55)),
                  (lo+pd.Timedelta(seconds=.55),lo+pd.Timedelta(seconds=2.31)),
                  (lo+pd.Timedelta(seconds=2.31),lo+pd.Timedelta(seconds=20))]
    assert (gaps[1][1]-gaps[1][0]).total_seconds()==1.76
