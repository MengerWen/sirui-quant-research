from pathlib import Path
import sys

import numpy as np
import pandas as pd

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from quantify_szse_replay_factors import column_inventory,merge_stock_records,reusable_parts,contract_prior,temporal_compatibility
from summarize_szse_replay_factors import compare_column,comparison_rows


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
    result=merge_stock_records([first,second,row({'A':[1.,None]})])['000725']
    assert set(result['values'])=={'A','B'} and result['cpu_seconds']==4
    assert set(first['values'])=={'A'}
    with pytest.raises(ValueError,match='overlapping resume'):
        merge_stock_records([first,row({'A':[2.,np.nan]})])
    conflict=row({'B':[2.,np.nan]});conflict['replay_plan_checks']={'cutoff_unpublished_quantity':0}
    with pytest.raises(ValueError,match='stock identity'):
        merge_stock_records([first,conflict])


def test_primary_reference_axis_excludes_other_market_rows(tmp_path,monkeypatch):
    import json
    import audit_visible_factor_dependencies as module
    root=tmp_path/'orig-2026-06-30';root.mkdir()
    (root/'result.json').write_text(json.dumps(dict(output_files=[dict(path='original.parquet',sha256='verified')])))
    monkeypatch.setattr(module,'LEGACY',tmp_path);monkeypatch.setattr(module,'sha',lambda path:'verified')
    def parquet(path):
        if str(path)=='original.parquet':return pd.DataFrame(dict(code=['000001','000002'],f=[1.,np.nan]))
        if 'cancel-phase' in str(path):return pd.DataFrame(dict(code=['000001','600000'],cph01=[2.,3.]))
        return pd.DataFrame(dict(code=['000001','600000'],dm=[4.,5.]))
    monkeypatch.setattr(module.pd,'read_parquet',parquet)
    columns=['f','cph01__side_buy','cph01__side_sell','dm']
    original,_=module.reference_values(columns)
    primary,_=module.reference_values(columns,primary_universe=True)
    assert set(original.index)=={'000001','000002','600000'}
    assert list(primary.index)==['000001','000002'] and primary.loc['000002'].isna().all()


def test_complete_prior_shards_are_referenced_once_and_partial_variants_are_merged():
    full=[dict(code='000001',values={'A':[1.],'B':[2.]})]
    partial=[dict(code='000725',values={'B':[3.]})]
    candidates=[(dict(path='accepted',sha256='verified',stocks=1),full),
        (dict(path='accepted-copy',sha256='verified',stocks=1),full),
        (dict(path='partial',sha256='verified-partial',stocks=1),partial)]
    parts,codes=reusable_parts(candidates,{'000001','000725'},('A','B'))
    assert [part['path'] for part in parts]==['accepted'] and codes=={'000001'}


def test_temporal_contract_reuses_A_C_and_verifies_other_columns(monkeypatch):
    import pytest
    import quantify_szse_replay_factors as module
    monkeypatch.setattr(module,'COLUMNS',('factor','f121_signed','f122_abs'))
    row=dict(code='000001',values={name:[1.,2.,3.] for name in ('A','AC','ACB','B')},
        phases={name:{} for name in ('A','AC','ACB','B')})
    selected=contract_prior(row,temporal_contract_matches=False)
    assert set(selected['values'])=={'A','AC'} and set(row['values'])=={'A','AC','ACB','B'}
    assert set(selected['prior_temporal_values'])=={'ACB','B'}
    checks=temporal_compatibility({'B':[1.,4.,5.]},selected)
    assert checks['B']['protected_columns']==1 and checks['B']['passed']
    with pytest.raises(ValueError,match='other columns'):
        temporal_compatibility({'B':[2.,4.,5.]},selected)
    same=contract_prior(row,temporal_contract_matches=True)
    assert set(same['values'])=={'A','AC','ACB','B'}


def test_resumed_metrics_include_the_prior_attempt_exactly_once():
    old=dict(code='000001',values={'A':[1.]},phases={'A':{'wall_seconds':2}},cpu_seconds=2,wall_seconds=2,
        prior_temporal_values={'ACB':[2.]})
    combined=dict(code='000001',values={'A':[1.],'B':[2.]},phases={'A':{'wall_seconds':2},'B':{'wall_seconds':3}},
        cpu_seconds=5,wall_seconds=5,metrics_include_prior=True)
    result=merge_stock_records([old,combined])['000001']
    assert result['cpu_seconds']==5 and result['prior_temporal_values']=={'ACB':[2.]}


def test_resume_preserves_new_optional_accelerator_certificate_and_rejects_conflicts():
    import pytest
    old=dict(code='000001',values={'A':[1.]},phases={'A':{}})
    proof=dict(passed=True,rows=7,column_count=4)
    new=dict(code='000001',values={'B':[2.]},phases={'B':{}},original_accelerator_parity=proof)
    for rows in ([old,new],[new,old]):
        assert merge_stock_records(rows)['000001']['original_accelerator_parity']==proof
    conflict={**new,'original_accelerator_parity':{**proof,'rows':8}}
    with pytest.raises(ValueError,match='original_accelerator_parity'):
        merge_stock_records([new,conflict])


