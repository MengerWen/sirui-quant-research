from dataclasses import replace
from types import SimpleNamespace
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]/'scripts'))
from algobench.formal_public_marketability_calibration import (
    collect_public_marketability, PublicMarketabilityError, SCALE,
)
from algobench.formal_sse_calibration import kernel_config
from algobench.formal_price_units import raw_prices_to_ticks, resolve_quote_tick_metadata
from algobench.cancel_phase_panel import WINDOW
from calibrate_kernel_scales import calibrate_hierarchical_kernel_scales


def sample_input(rows):
    """rows: id, side, has_add, E0, price, opponent, timestamp."""
    life = pd.DataFrame([dict(order_id=oid, side=side, visible_has_add=add,
        visible_initial_quantity=e0, submit_price_tick=price, submit_qty=100,
        submit_ts=pd.Timestamp('2026-06-30 '+ts),date='2026-06-30',code='600000')
        for oid,side,add,e0,price,opp,ts in rows])
    pre = pd.DataFrame([dict(action_order_id=oid,event_leg='order',ref_complete_pre=True,
        best_ask_tick_pre=opp if side=='B' else 10000,
        best_bid_tick_pre=opp if side=='S' else 10000)
        for oid,side,add,e0,price,opp,ts in rows])
    pre.attrs['source_event_order_proven'] = True
    return SimpleNamespace(lifecycle=life,event_prestate=pre,
        options=SimpleNamespace(public_order_behavior=True,public_definition='v5'))


def collect(value, tick=100, **kwargs):
    quote = resolve_quote_tick_metadata(date='2026-06-30',code='600000',exchange='XSHG')
    quote = replace(quote, price_scale=100*tick, raw_units_per_tick=tick)
    return collect_public_marketability(value,window_spec=replace(WINDOW,market='XSHG'),
                                        quote=quote,**kwargs)


@pytest.mark.parametrize('side', ['B','S'])
@pytest.mark.parametrize('tick', [10,100,1000])
def test_scalar_oracle_mirrors_sides_units_wide_ids_and_mutually_exclusive_states(side,tick):
    sign=1 if side=='B' else -1
    rows=[(2**53+17+i,side,add,e0,10000,opp,'09:30:01') for i,(add,e0,opp) in enumerate([
        (True,0,10000+sign*tick),(True,0,10000+sign*2*tick),(True,0,10000),
        (True,0,np.nan),(True,20,10000+sign*tick),(False,100,10000+sign*tick)])]
    result=collect(sample_input(rows),tick,retain_observations=True)
    expected=[]
    for oid,s,add,e0,price,opponent,ts in rows:
        if add and e0==0 and not math.isnan(opponent):
            distance=max((1 if s=='B' else -1)*(opponent-price)/tick,0)
            if distance>0: expected.append(distance)
    assert expected==[1.,2.]
    assert result.summary[SCALE+'__median']==1.5
    assert result.summary['counts']==dict(pure_execution=1,displayed_initial_execution=1,
        soft_positive=2,soft_zero=1,soft_missing_opponent=1,quality_error=0)
    np.testing.assert_array_equal(result.support.values,expected)
    assert result.support.eligible_observations==2
    assert result.observations.order_id.tolist()==[r[0] for r in rows]


def test_candidate_degree_cannot_reweight_independent_orders():
    rows=[(i+1,'B',True,0,10000,10000+100*gap,'09:30:00') for i,gap in enumerate([1,5,5])]
    value=sample_input(rows)
    value.candidate_degree=[100,1,1]
    first=collect(value)
    value.candidate_degree=[10000,1,1]
    second=collect(value)
    assert first.summary==second.summary
    assert first.summary[SCALE+'__median']==5.
    assert first.support.eligible_observations==3
    np.testing.assert_array_equal(first.support.values,[1.,5.])
    np.testing.assert_array_equal(first.support.weights,[1/3,2/3])


@pytest.mark.parametrize('mutation', ['duplicate','float_id','missing_ref','bad_ref','quantity','unit','infinity','source'])
def test_quality_errors_fail_instead_of_becoming_legal_missing(mutation):
    value=sample_input([(2**53+17,'B',True,0,10000,10100,'09:30:00')])
    if mutation=='duplicate': value.lifecycle=pd.concat([value.lifecycle]*2,ignore_index=True)
    if mutation=='float_id': value.lifecycle.order_id=value.lifecycle.order_id.astype(float)
    if mutation=='missing_ref': value.event_prestate.action_order_id=[19]
    if mutation=='bad_ref': value.event_prestate.ref_complete_pre=False
    if mutation=='quantity': value.lifecycle.visible_initial_quantity=-1
    if mutation=='infinity': value.event_prestate.best_ask_tick_pre=float('inf')
    if mutation=='source': value.event_prestate.attrs.clear()
    with pytest.raises((PublicMarketabilityError,ValueError)):
        collect(value,tick=0 if mutation=='unit' else 100)


def test_cutoff_is_half_open_and_zero_support_is_preserved():
    value=sample_input([(1,'B',True,0,10000,10000,'09:30:00'),
        (2,'B',True,0,10000,10100,'09:35:00'),(3,'B',True,0,10000,10100,'09:29:59')])
    result=collect(value)
    assert result.summary['population']==1
    assert result.summary['counts']['soft_zero']==1
    assert result.support.eligible_observations==0
    assert math.isnan(result.summary[SCALE+'__median'])


