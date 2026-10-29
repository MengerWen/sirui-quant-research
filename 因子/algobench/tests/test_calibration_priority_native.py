import os
import numpy as np
import pandas as pd
import pytest
from algobench.formal_calibration_priority_native import load_calibration_priority
from algobench.formal_structural_calibration import build_f16_priority_primitives


@pytest.fixture(scope='module')
def native():
    path=os.environ.get('SIRUI_TEST_CALIBRATION_PRIORITY_BUILD')
    if not path:pytest.skip('requires the frozen calibration priority build')
    return load_calibration_priority(path)


def inputs(dtype):
    edges=pd.DataFrame(dict(cancel_order_id=[1,2,1,9,4,5],cancel_seq=[10,20,10,30,40,50],
        replacement_order_id=[3,4,3,5,6,7],directed_price_change_ticks=[0.,2.,-1.,0.,0.,np.inf]))
    cancel=pd.DataFrame(dict(action_order_id=[1,2,1,4,5],seq=[10,20,10,40,50],
        qty_ahead_pre=[120.,30.,100.,-0.,np.nan]))
    orders=pd.DataFrame(dict(action_order_id=[3,4,3,6,7],qty_ahead_pre=[25.,pd.NA,90.,1.,np.inf]))
    for frame,names in ((edges,('cancel_order_id','cancel_seq','replacement_order_id')),
            (cancel,('action_order_id','seq')),(orders,('action_order_id',))):
        for name in names:frame[name]=frame[name].astype(dtype)
    if dtype=='Int64':edges.loc[3,'replacement_order_id']=pd.NA
    return edges,cancel,orders


@pytest.mark.parametrize('dtype',['int64','float64','Int64'])
def test_native_priority_retains_duplicate_precedence_missing_values_and_signed_zero(native,dtype):
    args=inputs(dtype)
    expected=build_f16_priority_primitives(*args)
    actual=native.primitives(*args)
    assert actual is not None
    for name in expected.__dataclass_fields__:
        left,right=getattr(expected,name),getattr(actual,name)
        assert left.dtype==right.dtype and left.shape==right.shape and left.tobytes()==right.tobytes()


def test_priority_keeps_scalar_domains_on_python(native):
    edges,cancel,orders=inputs('int64')
    edges.loc[0,'cancel_order_id']=2**53+3
    assert native.primitives(edges,cancel,orders) is None
    edges,cancel,orders=inputs('int64')
    assert native.primitives(edges.astype({'cancel_seq':object}),cancel,orders) is None


def test_priority_execution_keeps_reference_fallback_and_restores_market_scope(native):
    from algobench.formal_calibration_priority_native import calibration_priority_execution,current_calibration_priority
    arguments=inputs('int64')
    arguments[0].loc[0,'cancel_order_id']=2**53+3
    expected=build_f16_priority_primitives(*arguments)
    with calibration_priority_execution(os.environ['SIRUI_TEST_CALIBRATION_PRIORITY_BUILD']):
        assert current_calibration_priority() is native
        actual=build_f16_priority_primitives(*arguments)
        for name in expected.__dataclass_fields__:
            assert getattr(expected,name).tobytes()==getattr(actual,name).tobytes()
    assert current_calibration_priority() is None
