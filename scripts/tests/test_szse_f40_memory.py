from dataclasses import replace
from pathlib import Path
import sys

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_szse_factor_reuse import source
from algobench import formal_f40_stages as stages
from algobench.formal_f40_cache import F40MatchingMemo
from algobench.formal_f40_execution import F40Execution, f40_execution


def backend(monkeypatch):
    calls = []
    def compute(episodes, orders, parameters, *, raw_units_per_tick, settings):
        calls.append(True)
        return pd.DataFrame(dict(W=[float(orders.submit_qty.sum())])), dict(nested=dict(count=1))
    monkeypatch.setattr(stages, '_match_f40_sources_with_resources', compute)
    return calls


def test_explicit_F40_memo_reuses_complete_statistics_with_independent_ownership(monkeypatch):
    calls = backend(monkeypatch)
    episodes, orders, parameters = source()
    memo = F40MatchingMemo()
    with f40_execution(F40Execution(stock='2026-06-30/000725', matching_memo=memo)):
        first, counts = stages.match_f40_sources(episodes, orders, parameters, raw_units_per_tick=1.)
        first.loc[0, 'W'] = 999.
        counts['nested']['count'] = 99
        second, counts = stages.match_f40_sources(episodes, orders, parameters, raw_units_per_tick=1.)
    assert second.W.iloc[0] == 200. and counts['nested']['count'] == 1
    assert calls == [True] and memo.telemetry()['hits'] == 1


@pytest.mark.parametrize('changed', ['quantity', 'row_order', 'parameters', 'tick', 'stock'])
def test_explicit_F40_memo_invalidates_every_matching_dependency(monkeypatch, changed):
    calls = backend(monkeypatch)
    episodes, orders, parameters = source()
    memo = F40MatchingMemo()
    tick = 1.
    with f40_execution(F40Execution(stock='2026-06-30/000001', matching_memo=memo)):
        stages.match_f40_sources(episodes, orders, parameters, raw_units_per_tick=tick)
    if changed == 'quantity':
        orders.loc[0, 'submit_qty'] += 1
    if changed == 'row_order':
        orders = orders.iloc[::-1]
    if changed == 'parameters':
        parameters = replace(parameters, lambda40=parameters.lambda40+.001)
    if changed == 'tick':
        tick = 2.
    stock = '2026-06-30/000002' if changed == 'stock' else '2026-06-30/000001'
    with f40_execution(F40Execution(stock=stock, matching_memo=memo)):
        stages.match_f40_sources(episodes, orders, parameters, raw_units_per_tick=tick)
    assert calls == [True, True] and memo.hits == 0


def test_memo_budget_is_bounded_and_default_matching_does_not_retain_results(monkeypatch):
    calls = backend(monkeypatch)
    episodes, orders, parameters = source()
    memo = F40MatchingMemo(max_bytes=0)
    with f40_execution(F40Execution(matching_memo=memo)):
        for _ in range(2):
            stages.match_f40_sources(episodes, orders, parameters, raw_units_per_tick=1.)
    assert len(calls) == 2 and memo.retained_bytes == memo.hits == 0
    with f40_execution(F40Execution()):
        stages.match_f40_sources(episodes, orders, parameters, raw_units_per_tick=1.)
    assert len(calls) == 3
