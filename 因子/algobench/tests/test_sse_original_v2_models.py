import importlib.util
from pathlib import Path
from types import SimpleNamespace
import pandas as pd
import numpy as np


def module():
    path=Path(__file__).resolve().parents[3]/'scripts/sse_original_v2_models.py'
    spec=importlib.util.spec_from_file_location('order_only_models',path)
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m


def test_fitting_view_excludes_native_truth_labels():
    m=module()
    assert not any(c.startswith('true_') for c in m.FIT_COLUMNS)
    assert 'previous_activity_missing' in m.FIT_COLUMNS and 'lower_k' in m.FIT_COLUMNS


def test_visible_excess_hypothesis_is_checked_against_hidden_truth():
    m=module()
    f=pd.DataFrame(dict(true_type=['M','M'],true_qty=[300,300],active=[True,True],residual_qty=[0,0],
                        executed=[100,100],side=['B','B'],board=['main','main'],log_price_tick=[np.log(1000)]*2,
                        seconds=[10,10],levels=[1,1]))
    model=SimpleNamespace(hidden=SimpleNamespace(excess={'main|1|0|1':{'values':[200],'cdf':[1.]}}))
    r=m.quantity_hypothesis(f,model)
    assert r['hidden_truth_orders']==2 and r['strata'][0]['ks_distance']==0


def test_fitting_admission_discards_passive_and_incomplete_rows_per_page(monkeypatch):
    m=module();f=pd.DataFrame(dict(active=[True,False,True,True],stock_complete=[True,True,False,True],
                                 episode_complete=[True,True,True,False],order_id=[1,2,3,4]))
    monkeypatch.setattr(m,'sha',lambda p:'hash')
    monkeypatch.setattr(m.pd,'read_parquet',lambda path,columns:f)
    result=m.read_training([{'payloads':[{'path':'page','sha256':'hash'}]}])
    assert result.order_id.tolist()==[1]


def test_persistent_v2_view_retains_contract_without_duplicating_truth_or_features():
    m=module()
    columns=['order_id','proof_qty','types','sample_quantity','version','levels','true_qty','v1_price',
             'log_qty_depth1','opposite_quantities']
    assert m.output_columns(pd.DataFrame(columns=columns))==columns[:6]
