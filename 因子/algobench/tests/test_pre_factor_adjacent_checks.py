import numpy as np
import pandas as pd
import pytest
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[3]/'scripts'))

from algobench.formal_chains import aggressive_quantity_gate, AGGRESSIVE_LINK_NANOSECONDS
from test_aggressive_clusters_adjacent import adjacent
from test_aggressive_clusters_v2 import node
from pre_factor_adjacent_checks import adjacent_diagnostics


@pytest.mark.parametrize('quantities', [[100,90,91,100,110,111],[10,11,12,10,0,-1],[100,100,100],[100,200,100]])
def test_independent_size_expectation_equals_exhaustive_formal_integer_gate(quantities):
    rows=[node(i+1,i,qty) for i,qty in enumerate(quantities)]
    result=adjacent_diagnostics(adjacent(rows))
    expected=sum(sum(aggressive_quantity_gate(q,r) for j,r in enumerate(quantities) if j!=i)/(len(quantities)-1)
        for i,q in enumerate(quantities[:-1]))
    assert result['expected_edges']==pytest.approx(expected,abs=1e-15)
    assert result['time_eligible_positions']==len(quantities)-1


def test_expected_positions_use_time_gate_and_include_other_nodes_in_size_population():
    rows=[node(1),node(2,AGGRESSIVE_LINK_NANOSECONDS+1,100),node(3,AGGRESSIVE_LINK_NANOSECONDS+2,110)]
    result=adjacent_diagnostics(adjacent(rows))
    assert result['time_eligible_positions']==1
    assert result['expected_edges']==1.


def test_empty_and_singleton_sides_have_no_expected_positions():
    result=adjacent_diagnostics(adjacent([node(1),node(2,side='S')]))
    assert result['expected_edges']==result['time_eligible_positions']==0


def test_independent_size_diagnostic_handles_integer_upper_bound():
    value=adjacent([node(1),node(2,1)])
    value.nodes['submit_qty']=pd.Series([int(np.iinfo(np.int64).max)-1,int(np.iinfo(np.int64).max)],dtype='int64')
    result=adjacent_diagnostics(value)
    assert result['expected_edges']==result['actual_edges']==1


@pytest.mark.parametrize('field,value',[
    ('sse_max_stock_days',73),('szse_max_stock_days',17),('full_scoring_max_stock_days',17),
    ('special_lane_full_market_dates',['2024-07-01']),('doris_queries',1),('stages',['special-lane']),
    ('null_permutations',1),
])
def test_v3_configuration_enforces_independent_stage_bounds(tmp_path,field,value):
    pytest.importorskip('resource')
    import json
    import research_sse_marketability_f26 as research
    root=Path(__file__).resolve().parents[1]
    config=json.loads((root/'configs/sse_marketability_f26_research_v3.json').read_text(encoding='utf-8'))
    path=tmp_path/'config.json';path.write_text(json.dumps(config))
    assert research.load_config(path)[0]==config
    config[field]=value;path.write_text(json.dumps(config))
    with pytest.raises(ValueError):
        research.load_config(path)
