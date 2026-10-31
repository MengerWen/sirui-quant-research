import json
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from algobench.anchors.rqdata_fetch import (BatchManifest, RQDataSchemaError, fetch_minute_prices,
                                           normalize_price_bars, normalize_circulating_market_cap)
from algobench.anchors.rqdata_minute_dataset import (MinuteDataset, QuotaWait,
    daily_a_share_codes, normalize_index_future_instruments)


def test_index_future_expiry_uses_documented_instrument_dates():
    item = SimpleNamespace(order_book_id="IM2606", exchange="CFFEX", underlying_symbol="IM",
                           maturity_date="2026-06-22", de_listed_date="2026-06-22",
                           listed_date="2025-10-20", contract_multiplier=200.)
    result = normalize_index_future_instruments([item])["IM2606"]
    assert result["last_trading_date"] == "2026-06-22"
    assert result["maturity_date"] == result["de_listed_date"]
    item.de_listed_date = "2026-06-23"
    with pytest.raises(ValueError, match="dates differ"):
        normalize_index_future_instruments([item])


class PriceClient:
    def __init__(self):
        self.calls = []
        self.used = 0
        self.user = SimpleNamespace(get_quota=lambda: dict(bytes_limit=10**9, bytes_used=self.used))

    def get_price(self, codes, start, end, **kwargs):
        self.calls.append(dict(codes=codes, start=start, end=end, **kwargs))
        self.used += 100
        index = pd.MultiIndex.from_product([codes, [pd.Timestamp(start + " 09:36")]], names=["order_book_id", "datetime"])
        return pd.DataFrame(dict(open=10., high=11., low=9., close=10., volume=100., total_turnover=1020.), index=index)


def test_minute_fetch_preserves_future_and_index_identity_and_uses_zstd(tmp_path):
    import pyarrow.parquet as pq
    client = PriceClient()
    manifest = BatchManifest(tmp_path / "batches.jsonl")
    args = dict(client=client, manifest=manifest, root=tmp_path / "prices", codes=["IC2510", "000905.XSHG"],
                trade_date="2025-10-09", batch_size=1)
    first = fetch_minute_prices(**args)
    second = fetch_minute_prices(**args)
    assert second.status == "cached"
    assert len(client.calls) == 2
    assert all(x["frequency"] == "1m" and x["adjust_type"] == "none" and x["skip_suspended"] for x in client.calls)
    frame = pd.read_parquet(first.path)
    assert set(frame.rq_code) == {"IC2510", "000905.XSHG"}
    assert str(frame.timestamp.dtype) == "datetime64[ns]"
    assert pq.ParquetFile(first.path).metadata.row_group(0).column(0).compression == "ZSTD"
    changed = dict(args, codes=["IC2510"])
    with pytest.raises(RQDataSchemaError, match="incompatible"):
        fetch_minute_prices(**changed)
    Path(first.path).write_bytes(b"tampered")
    with pytest.raises(RQDataSchemaError, match="incompatible"):
        fetch_minute_prices(**args)


def test_schema_and_duplicate_failures_are_not_silently_dropped():
    client = PriceClient()
    raw = client.get_price(["000001.XSHE"], "2025-10-09", "2025-10-09")
    with pytest.raises(RQDataSchemaError, match="duplicate"):
        normalize_price_bars(pd.concat([raw, raw]), frequency="1m")
    with pytest.raises(RQDataSchemaError, match="total_turnover"):
        normalize_price_bars(raw.drop(columns="total_turnover"), frequency="1m")


def test_circulating_cap_does_not_accept_total_cap():
    raw = pd.DataFrame(dict(order_book_id=["000001.XSHE"], date=["2025-10-09"],
                            a_share_market_val_in_circulation=[1e9]))
    assert normalize_circulating_market_cap(raw).circulating_market_cap.iloc[0] == 1e9
    with pytest.raises(RQDataSchemaError, match="circulating"):
        normalize_circulating_market_cap(raw.rename(columns={"a_share_market_val_in_circulation": "market_cap_3"}))


