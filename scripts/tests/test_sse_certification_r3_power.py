"""Power injections preserve their registered scope and structural conditions."""
from pathlib import Path
import sys
import pandas as pd

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import run_sse_certification_r3_power as power


def source():
    return pd.DataFrame([dict(seq=i+1,etype='order',code='600000',channel_no=1,
        ts=pd.Timestamp('2026-06-01 09:30:01'),side='B',order_id=i+1,bid_id=0,ask_id=0,
        ord_type='L',price_tick=100000,qty=quantity) for i,quantity in enumerate((100,200))])


def test_queue_swap_preserves_native_slots_and_total_price_quantity(monkeypatch):
    monkeypatch.setattr(power.r2,'DAY','2026-06-01')
    frame=source()
    changed,detail=power.mutate(frame,'M3',17)
    assert detail['status']=='injected'
    assert changed.seq.tolist()==frame.seq.tolist()
    assert changed.order_id.tolist()==[2,1]
    assert changed.qty.sum()==frame.qty.sum()
    assert changed.price_tick.tolist()==frame.price_tick.tolist()


def test_passive_fill_disqualifies_queue_swap_and_missing_cancel_is_explicit(monkeypatch):
    monkeypatch.setattr(power.r2,'DAY','2026-06-01')
    frame=source()
    trade=dict(seq=3,etype='trade',code='600000',channel_no=1,ts=pd.Timestamp('2026-06-01 09:30:02'),
        side='S',order_id=0,bid_id=1,ask_id=99,ord_type='',price_tick=100000,qty=100)
    frame=pd.concat([frame,pd.DataFrame([trade])],ignore_index=True)
    assert power.mutate(frame,'M3',17)[1]['status']=='no_eligible_event'
    assert power.mutate(frame,'M1',17)[1]['status']=='no_eligible_event'
