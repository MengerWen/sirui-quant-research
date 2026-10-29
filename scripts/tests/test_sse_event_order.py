import os

import numpy as np
import pandas as pd
import pytest

import _bootstrap
from snapshot.event_order import event_order_execution,stable_event_sort
from algobench.formal_sse_event_order_native import load_sse_event_order


def test_integer_order_provider_preserves_ties_and_scope_restoration():
    frame=pd.DataFrame(dict(channel_no=[2,1,1,2],seq=[1,2,2,0],payload=['a','b','c','d']))
    expected=frame.sort_values(['channel_no','seq'],kind='mergesort').reset_index(drop=True)
    class Provider:
        def order(self,*arrays):return np.array([1,2,3,0])
    with pytest.raises(RuntimeError),event_order_execution(Provider()):
        pd.testing.assert_frame_equal(stable_event_sort(frame),expected)
        raise RuntimeError('later collection failed')
    pd.testing.assert_frame_equal(stable_event_sort(frame),expected)


@pytest.mark.parametrize('dtype',['float64','Int64'])
def test_non_native_integer_domains_use_the_existing_sort(dtype):
    frame=pd.DataFrame(dict(channel_no=pd.Series([2,None,1],dtype=dtype),seq=[2,0,1]))
    class Provider:
        def order(self,*arrays):raise AssertionError('unsupported dtype dispatched')
    with event_order_execution(Provider()):
        pd.testing.assert_frame_equal(stable_event_sort(frame),
            frame.sort_values(['channel_no','seq'],kind='mergesort').reset_index(drop=True))


def test_frozen_native_order_matches_multicolumn_stable_sort():
    path=os.environ.get('SIRUI_SSE_EVENT_ORDER_MANIFEST')
    if not path:pytest.skip('requires the frozen Linux event-order library')
    provider=load_sse_event_order(path)
    rng=np.random.default_rng(19)
    for size in [0,1,10,1000]:
        frame=pd.DataFrame(dict(channel_no=rng.integers(-3,4,size,dtype=np.int64),
            seq=rng.choice(np.array([-(2**63),-2,0,3,2**63-1],dtype=np.int64),size),payload=np.arange(size)))
        expected=stable_event_sort(frame)
        with event_order_execution(provider):
            pd.testing.assert_frame_equal(stable_event_sort(frame),expected,check_exact=True)


@pytest.mark.parametrize('failed',[False,True])
def test_stock_worker_selects_its_event_provider_and_restores_after_exit(monkeypatch,failed):
    import run_sse_public340_calibration as job
    from algobench import formal_sse_event_order_native as native
    frame=pd.DataFrame(dict(channel_no=[2,1,1],seq=[1,2,2],code=['000001']*3))
    expected=stable_event_sort(frame)
    observed=[]
    class Provider:
        def order(self,*arrays):
            observed.append(True)
            return np.array([1,2,0])
    monkeypatch.setattr(native,'load_sse_event_order',lambda path:Provider())
    monkeypatch.setattr(job,'STATE',dict(event_order_build='frozen-event-build'))
    monkeypatch.setattr(job,'profile_worker_call',lambda phase,function,*args:function(*args))
    def collect(code):
        pd.testing.assert_frame_equal(stable_event_sort(frame),expected)
        if failed:raise RuntimeError('collection failed')
        return dict(code=code,status='ok')
    monkeypatch.setattr(job,'stock_worker',collect)
    if failed:
        with pytest.raises(RuntimeError,match='collection failed'):
            job.measured_stock_worker('600000')
    else:
        assert job.measured_stock_worker('600000')['status']=='ok'
    pd.testing.assert_frame_equal(stable_event_sort(frame),expected)
    assert len(observed)==1
