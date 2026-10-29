import os
import sys

import numpy as np
import pandas as pd
import pytest

from algobench.formal_trade_payload_native import load_trade_payload_library
from algobench.formal_scorers import _native_execution_event_arrays_python
from algobench.formal_chains import _aggressive_trade_summaries_python


@pytest.fixture
def native():
    manifest = os.environ.get('SIRUI_TRADE_PAYLOAD_NATIVE_MANIFEST')
    if not manifest:
        pytest.skip('explicit frozen trade-payload build required')
    return load_trade_payload_library(manifest)


def event(seq=1, qty=7, owner=1, **extra):
    return dict(seq=seq, qty=qty, ts=pd.Timestamp('2026-03-19 09:30:00.123456789'),
        formal_aggressor_determined=True, formal_aggressor_order_id=owner, **extra)


def test_execution_arrays_exact_int64_and_timestamp_values(native):
    events = [event(seq=i-93, qty=2**62+i) for i in range(193)]
    before = _native_execution_event_arrays_python(events)
    after = native.execution_arrays(events)
    assert all(a.dtype == b.dtype and a.tobytes() == b.tobytes() for a,b in zip(before,after))


@pytest.mark.parametrize('field,value', [('qty', 2.5), ('qty', 2**70), ('seq', True),
    ('ts', pd.Timestamp('2026-03-19', tz='UTC'))])
def test_execution_arrays_decline_noncanonical_values(native, field, value):
    events = [event() for _ in range(128)]
    events[-1][field] = value
    assert native.execution_arrays(events) is None


def test_aggressive_summary_preserves_stable_order_zero_quantities_and_borrowed_refs(native):
    a,b,c = event(seq=7,qty=0),event(seq=1),event(seq=7,qty=3)
    ignored = event(owner=2)
    ignored['qty'] = object()
    frame = pd.DataFrame(dict(order_id=np.array([1,2,3],dtype=np.int64),
        trade_events=[[a,b,c,ignored],[],[dict(event(owner=3),qty=-1)]]))
    before = _aggressive_trade_summaries_python(frame)
    after = native.aggressive_summaries(frame)
    assert before[0].tobytes() == after[0].tobytes()
    assert before[1].tobytes() == after[1].tobytes()
    assert after[2][0] is b and after[3][0] is c
    del before,after
    watched = [sys.getrefcount(value) for value in (a,b,c,frame.trade_events.iloc[0])]
    for _ in range(31):
        native.aggressive_summaries(frame)
    assert watched == [sys.getrefcount(value) for value in (a,b,c,frame.trade_events.iloc[0])]


@pytest.mark.parametrize('qty', [0.5, 2**53+1, np.int64(4)])
def test_aggressive_summary_declines_quantity_without_exact_integer_total(native, qty):
    frame = pd.DataFrame(dict(order_id=np.array([1],dtype=np.int64),trade_events=[[event(qty=qty)]]))
    assert native.aggressive_summaries(frame) is None
