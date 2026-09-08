import numpy as np
import pandas as pd
import pytest

from algobench.depth_match_evaluation import average_ranks,centered_corr,nw_summary,deciles,ols,evaluate_frames,LABEL
from algobench.depth_match_registry import depth_match_columns


def test_independent_average_ranks_and_ties():
    np.testing.assert_array_equal(average_ranks(np.array([3.,1.,1.,2.])),[4,1.5,1.5,3])
    np.testing.assert_array_equal(deciles(np.array([1.,1.,1.,2.])),[5,5,5,10])
    assert np.isnan(centered_corr(np.ones(3),np.arange(3)))
    assert np.isnan(ols(np.ones(3),np.arange(3))['beta'])
    assert ols(np.arange(5),2+3*np.arange(5))['beta']==3


def test_nw_matches_direct_bartlett():
    x=np.array([1.,3.,2.,5.,-1.]);u=x-x.mean()
    expected=np.sqrt((u@u+u[1:]@u[:-1])/len(x)**2)
    assert nw_summary(x)['nw_se']==pytest.approx(expected)
    assert np.isnan(nw_summary([1.,2.])['nw_se'])


def frames():
    p=[];l=[]
    for day in ['2024-01-02','2025-01-02','2026-06-30']:
        for i in range(40):
            p.append(dict(date=day,code=f'{i:06d}',**{c:float(i//2)/20 for c in depth_match_columns()}))
            l.append(dict(date=day,code=f'{i:06d}',**{LABEL:(i-20)/1000}))
    return pd.DataFrame(p),pd.DataFrame(l)


def test_complete_evaluation_audit_and_group_conservation():
    p,l=frames();out=evaluate_frames(p,l)
    assert out['independent_ic_audit']['passed']
    assert out['independent_ic_audit']['attempts']==72
    assert out['decile_daily'].groupby(['date','formal_column']).n.sum().eq(40).all()
    assert out['daily_ic'].pearson_ic.gt(.99).all()
    assert len(out['ols'])==24
    assert out['period_summary'].period.eq('2026H1').any()
    spread=out['decile_spread'];assert spread.spread.gt(0).all()


def test_label_key_alignment_fails_closed():
    p,l=frames()
    for bad in (l.iloc[:-1],pd.concat([l,l.iloc[:1]])):
        with pytest.raises(ValueError,match='key'):evaluate_frames(p,bad)


def test_small_constant_and_missing_statuses():
    p,l=frames();p.loc[p.date.eq('2024-01-02'),list(depth_match_columns())]=0.
    l.loc[l.date.eq('2025-01-02'),LABEL]=np.nan
    result=evaluate_frames(p,l)
    audit=result['independent_ic_audit']
    assert audit['status_counts']['constant']==24
    assert audit['status_counts']['missing']==24
    assert audit['passed']
