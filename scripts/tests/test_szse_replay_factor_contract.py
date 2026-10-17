from pathlib import Path
import sys

import numpy as np
import pandas as pd

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from quantify_szse_replay_factors import column_inventory,merge_stock_records
from summarize_szse_replay_factors import compare_column


def test_frozen_328_and_requested_window_inventory_are_preserved():
    columns,frozen,_=column_inventory()
    assert len(frozen)==len(set(frozen))==328
    assert set(frozen)<=set(columns)
    for factor in (*range(87,97),129,130,135):
        assert any(c.startswith(f'f{factor}_') for c in columns)


def test_resume_combines_variants_and_rejects_conflicting_values():
    import pytest
    def row(values):return dict(code='000725',values=values,phases={k:{} for k in values},
        replay_plan_checks={'cutoff_unpublished_quantity':100},baseline_comparison=None,
        original_accelerator_parity=None,cpu_seconds=2,wall_seconds=3)
    first=row({'A':[1.,np.nan]});second=row({'B':[2.,np.nan]})
    result=merge_stock_records([first,second,row({'A':[1.,np.nan]})])['000725']
    assert set(result['values'])=={'A','B'} and result['cpu_seconds']==4
    assert set(first['values'])=={'A'}
    with pytest.raises(ValueError,match='overlapping resume'):
        merge_stock_records([first,row({'A':[2.,np.nan]})])
    conflict=row({'B':[2.,np.nan]});conflict['replay_plan_checks']={'cutoff_unpublished_quantity':0}
    with pytest.raises(ValueError,match='stock identity'):
        merge_stock_records([first,conflict])


def test_rank_uses_finite_intersection_and_average_ties():
    result=compare_column([1,1,2,np.nan],[2,2,1,4])
    assert result['paired']==3 and result['rho']==-1.
    assert result['newly_finite']==1 and result['category']=='明显变化'


def test_equal_constant_sections_keep_rho_unknown():
    result=compare_column([0,0,np.nan],[0,0,np.nan])
    assert result['rho'] is None and result['category']=='未变'


def test_more_than_one_percent_missing_changes_is_material():
    a=np.arange(100,dtype=float);b=a.copy();b[:2]=np.nan
    result=compare_column(a,b)
    assert result['missing_changed']==2 and result['category']=='明显变化'


def test_post_event_holding_does_not_shift_trade_impact_to_the_next_event():
    from algobench.formal_window_states_v2 import build_window_states_v2
    frame=pd.DataFrame(dict(ts=pd.date_range('2026-06-30 09:30:00',periods=12,freq='20ms'),
        event_pos=np.arange(12),seq=np.arange(12),event_leg='trade_bid',price_tick=100,
        best_bid_tick_pre=100+np.arange(12),best_ask_tick_pre=101+np.arange(12),
        best_bid_qty_pre=100,best_ask_qty_pre=100,bid_depth_topn_pre=100,ask_depth_topn_pre=100,
        last_trade_direction_pre=1,trade_direction=1))
    post=frame.copy();post['best_bid_tick_pre']=100+np.arange(12)**2;post['best_ask_tick_pre']=post.best_bid_tick_pre+1
    args=dict(lambda_rv=1.,bid_depth_scale=1.,ask_depth_scale=1.,raw_units_per_tick=1.,
        state_ids=('z10_trade_count_impact_illiquidity',))
    original=build_window_states_v2(frame,**args)
    held=build_window_states_v2(frame,**args,_temporal_quote_rows=post)
    np.testing.assert_array_equal(original.values,held.values)
    np.testing.assert_array_equal(original.coverage,held.coverage)
