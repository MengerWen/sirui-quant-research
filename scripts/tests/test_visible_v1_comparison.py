from pathlib import Path
import sys

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'因子/algobench/src'))
sys.path.insert(0,str(ROOT/'因子/algobench/tests'))
from test_visible_candidate_policy import inputs, policy, CONFIG, WINDOW
from algobench.data import events_from_tables
from algobench.formal_engine import build_shared_artifacts, ScoreParameters
from algobench.formal_artifact_graph import Artifact
from algobench.formal_scorers import _marketability_by_order, _marketability_for_order


def test_registered_v1_uses_public_initial_execution_and_v2_keeps_frozen_soft_marketability():
    raw = inputs(False)
    params = ScoreParameters(theta_wall_seconds=1., theta_events=10., theta_marketability_ticks=1.)
    results = {}
    for version in (1,2):
        visible,rules = policy(raw,version)
        with rules.activate():
            events = events_from_tables(rules.replay_order(visible.order),visible.trade,visible.cancel,
                CONFIG,continuous_only=False,passthrough_vendor_side=True)
            artifacts = build_shared_artifacts(events,window_spec=WINDOW,
                required_artifacts={Artifact.LIFECYCLE,Artifact.ORDER_PRESTATE})
            row = next(r for r in artifacts.lifecycle.itertuples(index=False) if r.order_id == 20)
            results[version] = _marketability_for_order(artifacts,row,params)
            assert _marketability_by_order(artifacts,params)[20] == results[version]
        if version == 2:
            assert _marketability_for_order(artifacts,row,params) == results[version]
    assert results[1] == 0.
    assert 0. < results[2] < 1.


def test_initial_execution_indicator_is_public_and_separate_from_latent_type():
    visible,rules = policy(inputs(True),1)
    np.testing.assert_array_equal(rules.v1_marketability([10,20]),[0.,1.])
    assert visible.order.set_index('order_id').at[20,'visible_has_add'] == False
    _,v2 = policy(inputs(True),2)
    with pytest.raises(ValueError,match='v1'):
        v2.v1_marketability([20])


def test_v1_response_active_gain_keeps_columnar_and_scalar_actions_identical():
    from types import SimpleNamespace
    from algobench.visible_candidate_policy import _ACTIVE
    from algobench.formal_response_templates import build_response_action_table, _build_response_action_table_reference
    from test_formal_response_actions import inputs as action_inputs, same, KWARGS
    tables = action_inputs()
    public = {int(oid):float(i%2) for i,oid in enumerate(tables[0].order_id)}
    rules = SimpleNamespace(version=1,v1_marketability=lambda ids:np.array([public[int(oid)] for oid in ids]))
    token = _ACTIVE.set(rules)
    try:
        actual = build_response_action_table(*tables,**KWARGS)
        expected = _build_response_action_table_reference(*tables,**KWARGS)
    finally:
        _ACTIVE.reset(token)
    same(actual,expected)
