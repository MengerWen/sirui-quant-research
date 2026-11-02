import importlib.metadata
import json
import gc
import tracemalloc
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

import run_rqdata_minute_full_history as full


@pytest.mark.parametrize("server_clock,closed,limited", [
    ("2026-11-02T09:35:00+08:00", True, False),
    ("2026-11-02T09:36:19+08:00", False, True),
    ("2026-11-02T15:00:00+08:00", False, True),
    ("2026-11-02T15:01:19+08:00", False, False),
])
def test_download_policy_uses_measured_clock_correction(monkeypatch, server_clock, closed, limited):
    original = full.datetime.fromisoformat(server_clock)
    monkeypatch.setattr(full, "now", lambda: original)
    moment = full.download_time(-78.235521)
    assert full.now() == original
    if closed:
        with pytest.raises(full.DownloadWindowClosed):
            full.assert_download_window(moment, is_trading_day=lambda day: True)
    else:
        full.assert_download_window(moment, is_trading_day=lambda day: True)
        assert full.session_rate_applies(moment, is_trading_day=lambda day: True) == limited


class Client:
    def __init__(self):
        self.calls = []
        self.user = SimpleNamespace(get_quota=lambda: dict(bytes_used=0, bytes_limit=10**9))
        self.days = ["2024-01-02", "2024-01-03"]
        self.futures = SimpleNamespace(get_dominant=lambda symbol, *args, **kwargs:
            pd.Series([symbol+"2401"]*len(self.days), index=pd.to_datetime(self.days)))

    def get_trading_dates(self, *args):
        return pd.to_datetime(self.days)

    def all_instruments(self, **kwargs):
        return pd.DataFrame(dict(order_book_id=["000001.XSHE", "600000.XSHG"],
            listed_date=["2020-01-01"]*2, de_listed_date=["0000-00-00"]*2))

    def instruments(self, codes):
        return [SimpleNamespace(order_book_id=c, exchange="CFFEX", underlying_symbol=c[:2],
            listed_date="2023-01-01", maturity_date="2024-01-19", de_listed_date="2024-01-19",
            contract_multiplier=300. if c[:2] in {"IF", "IH"} else 200.) for c in codes]

    def get_price(self, codes, start, end, **kwargs):
        self.calls.append((codes, start))
        stamps = pd.date_range(start+" 09:31", periods=120, freq="min").append(
            pd.date_range(start+" 13:01", periods=120, freq="min"))
        index = pd.MultiIndex.from_product([codes, stamps], names=["order_book_id", "datetime"])
        return pd.DataFrame(dict(open=10., high=11., low=9., close=10., volume=100., total_turnover=1000.), index=index)


def test_daily_universe_initialization_has_bounded_transient_memory(tmp_path):
    codes = [f"{i:06d}.XSHE" for i in range(1, 3001)]
    pools = {d: codes for d in pd.bdate_range("2024-01-02", periods=180).strftime("%Y-%m-%d")}
    gc.collect()
    tracemalloc.start()
    try:
        ds = full.MinuteDataset.from_daily_universes(tmp_path, client=Client(), daily_universes=pools,
            revision="a"*40, version="test", window_check=lambda: None)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert len(ds.codes) == 3000 and len(ds.dates) == 180
    assert peak < 32*1024**2, peak


def test_continuous_dates_release_payload_memory(tmp_path):
    import psutil
    import pyarrow as pa
    client = Client()
    days = pd.bdate_range("2024-01-02", periods=24).strftime("%Y-%m-%d").tolist()
    codes = [f"{i:06d}.XSHE" for i in range(1, 65)]
    ds = full.MinuteDataset.from_daily_universes(tmp_path, client=client,
        daily_universes={d: codes for d in days}, revision="a"*40, version="test", window_check=lambda: None)
    samples = []
    tracemalloc.start()
    try:
        for day in days:
            result = ds.stock_day(day, market="XSHE")
            check = full.check_stock_day(SimpleNamespace(root=tmp_path), ds, result)
            assert check["passed"]
            full.release_day_memory()
            samples.append((tracemalloc.get_traced_memory()[0], psutil.Process().memory_info().rss))
            assert pa.total_allocated_bytes() == 0
    finally:
        tracemalloc.stop()
    assert samples[-1][0] - samples[7][0] < 2*1024**2
    assert samples[-1][1] - samples[7][1] < 64*1024**2