def test_dataset_records_quota_and_shard_reread_and_identity(tmp_path):
    client = PriceClient()
    args = dict(client=client, panel=pd.DataFrame(dict(code=["000001"], date=["2025-10-09"])),
                signal_sha256="a" * 64, revision="b" * 40, window_check=lambda: None, version="3.5.3.1")
    dataset = MinuteDataset(tmp_path, **args)
    result = dataset.stock_day("2025-10-09")
    assert result["rows"] == 1
    manifest = dataset.manifest()
    assert manifest["codes_sha256"]
    event = json.loads((tmp_path / "requests.jsonl").read_text().splitlines()[0])
    assert event["quota_bytes_delta"] == 100
    assert event["before"]["bytes_used"] == 0
    assert event["after"]["bytes_used"] == 100
    assert "3.5.3.1" == manifest["rqdatac_version"]
    with pytest.raises(ValueError, match="identity"):
        MinuteDataset(tmp_path, **{**args, "signal_sha256": "c" * 64})


def test_insufficient_quota_stops_before_request(tmp_path):
    client = PriceClient()
    client.user = SimpleNamespace(get_quota=lambda: dict(bytes_limit=50, bytes_used=0))
    dataset = MinuteDataset(tmp_path, client=client,
        panel=pd.DataFrame(dict(code=["000001"], date=["2025-10-09"])), signal_sha256="a" * 64,
        revision="b" * 40, window_check=lambda: None, version="3.5.3.1")
    with pytest.raises(QuotaWait):
        dataset.request("get_price", lambda: client.get_price([], "2025-10-09", "2025-10-09"),
                        parameters={}, estimated_rows=240)
    assert not client.calls
    assert json.loads((tmp_path / "requests.jsonl").read_text())["status"] == "quota_wait"


def test_window_checked_again_before_every_network_request(tmp_path):
    checks = []
    client = PriceClient()
    dataset = MinuteDataset(tmp_path, client=client,
        panel=pd.DataFrame(dict(code=["000001"], date=["2025-10-09"])), signal_sha256="a" * 64,
        revision="b" * 40, window_check=lambda: checks.append(True), version="3.5.3.1")
    for _ in range(2):
        dataset.request("sample", lambda: [], parameters={}, estimated_rows=1)
    assert checks == [True, True]


def test_strict_cache_requires_matching_record_and_content(tmp_path):
    path = tmp_path / "reference.parquet"
    manifest = BatchManifest(tmp_path / "batches.jsonl")
    frame = pd.DataFrame(dict(rq_code=["000001.XSHE"], date=["2025-10-09"],
                              open=[10.], close=[11.], prev_close=[10.], total_turnover=[100.]))
    kwargs = dict(dataset="price_reference", batch_key="reference", path=path, fetcher=lambda: frame,
                  force=False, strict_cache=True)
    manifest.run(**kwargs)
    altered = pd.read_parquet(path)
    altered["close"] = 20.
    altered.to_parquet(path, index=False)
    with pytest.raises(RQDataSchemaError, match="unverified"):
        manifest.run(**kwargs)


def test_stock_day_respects_configured_request_size(tmp_path):
    client = PriceClient()
    dataset = MinuteDataset(tmp_path, client=client,
        panel=pd.DataFrame(dict(code=["000001", "000002", "000003"], date=["2025-10-09"] * 3)),
        signal_sha256="a" * 64, revision="b" * 40, window_check=lambda: None, version="3.5.3.1")
    dataset.stock_batch_size = 2
    assert dataset.stock_day("2025-10-09")["rows"] == 3
    assert [len(call["codes"]) for call in client.calls] == [2, 1]


