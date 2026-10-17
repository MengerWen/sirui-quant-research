from dataclasses import replace
from pathlib import Path
import sys

import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from sse_stage1_common import ROOT
from szse_factor_reuse import matching_reuse
from algobench import formal_f40_stages as stages
from algobench.formal_structural_calibration import StructuralCalibrationParameters
from algobench.formal_f40_execution import F40Execution,f40_execution


def source():
    stamp=pd.Timestamp('2026-06-30 09:30:00')
    episodes=pd.DataFrame(dict(episode_id=[0,1],order_id=[10,20],side='B',end_ts=stamp,
        end_seq=[2,4],price_tick=[100,100],consumed_qty=[100,100]))
    orders=pd.DataFrame(dict(order_id=[30,40],side='B',ord_type='L',submit_ts=stamp,
        submit_seq=[5,6],submit_price_tick=[100,100],submit_qty=[100,100]))
    return episodes,orders,StructuralCalibrationParameters()


def backend(monkeypatch):
    calls=[]
    def compute(episodes,orders,parameters,*,raw_units_per_tick):
        calls.append(True)
        return pd.DataFrame(dict(W=[float(orders.submit_qty.sum())])),dict(nested=dict(count=1))
    monkeypatch.setattr(stages,'match_f40_sources',compute)
    return calls,compute


def test_identical_inputs_reuse_values_with_independent_return_ownership(monkeypatch):
    calls,original=backend(monkeypatch);episodes,orders,params=source()
    with matching_reuse() as stats:
        first,counts=stages.match_f40_sources(episodes,orders,params,raw_units_per_tick=1.)
        first.loc[0,'W']=999.;counts['nested']['count']=99
        second,counts=stages.match_f40_sources(episodes,orders,params,raw_units_per_tick=1.)
        assert second.W.iloc[0]==200. and counts['nested']['count']==1
        assert stats['hits']==1 and stats['misses']==1
    assert calls==[True] and stages.match_f40_sources is original


@pytest.mark.parametrize('changed',['quantity','row_order','parameters','tick','stock'])
def test_matching_reuse_invalidates_each_contract_dependency(monkeypatch,changed):
    calls,_=backend(monkeypatch);episodes,orders,params=source();tick=1.
    with matching_reuse() as stats:
        with f40_execution(F40Execution(stock='2026-06-30/000001')):
            stages.match_f40_sources(episodes,orders,params,raw_units_per_tick=tick)
        if changed=='quantity':orders.loc[0,'submit_qty']+=1
        if changed=='row_order':orders=orders.iloc[::-1]
        if changed=='parameters':params=replace(params,lambda40=params.lambda40+.001)
        if changed=='tick':tick=2.
        stock='2026-06-30/000002' if changed=='stock' else '2026-06-30/000001'
        with f40_execution(F40Execution(stock=stock)):
            stages.match_f40_sources(episodes,orders,params,raw_units_per_tick=tick)
        assert stats['hits']==0 and stats['misses']==2
    assert len(calls)==2


def test_memory_budget_prevents_retaining_an_oversized_result(monkeypatch):
    calls,_=backend(monkeypatch);episodes,orders,params=source()
    with matching_reuse(max_bytes=0) as stats:
        for _ in range(2):stages.match_f40_sources(episodes,orders,params,raw_units_per_tick=1.)
        assert stats['retained_bytes']==0 and stats['hits']==0
    assert len(calls)==2
