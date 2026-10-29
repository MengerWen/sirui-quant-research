import os
import sys

import numpy as np
import pytest

from algobench.formal_event_identity_native import load_event_identity_library
from algobench.formal_impacts import _grouped_trigger_order_ids_python


@pytest.fixture
def native():
    manifest = os.environ.get('SIRUI_EVENT_IDENTITY_NATIVE_MANIFEST')
    if not manifest:
        pytest.skip('explicit frozen event-identity build required')
    return load_event_identity_library(manifest)


def test_grouped_ids_keep_first_occurrence_and_exact_python_integers(native):
    ids = np.array([7,7,-2,7,0,2**63-1,-2**63,0,5],dtype=np.int64)
    starts,stops = np.array([0,4,5,9],dtype=np.int64),np.array([4,5,9,9],dtype=np.int64)
    expected = _grouped_trigger_order_ids_python(ids,starts,stops)
    actual = native.grouped_order_ids(ids,starts,stops)
    assert actual.dtype == expected.dtype and actual.tolist() == expected.tolist()
    assert all(type(value) is int for group in actual for value in group)
    assert all(type(group) is tuple for group in actual)


def test_grouped_ids_support_empty_and_strided_buffers_with_balanced_refs(native):
    assert native.grouped_order_ids(*(np.empty(0,dtype=np.int64) for _ in range(3))).shape == (0,)
    ids = np.arange(70,dtype=np.int64)[::-2]
    starts,stops = np.array([0,2,4],dtype=np.int64),np.array([2,4,30],dtype=np.int64)
    expected = _grouped_trigger_order_ids_python(ids,starts,stops)
    before = sys.getrefcount(None)
    for _ in range(100):
        assert native.grouped_order_ids(ids,starts,stops).tolist() == expected.tolist()
    assert sys.getrefcount(None) == before
