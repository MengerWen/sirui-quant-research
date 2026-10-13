import numpy as np
import pandas as pd
from algobench.sse_hidden_remainder_model import fit_hidden_remainder,HiddenRemainder,groups


def observations():
    rows=[]
    for i in range(600):
        rare=i<200;stop=(i%20==0) if rare else (i%4==0)
        depth=137 if rare else 100
        rows.append(dict(market='XSHG',date='2024-01-02',code='600000',channel_no=1,order_id=i,
                         active=True,side='B',episode_complete=True,board='main',growth_board=0,
                         log_price_tick=np.log(1000),seconds_0_30=1,seconds_30_60=0,seconds_60_120=0,seconds=10,
                         opposite_quantities=[depth],executed=depth,residual_qty=0 if stop else 200-depth,
                         exhausted=True,proof_qty=-1 if stop else 200,levels=1))
    return pd.DataFrame(rows)


def test_rare_depth_transport_and_excess_are_exchange_specific():
    f=observations();m=fit_hidden_remainder(f,market='XSHG',fitting_dates=['2024-01-02'])
    p=m.probability(f)
    assert np.all(p[:200:20]==1)
    assert abs(p[200]-0.05/0.95*3)<0.001
    assert np.all(p[f.residual_qty.gt(0)]==0)
    assert m.excess_quantile(f.iloc[[200]],.5)[0]==100
    assert HiddenRemainder.from_dict(m.to_dict()).parameter_hash==m.parameter_hash


def test_unidentified_sell_side_remains_unknown_and_holdout_fit_is_rejected():
    import pytest
    f=observations();m=fit_hidden_remainder(f,market='XSHG',fitting_dates=['2024-01-02'])
    sells=f.iloc[[200]].assign(side='S')
    assert np.isnan(m.probability(sells)[0])
    with pytest.raises(ValueError,match='training dates'):
        fit_hidden_remainder(f,market='XSHG',fitting_dates=['2026-01-05'])


def test_no_observed_stop_density_keeps_new_stop_probability_unknown():
    f=observations();m=fit_hidden_remainder(f,market='XSHG',fitting_dates=['2024-01-02'])
    for counts in m.density.values():counts['stop']=0
    assert np.isnan(m.probability(f.iloc[[200]])[0])


def test_proved_quantity_fixes_hidden_remainder_probability():
    f=observations();m=fit_hidden_remainder(f,market='XSHG',fitting_dates=['2024-01-02'])
    exact=f.iloc[[200,204]].copy();exact['proof_qty']=[100,200]
    assert np.array_equal(m.probability(exact),[0.,1.])


def test_price_cohorts_respect_exact_tick_boundaries():
    ticks=np.array([499,500,999,1000,1999,2000,4999,5000])
    f=pd.DataFrame(dict(board=['main']*len(ticks),log_price_tick=np.log(ticks),seconds=10))
    assert groups(f,np.ones(len(ticks),int))==[f'main|{p}|0|1' for p in [0,1,1,2,2,3,3,4]]


def test_insufficient_rare_variation_preserves_unknown_rates_and_visible_distribution():
    f=observations();f=f.loc[(f.index>=200)|(f.residual_qty>0)].reset_index(drop=True)
    m=fit_hidden_remainder(f,market='XSHG',fitting_dates=['2024-01-02'])
    assert not m.optimizer['identified'] and m.optimizer['fit_status']=='unidentified'
    ambiguous=f.loc[f.residual_qty.eq(0)]
    assert np.isnan(m.probability(ambiguous)).all()
    assert m.excess_quantile(ambiguous.iloc[:1],.5)[0]==100
