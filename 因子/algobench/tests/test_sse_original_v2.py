import numpy as np
import pandas as pd
from algobench.sse_original_v2 import keyed_uniform,TailReferenceHazard,OriginalV2
from algobench.sse_censored_tick_model import TickHazard
from algobench.sse_hidden_remainder_model import HiddenRemainder
from algobench.sse_order_research import FEATURES


def hazard(market,p=.1):
    return TickHazard((0,),np.array([np.log(p/(1-p))]),np.zeros(len(FEATURES)),FEATURES,
                      np.zeros(len(FEATURES)),np.ones(len(FEATURES)),market,('2024-01-02',),{})


def identities():
    return pd.DataFrame(dict(date=['2024-01-02']*3,code=['600000','600001','600000'],
                             channel_no=[1,1,2],order_id=[1,1,1],market=['XSHG']*3))


def test_fixed_counter_draws_are_independent_of_batching_and_identity_scope():
    f=identities();u=keyed_uniform(f)
    assert np.array_equal(u,np.vstack([keyed_uniform(f.iloc[:1]),keyed_uniform(f.iloc[1:])]))
    assert not np.array_equal(u[0],u[1]) and not np.array_equal(u[0],u[2])
    assert u.shape==(3,20) and ((u>=0)&(u<1)).all()


def test_parallel_estimates_preserve_order_fields_and_all_seeded_scenarios():
    n=1024;f=pd.DataFrame({name:np.zeros(n) for name in FEATURES})
    f=f.assign(market='XSHG',date='2024-01-02',code='600000',channel_no=1,order_id=np.arange(n),
        active=True,side='B',board='main',seconds=10,episode_complete=True,exhausted=True,
        executed=100,residual_qty=0,proof_qty=-1,types=3,lower_k=0,upper_k=9,opposite_best=1000,
        log_price_tick=np.log(1000),seconds_0_30=1,levels=1,limit_lower=1000,limit_upper=1009,
        qty_lower=100,qty_upper=1000000,worst_price=1000,source_status='complete')
    f['opposite_quantities']=[[100] for _ in range(n)]
    hidden=HiddenRemainder('XSHG',('2024-01-02',),np.zeros(9),np.ones(9),np.zeros(10),
        {'main|2|0|1':{'stop':1,'continue':1}}, {'main|all':{'values':[100,200],'cdf':[.5,1.]}},{})
    model=OriginalV2(hazard('XSHG'),hidden,{'official_sse_text_sha256':'text'},{},10)
    expected=model.estimate(f)
    for workers in (4,16):
        pd.testing.assert_frame_equal(expected,model.estimate(f,workers=workers,batch_rows=128),check_exact=True)
    columnar=model.estimate(f,workers=4,batch_rows=128,columnar=True)
    for name in ('sample_quantity','sample_limit_conditional_L','sample_hidden_remainder','sample_type_feasible'):
        assert np.array_equal(np.asarray(expected[name].tolist()),np.asarray(columnar[name].tolist()))
    for name in ('type_probability_lower','type_probability_upper'):
        assert np.array_equal(np.asarray(expected[name].tolist()),np.asarray(columnar[name].tolist()))


def test_reference_changes_only_survival_above_cut_and_tiny_hazards_resolve_ticks():
    a=hazard('XSHG');b=hazard('XSHE',.2);h=TailReferenceHazard(a,b,3)
    x=np.zeros((5,len(FEATURES)));k=np.array([0,1,3,4,5])
    assert np.allclose(np.exp(h.log_survival(k,x)),[1,.9,.9**3,.9**3*.8,.9**3*.8**2])
    a.intercept[:]=-40;b.intercept[:]=-40
    assert h.conditional_quantile(.9,np.array([1000]),np.array([1009]),x[:1])[0]==1008


def test_v2_identity_includes_rules_models_training_dates_seed_and_unique_namespace():
    hidden=HiddenRemainder('XSHG',('2024-01-02',),np.zeros(9),np.ones(9),np.zeros(10),{}, {},{})
    m=OriginalV2(hazard('XSHG'),hidden,{'official_sse_text_sha256':'text','catalog_sha256':'rules'}, {'input':'data'},5)
    identity=m.identity()
    assert identity['cache_namespace']=='original-order-v2-research'
    assert identity['seed']==20261013 and identity['m']==20
    assert OriginalV2.from_dict(m.to_dict()).parameter_hash==m.parameter_hash
    ref_hidden=HiddenRemainder('XSHE',('2024-01-02',),np.zeros(9),np.ones(9),np.zeros(10),{}, {},{})
    ref=OriginalV2(hazard('XSHE'),ref_hidden,{}, {},5)
    assert m.identity(reference=ref)['model_parameter_sha256']!=identity['model_parameter_sha256']


