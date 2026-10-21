"""已认证频道后继可提前交付；整日验证仍控制签收。"""
from pathlib import Path
import sys
from dataclasses import replace

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parent))
from test_channel_closed_calibration_inputs import source_items
from snapshot.query_plan import QueryPlan
from snapshot.replay.inputs import iter_channel_closed_inputs, closure_evidence_identity


def test_independent_stock_preparation_overlaps_remaining_queries_with_identical_evidence(monkeypatch):
    import snapshot.query_plan as gateway
    source=source_items()[::-1]
    trace=[]
    def read(*args,**kwargs):
        for item in source:
            trace.append(item.code)
            yield item
    monkeypatch.setattr(gateway,'iter_raw_day_by_code',read)
    plan=QueryPlan.for_research('2026-06-30',['000001','000002'],tables=('order','trade','cancel'),
        data_time_upper_bound='2026-06-30 09:35:00')
    reference={item.code:item for item in iter_channel_closed_inputs(plan)}
    trace.clear()
    stream=iter_channel_closed_inputs(plan,overlap_preparation=True,early_row_limit=500000,arrow_threads=4)
    first=next(stream)
    assert first.code=='000002' and trace==['000002']
    actual=[first,*stream]
    assert trace==['000002','000001']
    for item in actual:
        assert closure_evidence_identity(item.channel_closure_evidence)==closure_evidence_identity(reference[item.code].channel_closure_evidence)


def test_large_stock_waits_for_full_extraction_before_scheduling_shards(monkeypatch):
    import snapshot.query_plan as gateway
    source=source_items()[::-1];trace=[]
    def read(*args,**kwargs):
        for item in source:
            trace.append(item.code)
            yield item
    monkeypatch.setattr(gateway,'iter_raw_day_by_code',read)
    plan=QueryPlan.for_research('2026-06-30',['000001','000002'],tables=('order','trade','cancel'),
        data_time_upper_bound='2026-06-30 09:35:00')
    stream=iter_channel_closed_inputs(plan,overlap_preparation=True,early_row_limit=1)
    next(stream)
    assert trace==['000002','000001']


def test_later_global_conflict_still_prevents_a_complete_input_date(monkeypatch):
    import snapshot.query_plan as gateway
    source=source_items()[::-1]
    bad=source[0].order.copy();bad['qty']+=1
    source.append(replace(source[0],order=bad))
    monkeypatch.setattr(gateway,'iter_raw_day_by_code',lambda *a,**kw:iter(source))
    plan=QueryPlan.for_research('2026-06-30',['000001','000002'],tables=('order','trade','cancel'),
        data_time_upper_bound='2026-06-30 09:35:00')
    stream=iter_channel_closed_inputs(plan,overlap_preparation=True,early_row_limit=500000)
    assert next(stream).code=='000002'
    with pytest.raises(ValueError,match='conflicting'):
        list(stream)


def test_contiguous_channel_tail_requires_every_intermediate_native_sequence():
    import numpy as np
    import snapshot.replay.inputs as inputs
    diagnostics = {'source_day': '2026-06-30'}
    native = {(1, 4): (10, 20), (1, 6): (0, 0)}
    assert inputs._contiguous_channel_evidence(1, 3, (10, 20), native, diagnostics) is None
    native[(1, 5)] = (10, 30)
    proof = inputs._contiguous_channel_evidence(1, 3, (10, 20), native, diagnostics)
    np.testing.assert_array_equal(proof.channels[1], [[5, 10, 30], [6, 0, 0]])
    assert proof.successor(1, 3, 10) == 6
    assert proof.successor(1, 3, 20) == 5
    assert not proof.channels[1].flags.writeable


def test_certified_terminal_stock_is_delivered_before_next_page(monkeypatch):
    import snapshot.query_plan as gateway
    import snapshot.replay.inputs as inputs
    from snapshot.query_plan import RawCodeFrames
    source = source_items()
    source.append(RawCodeFrames(source[0].date, '000003',
        *(getattr(source[0], name).iloc[:0] for name in ('order', 'trade', 'cancel'))))
    trace = []
    def read(*args, **kwargs):
        for item in source:
            trace.append(item.code)
            yield item
    monkeypatch.setattr(gateway, 'iter_raw_day_by_code', read)
    monkeypatch.setattr(inputs, '_EARLY_CHANNEL_BATCH', 1)
    plan = QueryPlan.for_research(source[0].date, ['000001', '000002', '000003'],
        tables=('order', 'trade', 'cancel'), data_time_upper_bound=source[0].date+' 09:35:00')
    expected = {item.code: item for item in iter_channel_closed_inputs(plan)}
    trace.clear()
    stream = iter_channel_closed_inputs(plan, overlap_preparation=True, early_row_limit=500000)
    first, second = next(stream), next(stream)
    assert {first.code, second.code} == {'000001', '000002'}
    assert trace == ['000001', '000002']
    actual = [first, second, *stream]
    for item in actual:
        assert closure_evidence_identity(item.channel_closure_evidence) == closure_evidence_identity(expected[item.code].channel_closure_evidence)