def test_discovery_pilot_download_and_resume_without_data_network_calls(tmp_path, monkeypatch):
    monkeypatch.setattr(full, "capacity_check", lambda args, **kwargs: dict(task_bytes=0))
    monkeypatch.setattr(importlib.metadata, "version", lambda name: "test")
    monkeypatch.setattr(full, "prior_coverage", lambda root: ({}, None))
    args = SimpleNamespace(root=tmp_path/"rq-full", prior_root=tmp_path/"prior", revision="a"*40,
                           phase="pilot", output_budget_bytes=10**9, factor_pool_catalog=[])
    client = Client()
    requests = full.RQDataRequests(args.root, client=client, revision=args.revision, window_check=lambda: None)
    pilot = full.run_download(args, requests)
    assert all(check["passed"] for check in pilot["checks"])
    assert full.signed_json(args.root/"cutoff.json")["date"] == "2024-01-03"
    args.phase = "download"
    result = full.run_download(args, requests)
    assert result["K1_passed"]
    assert len(full.read_json(args.root/"coverage_index.json")["files"]) == 2
    manifest = full.read_json(args.root/"manifest.json")
    assert manifest["complete"] and manifest["cutoff_date"] == "2024-01-03"
    count = len(client.calls)
    full.run_download(args, requests)
    assert len(client.calls) == count


def test_date_segments_resume_signed_shards_and_reject_tampering(tmp_path, monkeypatch):
    monkeypatch.setattr(full, "capacity_check", lambda args, **kwargs: dict(task_bytes=0))
    monkeypatch.setattr(importlib.metadata, "version", lambda name: "test")
    monkeypatch.setattr(full, "prior_coverage", lambda root: ({}, None))
    args = SimpleNamespace(root=tmp_path/"data", prior_root=tmp_path/"prior", revision="b"*40,
        phase="pilot", output_budget_bytes=10**9, factor_pool_catalog=[], max_dates=1)
    client = Client()
    client.days.append("2024-01-04")
    requests = full.RQDataRequests(args.root, client=client, revision=args.revision, window_check=lambda: None)
    full.run_download(args, requests)
    args.phase = "download"
    # 保留首日一个已签收批次，恢复只能补其余批次。
    pools = full.discover(args, requests)
    ds = full.dataset(args, requests, pools)
    ds.stock_day(client.days[0], market="XSHE")
    before = list(client.calls)
    result = full.run_download(args, requests)
    assert result["segment_complete"] and result["remaining_dates"] == 1
    result = full.run_download(args, requests)
    assert result["K1_passed"]
    assert client.calls.count((["000001.XSHE"], client.days[0])) == before.count((["000001.XSHE"], client.days[0]))
    part = next((args.root/"stocks/XSHE").rglob(client.days[0]+".parquet"))
    part.write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="signed stock shard"):
        full.run_download(args, requests)


def test_signed_metadata_rejects_tampering(tmp_path):
    path = tmp_path/"metadata.json"
    full.signed_json(path, {"date": "2024-01-02"})
    data = json.loads(path.read_text())
    data["value"]["date"] = "2024-01-03"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="checksum"):
        full.signed_json(path)


def test_history_verification_registers_completed_dates_with_watchdog(tmp_path, monkeypatch):
    from run_guarded import ProgressWatchdog
    clock = [0.0]
    watchdog = ProgressWatchdog(timeout_seconds=900, check_interval_seconds=60,
        paths=(tmp_path/"wait.json",), cpu_progress_min_usec=1_000_000, clock=lambda: clock[0])
    watchdog.observe_cpu_usage(0)
    days = pd.bdate_range("2024-01-02", periods=24).strftime("%Y-%m-%d").tolist()
    def accepted(ds, day, records):
        clock[0] += 61
        watchdog.observe_cpu_usage(int(clock[0]/61)*300_000)
        assert not watchdog.poll(), "completed hash checks must remain visible to the guard"
        return True
    monkeypatch.setattr(full, "accepted_day", accepted)
    assert full.resume_pending_dates(None, days, {}, control=tmp_path, revision="a"*40) == []
    receipt = full.read_json(tmp_path/"wait.json")
    assert receipt["verified_dates"] == 24 and receipt["last_date"] == days[-1]
    assert watchdog.snapshot()["cpu_progress"]["marks"] == 0
    clock[0] += 61
    assert not watchdog.poll()
    clock[0] += 901
    assert watchdog.poll(), "a stopped verification must still time out"


