from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace
import sys

import numpy as np
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[3]/'scripts'))
import pre_factor_cluster_checks as checks
from test_sse_cluster_diagnostics import input_case
from sse_cluster_diagnostics import analyze_input
from algobench.cancel_phase_panel import WINDOW


def cleaned(value):
    return json.loads(json.dumps(value,default=lambda item:item.item()),parse_constant=lambda _:None)


def test_shared_v1_reference_and_v2_scoring_reuse_the_same_nodes(monkeypatch):
    value,kernels,constants,complete,source=input_case()
    window=replace(WINDOW,market='XSHE')
    expected=cleaned(analyze_input(value,kernels=kernels,constants=constants,window_spec=window,
        initial_complete=complete,source=source,include_sensitivity=False)['report'])
    monkeypatch.setattr(checks,'R',SimpleNamespace(pilot=SimpleNamespace(cleaned=cleaned)))
    report,item,arrays=checks.summarize_value(value,source,complete,window,kernels,constants,expected)
    assert report['reverse_order_exact'] and report['g3']['nodes']==3
    assert report['g3']['censored_nodes']==0 and report['v2_edges']==2
    key=('XSHE',str(value.lifecycle.date.iloc[0]),'000001','S')
    monkeypatch.setattr(checks,'NODE_INPUTS',{key:item})
    for task in ((key,'consistency','',0),(key,'permutation','B',0),(key,'sensitivity','theta_wall_seconds',1.05)):
        result=checks.node_job(task)
        assert result['status']=='passed',result
    first=checks.node_job((key,'permutation','B',0));second=checks.node_job((key,'permutation','B',0))
    assert first['seed']==second['seed'] and first['positive_count_numerator']==second['positive_count_numerator']
    expected['variants']['baseline']['nodes']+=1
    with pytest.raises(ValueError,match='G1'):
        checks.summarize_value(value,source,complete,window,kernels,constants,expected)


def test_locality_gate_uses_both_censoring_limits():
    def row(nodes,lost,total,numerator):
        return dict(market='XSHE',reports={'Q':dict(g3=dict(nodes=nodes,censored_nodes=lost,
            positive_count_numerator=total,censored_positive_count_numerator=numerator))})
    assert checks.gate_rates([row(10,1,10.,1.)])['XSHE_Q']['passed']
    assert not checks.gate_rates([row(10,2,10.,1.)])['XSHE_Q']['passed']
    assert not checks.gate_rates([row(10,1,10.,1.01)])['XSHE_Q']['passed']


@pytest.mark.parametrize('field,value',[
    ('sse_max_stock_days',73),('szse_max_stock_days',17),('sse_dates',['2026-06-30']),('doris_queries',1),
    ('null_permutations',21),('diagnostics_max_bytes',129*1024**2),('cluster_observation','inclusive'),
])
def test_method_configuration_rejects_scope_and_method_expansion(tmp_path,field,value):
    pytest.importorskip('resource')
    import research_sse_marketability_f26 as research
    root=Path(__file__).resolve().parents[1]
    config=json.loads((root/'configs/sse_marketability_f26_research_v2.json').read_text(encoding='utf-8'))
    path=tmp_path/'config.json';path.write_text(json.dumps(config))
    assert research.load_config(path)[0]==config
    config[field]=value;path.write_text(json.dumps(config))
    with pytest.raises(ValueError):
        research.load_config(path)
