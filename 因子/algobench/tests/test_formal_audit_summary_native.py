import os
import struct

import numpy as np
import pytest

from algobench.formal_audit_summary_native import load_audit_summary_library
from algobench.formal_raw_consensus_audit import _value_summary_python


@pytest.fixture
def native():
    manifest = os.environ.get('SIRUI_AUDIT_SUMMARY_NATIVE_MANIFEST')
    if not manifest:
        pytest.skip('explicit frozen audit-summary build required')
    return load_audit_summary_library(manifest)


def bits(value):
    if isinstance(value,dict):
        return tuple((key,bits(item)) for key,item in value.items())
    if isinstance(value,float):
        return struct.pack('<d',value)
    return value


@pytest.mark.parametrize('count', [0,1,2,3,7,8,31,127,128,129,1024,2049])
@pytest.mark.parametrize('kind', ['constant','random','nonfinite','reverse'])
def test_native_quantiles_and_numpy_sorted_sum_are_bit_identical(native,count,kind):
    values = np.random.default_rng(908+count).normal(size=count)
    if kind=='constant':values[:]=.25
    elif kind=='nonfinite':values[::5]=np.nan;values[1::7]=np.inf
    elif kind=='reverse':values=values[::-1]
    assert bits(native.summary(values)) == bits(_value_summary_python(values))


def test_native_summary_preserves_signed_zero_extremes_and_histogram_reference(native):
    for values in (np.array([0.,-0.,0.,1.]),np.array([-1.7e308,1.7e308,1.,0.]),
            np.array([np.nan,np.inf,-np.inf]),np.arange(24.).reshape(6,4)):
        with np.errstate(all='ignore'):
            assert bits(native.summary(values)) == bits(_value_summary_python(values))
    values=np.array([0.,.01,.5,1.,np.nan])
    assert native.summary(values,histogram_domain=(0.,1.)) == _value_summary_python(values,histogram_domain=(0.,1.))
