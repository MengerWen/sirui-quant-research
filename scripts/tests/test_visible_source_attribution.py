from pathlib import Path
import sys

import pandas as pd
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'因子/algobench/src'))
sys.path.insert(0,str(ROOT/'scripts'))
from algobench.visible_order_flow import szse_visible_tables
from test_szse_visible_tables import frames, b_case, DAY
import attribute_visible_sources as module


def test_remainder_source_changes_quantity_and_cancel_but_keeps_latent_type():
    raw = b_case()
    visible = szse_visible_tables(*raw,day=DAY)
    output = module.source_tables(raw,visible,{'R'})
    assert output[0].set_index('order_id').at[10,'qty'] == 100
    assert output[0].set_index('order_id').at[10,'ord_type'] == 'M'
    assert output[2].empty
    pd.testing.assert_frame_equal(output[1],raw[1])
    assert raw[0].set_index('order_id').at[10,'qty'] == 200


def test_zero_and_published_price_switches_are_independent():
    raw = frames([(1,1,'B',100,9.99,'L','09:29:00'),
                  (2,10,'B',200,0.,'U','09:30:00'),
                  (3,20,'S',100,0.,'M','09:30:01')],
                 cancels=[(4,20,'S',100,'09:30:01')])
    visible = szse_visible_tables(*raw,day=DAY)
    zero = module.source_tables(raw,visible,{'Z'})
    assert zero[0].order_id.tolist() == [1,10]
    assert zero[0].set_index('order_id').at[10,'ord_type'] == 'U'
    price = module.source_tables(raw,visible,{'A'})
    assert price[0].set_index('order_id').at[10,'ord_type'] == 'L'
    assert price[0].set_index('order_id').at[10,'price'] == 9.99
    assert 20 in set(price[0].order_id)


def test_shapley_allocates_interaction_and_keeps_public_definition_residual_separate(monkeypatch):
    monkeypatch.setattr(module,'COLUMNS',('factor',))
    values = {}
    for z in (0,1):
        for r in (0,1):
            for a in (0,1):
                values[f'{z}{r}{a}'] = [10+z*2+r*3+a*4+z*r*6]
    values['v2'] = [28]
    reference = pd.DataFrame({'factor':[10.]},index=['000001'])
    output = module.attribution_summary([dict(code='000001',values=values)],reference)
    errors = {r['source']:r['maximum'] for r in output}
    assert errors['Z'] == pytest.approx(.5)
    assert errors['R'] == pytest.approx(.6)
    assert errors['A'] == pytest.approx(.4)
    assert errors['P_and_public_entry_residual'] == pytest.approx(.3)
    assert errors['native_implementation_baseline_residual'] == 0


def test_unobserved_source_amplitudes_keep_missingness_separate(monkeypatch):
    monkeypatch.setattr(module,'COLUMNS',('factor',))
    values = {f'{z}{r}{a}':[np.nan] for z in (0,1) for r in (0,1) for a in (0,1)}
    values['v2'] = [1.]
    reference = pd.DataFrame({'factor':[np.nan]},index=['000001'])
    output = module.attribution_summary([dict(code='000001',values=values)],reference)
    for row in output:
        assert row['finite'] == 0
        assert row['affected_fraction'] is None
        assert row['p99'] is None
        assert row['maximum'] is None
        assert row['unattributable_stock_days'] == 1
        assert row['total_missing_changes_000_to_v2'] == 1