def test_reference_tail_uses_each_order_cohort_cut():
    h=TailReferenceHazard(hazard('XSHG'),hazard('XSHE',.2),np.array([0,2,5]))
    survival=np.exp(h.log_survival(np.full(3,4),np.zeros((3,len(FEATURES)))))
    assert np.allclose(survival,[.8**4,.9**2*.8**2,.9**4])
    h=TailReferenceHazard(hazard('XSHG',.01),hazard('XSHE',.9),np.array([2,4]))
    assert h.conditional_mode(np.zeros(2,int),np.full(2,8),np.zeros((2,len(FEATURES)))).tolist()==[2,4]


def test_scenarios_preserve_conditional_price_distribution_across_hidden_outcomes():
    n=4096
    f=pd.DataFrame({name:np.zeros(n) for name in FEATURES})
    f=f.assign(market='XSHG',date='2024-01-02',code='600000',channel_no=1,order_id=np.arange(n),
               active=True,side='B',board='main',seconds=10,episode_complete=True,exhausted=True,
               executed=100,residual_qty=0,proof_qty=-1,types=3,lower_k=0,upper_k=9,
               opposite_best=1000,log_price_tick=np.log(1000),seconds_0_30=1,levels=1,
               limit_lower=1000,limit_upper=1009,qty_lower=100,qty_upper=1000000,worst_price=1000,
               source_status='complete')
    f['opposite_quantities']=[[100] for _ in range(n)]
    coefficient=np.zeros(10);coefficient[0]=-np.log(2)
    hidden=HiddenRemainder('XSHG',('2024-01-02',),np.zeros(9),np.ones(9),coefficient,
                          {'main|2|0|1':{'stop':1,'continue':1}},
                          {'main|all':{'values':[100],'cdf':[1]}},{})
    m=OriginalV2(hazard('XSHG',1e-12),hidden,{'official_sse_text_sha256':'text'},{},10)
    result=m.estimate(f)
    price=np.array(result.sample_limit_conditional_L.tolist()).ravel()
    remainder=np.array(result.sample_hidden_remainder.tolist()).ravel().astype(bool)
    assert abs(remainder.mean()-.5)<.01
    assert abs(price[remainder].mean()-price[~remainder].mean())<.15
    assert abs(np.corrcoef(price,remainder)[0,1])<.05


def test_all_twenty_draws_preserve_proved_original_attributes():
    from algobench.sse_order_research import project_stock_day
    from algobench.sse_truth_mask import ORDER_COLUMNS,TRADE_COLUMNS,CANCEL_COLUMNS
    o=pd.DataFrame([(1,1,'600001',100,2.5,'2024-01-02 09:20:00','S',1,'L'),
                    (2,1,'600001',100,2.49,'2024-01-02 09:20:01','B',2,'L'),
                    (5,1,'600001',100,2.60,'2024-01-02 09:30:01','B',3,'L')],
                   columns=[c for c in ORDER_COLUMNS if c!='received_time'])
    t=pd.DataFrame([(4,1,'600001',100,2.5,'2024-01-02 09:30:01','B',3,1)],
                   columns=[c for c in TRADE_COLUMNS if c!='received_time'])
    c=pd.DataFrame(columns=[c for c in CANCEL_COLUMNS if c!='received_time'])
    f,d=project_stock_day(o,t,c,market='XSHG',date='2024-01-02',code='600001')
    hidden=HiddenRemainder('XSHG',('2024-01-02',),np.zeros(9),np.ones(9),np.zeros(10),{}, {},{})
    m=OriginalV2(hazard('XSHG'),hidden,{'official_sse_text_sha256':'text'}, {'input':'data'},5)
    result=m.estimate(f)
    assert d['status']=='complete' and len(result)==1
    assert result.sample_limit_conditional_L.iloc[0]==[260]*20
    assert result.sample_quantity.iloc[0]==[200]*20
    assert result.sample_type_feasible.iloc[0]==[1]*20
    assert result.type_point.iloc[0]=='L' and result.type_probability_identified.iloc[0]
    assert result.observed_exact_stop_ceiling.iloc[0]==5
    seller=f.assign(side='S',proof_qty=-1,proof_type='',residual_qty=0,residual_price=-1,types=3,
                    lower_k=0,upper_k=5,opposite_best=250,limit_lower=245,limit_upper=250)
    estimated=m.estimate(seller)
    assert estimated.sample_quantity.iloc[0]==[-1]*20 and estimated.quantity_point_kind.iloc[0]=='unknown'
    assert estimated.sample_hidden_remainder.iloc[0]==[-1]*20
    assert estimated.quantity_estimate_unavailable.iloc[0] and not estimated.limit_estimate_unavailable.iloc[0]
