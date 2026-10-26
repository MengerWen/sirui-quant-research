from dataclasses import replace
import pandas as pd
import pytest
from algobench.formal_aggregation import HorizonSpec, factor_observability
from algobench.cancel_phase_panel import WINDOW


def test_fixed_horizon_is_independent_of_continuous_wall_scale():
    spec=HorizonSpec('f26_v2','cluster_end_ts',100.,fixed_horizon_seconds=3.11)
    assert spec.horizon_seconds==replace(spec,theta_wall_seconds=.01).horizon_seconds==3.11


def test_registered_v2_observation_requires_strictly_exhausted_closed_link_gate():
    from algobench.formal_chains import aggressive_observation_spec
    from test_formal_pair_reducers import PARAMS
    params=replace(PARAMS,matching='match_mutual_best')
    boundary=pd.Timestamp('2026-06-30 09:34:56.890')
    anchors=pd.Series([boundary-pd.Timedelta(1,unit='ns'),boundary,boundary+pd.Timedelta(1,unit='ns')])
    spec=aggressive_observation_spec('f26_default_v2',params)
    assert spec.horizon_seconds==3.11 and not spec.right_boundary_inclusive
    assert factor_observability(anchors,spec,window_spec=WINDOW).tolist()==[True,False,False]
    assert aggressive_observation_spec('f26_default_v1',PARAMS).right_boundary_inclusive


@pytest.mark.parametrize('inclusive,expected',[(True,[True,True,False]),(False,[True,False,False])])
def test_fixed_horizon_keeps_nanosecond_boundary_explicit(inclusive,expected):
    boundary=pd.Timestamp('2026-06-30 09:35:00')-pd.Timedelta(3_110_000_000,unit='ns')
    anchors=pd.Series([boundary-pd.Timedelta(1,unit='ns'),boundary,boundary+pd.Timedelta(1,unit='ns')])
    spec=HorizonSpec('f26_v2','cluster_end_ts',1.,fixed_horizon_seconds=3.11,right_boundary_inclusive=inclusive)
    assert factor_observability(anchors,spec,window_spec=WINDOW).tolist()==expected
