from pathlib import Path
import sys
import numpy as np
import pandas as pd
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[3]/'scripts'))
from run_sse_stage1_levels import excluded_batches
from sse_stage1_observations import ObservationSink


def test_new_full_market_ranges_exclude_every_reused_stock():
    codes=['600001','600002','600003','601000','688001','688002']
    reused={'600002','688001'}
    groups=excluded_batches(codes,reused)
    assert {c for g in groups for c in g}==set(codes)-reused
    assert all(not any(g[0]<=c<=g[-1] for c in reused) for g in groups)


def test_observations_preserve_endpoint_correction_and_empty_lane():
    class View:
        def array(self,name):return np.array(values[name])
    values=dict(sequence_mode=['cancel_first','replace_first'],price_gate_lane=['limit_tick','limit_tick'],
        quantity_distance_fraction=[0,.1],abs_delta_t_seconds=[0.,1.],abs_delta_event_count=[0,3],
        ordinary_price_distance_ticks=[0,2],bbo_distance_ticks=[0,2],special_marketability_tick_gap=[np.nan,np.nan],
        cancel_seq=[1,1],replacement_submit_seq=[2,5])
    sink=ObservationSink('2026-06-30','600000',(np.array([1,2,5]),{'native':np.array([10,11,15]),'v2':np.array([20,21,27])}))
    sink.begin(schema=None,metadata=dict(date='2026-06-30',code='600000'));sink.consume_view(View());sink.finish(stats=None)
    result=sink.result.summary
    assert result['theta_events__median']==3 and result['theta_events__zero_count']==1
    assert result['theta_marketability_ticks__positive_count']==0 and np.isnan(result['theta_marketability_ticks__median'])
    assert sink.control_summary()['theta_events_native__median']==4
    assert sink.control_summary()['theta_events_v2__median']==6


def test_formal_boundary_rejects_v2_and_requires_equity_identity():
    from test_sse_formal_integration import source,profile,DAY
    from algobench.cancel_phase_panel import WINDOW
    from algobench.formal_panel import prepare_formal_input
    from snapshot.scheduler import CodeDayInput
    with pytest.raises(ValueError,match='Q_equity'):
        prepare_formal_input(CodeDayInput(DAY,'600000',*source()),window_spec=WINDOW,profiles={5:profile()})
