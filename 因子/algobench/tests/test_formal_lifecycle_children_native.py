import os
import sys
import gc

import numpy as np
import pandas as pd
import pytest

from algobench.formal_lifecycle_accel import materialize_lifecycle_children_python
from algobench.formal_lifecycle_children_native import load_lifecycle_children_library


@pytest.fixture
def native():
    path = os.environ.get('SIRUI_LIFECYCLE_CHILDREN_NATIVE_MANIFEST')
    if not path:
        pytest.skip('explicit frozen lifecycle-child build required')
    return load_lifecycle_children_library(path)


def inputs(selected):
    size=19
    zeros=np.zeros(size,dtype=np.int64)
    trades=np.arange(2,11,dtype=np.int64)
    cancels=np.arange(11,size,dtype=np.int64)
    bid,ask,owner=zeros.copy(),np.ones(size,dtype=np.int64),zeros.copy()
    owner[::2]=2
    aggressors=np.full(size,-1,dtype=np.int64)
    aggressors[trades[::2]]=0
    target=np.full(3,-1,dtype=np.int64)
    target[selected]=np.arange(len(selected))
    return dict(selected_count=len(selected),target=target,trade_pos=trades,cancel_pos=cancels,
        bid=bid,ask=ask,owner=owner,aggressors=aggressors,
        seq=np.arange(size,dtype=np.int64)+2**40,quantities=np.arange(size,dtype=np.int64)+2**40,
        prices=np.arange(size,dtype=np.int64)+12300,ids=np.arange(3,dtype=np.int64)+2**53,
        before=np.arange(size*2,dtype=np.int64).reshape(size,2)+2**40,
        after=np.arange(size*2,dtype=np.int64).reshape(size,2),reason_codes=(np.arange(size)%9).astype(np.int8),
        timestamps=[pd.Timestamp('2026-03-19 09:30:00')+pd.Timedelta(nanoseconds=i) for i in range(size)],
        side=np.array(['B','S',''],dtype=object),
        vendor_trade=[None,'B','S','N','X','','B','S','N'],vendor_cancel=[None,'B','S','N','X','','B','S'])


def test_python_child_materializer_preserves_vendor_categories_and_roles():
    trades,cancels=materialize_lifecycle_children_python(**inputs([0,1,2]))
    assert list(map(len,trades))==[9,9,0]
    assert list(map(len,cancels))==[4,0,4]
    assert [row['side_role'] for row in trades[0]]==['bid']*9
    assert [row['side_role'] for row in trades[1]]==['ask']*9
    assert [row['vendor_agrees_formal'] for row in trades[0]]==[
        'vendor_missing','formal_undetermined','disagree','vendor_n','vendor_missing',
        'vendor_missing','agree','formal_undetermined','vendor_n']


@pytest.mark.parametrize('selected', [[],[0],[1],[2],[0,1,2]])
def test_native_children_preserve_types_values_keys_and_event_order(native,selected):
    arguments=inputs(selected)
    before=materialize_lifecycle_children_python(**arguments)
    after=native.materialize(**arguments)
    assert before==after
    for left,right in zip(before,after,strict=True):
        for old,new in zip(left,right,strict=True):
            for expected,actual in zip(old,new,strict=True):
                assert tuple(expected)==tuple(actual)
                assert [(key,type(value)) for key,value in expected.items()]==[(key,type(value)) for key,value in actual.items()]
                assert actual['ts'] is arguments['timestamps'][int(actual['seq']-2**40)]


def test_native_children_release_borrowed_timestamps_and_vendors(native):
    arguments=inputs([0,1,2])
    native.materialize(**arguments)
    watched=(arguments['timestamps'][2],arguments['side'][0],native.keys[0])
    before=[sys.getrefcount(value) for value in watched]
    for _ in range(100):
        result=native.materialize(**arguments)
        del result
    gc.collect()
    assert before==[sys.getrefcount(value) for value in watched]