def test_partial_reference_cache_fetches_only_missing_stock_dates(tmp_path):
    class ReferenceClient(PriceClient):
        def get_trading_dates(self, start, end):
            return pd.to_datetime(["2025-10-08", "2025-10-09"])

        def get_price(self, codes, start, end, **kwargs):
            self.calls.append(dict(codes=codes, start=start, end=end, **kwargs))
            index = pd.MultiIndex.from_product([codes, pd.date_range(start, end)], names=["order_book_id", "date"])
            return pd.DataFrame(dict(open=10., close=11., prev_close=10., total_turnover=1000.), index=index)

        def get_factor(self, codes, factor, start, end):
            index = pd.MultiIndex.from_product([codes, pd.date_range(start, end)], names=["order_book_id", "date"])
            return pd.DataFrame({factor: 1e9}, index=index)

        def is_suspended(self, codes, start, end):
            return pd.DataFrame({code: [False, False] for code in codes},
                                index=pd.Index(pd.to_datetime(["2025-10-08", "2025-10-09"]), name="date"))

    cache = tmp_path / "cache.parquet"
    pd.DataFrame(dict(rq_code=["000001.XSHE"], date=["2025-10-08"], open=[9.], close=[10.],
                      prev_close=[9.], total_turnover=[900.], provider=["RQData"])).to_parquet(cache, index=False)
    client = ReferenceClient()
    dataset = MinuteDataset(tmp_path / "dataset", client=client,
        panel=pd.DataFrame(dict(code=["000001"], date=["2025-10-09"])), signal_sha256="a" * 64,
        revision="b" * 40, window_check=lambda: None, version="3.5.3.1")
    dataset.references(start="2025-10-08", cache_files=(cache,))
    stock_requests = [x for x in client.calls if x["codes"] == ["000001.XSHE"]]
    assert len(stock_requests) == 1
    assert stock_requests[0]["start"] == stock_requests[0]["end"] == "2025-10-09"
    saved = pd.read_parquet(dataset.root / "reference/price_reference/000.parquet")
    assert saved.set_index("date").loc["2025-10-08", "open"] == 9


def daily_dataset(root, client, pools, **kwargs):
    return MinuteDataset.from_daily_universes(root, client=client, daily_universes=pools,
        revision="a"*40, window_check=lambda: None, version="test", **kwargs)


def test_daily_universe_keeps_historical_delisted_and_listing_day():
    raw = pd.DataFrame(dict(order_book_id=["000001.XSHE", "600001.XSHG", "300001.XSHE", "200001.XSHE", "900001.XSHG", "830001.XBSE"],
        listed_date=["2024-01-02", "2020-01-01", "2024-01-03"]+["2020-01-01"]*3,
        de_listed_date=["0000-00-00", "2024-01-03"]+["0000-00-00"]*4))
    assert daily_a_share_codes(raw, "2024-01-02") == ["000001.XSHE", "600001.XSHG"]
    assert daily_a_share_codes(raw, "2024-01-03") == ["000001.XSHE", "300001.XSHE"]
    raw.loc[0, "listed_date"] = "invalid"
    with pytest.raises(ValueError, match="listing"):
        daily_a_share_codes(raw, "2024-01-02")


def test_daily_fetch_deduplicates_prior_and_writes_exact_source_index(tmp_path):
    client = PriceClient()
    day = "2025-10-09"
    pools = {day: ["000001.XSHE", "000002.XSHE", "600000.XSHG"]}
    kwargs = dict(prior_coverage={day: ["000001.XSHE"]},
                  prior_identity=dict(run_id="old", manifest_sha256="b"*64))
    ds = daily_dataset(tmp_path, client, pools, **kwargs)
    assert ds.stock_day(day, market="XSHE")["requested_codes"] == 1
    ds.stock_day(day, market="XSHG")
    assert [call["codes"] for call in client.calls] == [["000002.XSHE"], ["600000.XSHG"]]
    coverage = ds.coverage_index()
    frame = pd.read_parquet(tmp_path / coverage["files"][0]["path"]).set_index("rq_code")
    assert frame.loc["000001.XSHE", "run_id"] == "old"
    assert frame.loc["000002.XSHE", "rows"] == 1
    assert frame.loc["600000.XSHG", "status"] == "returned"
    assert ds.manifest()["daily_universes_sha256"]
    with pytest.raises(ValueError, match="identity"):
        daily_dataset(tmp_path, client, {day: ["000001.XSHE"]}, **kwargs)
    (tmp_path / "daily_universes.json").write_text("{}")
    with pytest.raises(ValueError, match="control"):
        daily_dataset(tmp_path, client, pools, **kwargs)


