from dataclasses import replace
from pathlib import Path
import sys
import math

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[3]/'scripts'))
from sse_cluster_diagnostics import analyze_input,compare_vectors,aggregate_observed_prefix
from algobench.formal_factor_input import FactorInput,FactorInputOptions
from algobench.formal_cluster_observation import ClusterObservationSource
from algobench.cancel_phase_panel import WINDOW
from test_formal_chain_scorers import _active_artifacts,_ts


def input_case(times=(1.,2.,3.)):
    a=_active_artifacts(list(times),[0.]*len(times))
    life=a.lifecycle.copy()
    for name in ('count_eligible_pre','qty_eligible_pre','amount_eligible_pre','observable_for_lifecycle'):
        life[name]=True
    life['amount_reference_price_tick_pre']=life.submit_price_tick
    life['visible_has_add']=False
    life['visible_initial_quantity']=100
    value=FactorInput(pd.DataFrame(),life,a.event_prestate,FactorInputOptions(public_order_behavior=True))
    kernels=dict(theta_wall_seconds=2.,theta_events=1000.,theta_qty=1.,theta_price_ticks=1.,
        theta_bbo_ticks=1.,theta_marketability_ticks=7.)
    constants=dict(p=1.,theta_chain_length=1.,c_depth_consumption=1.,c_state_response_ratio=1.,
                   kernel_floor=.01,coverage_thresholds=dict(count=0.,qty=0.,amount=0.))
    complete=pd.Series(True,index=pd.Index(life.order_id,name='order_id'))
    source=ClusterObservationSource('a'*64,'test-full-axis',True,True,True,True,1000,_ts(299.99),'materialized')
    return value,kernels,constants,complete,source


def test_diagnostic_uses_formal_scores_anchors_and_all_three_exact_aggregation_denominators():
    value,kernels,constants,complete,source=input_case()
    result=analyze_input(value,kernels=kernels,constants=constants,window_spec=replace(WINDOW,market='XSHE'),
                         initial_complete=complete,source=source)
    baseline=result['report']['variants']['baseline']['factors']
    # 三笔100股主动单，首笔深度100；边间隔1秒、9条消息。
    time_quality=math.exp(-.5*(1/2+9/1000))
    expected=(1-math.exp(-2))*math.exp((math.log(time_quality)+math.log(1-math.exp(-3)))/3)
    np.testing.assert_allclose(result['vectors']['baseline__f26__score'],expected,rtol=1e-14)
    assert baseline['f26']['native']['determinable_total_count']==3
    assert baseline['f26']['native']['activity_qty']==pytest.approx(expected*300)
    assert baseline['f26']['native']['activity_amount']==pytest.approx(expected*303.)
    assert result['report']['research_factor_evaluations']>=10
    assert result['report']['nodes_extracted_once']


def test_constant_rank_is_undefined_and_exiting_orders_remain_visible():
    result=compare_vectors([0.,0.,.5],[0.,0.,.9],[True,True,True],[True,True,False],[1,2,3])
    assert result['common_rank_correlation'] is None
    assert result['exited']==1 and result['common_orders']==2
    assert result['transitions'][1][2]==1


def test_top_decile_ties_use_integer_identity_and_do_not_fill_missing_scores():
    result=compare_vectors([1.,1.,np.nan],[1.,1.,0.],[True]*3,[True]*3,[2**53+19,2**53+17,9])
    assert result['entered']==1
    assert result['transitions'][2][0]==1
    assert result['common_top_decile_overlap']==1.


def test_observed_prefix_reuses_scores_and_recovers_a_censored_early_member_without_future_facts():
    value,kernels,constants,complete,source=input_case((1.,299.))
    kernels['theta_wall_seconds']=100.
    cached=analyze_input(value,kernels=kernels,constants=constants,window_spec=replace(WINDOW,market='XSHE'),
                         initial_complete=complete,source=source)
    result=aggregate_observed_prefix(value,cached_vectors=cached['vectors'],cached_report=cached['report'],
        initial_complete=complete,constants=constants,source_proven=True)
    assert result['research_factor_evaluations']==0 and result['original_scorer_values_reused']
    assert result['variants']['baseline']['f26']['aggregate']['determinable_total_count']==2
    assert result['variants']['baseline']['f26']['restored_early_positive_orders']==1
    assert result['variants']['baseline']['f26']['old_aggregations_exact']
    complete.iloc[0]=False
    with pytest.raises(ValueError,match='complete initial execution'):
        aggregate_observed_prefix(value,cached_vectors=cached['vectors'],cached_report=cached['report'],
            initial_complete=complete,constants=constants,source_proven=True)


def test_observed_prefix_rejects_changed_aggregation_weights_before_emitting_new_values():
    value,kernels,constants,complete,source=input_case()
    cached=analyze_input(value,kernels=kernels,constants=constants,window_spec=replace(WINDOW,market='XSHE'),
                         initial_complete=complete,source=source)
    changed=replace(value,lifecycle=value.lifecycle.assign(submit_qty=[200,100,100]))
    with pytest.raises(ValueError,match='aggregate'):
        aggregate_observed_prefix(changed,cached_vectors=cached['vectors'],cached_report=cached['report'],
            initial_complete=complete,constants=constants,source_proven=True)
