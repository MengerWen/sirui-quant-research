"""只提前交付不依赖频道后继的普通股票；整日验证仍控制签收。"""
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