def test_daily_quota_wait_preserves_signed_batches_and_resumes_missing_only(tmp_path):
    day = "2025-10-09"
    client = PriceClient()
    limit = [100000]
    client.user = SimpleNamespace(get_quota=lambda: dict(bytes_limit=limit[0], bytes_used=40000*len(client.calls)))
    pools = {day: ["000001.XSHE", "000002.XSHE"]}
    ds = daily_dataset(tmp_path, client, pools)
    ds.stock_batch_size = 1
    with pytest.raises(QuotaWait):
        ds.stock_day(day, market="XSHE")
    assert len(client.calls) == 1
    limit[0] = 10**9
    resumed = daily_dataset(tmp_path, client, pools)
    resumed.stock_batch_size = 1
    result = resumed.stock_day(day, market="XSHE")
    assert [p["status"] for p in result["parts"]] == ["cached", "fetched"]
    assert len(client.calls) == 2
    Path(result["parts"][0]["path"]).write_bytes(b"changed")
    with pytest.raises(RQDataSchemaError, match="incompatible"):
        resumed.stock_day(day, market="XSHE")


def test_daily_minute_estimate_is_independent_of_account_delta_and_wide_references(tmp_path):
    client = PriceClient()
    pools = {"2025-10-09": ["000001.XSHE"], "2025-10-10": ["000001.XSHE"]}
    ds = daily_dataset(tmp_path, client, pools)
    ds.stock_day("2025-10-09", market="XSHE")
    def suspension():
        client.used += 200_000_000
        return pd.DataFrame({"000001.XSHE": [True]})
    ds.request("is_suspended", suspension, parameters={}, estimated_rows=1)
    assert ds.bytes_per_row == 128.0
    assert ds.stock_day("2025-10-10", market="XSHE")["rows"] == 1


@pytest.mark.parametrize("symbols,indices", [(("IC", "IM"), ("000905.XSHG", "000852.XSHG")),
    (("IF", "IH", "IC", "IM"), ("000016.XSHG", "000300.XSHG", "000905.XSHG", "000852.XSHG", "399006.XSHE", "000688.XSHG"))])
def test_market_minutes_defaults_and_full_history_configuration(tmp_path, symbols, indices):
    client = PriceClient()
    day = "2025-10-09"
    dominant_calls = []
    def dominant(symbol, start, end, **kwargs):
        dominant_calls.append((symbol, start, end, kwargs))
        return pd.Series([symbol+"2510"], index=[pd.Timestamp(day)])
    client.futures = SimpleNamespace(get_dominant=dominant)
    client.instruments = lambda codes: [SimpleNamespace(order_book_id=code, exchange="CFFEX", underlying_symbol=code[:2],
        maturity_date="2025-10-17", de_listed_date="2025-10-17", listed_date="2025-01-01",
        contract_multiplier=300. if code[:2] in {"IF", "IH"} else 200.) for code in codes]
    ds = daily_dataset(tmp_path, client, {day: ["000001.XSHE"]}, index_codes=indices, future_symbols=symbols)
    ds.market_minutes(days=[day])
    assert [x[0] for x in dominant_calls] == list(symbols)
    assert all(x[-1] == dict(rule=0, rank=1) for x in dominant_calls)
    assert client.calls[0]["codes"] == list(indices)
    assert client.calls[1]["codes"] == [s+"2510" for s in symbols]
    information = json.loads((tmp_path / "contract_information.json").read_text())
    assert information[symbols[0]+"2510"]["contract_multiplier"] == (300. if symbols[0] == "IF" else 200.)
    ds.market_minutes(days=[day])
    assert len(client.calls) == 2
