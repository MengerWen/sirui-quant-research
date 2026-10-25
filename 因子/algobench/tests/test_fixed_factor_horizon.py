from dataclasses import replace
import pandas as pd
import pytest
from algobench.formal_aggregation import HorizonSpec, factor_observability
from algobench.cancel_phase_panel import WINDOW


def test_fixed_horizon_is_independent_of_continuous_wall_scale():
    spec=HorizonSpec('f26_v2','cluster_end_ts',100.,fixed_horizon_seconds=3.11)
    assert spec.horizon_seconds==replace(spec,theta_wall_seconds=.01).horizon_seconds==3.11


@pytest.mark.parametrize('inclusive,expected',[(True,[True,True,False]),(False,[True,False,False])])
def test_fixed_horizon_keeps_nanosecond_boundary_explicit(inclusive,expected):
    boundary=pd.Timestamp('2026-06-30 09:35:00')-pd.Timedelta(3_110_000_000,unit='ns')
    anchors=pd.Series([boundary-pd.Timedelta(1,unit='ns'),boundary,boundary+pd.Timedelta(1,unit='ns')])
    spec=HorizonSpec('f26_v2','cluster_end_ts',1.,fixed_horizon_seconds=3.11,right_boundary_inclusive=inclusive)
    assert factor_observability(anchors,spec,window_spec=WINDOW).tolist()==expected
