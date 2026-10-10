import json
import numpy as np
import pandas as pd
import pytest
from algobench.sse_clock import calibrate_clock_profiles,load_clock_profiles
from algobench.sse_clock_runtime import bind_clock
from algobench.sse_clock_gaps import reference_clocks,cumulative_reference
from algobench.sse_order_flow import profiled_sequence,sse_to_szse_tables
from algobench.cancel_phase_panel import WINDOW
from test_sse_order_flow import tables,book
from algobench.sse_clock_gap_audit import audit_gap_maps,acceptance,SPANS,PERIODS

DAY='2026-06-30'


def observations(times,seq,code='600000',channel=5):
    return pd.DataFrame(dict(code=code,channel_no=channel,seq=seq,
        data_time=pd.Timestamp(DAY+' 09:30:00')+pd.to_timedelta(times,unit='s')))


def inputs(gap=True):
    rt=np.arange(3000)/10
    rs=np.where(rt<=.1,1000+9000*rt,np.where(rt<1,1900+(rt-.1)*100/.9,1000+1000*rt)).astype('int64')
    ref=observations(rt,rs,'000001',1)
    tt=np.r_[0.,.1,.2,np.arange(18,3000)/10] if gap else rt
    target=observations(tt,100+10*np.arange(len(tt)))
    target['seq_min']=target.seq-3
    return ref,target


def test_batch_gap_batch_assigns_exact_r100_endpoint_mass_and_keeps_second_anchors():
    ref,target=inputs();profiles,proof=calibrate_clock_profiles(ref,target,day=DAY,mapping='v3')
    p=profiles[5];clock=reference_clocks(ref,DAY)
    assert p.map_sequence(127)-p.map_sequence(120)==pytest.approx(
        float(cumulative_reference(1.8,clock)-cumulative_reference(.2,clock)))
    assert proof['target_channels'][5]['gap_nodes'][0]['sequence_after_min']==127
    # The second boundary inside the gap uses the two observed batch extrema.
    inside=120+(.8/1.6)*7
    assert p.map_sequence(inside)==pytest.approx(clock['R1s'][1])
    assert np.all(np.diff(p.native_boundaries)>0) and np.all(np.diff(p.equivalent_boundaries)>0)


def test_continuous_publication_has_identical_v2_and_v3_map_and_window_extrapolation():
    ref,target=inputs(False)
    a,_=calibrate_clock_profiles(ref,target,day=DAY,mapping='v2')
    b,proof=calibrate_clock_profiles(ref,target,day=DAY,mapping='v3')
    assert a==b and proof['target_channels'][5]['gap_nodes']==[]
    p=b[5];s1,s2=p.native_boundaries[0],p.native_boundaries[-1]
    assert p.map_sequence(s1-10)==pytest.approx(p.equivalent_boundaries[0]-10*p.default)
    assert p.map_sequence(s2+10)==pytest.approx(p.equivalent_boundaries[-1]+10*p.default)


def test_gap_map_preserves_integer_uniqueness_and_execution_entry_slot():
    ref,target=inputs();p=calibrate_clock_profiles(ref,target,day=DAY,mapping='v3')[0][5]
    seq=np.arange(120,150);stamps=pd.Series(pd.Timestamp(DAY+' 09:30:01.8'),index=range(len(seq)))
    assert np.all(np.diff(profiled_sequence(seq,stamps,p))>0)
    order,trade,cancel=tables(book(),[(130,'09:30:01.8',10,2,'B',600,10.)],[(160,'09:30:02',1,'B',500)])
    out=sse_to_szse_tables(order,trade,cancel,window_spec=WINDOW,clock_profile=p)
    assert out.trade.seq.iloc[0]-out.order.set_index('order_id').loc[10,'seq']==1
    assert pd.concat([out.order.seq,out.trade.seq,out.cancel.seq]).is_unique


def test_gap_cache_binds_threshold_mapping_timestamp_minima_and_rejects_v2(tmp_path):
    ref,target=inputs();path=tmp_path/'clock.json'
    bind_clock(path,ref,target,day=DAY,revision='science',mapping='v3')
    for change in (dict(gap_seconds=.4),dict(mapping='v2')):
        with pytest.raises(ValueError,match='identity'):
            bind_clock(path,ref,target,day=DAY,revision='science',resume=True,**{**dict(mapping='v3'),**change})
    changed=target.copy();changed.loc[3,'seq_min']+=1
    with pytest.raises(ValueError,match='identity'):
        bind_clock(path,ref,changed,day=DAY,revision='science',mapping='v3',resume=True)
    doc=json.loads(path.read_text());doc['schema_version']='sse-sequence-boundary-clock-v2'
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError,match='schema/date'):load_clock_profiles(path,day=DAY)