def test_fully_reused_market_day_has_durable_acceptance(tmp_path):
    day = "2025-10-09"
    ds = SimpleNamespace(daily_universes={day: ["000001.XSHE"]},
        prior_coverage={day: ["000001.XSHE"]})
    check = full.check_stock_day(SimpleNamespace(root=tmp_path), ds, dict(date=day, market="XSHE"))
    assert check["passed"] and check["reused_only"]
    assert full.signed_json(tmp_path/"checks/XSHE"/day/"summary.json") == check


def test_resume_accepts_prior_covered_market_and_verifies_other_shards(tmp_path):
    day = "2024-01-02"
    client = Client()
    client.days = [day]
    ds = full.MinuteDataset.from_daily_universes(tmp_path, client=client,
        daily_universes={day: ["000001.XSHE", "600000.XSHG"]},
        prior_coverage={day: ["000001.XSHE"]}, prior_identity=dict(run_id="old", manifest_sha256="d"*64),
        revision="a"*40, version="test", window_check=lambda: None)
    result = ds.stock_day(day, market="XSHG")
    full.check_stock_day(SimpleNamespace(root=tmp_path), ds, result)
    ds.market_minutes(days=[day])
    full.durable_json(tmp_path/"checks/market"/(day+".json"), full.market_day_check(ds, day))
    records = {r.path: r for r in ds.batches.records}
    before = list(client.calls)
    assert full.accepted_day(ds, day, records)
    check = full.signed_json(tmp_path/"checks/XSHE"/day/"summary.json")
    assert check["passed"] and check["reused_only"] and check["expected_codes"] == 0
    assert client.calls == before
    Path(result["parts"][0]["path"]).write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="signed stock shard"):
        full.accepted_day(ds, day, records)


def test_capacity_counts_other_tasks_and_new_growth_once(tmp_path, monkeypatch):
    monkeypatch.setattr(full, "storage_client", lambda account: SimpleNamespace(account=lambda:
        dict(size=100, details=dict(quota=dict(quota=250)))))
    args = SimpleNamespace(root=tmp_path/"data", control=tmp_path/"control", account_baseline_bytes=100,
                           output_budget_bytes=50, other_pending_bytes=40, failure_reserve_bytes=20)
    args.root.mkdir()
    args.control.mkdir()
    (args.root/"data").write_bytes(b"x"*10)
    result = full.capacity_check(args)
    assert result["projected_peak_bytes"] == 210
    args.other_pending_bytes = 100
    with pytest.raises(ValueError, match="admission"):
        full.capacity_check(args)


def test_verified_segment_upper_bound_still_checks_current_account_growth(tmp_path, monkeypatch):
    current = {"size": 100}
    monkeypatch.setattr(full, "storage_client", lambda account: SimpleNamespace(account=lambda:
        dict(size=current["size"], details=dict(quota=dict(quota=250)))))
    args = SimpleNamespace(root=tmp_path/"data", control=tmp_path, account_baseline_bytes=100,
        output_budget_bytes=50, other_pending_bytes=40, failure_reserve_bytes=20)
    result = full.capacity_check(args, task_bytes_upper_bound=20)
    assert result["task_bytes_are_upper_bound"] and result["projected_peak_bytes"] == 210
    current["size"] = 200
    with pytest.raises(ValueError, match="admission"):
        full.capacity_check(args, task_bytes_upper_bound=20)


