"""Verify source segregation, unknown clock deferral and saved comparison evidence."""
from __future__ import annotations

import numpy as np
import pandas as pd

import factor_candidates_batch4_identity_source as mixed
import factor_candidates_batch4_sources as sources
from factor_candidates_batch3a import NUMERIC
import run_factor_candidates_batch4_sources_only as runner
from run_factor_candidates_batch4 import Store

DAY = "2026-10-16"
CODE = "600000"
BASIS = "SSE_VENDOR_RECEIVE_DATE_PLUS_HHMMSS"
XTP = "xtp_data_time;receiver_unavailable"
LEFT = f"{BASIS}|vendor"
RIGHT = f"{XTP}|xtp"


def sample(basis, run, price, *, code=CODE, attested=True):
    events = [("09:19:58", price, 0.), ("09:25:05", price, 200.), ("09:34:57", price, 200.)]
    rows = []
    for clock, p, v in events:
        stamp = pd.Timestamp(f"{DAY} {clock}")
        row = dict.fromkeys(NUMERIC, 0.)
        row.update(code=code, source_event_time=stamp.isoformat(), source_time_basis=basis, run_id=run,
                   open_price=p, total_volume=v, num_trades=float(v>0),
                   bid_price_1=p, ask_price_1=p, bid_qty_1=10, ask_qty_1=10,
                   capture_received_utc_us=(stamp.value//1000-8*3600*1_000_000+50_000 if attested else 0),
                   source_receive_time=None, mapping_status="source_map", schema_version="v1")
        rows.append(row)
    return pd.DataFrame(rows)


def mock_page(frame_by_code, calls):
    def read(spec, *, arrow_threads, metrics):
        assert spec.date == DAY and spec.table == "snapshot" and arrow_threads == 1
        sql = mixed.gateway.build_select_sql(spec)
        assert "09:34:45" in sql and "17:34:45" in sql and "LIMIT" not in sql
        calls.append(spec.code_range)
        frame = {c: frame_by_code[c] for c in spec.codes if c in frame_by_code}
        n = sum(len(f) for f in frame.values())
        metrics.query_count, metrics.read_rows, metrics.retained_rows = 1, n, n
        metrics.bytes_read = n * 30
        metrics.max_completed_query_rows = n
        return frame
    return read


def test_supplement_is_signed_date_market_only():
    base = sources.clock_document()
    scope, digest = mixed.supplemental_clocks(base)
    assert set(scope) == {(DAY, "sse"), ("2026-10-14", "sse")} and len(digest) == 64
    identity, offset = next(iter(scope[DAY,"sse"].items()))
    assert identity.startswith(BASIS+"|e514c638") and offset == 0
    assert identity not in base["base_rules"]


def test_mixed_stock_keeps_two_daily_paths_and_arrival_eligibility(monkeypatch, tmp_path):
    both = pd.concat([sample(BASIS,"vendor",10.),sample(XTP,"xtp",11.,attested=False)],ignore_index=True)
    calls = []
    monkeypatch.setattr(mixed,"load_table_code_range",mock_page({CODE:both},calls))
    clocks = {"base_rules":{LEFT:0,RIGHT:0},"by_date":{}}
    tables, proof = mixed.acquire_market_day(DAY,"sse",[CODE],clocks,{})
    assert len(calls) == 1 and proof["status"] == "mixed"
    assert [(r["rows"],r["stocks"],r["layouts"][0]["schema_version"]) for r in proof["identities"]] == [(3,1,"v1")]*2
    store = Store(tmp_path/"published",tmp_path)
    left = store.read_frame(store.frame("vendor.parquet",tables[LEFT]))
    right = store.read_frame(store.frame("xtp.parquet",tables[RIGHT]))
    assert np.array_equal(left.iloc[0].grid_path, np.repeat(10.,60))
    assert np.array_equal(right.iloc[0].grid_path, np.repeat(11.,60))
    assert left.iloc[0].book_age_seconds==3. and np.isnan(right.iloc[0].book_age_seconds)
    assert right.iloc[0].event_book_age_seconds==3.
    fields = mixed.compare_tables(left,right)["fields"]
    assert fields["grid_path"]["agreement"]==0. and fields["grid_path"]["compared_slots"]==60
    assert fields["two_sided_book"]["left_only"]==1 and fields["two_sided_book"]["agreement"] is None
    assert fields["event_two_sided_book"]["agreement"]==0.
    assert fields["event_book_age_seconds"]["agreement"]==1.


def test_unknown_late_page_skips_the_market_day_without_keeping_partial_tables(monkeypatch):
    calls = []
    frames = {CODE:sample(BASIS,"vendor",10.),"603000":sample(XTP,"other",12.,code="603000"),
              "688000":sample(BASIS,"vendor",13.,code="688000")}
    monkeypatch.setattr(mixed,"load_table_code_range",mock_page(frames,calls))
    tables, proof = mixed.acquire_market_day(DAY,"sse",list(frames),
                                               {"base_rules":{LEFT:0},"by_date":{}},{})
    assert len(calls)==3 and not tables and proof["status"]=="skipped_unknown_clock"
    assert proof["unknown"]==[XTP+"|other"]
    assert sum(r["rows"] for r in proof["identities"])==9


def test_batch_publishes_distinct_files_and_resumes_without_acquisition(monkeypatch,tmp_path):
    stats = dict(date=DAY,market="sse",status="mixed",
                 identities=[dict(identity=LEFT),dict(identity=RIGHT)])
    tables = {key:pd.DataFrame(dict(date=[DAY],market=["sse"],code=[CODE],source_identity=[key]))
              for key in (LEFT,RIGHT)}
    def execution(fn, jobs, workers):
        yield tables,stats
    monkeypatch.setattr(runner.batch4,"map_jobs",execution)
    monkeypatch.setattr(runner,"account_sql_limit",lambda:2)
    store = Store(tmp_path/"published",tmp_path)
    signed, engine = runner.checkpoint_engines()
    assert signed[runner._CAPTURE_MODULE] == runner._INITIAL_ENGINE
    assert engine[runner._CAPTURE_MODULE] == runner._CAPTURE_ENGINE
    identity = {"day_reduction_sha256": signed}
    one = runner.publish_batch(store,"trial",identity,[(DAY,"sse")],runner._INITIAL_REVISION)
    assert len(one["files"])==2 and len({r["path"] for r in one["files"]})==2
    def no_queries(*_):
        raise AssertionError("signed market-day cannot be read from Doris again")
    monkeypatch.setattr(runner.batch4,"map_jobs",no_queries)
    two = runner.publish_batch(store,"trial",identity,[(DAY,"sse")],"second",engine=engine)
    assert one==two


def test_speed_gate_extrapolates_both_markets_for_all_764_days():
    days = pd.bdate_range("2023-08-31",periods=764).strftime("%Y-%m-%d").tolist()
    market_days = [dict(date=day, market=market,wall_seconds=8.)
                   for day in [days[0],days[-1]] for market in ("sse","szse")]
    result = runner.speed_gate(dict(market_days=market_days,seconds=18.),days,1.)
    assert result["source_dates"]==764 and result["market_days"]==1528
    assert result["conservative_source_seconds"]==6876. and result["passed"]


def test_recovery_accepts_only_the_signed_bounded_capture_revision():
    _, engine = runner.checkpoint_engines()
    previous = {**engine, runner._CAPTURE_MODULE: runner._BOUNDED_ENGINE}
    receipt = dict(code_sha=runner._BOUNDED_REVISION, reducer_engine_sha256=previous)
    assert runner.compatible_engine(receipt, engine)
    assert not runner.compatible_engine({**receipt, "code_sha": "other"}, engine)
    assert not runner.compatible_engine({**receipt, "reducer_engine_sha256": {}}, engine)
