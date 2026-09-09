from pathlib import Path
import sys
import json
import numpy as np
import pandas as pd
import pytest

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'scripts'))
from run_cancel_phase_prescreen import load_contract,validate_approval,compute_stock
from evaluate_cancel_phase_prescreen import decomposition,evaluate_day,summarize_uncertainty,LABEL,rank_design
from algobench.cancel_phase_prescreen import descriptor_names


def test_contract_requires_frozen_workload(tmp_path):
    path=ROOT/'PLAN/factor_preregister_mechanical_cancel_prescreen_v1.yaml'
    c=load_contract(path)
    assert c['history_authorized'] is False and c['bootstrap_repeats']==128
    changed=tmp_path/'config.yaml'
    changed.write_text(path.read_text(encoding='utf-8').replace('bootstrap_repeats: 128','bootstrap_repeats: 64'),encoding='utf-8')
    with pytest.raises(ValueError,match='contract'):load_contract(changed)


def test_history_requires_explicit_bound_approval(tmp_path):
    c=load_contract(ROOT/'PLAN/factor_preregister_mechanical_cancel_prescreen_v1.yaml')
    with pytest.raises(ValueError,match='human approval'):validate_approval(c,None,'a'*40)
    p=tmp_path/'approval.json';p.write_text(json.dumps({'approved':True,'performance_passed':True}))
    with pytest.raises(ValueError,match='identity'):validate_approval(c,p,'a'*40)


def test_return_decomposition_keeps_zero_and_missing_conditional_mean():
    d=decomposition(np.array([.03,-.01,0,np.nan]),minimum=3)
    assert d['mean_return']==pytest.approx(d['up_contribution']-d['down_loss_contribution'])
    assert d['zero_count']==1 and d['count']==3
    d=decomposition(np.zeros(30))
    assert np.isnan(d['conditional_up']) and d['up_contribution']==0
    assert decomposition(np.ones(29))['status']=='insufficient_cell'


def frames():
    rng=np.random.default_rng(1);n=60
    keys=dict(date=['2026-06-30']*n,code=[f'{i:06}' for i in range(n)])
    factors=pd.DataFrame({**keys,'direction':'total',**{name:rng.normal(size=n) for name in descriptor_names()},'eligible_orders':rng.integers(100,1000,n)})
    markets=pd.DataFrame({**keys,'price':rng.uniform(1,10,n),'rv':rng.uniform(0,.01,n),'trade_amount':rng.uniform(1,100,n),
        'spread_relative':rng.uniform(.001,.005,n),'best_depth':rng.uniform(1,100,n),'price_direction':rng.choice([-1,0,1],n),'volume_imbalance':rng.uniform(-1,1,n)})
    labels=pd.DataFrame({**keys,LABEL:rng.normal(size=n)/100})
    return factors,markets,labels


def test_daily_common_sample_and_all_groups_survive_missing_state():
    f,m,l=frames();m.loc[0,'rv']=np.nan
    d=evaluate_day(f,m,l)
    corr=d.loc[d.analysis.eq('correlation')]
    assert corr.common_count.eq(59).all()
    assert corr.common_sample_loss.eq(1).all()
    for name in descriptor_names():
        groups=d.loc[d.descriptor.eq(name)&d.analysis.eq('conditional_groups')]
        assert set(groups.peak_group)=={1,2,3,4,5}
    changed=l.copy();changed[LABEL]*=-1
    other=evaluate_day(f,m,changed)
    assert not d.equals(other)
    pd.testing.assert_frame_equal(f,frames()[0])


def test_rank_deficiency_uses_fixed_control_order():
    a=np.arange(40,dtype=float)
    _,keep=rank_design(np.column_stack([a,a,2*a,np.ones(40),a%3]))
    assert keep==[0,4]


def test_uncertainty_preserves_common_names_and_migration_probabilities():
    n=len(descriptor_names());points=np.tile(np.arange(4)[:,None],(1,n)).astype(float)
    samples=np.repeat(points[:,None,:],8,axis=1)
    samples[0,0,0]=np.nan
    result=summarize_uncertainty(points,samples,estimable=[True,True,True,False])
    first=result.loc[result.descriptor.eq(descriptor_names()[0])]
    assert first.rank_common_count.eq(2).all()
    assert first.loc[first.stock_index.eq(0),'rank_low'].isna().all()
    probabilities=result[[f'group_{i}_probability' for i in range(1,6)]]
    np.testing.assert_allclose(probabilities.sum(axis=1,min_count=1).dropna(),1)
    assert result.loc[result.stock_index.eq(3),'standard_error'].isna().all()


def test_full_stock_builder_cannot_use_future_events():
    from test_cancel_phase_panel import events,DAY
    raw=events();a=compute_stock(raw,DAY,'000001')
    future=raw.iloc[:1].copy();future['ts']=pd.Timestamp(DAY+' 09:36');future['seq']=999;future['order_id']=999
    b=compute_stock(pd.concat([raw,future],ignore_index=True),DAY,'000001')
    for direction in ('total','buy','sell'):
        np.testing.assert_allclose(a['point'][direction],b['point'][direction],equal_nan=True)
    np.testing.assert_allclose(a['quote_mid'],b['quote_mid'],equal_nan=True)
    empty=compute_stock(raw.iloc[:0],DAY,'000001')
    assert empty['status']=='no_source_data'


def test_complete_daily_artifact_writer_keeps_full_workload(tmp_path):
    from test_cancel_phase_panel import events,DAY
    from run_cancel_phase_prescreen import materialize_day
    from copy import deepcopy
    base=compute_stock(events(),DAY,'000001')
    results=[]
    for code in ('000001','000002','000003'):
        r=deepcopy(base);r['code']=code;results.append(r)
    labels=pd.DataFrame(dict(date=[DAY]*3,code=[r['code'] for r in results],**{LABEL:[.01,np.nan,-.02]}))
    c=load_contract(ROOT/'PLAN/factor_preregister_mechanical_cancel_prescreen_v1.yaml')
    f,m,d=materialize_day(results,labels,tmp_path/'day',c)
    assert len(f)==9 and len(m)==3
    u=pd.read_parquet(tmp_path/'day/uncertainty.parquet')
    assert len(u)==3*3*3*len(descriptor_names())
    assert set(d.direction)=={'total','buy','sell'}
    assert set(pd.read_parquet(tmp_path/'day/peak_statistics.parquet').submit_window)=={'full','early','late','last10s'}


def test_outer_timer_records_failed_child_as_failed_business(tmp_path):
    import subprocess
    command=[sys.executable,str(ROOT/'scripts/run_cancel_phase_prescreen.py'),'--expected-revision','0'*40,
        '--output',str(tmp_path/'output'),'--scratch',str(tmp_path/'scratch'),
        '--progress-hot-path',str(tmp_path/'progress.json'),'--input-audit',str(tmp_path/'audit.json')]
    result=subprocess.run(command,capture_output=True,text=True)
    assert result.returncode!=0
    timing=json.loads((tmp_path/'timing.json').read_text(encoding='utf-8'))
    status=json.loads((tmp_path/'PRESCREEN_RESULT.json').read_text(encoding='utf-8'))
    assert timing['full_day_wall_seconds']>0 and timing['exit_code']!=0
    assert not status['business_complete'] and not status['review_ready'] and not status['history_authorized']
