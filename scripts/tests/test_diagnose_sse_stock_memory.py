import diagnose_sse_stock_memory as diagnostic
from pathlib import Path
from types import SimpleNamespace
import pytest


def test_memory_diagnostic_retains_only_measurements_and_cannot_claim_factor_acceptance():
    result=diagnostic.diagnostic_summary(dict(records=[dict(code='600930',input_rows=1501909,
        passed=True,bitwise_baseline_checked=True,candidate=dict(values=[1.],audit={'passed':True},
        wall_seconds=3.,cpu_seconds=4.))],queries=[]),matching_memo=False)
    assert result['diagnostic'] and not result['factor_production_accepted']
    assert not result['bbo_response_evaluated']
    assert result['records'][0]['timing']['wall_seconds']==3.
    assert set(result['records'][0])=={'code','input_rows','timing'}


def test_memory_stage_emits_transitions_without_repeated_batch_events(monkeypatch,capsys):
    monkeypatch.setattr('algobench.formal_worker_memory._resident_bytes',lambda:123)
    stages=diagnostic.MemoryStages()
    stages.phase('main_engine_begin')
    stages.phase('main_engine_begin')
    stages.phase('cancel_phase_begin',side='buy')
    assert len(capsys.readouterr().out.splitlines())==2


def test_prepare_f40_stops_before_graph_and_preserves_exact_dependency_identity(tmp_path,monkeypatch):
    from test_f40_streaming_matching import graph_case
    from algobench import artifact_io
    from algobench.formal_f40_cache import matching_identity
    from algobench.formal_f40_execution import F40Execution,f40_execution
    episodes,orders,parameters=graph_case(10)
    episodes.attrs['unrelated_pair_workspace']=object()
    saved=[]
    monkeypatch.setattr(diagnostic.production,'publication',lambda:None)
    monkeypatch.setattr(artifact_io,'publish_file',lambda source,*a,**k:diagnostic.production.sha(source))
    monkeypatch.setattr(diagnostic.production,'save',lambda args,name,value:saved.append((name,value)))
    args=SimpleNamespace(hot=tmp_path,output=Path('/derived'),expected_revision='a'*40)
    settings=F40Execution(stock='2025-07-16/600930')
    with f40_execution(settings):
        identity=matching_identity(episodes,orders,parameters,1.,settings)
        with pytest.raises(diagnostic.PreparedF40):
            diagnostic.prepare_f40_inputs(args,{'content_sha256':'b'*64},episodes,orders,parameters,raw_units_per_tick=1.)
    assert len(saved)==1
    name,value=saved[0]
    assert name==Path('prepared-f40/manifest.json')
    assert value['identity']==identity and not value['factor_production_accepted']
    assert set(value['members'])=={'episodes','orders'}