def test_gap_map_ignores_all_payload_at_causal_cutoff_and_rejects_overlapping_extrema():
    ref,target=inputs();expected=calibrate_clock_profiles(ref,target,day=DAY,mapping='v3')[0]
    future=pd.DataFrame([dict(code='bad',seq='bad',seq_min='bad',channel_no='bad',data_time=DAY+' 09:35:00')])
    actual=calibrate_clock_profiles(pd.concat([ref,future]),pd.concat([target,future]),day=DAY,mapping='v3')[0]
    assert actual==expected
    target.loc[3,'seq_min']=119
    with pytest.raises(ValueError,match='strictly'):calibrate_clock_profiles(ref,target,day=DAY,mapping='v3')


def test_timestamp_adjacent_audit_counts_batches_and_all_four_reference_comparisons():
    ref,target=inputs(False)
    extra=target.iloc[[1]].copy();extra['seq']=extra.seq-1;extra['seq_min']=extra.seq
    result=audit_gap_maps(pd.concat([target,extra]),ref,day=DAY)
    ch=result['channels']['5'];row=ch['groups']['full_window']
    assert row['pairs']==len(target)-1
    assert set(row['comparisons'])=={'v2_R100','v2_R1s','v3_R100','v3_R1s'}
    assert row['comparisons']['v3_R100']['weighted_ratio']==pytest.approx(1.)
    for period in ch['period_spans'].values():
        for cell in period.values():assert cell['comparisons']['v2_R100']==cell['comparisons']['v3_R100']


def accepted_channel():
    def row():return dict(pairs=1000,comparisons={name:dict(weighted_ratio=1.) for name in ('v2_R100','v3_R100')})
    return dict(groups={'full_window':row()},periods={p:row() for p in PERIODS},
        after10_spans={s:row() for s in SPANS},period_spans={p:{s:row() for s in SPANS} for p in PERIODS})


def test_acceptance_uses_sparse_reporting_and_exact_deviation_increase_gates():
    ch=accepted_channel();ch['after10_spans'][SPANS[2]]['pairs']=999
    ch['after10_spans'][SPANS[2]]['comparisons']['v3_R100']['weighted_ratio']=1.1
    assert acceptance({'5':ch})['v3_abcde_passed']
    ch['after10_spans'][SPANS[2]]['pairs']=1000
    assert any(f['gate']=='b' for f in acceptance({'5':ch})['failures']['v3'])
    ch=accepted_channel();cell=ch['period_spans'][PERIODS[1]][SPANS[0]]
    cell['comparisons']['v2_R100']['weighted_ratio']=1.01
    cell['comparisons']['v3_R100']['weighted_ratio']=1.015
    assert acceptance({'5':ch})['v3_abcde_passed']
    cell['comparisons']['v3_R100']['weighted_ratio']=1.01501
    assert any(f['gate']=='e' for f in acceptance({'5':ch})['failures']['v3'])
    ch=accepted_channel();ch['periods'][PERIODS[0]]['comparisons']['v3_R100']['weighted_ratio']=.9999
    assert any(f['gate']=='d' for f in acceptance({'5':ch})['failures']['v3'])


def test_default_clock_uses_second_boundary_v2_and_v3_remains_explicit(tmp_path):
    ref,target=inputs()
    default,proof=calibrate_clock_profiles(ref,target,day=DAY)
    v2,_=calibrate_clock_profiles(ref,target,day=DAY,mapping='v2')
    v3,_=calibrate_clock_profiles(ref,target,day=DAY,mapping='v3')
    assert default==v2 and default!=v3 and proof['mapping']=='v2'
    assert len(default[5].native_boundaries)==301
    _,identity,_=bind_clock(tmp_path/'clock.json',ref,target,day=DAY,revision='science')
    assert identity['mapping']=='v2'
    with pytest.raises(ValueError,match='identity'):
        bind_clock(tmp_path/'clock.json',ref,target,day=DAY,revision='science',mapping='v3',resume=True)
