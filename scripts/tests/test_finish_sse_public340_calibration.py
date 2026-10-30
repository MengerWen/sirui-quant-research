from pathlib import Path
import sys

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import finish_sse_public340_calibration as job


def descriptors(stock_counts=(100,200), unions=(25,50)):
    return [[dict(kind='stock',name=job.DEPTH,length=stock,offset=0),
        dict(kind='support',name=job.DEPTH,length=union,offset=stock)]
        for stock,union in zip(stock_counts,unions)]


def test_daily_group_budget_preserves_original_overheads_and_other_axes():
    original = job.reduction.support_memory_admission
    rows = descriptors()
    prior = original(rows,[job.DEPTH],include_depth=True)
    evidence = {}
    result = job.daily_group_admission(iter(rows),[job.DEPTH],include_depth=True,evidence=evidence)
    assert result[job.DEPTH]==prior[job.DEPTH]
    assert result['__depth__']==128*75+96*200+512*2+2*16*250+512*1024**2
    assert evidence['counts']==dict(stock_items=300,daily_global_items=75,dates=2)
    assert job.daily_group_admission(rows,[job.DEPTH])==original(rows,[job.DEPTH])


@pytest.mark.parametrize('unions',[(0,50),(101,50),(-1,50)])
def test_daily_group_budget_rejects_invalid_support_union(unions):
    with pytest.raises(ValueError,match='daily depth union'):
        job.daily_group_admission(descriptors(unions=unions),[job.DEPTH],include_depth=True)


def test_daily_group_budget_retains_original_descriptor_inventory_validation():
    with pytest.raises(ValueError,match='inventory differs'):
        job.daily_group_admission(descriptors(),[job.DEPTH,'missing'],include_depth=True)


def test_admission_context_restores_original_on_numeric_failure():
    original = job.reduction.support_memory_admission
    with pytest.raises(RuntimeError,match='numeric failed'):
        with job.depth_admission({}):
            raise RuntimeError('numeric failed')
    assert job.reduction.support_memory_admission is original


def test_admission_context_requires_single_fixed_sse_call():
    original = job.reduction.support_memory_admission
    with pytest.raises(ValueError,match='fixed SSE'):
        with job.depth_admission({}):
            job.reduction.support_memory_admission([],['other'],include_depth=True)
    assert job.reduction.support_memory_admission is original
    with pytest.raises(ValueError,match='not consumed'):
        with job.depth_admission({}):
            pass
    assert job.reduction.support_memory_admission is original
