"""Round 20 boundary, signed-identity and resumability regressions."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import factor_candidates_batch4 as math4
import factor_candidates_batch4_sources as sources
import run_factor_candidates_batch4 as runner
import verify_factor_candidates_batch4 as verify
from check_factor_candidates_batch4 import roll_selection
from factor_candidates_batch3a import NUMERIC, canonical_page
from snapshot.external_snapshot import event_time_sql, external_gateway
from snapshot.query_plan import QueryPlan

DAY = "2024-01-02"
CODE = "000001"


def bars(*rows):
    return pd.DataFrame([(c, f"{DAY} {clock}", o, p, v) for c, clock, o, p, v in rows],
                        columns=sources.MINUTE_COLUMNS)


def frame(events):
    data = []
    for clock, price, fields in events:
        stamp = pd.Timestamp(f"{DAY} {clock}")
        row = {c: 0. for c in NUMERIC}
        row.update(code=CODE, source_event_time=stamp, arrival_time=stamp + pd.Timedelta(milliseconds=50),
                   bid_price_1=price, ask_price_1=price, bid_qty_1=100, ask_qty_1=100)
        row.update(fields)
        data.append(row)
    return pd.DataFrame(data)


def test_frozen_contracts_and_exact_r15_clock():
    records, identities = runner.registrations("4a")
    assert len(records) == 9 and len(identities) == 1
    records, identities = runner.registrations("4c")
    assert len(records) == 10 and len(identities) == 2
    assert {r["variant_id"] for r in records if "LIMITROOM" in r["variant_id"]} == set(math4.VOL)
    doc = sources.clock_document()
    assert len(doc["base_rules"]) == 116 and len(doc["by_date"]) == 5
    calendar = json.loads(sources.CALENDAR_RECEIPT.read_bytes())["B3"]["calendar"]
    assert len(calendar) == 8753 and sources.canonical_hash(calendar) == sources.CALENDAR_SHA
    inventory, _ = sources.copy_inventory(json.loads(sources.COPY_RECEIPT.read_bytes()))
    assert len(inventory) == 114 and len({(r["path"],r["sha256"]) for r in inventory}) == 114


def test_calendar_extends_official_dates_and_retains_strict_five_day_rule():
    cal = math4.extend_calendar(["2026-10-28", "2026-10-29", "2026-10-30"], "2026-11-20")
    info = {"IM2611": {"last_trading_date": "2026-11-20", "underlying_symbol": "IM",
                        "listed_date": "2026-09-01", "de_listed_date": "2026-11-20"},
            "IM2612": {"last_trading_date": "2026-12-18", "underlying_symbol": "IM",
                        "listed_date": "2026-09-01", "de_listed_date": "2026-12-18"}}
    assert roll_selection("2026-11-13", "IM2611", info, cal) == ("IM2611", None)
    assert roll_selection("2026-11-16", "IM2611", info, cal) == ("IM2612", None)
    assert "2026-11-01" not in cal and cal[-1] == "2026-11-20"
    with pytest.raises(ValueError, match="official holiday"):
        math4.extend_calendar(["2026-12-31"], "2027-01-02")


def test_minute_labels_are_fixed_and_absorb_preserves_t_minus_one_denominator():
    raw = bars((CODE,"09:31:00",10.,50.,5.),(CODE,"09:35:00",30.,11.,7.),
               (CODE,"09:36:00",40.,90.,7.),("000002","09:31:00",20.,20.,0.),
               ("000002","09:35:00",20.,10.,2.))
    endpoints = math4.minute_endpoints(raw, DAY)
    assert sources.minute_future_unchanged(raw, DAY, endpoints)
    value, n, total = math4.absorb_day([CODE], endpoints)
    assert value == pytest.approx(10_000*np.log(1.1)) and (n,total)==(1,1)
    value, n, total = math4.absorb_day([CODE,"000002"], endpoints)
    assert np.isnan(value) and (n,total)==(1,2)
    with pytest.raises(pd.errors.MergeError):
        math4.minute_endpoints(pd.concat([raw,raw]), DAY)


def test_market_formula_and_history_do_not_use_future_days():
    dates = pd.bdate_range(DAY, periods=74).strftime("%Y-%m-%d").tolist()
    rows = []
    for i, day in enumerate(dates):
        pairs = {c:(100.,101+i/100,98.,100.,20) for c in math4.SYMBOLS}
        row = math4.market_primitives(pairs, (float(i*i),91,100))
        rows.append(dict(date=day, **row))
    source = pd.DataFrame(rows)
    panel = math4.market_history(source, dates)
    assert panel.loc[0,math4.BASIS[0]] == pytest.approx(18.25)
    assert panel.loc[0,math4.LEAD[0]] == pytest.approx(10_000*(1.01-100/98))
    assert panel.loc[:39,math4.BASIS[1]].isna().all()
    assert np.isfinite(panel.loc[40,math4.BASIS[1]])
    changed = source.copy()
    changed.loc[60:,math4.ABSORB[0]] = 1e10
    pd.testing.assert_frame_equal(panel.iloc[:60], math4.market_history(changed, dates).iloc[:60])


def test_instability_grid_uses_strict_prior_same_day_slots_and_tail_gate():
    raw = frame([("09:19:58",10.,{}),("09:20:00",11.,{}),("09:20:05",8.,{}),
                 ("09:24:56",200.,{}),("09:25:00",300.,{})])
    canonical = canonical_page(raw,DAY)
    result = math4.instability_grid(canonical,DAY)
    oracle = verify.scalar_grid(canonical,DAY)
    assert result["grid_coverage"] == 60 and result["tail_coverage"] == 12
    assert result["variation_bp"] == pytest.approx(4000.)
    assert result["wiggle_bp"] == pytest.approx(2000.)
    assert result["flips"] == 1 and result["tail_std_bp"] == pytest.approx(0., abs=1e-8)
    assert result["longest_gap_seconds"] == 291.
    assert all(verify.equal(result[c],v) for c,v in oracle.items())
    late = frame([("09:24:00",10.,{})])
    short = math4.instability_grid(canonical_page(late,DAY),DAY)
    assert short["grid_coverage"] == 11 and short["tail_coverage"] == 11
    assert np.isnan(short["flips"]) and np.isfinite(short["tail_std_bp"])


def test_gap_auction_actual_two_ticks_and_book_arrival_boundaries():
    raw = frame([("09:24:58",12.,{}),("09:25:00",9.97,{"open_price":9.97,"total_volume":100}),
                 ("09:34:44.999",40.,{}),("09:34:45",10.,{}),
                 ("09:34:58",6.,{"arrival_time":pd.Timestamp(f"{DAY} 09:35:00")}),
                 ("09:35:00",50.,{})])
    result = sources.snapshot_page(raw,DAY)[0]
    assert (result["auction"],result["midpoint"],result["book_reason"]) == (9.97,10.,"valid")
    assert math4.gap_book(raw,DAY)[:3] == (9.97,10.,"valid")
    result["prev_close"] = 10.
    value, reason = math4.gap_state(pd.DataFrame([result,dict(result,auction=9.98)]))
    assert value.tolist() == [1.,0.] and reason.tolist() == ["valid","valid"]
    raw.loc[raw.source_event_time.eq(pd.Timestamp(f"{DAY} 09:34:45")),"arrival_time"] = pd.NaT
    missing = sources.snapshot_page(raw,DAY)[0]
    assert missing["book_reason"] == "unknown_arrival" and missing["unknown_arrival_frames"]==1
    assert np.isnan(missing["midpoint"])


def test_gap_missing_reasons_are_mutually_exclusive_and_preserve_true_zero():
    f = pd.DataFrame(dict(auction=[np.nan,10.,10.,10.,10.,10.],prev_close=[0.,0.,10.,10.,10.,10.],
                          midpoint=[np.nan,np.nan,np.nan,np.nan,np.nan,10.],
                          book_reason=["no_fresh_frame","invalid_book","one_sided","no_fresh_frame","unknown_arrival","valid"]))
    result,reasons = math4.gap_state(f)
    assert reasons.tolist() == ["no_auction_trade","invalid_reference","one_sided","no_fresh_frame","unknown_arrival","valid"]
    assert result.isna().sum() == 5 and result.iloc[-1] == 0



def test_stale_book_requires_observed_quote_and_keeps_empty_tail_distinct():
    actual = ("09:25:00",10.,{"open_price":10.,"total_volume":100})
    stale = sources.snapshot_page(frame([actual]), DAY)[0]
    assert stale["book_reason"] == "stale_observed_book"
    no_book = sources.snapshot_page(frame([("09:19:59",10.,{})]), DAY)[0]
    assert no_book["book_reason"] == "no_fresh_frame"

def test_rule_categories_valid_minute_and_exact_limit_are_distinct():
    panel = pd.DataFrame(dict(date=[DAY]*4,code=[CODE]*4,ruleset=["10%",math4.NO_LIMIT,"10%","未知"],
                              close_0935=[11.,11.,11.,11.],volume_0935=[1.,1.,0.,1.],
                              limit_up=[11.]*4,limit_down=[9.]*4))
    up, down = math4.limit_room(panel)
    assert up[0] == 0 and down[0] == pytest.approx(10_000*(1-9/11))
    assert np.isnan(up[1:]).all() and np.isnan(down[1:]).all()
    panel.loc[0,"close_0935"] = 11.01
    with pytest.raises(ValueError,match="outside signed limits"):
        math4.limit_room(panel)


def test_twenty_valid_history_and_five_other_industry_members():
    days = pd.bdate_range(DAY,periods=35).strftime("%Y-%m-%d").tolist()
    data = []
    for j in range(6):
        for i, day in enumerate(days):
            data.append(dict(date=day,code=f"{j:06}",industry="A", variation_bp=np.nan if i % 4==1 else 2.,
                             wiggle_bp=float(j),flips=0,tail_std_bp=0.,grid_coverage=60,tail_coverage=12,
                             **{math4.GAP[0]:float(j%2)}))
    result = math4.stock_cross(math4.stock_history(pd.DataFrame(data),days))
    first = result.loc[result.code.eq("000000")].reset_index(drop=True)
    assert first.loc[:25,math4.INSTABILITY[0]].isna().all()
    assert first.loc[27,math4.INSTABILITY[0]] == 0.
    assert first.loc[27,math4.INSTABILITY[1]] == -1.5
    assert first[math4.GAP[2]].isna().all()


def test_single_date_query_has_disjoint_windows_and_no_trade_table():
    codes = [CODE, "000002"]
    rule = {"DISK_SZ_ORIGTIME_MILLISECONDS|run":0}
    for day, allowed in ((DAY,2),("2023-08-31",1)):
        with external_gateway(day, sources.COLUMNS, history=False, date_column="date", physical={}, clock_rules=rule):
            spec = QueryPlan.for_research(day,codes,tables=("snapshot",),columns_by_table={"snapshot":sources.COLUMNS},
                  data_time_intervals_by_table={"snapshot":sources.snapshot_intervals(day)}).code_range_spec("snapshot",codes)
            sql = event_time_sql(spec,rule)
        assert sql.count("source_event_time < ") == allowed and f"date = '{day}'" in sql
        assert "l2.snapshot" in sql and "OFFSET" not in sql
        assert ("09:34:45" in sql) == (allowed==2)
        assert ("09:25:00" in sql) == (allowed==1)



def test_source_day_uses_guarded_gateway_shape_and_produces_only_daily_values(monkeypatch):
    raw = frame([("09:19:59",10.,{}),("09:25:00",10.,{"open_price":10.,"total_volume":100}),
                 ("09:34:54",10.,{})])
    raw["capture_received_utc_us"] = [
        pd.Timestamp(t).value // 1000 - 8 * 3600 * 1_000_000
        for t in raw.arrival_time]
    raw["source_receive_time"] = None
    raw["source_time_basis"] = "DISK_SZ_ORIGTIME_MILLISECONDS"
    raw["run_id"] = "run"

    def mock_load(spec, *, arrow_threads, metrics):
        assert spec.date == DAY and spec.table == "snapshot" and len(spec.data_time_intervals) == 2
        assert arrow_threads == 1
        metrics.query_count, metrics.read_rows, metrics.bytes_read = 1, len(raw), 100
        return {CODE:raw.drop(columns="arrival_time")}

    monkeypatch.setattr(sources,"load_table_code_range",mock_load)
    reduced, stats = sources.snapshot_day(DAY,[CODE],{
        "base_rules":{"DISK_SZ_ORIGTIME_MILLISECONDS|run":0}, "by_date":{}})
    assert set(reduced.columns)==set([*math4.KEYS,*math4.PRIMITIVES])
    assert reduced.loc[0,"grid_coverage"] == 60 and reduced.loc[0,"book_reason"] == "valid"
    assert (stats["query_count"],stats["read_rows"],stats["bytes_read"]) == (1,3,100)

def test_receiver_requires_explicit_clock_or_same_day_capture():
    stamps = pd.Series(pd.to_datetime([DAY+" 09:34:57"]*4))
    micros = pd.Timestamp(DAY+" 01:34:58",tz="UTC").value//1000
    raw = pd.DataFrame(dict(source_event_time=stamps,capture_received_utc_us=[micros,0,0,0],
                       source_receive_time=[None,DAY+"T09:34:58+08:00",DAY+" 09:34:58",DAY+"T09:34:55+08:00"]))
    arrival = sources.arrival_times(raw,DAY)
    assert arrival.iloc[:2].eq(pd.Timestamp(DAY+" 09:34:58")).all()
    assert arrival.iloc[2:].isna().all()


def test_receiver_coerces_capture_epoch_overflow(monkeypatch):
    event = pd.Timestamp(DAY+" 09:34:57")
    expected = pd.Timestamp(DAY+" 09:34:58")
    micros = pd.Timestamp(DAY+" 01:34:58", tz="UTC").value//1_000
    raw = pd.DataFrame({"source_event_time": [event]*6,
                        "capture_received_utc_us": [micros, 1e308, float("inf"),
                                                    9.2e15, micros-86_400_000_000, np.nan],
                        "source_receive_time": [None, DAY+"T09:34:58+08:00", None, None,
                                                DAY+"T09:34:58+08:00", None]})
    decoder = pd.to_datetime

    def finite_epochs(value, **kwargs):
        if kwargs.get("unit") == "us" and kwargs.get("utc") and isinstance(value, pd.Series):
            assert np.isfinite(value.to_numpy()).all()
        return decoder(value, **kwargs)

    monkeypatch.setattr(pd, "to_datetime", finite_epochs)
    with np.errstate(over="raise"):
        arrival = sources.arrival_times(raw, DAY)
    assert arrival.iloc[:2].eq(expected).all()
    assert arrival.iloc[2:].isna().all()


def test_zoned_receipts_keep_fixed_offsets_without_tzdata_metadata(monkeypatch):
    decoder = pd.to_datetime

    def without_metadata(*args, **kwargs):
        if kwargs.get("utc") and kwargs.get("format") == "ISO8601":
            raise ImportError("Can't determine version for tzdata")
        return decoder(*args, **kwargs)

    monkeypatch.setattr(pd, "to_datetime", without_metadata)
    source = pd.Series([DAY+"T09:34:58.123456789+08:00", DAY+"T01:34:58Z",
                        DAY+"T03:34:58+0200", DAY+"T00:34:58-0100",
                        DAY+"T09:34:58+08:60", DAY+"T01:34:58"], dtype="string")
    utc = sources.zoned_source_utc(source, DAY)
    assert utc.iloc[0] == pd.Timestamp(DAY+"T01:34:58.123456789Z")
    assert utc.iloc[1:4].eq(pd.Timestamp(DAY+"T01:34:58Z")).all()
    assert utc.iloc[4:].isna().all()


def test_checkpoint_is_read_back_and_resume_rejects_changed_payload(tmp_path):
    store = runner.Store(tmp_path / "run", tmp_path)
    original = pd.DataFrame(dict(date=[DAY],code=[CODE],x=[1.]))
    result, proof = runner.checkpoint(store,"sample",{"contract":"one"},[DAY],lambda _:(original,[{}]))
    assert result.equals(original)
    def unexpected(_):
        raise AssertionError("already signed day was re-queried")
    restored, _ = runner.checkpoint(store,"sample",{"contract":"one"},[DAY],unexpected)
    assert restored.equals(original)
    with pytest.raises(ValueError,match="identity changed"):
        runner.checkpoint(store,"sample",{"contract":"two"},[DAY],unexpected)
    original.assign(x=2.).to_parquet(proof["file"]["path"],index=False)
    with pytest.raises(ValueError,match="checkpoint changed"):
        runner.checkpoint(store,"sample",{"contract":"one"},[DAY],unexpected)


def test_independent_market_prefix_verifies_all_nine_columns():
    days = pd.bdate_range(DAY,periods=75).strftime("%Y-%m-%d").tolist()
    entries = []
    minute = bars((CODE,"09:31:00",10.,10.,1.),(CODE,"09:35:00",10.,11.,2.))
    endpoints = math4.minute_endpoints(minute,DAY)
    for i,day in enumerate(days):
        raw = minute.assign(timestamp=minute.timestamp.str.replace(DAY,day,regex=False))
        pairs = {symbol:(100.,102.+i/100,98.,100.,30) for symbol in math4.SYMBOLS}
        calc = math4.market_primitives(pairs,math4.absorb_day([CODE],endpoints))
        expected = verify.scalar_market_primitive(pairs,[CODE],raw,day)
        entries.append(dict(date=day,**calc,**{f"oracle_{c}":v for c,v in expected.items()},
                            intraday_future_pass=True))
    raw = pd.DataFrame(entries)
    panel = math4.market_history(raw,days)
    audit = verify.market_prefixes(days,raw,panel)
    assert len(audit)==90 and all(r["prefix"] and r["future"] for r in audit)


def test_native_capacity_keeps_partial_objects_out_of_covered_bytes():
    root = Path("/home/wenjie/hdd-store/outputs/sirui/factor-candidates/test")
    prefix = root.relative_to("/home/wenjie/hdd-store").as_posix()+"/"
    objects = type("Objects",(),{"page":lambda self,prefix,**_:dict(complete=True,rows=[
        dict(key=prefix+"primitives/one.json",bytes=99),
        dict(key=prefix+"primitives/one.parquet",bytes=600),
        dict(key=prefix+"primitives/partial.parquet",bytes=21)])})()
    store = type("Store",(),{"root":root,"get":lambda self,_:dict(
        file=dict(path=str(root/"primitives/one.parquet"),bytes=600))})()
    assert runner.native_capacity_state(store,objects)==(720,600)


def test_transfer_joins_on_source_path_and_sha_not_basename():
    ids = ["a" * 64, "b" * 64]
    requested = [dict(path=f"/old/{i}/same.parquet", sha256=sha, kind="signed_pool_input", bytes=7)
                 for i, sha in enumerate(ids)]
    received = [dict(source_path=r["path"], source_sha256=r["sha256"], sha256=r["sha256"],
                     kind=r["kind"], bytes=r["bytes"], native_sha_verified=True,
                     target=str(sources.COPY_ROOT / f"delivered-{i}.parquet")) for i,r in enumerate(requested)]
    document = dict(complete=True, native_sha_verified=True, files=received[::-1])
    bound = sources.bind_transfer(requested, document)
    assert [r["target"] for r in bound] == [r["target"] for r in received]
    received[0]["source_path"] = "/other/same.parquet"
    with pytest.raises(ValueError, match="source-path and SHA"):
        sources.bind_transfer(requested, document)


def test_capacity_retains_original_base_across_code_only_restart(tmp_path):
    from types import SimpleNamespace

    args = SimpleNamespace(batch="4c", s3_base_floor_bytes=20_000_000_000, other_s3_bytes=0)
    store = runner.Store(tmp_path / "results", tmp_path)
    admission = dict(s3_current_bytes=10_000_000_000, s3_quota_bytes=50_000_000_000)
    one = runner.capacity(store, admission, args, dict(code_sha="old", registry="v1"))
    two = runner.capacity(store, admission, args, dict(code_sha="new", registry="v1"))
    assert one["base_bytes"] == two["base_bytes"] == 20_000_000_000
    assert store.get("capacity.json")["identity"]["code_sha"] == "old"
    with pytest.raises(ValueError, match="capacity|budget identity"):
        runner.capacity(store, admission, args, dict(code_sha="new", registry="v2"))
