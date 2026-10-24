import copy
from pathlib import Path
import sys

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import run_corrected344_factor_production as m


def account(size=407_181_086_695,quota=500_000_000_000):
    return dict(size=size,details=dict(quota=dict(quota=quota)))


def test_admission_reserves_all_retained_growth_and_temporary_peak():
    observed=account()
    result=m.capacity(observed,baseline=observed["size"],retained=0,reserve_full_run=True)
    assert result["conservative_bytes"]+m.RETAINED_BUDGET+m.TEMPORARY_BUDGET+m.RESERVE<=result["quota_bytes"]
    with pytest.raises(ValueError):
        m.capacity(account(size=420_000_000_001),baseline=420_000_000_001,retained=0,reserve_full_run=True)


def test_lagging_account_summary_does_not_hide_task_growth():
    result=m.capacity(account(size=400_000_000_000),baseline=407_181_086_695,retained=20_000_000_000)
    assert result["conservative_bytes"]==427_181_086_695
    with pytest.raises(ValueError):
        m.capacity(account(),baseline=407_181_086_695,retained=m.RETAINED_BUDGET+1)
    with pytest.raises(ValueError):
        m.capacity(account(size=480_000_000_001),baseline=407_181_086_695,retained=0)


def test_registered_gap_remains_an_explicit_pending_date():
    rows={"2024-01-02":{},"2026-06-30":dict(data_source_gaps=[dict(code="302132",source_identity="frozen")])}
    original=copy.deepcopy(rows)
    assert m.source_gap_dates(rows)=={"2026-06-30":rows["2026-06-30"]["data_source_gaps"]}
    assert rows==original
    for changed in ({}, {"2026-06-30":dict(data_source_gaps=[dict(code="000001")])},
                    {**rows,"2026-06-29":dict(data_source_gaps=[dict(code="302132")])}):
        with pytest.raises(ValueError):m.source_gap_dates(changed)


def test_daily_inventory_counts_all_sources_and_binds_page_prefixes():
    class Client:
        calls=[]
        def page(self,prefix,token=None):
            self.calls.append((prefix,token))
            return dict(rows=[dict(bytes=7)],complete=True,next_token=None)
    client=Client()
    result=m.day_inventory(client,Path(m.PRODUCTION_BANK),"2024-01-02","r01")
    assert result==dict(bytes=70,objects=10)
    assert len({prefix for prefix,token in client.calls})==10
    assert all("2024-01-02" in prefix and token is None for prefix,token in client.calls)


def test_daily_inventory_fails_before_unbounded_listing():
    class Client:
        calls=0
        def page(self,prefix,token=None):
            self.calls+=1
            return dict(rows=[],complete=False,next_token="next")
    client=Client()
    with pytest.raises(ValueError):m.day_inventory(client,Path(m.PRODUCTION_BANK),"2024-01-02","r01")
    assert client.calls==20


def test_resource_counters_distinguish_unavailable_io_from_zero(tmp_path,monkeypatch):
    monkeypatch.setattr(m,"observe_scope_resources",lambda:dict(scope=str(tmp_path)))
    (tmp_path/"cpu.stat").write_text("usage_usec 1200000\n")
    assert m.counters()==dict(cpu_seconds=1.2,rbytes=None,wbytes=None,io_status="unavailable")
    (tmp_path/"io.stat").write_text("8:0 rbytes=0 wbytes=123 rios=0 wios=1\n")
    assert m.counters()==dict(cpu_seconds=1.2,rbytes=0,wbytes=123,io_status="observed")
