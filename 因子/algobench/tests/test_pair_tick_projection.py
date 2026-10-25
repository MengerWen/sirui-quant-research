from dataclasses import fields
from types import SimpleNamespace

import numpy as np
import pytest

from algobench.formal_pairing import _prepare_pair_tick_projection,_evaluate_candidate_gates_vectorized
from algobench.formal_candidate_gates import CandidateGateConfig
from algobench.formal_price_units import resolve_quote_tick_metadata


@pytest.mark.parametrize('price_gate',[None,0,5])
def test_order_tick_projection_matches_every_original_gate_field(price_gate):
    n=21
    orders=SimpleNamespace(submit_qty=np.resize([50.,100.,110.,200.,0.,np.nan],n),
        side_code=np.resize(np.asarray([1,2,0],dtype=np.int8),n),
        ord_type_code=np.resize(np.asarray([1,2,3,4,0],dtype=np.int8),n),
        submit_price_tick=np.arange(100,100+n,dtype=float)*100,
        pre_best_bid_tick=np.resize([9900.,0.,10000.],n),
        pre_best_ask_tick=np.resize([10500.,10200.,np.nan],n),
        effective_price_tick_pre=np.resize([10000.,10200.,0.],n))
    cancels=SimpleNamespace(cancel_event_qty=np.asarray([100.,50.,0.,np.nan]),
        remaining_before=np.asarray([100.,120.,100.,0.]))
    quote=resolve_quote_tick_metadata(date='2026-06-30',code='600000',exchange='XSHG')
    projection=_prepare_pair_tick_projection(orders,np.asarray([100.,0.,np.nan,200.]),quote)
    assert projection is not None
    assert all(not value.flags.writeable for value in projection.values() if isinstance(value,np.ndarray))
    old_axis=np.flatnonzero(np.isin(orders.ord_type_code,(1,2,3))&(orders.side_code!=0))
    old=np.repeat(old_axis,n)
    replacement=np.tile(np.arange(n),len(old_axis))
    config=CandidateGateConfig(quantity_gate_fraction=.1,limit_price_gate_ticks=price_gate)
    arguments=dict(cancel_index=np.arange(len(old))%4,old=old,replacement=replacement,
        config=config,quote_tick_metadata=quote)
    original=_evaluate_candidate_gates_vectorized(orders,cancels,**arguments)
    reused=_evaluate_candidate_gates_vectorized(orders,cancels,**arguments,tick_projection=projection)
    for field in fields(original):
        a,b=getattr(original,field.name),getattr(reused,field.name)
        if isinstance(a,np.ndarray):
            if a.dtype.kind=='f':
                np.testing.assert_array_equal(a.view(np.uint64),b.view(np.uint64),err_msg=field.name)
            else:
                np.testing.assert_array_equal(a,b,err_msg=field.name)
        else:
            assert a==b,field.name
    with pytest.raises(ValueError,match='quote units'):
        _evaluate_candidate_gates_vectorized(orders,cancels,**arguments,
            tick_projection={**projection,'raw_units_per_tick':1})


def test_unaligned_unreferenced_source_keeps_the_original_candidate_validation_path():
    orders=SimpleNamespace(submit_price_tick=np.asarray([10000.,10001.]),
        pre_best_bid_tick=np.asarray([9900.,9900.]),pre_best_ask_tick=np.asarray([10100.,10100.]),
        effective_price_tick_pre=np.asarray([10000.,10000.]))
    quote=resolve_quote_tick_metadata(date='2026-06-30',code='600000',exchange='XSHG')
    assert _prepare_pair_tick_projection(orders,np.asarray([100.]),quote) is None