def test_empty_phase_and_depth_use_missing_denominator_contract():
    from algobench.cancel_phase_panel import compute_cancel_phase_directions_stock_day
    from algobench.depth_match_panel import project_depth_match_events
    from algobench.depth_match_factors import aggregate_depth_match
    empty=pd.DataFrame({name:pd.Series(dtype='int64') for name in ('channel_no','seq','price_tick','qty','order_id','bid_id','ask_id')})
    for name in ('code','etype','side','ord_type'):empty[name]=pd.Series(dtype=object)
    empty['ts']=pd.Series(dtype='datetime64[ns]')
    phase=compute_cancel_phase_directions_stock_day(empty,day='2026-06-30',code='000002')
    for side in ('buy','sell'):
        values=[value for name,value in phase[side][0].items() if name.startswith('cph')]
        assert len(values)==24 and np.isnan(values).all()
    depth,_=aggregate_depth_match(project_depth_match_events(pd.DataFrame()))
    assert len(depth)==24 and np.isnan(list(depth.values())).all()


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


def test_full_reference_axis_and_gap_sensitivity_rank_their_own_finite_pairs():
    left={str(i):dict(values={'original':[value]}) for i,value in enumerate((1.,2.,3.,np.nan))}
    right={str(i):dict(values={name:[value] for name in ('A','AC','ACB','B')})
        for i,value in enumerate((1.,3.,2.,np.nan))}
    rows=comparison_rows(left,right,['factor'],['factor'],pd.DataFrame(),{'2'})
    full=next(r for r in rows if r['comparison']=='A' and r['coverage']=='all_primary')
    clean=next(r for r in rows if r['comparison']=='A' and r['coverage']=='qualified')
    assert len(rows)==12 and full['coverage_stocks']==4 and clean['coverage_stocks']==3
    assert full['paired']==3 and clean['paired']==2
    assert np.isclose(full['rho'],.5) and np.isclose(clean['rho'],1.)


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


def test_post_endpoint_keeps_the_exact_cancel_prestate_and_restores_default():
    from algobench import algorithm_purpose_factors as module
    from algobench.event_prestate import _PostStateFrame
    from algobench.szse_replay import ReplayPlan,replay_context
    native=module._cancel_price_association
    pre=pd.DataFrame(dict(event_pos=[0,1,2],seq=[1,2,3],event_leg=['cancel','trade','order'],
        action_order_id=[7,0,8],ts=pd.to_datetime(['2026-06-30 09:30:00.100','2026-06-30 09:30:00.200','2026-06-30 09:30:00.400']),
        microprice_tick_pre=[100.,100.1,100.4],spread_ticks_pre=[2.,2.,2.]))
    post=pre.copy();post['microprice_tick_pre']=[999.,100.3,100.5]
    pre.attrs['szse_post_state_frame']=_PostStateFrame(post.iloc[[2,0,1]])
    lifecycle=pd.DataFrame(dict(order_id=[7],first_cancel_seq=[1],first_cancel_ts=[pre.ts.iloc[0]]))
    expected=native(lifecycle,pre,tick_size=1.)
    with replay_context(ReplayPlan({}, {}, {}),fix_a=False,fix_c=False,post_state=True):
        actual=module._cancel_price_association(lifecycle,pre,tick_size=1.)
    assert module._cancel_price_association is native
    assert np.isclose(expected[0][0],np.tanh(.1/2))
    assert np.isclose(actual[0][0],np.tanh(.3/2))
    np.testing.assert_array_equal(expected[1],actual[1])
    np.testing.assert_array_equal(expected[2],actual[2])


def test_original_certification_requires_the_accelerator_and_exact_values(monkeypatch):
    import pytest
    from types import SimpleNamespace
    from algobench import event_prestate_accel as module
    from algobench.szse_replay import original_accelerator_frame
    windows=SimpleNamespace(canonical_block=SimpleNamespace(frame=pd.DataFrame({'event':[1]}),replay_positions=[0]))
    serial=pd.DataFrame({'value':[1.]});serial.attrs['post_channel']='attached'
    monkeypatch.setattr(module,'build_event_prestate_accelerated',lambda *a,**k:pd.DataFrame({'value':[1.]}))
    actual,proof=original_accelerator_frame(windows,serial)
    assert proof==dict(passed=True,rows=1,column_count=1) and actual.attrs==serial.attrs
    monkeypatch.setattr(module,'build_event_prestate_accelerated',lambda *a,**k:pd.DataFrame({'value':[2.]}))
    with pytest.raises(ValueError,match='parity differs'):
        original_accelerator_frame(windows,serial)
    monkeypatch.setattr(module,'build_event_prestate_accelerated',lambda *a,**k:None)
    with pytest.raises(ValueError,match='unavailable'):
        original_accelerator_frame(windows,serial)