def test_server_capacity_uses_bounded_native_prefix_pages(tmp_path, monkeypatch):
    calls = []
    root = full.Path("/home/wenjie/hdd-store/outputs/sirui/published/rqdata-1m/test")
    def page(prefix, *, token, limit):
        calls.append((prefix, token, limit))
        return dict(rows=[dict(key=prefix+str(token), bytes=10)], complete=token == "next", next_token="next")
    monkeypatch.setattr(full, "storage_client", lambda name: SimpleNamespace(page=page,
        account=lambda: dict(size=100, details=dict(quota=dict(quota=250)))))
    args = SimpleNamespace(root=root, control=tmp_path, account_baseline_bytes=100,
        output_budget_bytes=50, other_pending_bytes=40, failure_reserve_bytes=20)
    result = full.capacity_check(args)
    assert result["task_bytes"] == 20 and result["projected_peak_bytes"] == 210
    assert [c[1] for c in calls] == [None, "next"]
    assert all(c[2] == 100 for c in calls)


def test_capacity_page_retries_transient_failures_and_restores_timeout(tmp_path, monkeypatch):
    from cleanup_wangly_s3 import StorageError
    calls = []
    objects = SimpleNamespace(timeout=30, account=lambda: dict(size=100, details=dict(quota=dict(quota=250))))
    def page(prefix, *, token, limit):
        calls.append((objects.timeout, limit))
        if len(calls) == 1:
            raise StorageError(0, "TimeoutError")
        return dict(rows=[dict(key=prefix+"data", bytes=10)], complete=True, next_token=None)
    objects.page = page
    monkeypatch.setattr(full, "storage_client", lambda name: objects)
    monkeypatch.setattr(full.time, "sleep", lambda seconds: None)
    args = SimpleNamespace(root=full.Path("/home/wenjie/hdd-store/outputs/sirui/published/rqdata-1m/test"),
        control=tmp_path, account_baseline_bytes=100, output_budget_bytes=50,
        other_pending_bytes=40, failure_reserve_bytes=20)
    assert full.capacity_check(args)["task_bytes"] == 10
    assert calls == [(120, 100), (120, 100)]
    assert objects.timeout == 30
    assert full.read_json(next((tmp_path/"storage_reads").glob("*.json")))["outcome"] == "recovered"


def test_factor_pool_catalog_uses_native_signed_control_read(tmp_path, monkeypatch):
    day = "2024-01-02"
    catalog = tmp_path/"not-in-mount-cache.json"
    calls = []
    def read(path, **kwargs):
        calls.append((path, kwargs))
        return {"days": {day: {"requested_codes": ["600000", "600001"]}}}, "a"*64
    publication = SimpleNamespace(object_size=lambda path: 500,
                                  read_json=read)
    monkeypatch.setattr(full.ObjectPublication, "for_path", lambda path: publication)
    root = tmp_path/"dataset"
    (root/"coverage").mkdir(parents=True)
    pd.DataFrame(dict(rq_code=["600000.XSHG"], status=["returned"])).to_parquet(root/"coverage"/(day+".parquet"))
    ds = SimpleNamespace(root=root, dates=[day], prior_coverage={})
    result = full.factor_pool_coverage(SimpleNamespace(factor_pool_catalog=[catalog]), ds)
    assert result["missing_stock_days"] == 1
    assert calls == [(catalog, {"with_sha256": True})]
    assert full.read_json(root/"checks/K2-factor-pools.json")["catalogs"][0]["sha256"] == "a"*64


def test_month_end_components_share_client_and_keep_both_markets(tmp_path):
    root = tmp_path/"minutes"
    dates = pd.date_range("2024-01-01", "2026-10-31", freq="BME").strftime("%Y-%m-%d").tolist()
    full.signed_json(root/"calendar.json", dates)
    full.publish(root, producer="wenjie", producer_host="test", git_revision="c"*40, run_id=root.name)
    minute_files = {p.name: p.read_bytes() for p in root.iterdir()}
    calls = []
    class IndexClient:
        user = SimpleNamespace(get_quota=lambda: dict(bytes_used=0, bytes_limit=10**9))
        def get_trading_dates(self, start, end):
            return pd.to_datetime(["2023-12-29"])
        def index_components(self, code, **kwargs):
            calls.append((code, kwargs))
            count = 250 if code == "000905.XSHG" else 500
            members = [f"{i:06d}.XSHE" for i in range(1, count+1)] + [f"{600000+i:06d}.XSHG" for i in range(count)]
            return {kwargs["start_date"]: (members, "2023-01-01")}
    args = SimpleNamespace(root=root, components_root=tmp_path/"components", revision="c"*40)
    client = IndexClient()
    full.monthly_components(args, client, lambda: None)
    acceptance = full.signed_json(args.components_root/"acceptance.json")
    assert acceptance["passed"] and acceptance["rows"] == 52500
    assert len(calls) == 70 and all(c[1]["return_create_tm"] for c in calls)
    assert full.signed_json(args.components_root/"identity.json")["dates"][0] == "2023-12-29"
    full.monthly_components(args, client, lambda: None)
    assert len(calls) == 70
    assert minute_files == {p.name: p.read_bytes() for p in root.iterdir()}


