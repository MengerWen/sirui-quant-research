import importlib.util
from pathlib import Path
import pandas as pd


def module():
    path=Path(__file__).resolve().parents[3]/'scripts/sse_original_v2_replay.py'
    spec=importlib.util.spec_from_file_location('research_scorecard',path)
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m


def test_baseline_price_scores_only_limit_truth_and_counts_hidden_quantity():
    m=module()
    f=pd.DataFrame(dict(true_type=['L','L','M'],true_price=[250,260,-1],v1_price=[250,255,250],
                        true_qty=[100,200,300],v1_qty=[100,200,100],executed=[100,100,100],
                        residual_qty=[0,100,0],active=[True,True,True]))
    s=m.score_v1(f)
    assert s['limit_orders']==2 and s['exact_limit_hits']==1
    assert s['tick_error_histogram']=={'-5':1,'0':1}
    assert s['type_hits']==2 and s['hidden_remainder_orders']==1
    assert s['quantity_absolute_error_sum']==200


def test_unavailable_book_preserves_truth_denominator_without_spurious_tick_errors():
    m=module()
    f=pd.DataFrame(dict(true_type=['L','M'],true_price=[250,-1],v1_price=[250,-1],
                        true_qty=[100,200],v1_qty=[100,-1],executed=[100,100],residual_qty=[0,0],
                        active=[True,True],v1_computable=[True,False]))
    s=m.score_v1(f)
    assert s['total_observed_truth_orders']==2 and s['unavailable_truth_orders']==1
    assert s['truth_orders']==1 and s['quantity_absolute_error_sum']==0
