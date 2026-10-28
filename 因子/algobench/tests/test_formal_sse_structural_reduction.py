import numpy as np
import pytest
from algobench.formal_sse_structural_reduction import support_memory_admission,reduce_support
from algobench.formal_calibration_quantiles import WeightedSupportRun,right_continuous_quantiles


def test_admission_covers_all_date_sources_and_largest_decoded_batch():
    days=[[dict(kind='support',name='x',length=10,offset=0),
        dict(kind='stock',name='x',length=30,offset=10)],
        [dict(kind='support',name='x',length=20,offset=0)]]
    assert support_memory_admission(iter(days),('x',))=={'x':48*30+2*16*40+512*1024**2}
    with pytest.raises(ValueError,match='inventory'):
        support_memory_admission(days,('x','missing'))
    with pytest.raises(ValueError,match='duplicate'):
        support_memory_admission([days[0]+[days[0][0]]],('x',))


def test_support_worker_keeps_exact_quantile_and_quality_reducer(monkeypatch):
    import build_open5m_selected_date_calibration_result as reference
    run=WeightedSupportRun(np.array([1.,2.,4.]),np.array([.25,.5,.25]),4)
    coverage=dict(eligible_observations=4,eligible_dates=2,support_count=3)
    monkeypatch.setattr(reference,'_global_support',lambda rows,name:(run,coverage))
    name,quantiles,quality,timing=reduce_support(([],'lambda42.best_R',0,None))
    assert name=='lambda42.best_R'
    assert quantiles==right_continuous_quantiles([run],(.01,.05,.1))
    assert quality==reference._support_quality(run,coverage)


def test_depth_job_reserves_source_groups_and_reuses_the_existing_hierarchy(monkeypatch):
    import build_open5m_selected_date_calibration_result as reference
    descriptors=[[dict(name='f85.two_sided_best_depth',kind='support',offset=0,length=4),
        dict(name='f85.two_sided_best_depth',kind='stock',offset=4,length=7)]]
    admitted=support_memory_admission(descriptors,('f85.two_sided_best_depth',),include_depth=True)
    assert admitted['__depth__']==128*7+96*7+512+2*16*11+512*1024**2
    expected={'stock_metadata':{'600000':{'board':'Main'}},'group_scales':{'global':1.}}
    def depth(rows,name,*,include_stock_scales):
        assert name=='f85.two_sided_best_depth' and include_stock_scales is False
        return expected
    monkeypatch.setattr(reference,'_depth_statistics',depth)
    name,quantiles,actual,timing=reduce_support(([],'__depth__',0,None))
    assert name=='__depth__' and quantiles is None and actual is expected