def test_signed_minute_source_reuses_covered_codes_and_fetches_only_missing(tmp_path):
    from algobench.anchors.rqdata_fetch import normalize_price_bars
    root, day = tmp_path/"source", "2024-01-02"
    source_client = Client()
    frame = normalize_price_bars(source_client.get_price(["000001.XSHE"], day, day), frequency="1m")
    batches = full.BatchManifest(root/"batch_manifest.jsonl")
    record = batches.run(dataset="minute_price", batch_key="source-day", path=root/"stocks"/(day+".parquet"),
        fetcher=lambda: frame, force=False)
    (root/"requests.jsonl").write_text('{"parameters":{"codes":["000001.XSHE"]}}\n')
    full.durable_json(root/"checks"/(day+".json"), dict(passed=True, native_verified=True,
        requested_codes=["000001.XSHE"], content_sha256=record.content_sha256))
    identity = dict(schema="szse683-atlas-minute-source-v1", frequency="1m", adjust_type="none",
        skip_suspended=True, fields=list(full.MINUTE_FIELDS), rqdatac_version="test", dates=[day],
        request_universes_sha256="d"*64, producer_code_revision="a"*40)
    full.durable_json(root/"manifest.json", dict(complete=True, identity=identity, records=[asdict(record)],
        requests_sha256=full._sha256_file(root/"requests.jsonl"),
        batch_manifest_sha256=full._sha256_file(root/"batch_manifest.jsonl"), executed_code_revision="a"*40))
    publication = full.publish(root, producer="wenjie", producer_host="dataserver-1", git_revision="a"*40,
        run_id="independent-minute-source")
    verified = full.verify_reused_source(root, publication["manifest_sha256"])
    assert verified["run_id"] == "independent-minute-source"
    with pytest.raises(ValueError, match="publication signature"):
        full.verify_reused_source(root, "f"*64)
    client = Client()
    wrapped = full.SignedMinuteSourceClient(client, root=root, audit_path=tmp_path/"reuse.jsonl",
        version="test", universes_sha256="d"*64)
    codes = ["000001.XSHE", "000002.XSHE"]
    kwargs = dict(frequency="1m", fields=list(full.MINUTE_FIELDS), adjust_type="none", skip_suspended=True)
    actual = normalize_price_bars(wrapped.get_price(codes, day, day, **kwargs), frequency="1m")
    expected = normalize_price_bars(Client().get_price(codes, day, day, **kwargs), frequency="1m")
    pd.testing.assert_frame_equal(actual, expected)
    assert client.calls == [(["000002.XSHE"], day)]
    wrapped.get_price(["000001.XSHE"], day, day, **kwargs)
    assert len(client.calls) == 1
    events = [json.loads(line) for line in (tmp_path/"reuse.jsonl").read_text().splitlines()]
    assert events[0]["network_codes"] == ["000002.XSHE"] and events[1]["network_codes"] == []
    with pytest.raises(ValueError, match="identity"):
        full.SignedMinuteSourceClient(client, root=root, audit_path=tmp_path/"reuse.jsonl",
            version="wrong", universes_sha256="d"*64)
    broken = full.SignedMinuteSourceClient(client, root=root, audit_path=tmp_path/"reuse.jsonl",
        version="test", universes_sha256="d"*64)
    (root/"stocks"/(day+".parquet")).write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="signed minute source content"):
        broken.get_price(codes, day, day, **kwargs)
