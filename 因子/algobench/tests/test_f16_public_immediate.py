from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from algobench.formal_engine import ScoreParameters
from algobench.formal_factor_input import FactorInputOptions, parameters_for_input
from algobench.formal_structural_calibration import build_f16_priority_primitives


@pytest.mark.parametrize('component,displayed', [('queueimp_same',False),('frontkeep',False),
    ('priceprio',False),('priorityworse',True)])
def test_f16_public_display_eligibility(component, displayed):
    params = replace(ScoreParameters(theta_wall_seconds=1., theta_events=10.), registered_logic=component)
    assert parameters_for_input(params, 'queue_priority_component',
        FactorInputOptions(public_order_behavior=True, response_variant='px')).display_only is displayed


@pytest.mark.parametrize('old,new,directed,ratio',[(100.,0.,0.,1.),(0.,0.,0.,np.nan),
    (100.,0.,1.,np.nan)])
def test_f16_same_price_primitives_accept_immediate_zero_ahead(old,new,directed,ratio):
    edges = pd.DataFrame(dict(cancel_order_id=[1],cancel_seq=[8],replacement_order_id=[2],
        directed_price_change_ticks=[directed]))
    cancel = pd.DataFrame(dict(action_order_id=[1],seq=[8],qty_ahead_pre=[old]))
    orders = pd.DataFrame(dict(action_order_id=[2],qty_ahead_pre=[new],visible_has_add=[False]))
    p = build_f16_priority_primitives(edges,cancel,orders)
    assert p.observable[0]
    assert p.new_ahead[0] == 0.
    assert p.queue_improvement_ratio[0] == ratio or (np.isnan(p.queue_improvement_ratio[0]) and np.isnan(ratio))