def test_three_level_medians_preserve_empty_days_and_order_independence():
    config=kernel_config()
    rows=[]
    for day,code,gaps in [('2024-10-08','600000',[1,5,5]),('2024-10-08','600001',[9]),
                          ('2025-07-01','600000',[]),('2026-06-30','600000',[3])]:
        row=dict(date=day,code=code)
        for name in config.scale_names:
            row.update({name+'__median':float(np.median(gaps)) if gaps else math.nan,
                        name+'__positive_count':len(gaps),name+'__zero_count':0,name+'__missing_count':0})
        rows.append(row)
    dates=sorted({r['date'] for r in rows})
    results=[calibrate_hierarchical_kernel_scales(r,config=config,expected_dates=dates)
             for r in (rows,list(reversed(rows)))]
    for fit in results:
        estimate=fit.scales[SCALE]
        assert estimate.full_period_median==5. # median(date medians 7, 3)
        assert estimate.theta==5/math.log(2)
        assert estimate.defined_date_count==2 and estimate.defined_stock_day_count==3
        assert math.isnan(fit.date_medians[1][SCALE+'__median'])
    with pytest.raises(ValueError,match='no positive distance'):
        calibrate_hierarchical_kernel_scales([rows[2]],config=config,expected_dates=['2025-07-01'])


def test_full_kernel_and_structural_projections_have_identical_order_supports():
    from test_sse_order_flow import tables,book
    from test_sse_public_adapter import adapt_tables
    raw=tables(book()+[(4,'09:30:00',10,'B',100,9.98),(6,'09:30:02',11,'B',100,9.98)],[],
               [(5,'09:30:01',10,'B',100)])
    results=[collect(adapt_tables(raw,**kwargs)[0]) for kwargs in (
        {},dict(kernel_projection=True),dict(calibration_projection=True))]
    assert all(r.summary==results[0].summary for r in results)
    for result in results:
        np.testing.assert_array_equal(result.support.values,results[0].support.values)
        np.testing.assert_array_equal(result.support.weights,results[0].support.weights)


def test_scalar_reference_matches_each_order_before_releasing_realistic_input():
    from sse_method_research_reference import verify_public_entry_scalar
    value=sample_input([(1,'B',True,0,10000,10100,'09:30:00'),
                        (2,'S',True,0,10300,10100,'09:30:01')])
    quote=resolve_quote_tick_metadata(date='2026-06-30',code='600000',exchange='XSHG')
    result=collect(value,retain_observations=True)
    check=verify_public_entry_scalar(value,quote=quote,window_spec=replace(WINDOW,market='XSHG'),sample=result)
    assert check['status']=='passed' and check['orders']==2
    result.observations.loc[0,'gap_ticks']=19.
    with pytest.raises(AssertionError):
        verify_public_entry_scalar(value,quote=quote,window_spec=replace(WINDOW,market='XSHG'),sample=result)


def test_candidate_diagnostic_preserves_counts_and_uses_old_price_at_new_opponent():
    from sse_marketability_diagnostics import CandidateMarketabilityDiagnostics
    value=sample_input([(1,'B',True,0,10000,10100,'09:30:00'),
                        (2,'S',True,0,10300,10100,'09:30:01')])
    quote=resolve_quote_tick_metadata(date='2026-06-30',code='600000',exchange='XSHG')
    sink=CandidateMarketabilityDiagnostics(value,quote)
    # 候选流的 old_price_tick 已由 formal_pairing 换算为档，前态盘口仍是原始单位。
    columns=dict(replacement_order_id=np.asarray([1,1,2]),side=np.asarray(['B','B','S']),
                 old_price_tick=raw_prices_to_ticks(np.asarray([9900,10100,10300]),quote.raw_units_per_tick))
    sink.consume_view(SimpleNamespace(array=lambda name:columns[name]))
    result=sink.finish()
    assert result['candidate_edges']==3
    assert result['candidate_degree_histogram']=={'1':1,'2':1}
    assert result['old_at_new']['positive']==2 and result['old_at_new']['zero']==1
    assert result['old_at_new']['positive_max']==2.
    assert result['old_at_new']['scale_estimated'] is False


def test_diagnostic_sink_observes_the_same_candidates_without_changing_five_kernels():
    from test_sse_order_flow import tables,book
    from test_sse_public_adapter import adapt_tables
    from algobench.formal_sse_calibration import collect_kernels
    from sse_marketability_diagnostics import CandidateMarketabilityDiagnostics
    value,_=adapt_tables(tables(book()+[(4,'09:30:00',10,'B',100,9.98),
        (6,'09:30:02',11,'B',100,9.98)],[],[(5,'09:30:01',10,'B',100)]))
    quote=resolve_quote_tick_metadata(date='2026-06-30',code='600000',exchange='XSHG')
    sink=CandidateMarketabilityDiagnostics(value,quote)
    kwargs=dict(window_spec=replace(WINDOW,market='XSHG'),quote=quote,
                config=kernel_config(marketability_method='bbo-reference-v1'))
    original=collect_kernels(value,**kwargs)
    diagnostic=collect_kernels(value,**kwargs,diagnostic_sinks=(sink,))
    assert diagnostic==original
    assert sink.result['candidate_edges']==original['candidate_edge_count']>0
    # 旧买单 9.98，替换单入场前对手最优价 10.00：真实候选流上为 2 档。
    assert sink.result['old_at_new']['positive_max']==2.
