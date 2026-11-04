import sys
from pathlib import Path

import pandas as pd
import pytest
import json
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run_factor_candidates_batch3b import select_dates


def test_cold_source_dates_include_maximum_and_both_rule_regimes():
    amounts = pd.Series([10., 1000., 200., 30., 50., 40.],
        index=['2024-01-02', '2026-07-03', '2024-03-29', '2025-03-31', '2026-10-22', '2026-10-29'])
    dates = select_dates(amounts)
    assert len(set(dates)) == 5
    assert {'2024-03-29', '2026-10-22', '2026-10-29', '2024-01-02'} <= set(dates)
    assert '2026-07-03' not in dates


def test_failed_source_query_keeps_attempt_count_without_a_daily_acceptance(tmp_path,monkeypatch):
    import run_factor_candidates_batch3b as runner
    monkeypatch.setattr(runner,'_ROOT',tmp_path)
    monkeypatch.setattr(runner,'_REVISION','synthetic')
    monkeypatch.setattr(runner,'identity',lambda revision:None)
    def cache_release(path):
        assert Path(path).is_file()
    monkeypatch.setattr(runner,'release_read_cache',cache_release)
    monkeypatch.setattr(runner.QueryPlan,'for_research',lambda *a,**kw:SimpleNamespace(code_range_spec=lambda *x:None))
    def failed(*a,**kw):
        kw['metrics'].query_count=1
        raise RuntimeError('synthetic source failure')
    monkeypatch.setattr(runner,'load_table_code_range',failed)
    with pytest.raises(RuntimeError,match='synthetic source'):
        runner.acquire('2026-07-03')
    proof=json.loads((tmp_path/'progress/ETF-query-2026-07-03.json').read_text(encoding='utf-8'))
    assert len(proof['attempts'])==1
    assert proof['attempts'][0]['status']=='query_failed'
    assert proof['attempts'][0]['telemetry']['query_count']==1
    assert not (tmp_path/'primitives/etf-2026-07-03.json').exists()
