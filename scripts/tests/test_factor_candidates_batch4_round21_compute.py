"""GAP event-time endpoints, missing reasons and causal transformations."""
from contextlib import nullcontext
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from factor_candidates_batch3a import NUMERIC
import factor_candidates_batch4 as math4
import run_factor_candidates_batch4_round21 as r21

DAY="2024-01-02"


def frames(rows):
    out=[]
    for code,clock,bid,ask,bq,aq,volume,price in rows:
        row=dict.fromkeys(NUMERIC,0.)
        row.update(code=code,source_event_time=pd.Timestamp(DAY+" "+clock),
                   bid_price_1=bid,ask_price_1=ask,bid_qty_1=bq,ask_qty_1=aq,
                   total_volume=volume,open_price=price,arrival_time=pd.NaT)
        out.append(row)
    return pd.DataFrame(out)


def test_event_cutoff_includes_15_seconds_and_ignores_receiver_time():
    raw=frames([("600000","09:25:00",10.,10.,10.,10.,100.,9.9),
                ("600000","09:34:45",10.,10.1,10.,10.,500.,9.9),
                ("600000","09:35:00",20.,20.,10.,10.,600.,9.9)])
    result=r21.reduce_events(raw,DAY,["600000"]).iloc[0]
    assert result.auction==9.9 and result.midpoint==10.05 and result.book_age_seconds==15
    assert result.book_event_time==pd.Timestamp(DAY+" 09:34:45")
    assert result.book_reason=="valid"
    checked=r21.raw_audit(raw,DAY,"600000",pd.DataFrame([result]))
    assert checked["prefix"] and checked["future"]


def test_book_missing_reasons_keep_one_sided_stale_and_invalid_distinct():
    raw=frames([("600000","09:34:59",10.,0.,10.,0.,100.,10.),
                ("600001","09:34:44",10.,10.1,10.,10.,100.,10.),
                ("600002","09:34:59",10.2,10.1,10.,10.,100.,10.)])
    result=r21.reduce_events(raw,DAY,["600000","600001","600002","600003"])
    assert result.book_reason.tolist()==["one_sided","stale_observed_book","invalid_book","no_fresh_frame"]
    assert result.midpoint.isna().all()
    assert result.loc[1,"book_age_seconds"]==16


def test_confirmation_requires_positive_volume_before_continuous_trading():
    raw=frames([("600000","09:25:00",10.,10.,10.,10.,0.,9.),
                ("600000","09:30:00",10.,10.,10.,10.,100.,9.),
                ("600000","09:34:59",10.,10.,10.,10.,200.,9.)])
    assert np.isnan(r21.reduce_events(raw,DAY,["600000"]).iloc[0].auction)
    raw.loc[0,"total_volume"]=1
    assert r21.reduce_events(raw,DAY,["600000"]).iloc[0].auction==9.


def test_inconsistent_confirmed_auction_is_rejected():
    raw=frames([("600000","09:25:00",10.,10.,10.,10.,100.,9.),
                ("600000","09:26:00",10.,10.,10.,10.,100.,9.1)])
    with pytest.raises(ValueError,match="inconsistent pre-continuous"):
        r21.reduce_events(raw,DAY,["600000"])


def test_only_gap_is_calculated_and_history_excludes_current_and_future_days():
    days=pd.bdate_range(DAY,periods=65).strftime("%Y-%m-%d").tolist()
    rows=[]
    for i,day in enumerate(days):
        for c in range(6):
            state=(i+c)%3-1
            auction=9.9 if state==1 else 10.1 if state==-1 else 10.
            rows.append(dict(date=day,code=f"60000{c}",market="sse",industry="A",prev_close=10.,
                auction=auction,midpoint=10.,book_reason="valid"))
    panel,timing=r21.calculate(pd.DataFrame(rows),days,1)
    assert set(math4.GAP).issubset(panel.columns)
    assert not set((*math4.VOL,*math4.INSTABILITY)).intersection(panel.columns)
    sample={days[50]:"600000",days[64]:"600001"}
    source={(d,c):dict(prefix=True,future=True) for d,c in sample.items()}
    checks=r21.prefixes(panel,days,sample,source)
    assert len(checks)==6 and all(x["prefix"] and x["future"] for x in checks)
    assert panel.loc[panel.date.eq(days[0]),math4.GAP[2]].isna().all()
    assert panel.loc[panel.date.eq(days[40]),math4.GAP[2]].notna().all()


def test_query_uses_registered_identity_one_day_code_ranges_and_four_parse_threads(monkeypatch):
    identity="BASIS|RUN"
    raw=frames([("600000","09:25:00",10.,10.,10.,10.,100.,9.9),
                ("600000","09:34:59",10.,10.1,10.,10.,200.,9.9)])
    raw["source_time_basis"],raw["run_id"]="BASIS","RUN"
    class Plan:
        def code_range_blocks(self):return [["600000"]]
        def code_range_spec(self,table,codes):return SimpleNamespace(data_time_intervals=[SimpleNamespace(start_inclusive=DAY+" 09:25",end_exclusive=DAY+" 09:35")])
    def create(day,codes,**kw):
        assert day==DAY and codes==["600000"] and kw["tables"]==("snapshot",)
        from snapshot.io import validate_data_time_intervals
        validate_data_time_intervals(day,kw["data_time_intervals_by_table"]["snapshot"])
        return Plan()
    def read(spec,arrow_threads,metrics):
        assert arrow_threads==4
        sql=r21.gateway.build_select_sql(spec)
        assert "source_time_basis = 'BASIS'" in sql and "run_id = 'RUN'" in sql
        metrics.query_count=1;metrics.read_rows=2;metrics.bytes_read=500
        return {"600000":raw}
    monkeypatch.setattr(r21.QueryPlan,"for_research",create)
    monkeypatch.setattr(r21,"external_gateway",lambda *a,**k:nullcontext())
    monkeypatch.setattr(r21.mixed,"bounded_clock_sql",lambda *a,**k:"date = '2024-01-02'")
    monkeypatch.setattr(r21,"load_table_code_range",read)
    monkeypatch.setattr(r21,"_FETCH",(dict(base_rules={identity:0},by_date={}),{},{}))
    table,proof=r21.acquire_job((DAY,"sse",identity,"event_endpoints",["600000"]))
    assert len(table)==1 and proof["query_count"]==1 and proof["read_rows"]==2
