from types import SimpleNamespace

import pytest

import prepare_sse_f40_inputs as prepared
from algobench.formal_f40_execution import current_f40_execution
from algobench.formal_pair_shard_execution import current_pair_shard_execution


def test_preparation_uses_complete_candidate_inputs_and_original_publisher(monkeypatch):
    args=SimpleNamespace(date=['2026-07-27'],code=['688825'],stock_mode='candidate',stock_baseline_output=None)
    preflight={'resources':{'f40_candidate_memory_mib':64}};calls=[]
    episodes,orders,parameters=object(),object(),object()
    def capture(actual,pre,left,right,params,**kwargs):
        assert actual is args and pre is preflight
        assert (left,right,params)==(episodes,orders,parameters)
        assert kwargs=={'raw_units_per_tick':100}
        assert current_f40_execution().stock=='2026-07-27/688825'
        assert current_f40_execution().candidate_memory_bytes==64*1024**2
        calls.append('published');raise prepared.PreparedF40()
    def probe(actual,pre):
        assert prepared.formal_sse_production._score_stock is prepared.admission.describe_stock
        assert prepared.admission.describe_public_input is prepared.prepare_public_input
        assert current_pair_shard_execution().enabled is False
        prepared.formal_f40_stages.match_f40_sources(episodes,orders,parameters,raw_units_per_tick=100)
    monkeypatch.setattr(prepared,'prepare_f40_inputs',capture)
    monkeypatch.setattr(prepared.production,'stock_probe',probe)
    assert prepared.prepare(args,preflight)==dict(prepared=True,factor_production_accepted=False)
    assert calls==['published']


def test_preparation_requires_actual_published_f40_boundary(monkeypatch):
    args=SimpleNamespace(date=['2026-07-27'],code=['688825'],stock_mode='candidate',stock_baseline_output=None)
    monkeypatch.setattr(prepared.production,'stock_probe',lambda *a:None)
    with pytest.raises(ValueError,match='没有生成'):
        prepared.prepare(args,{'resources':{'f40_candidate_memory_mib':64}})
