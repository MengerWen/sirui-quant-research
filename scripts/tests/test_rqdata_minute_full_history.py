import importlib.metadata
import json
from types import SimpleNamespace

import pandas as pd
import pytest

import run_rqdata_minute_full_history as full


class Client:
    def __init__(self):
        self.calls = []
        self.user = SimpleNamespace(get_quota=lambda: dict(bytes_used=0, bytes_limit=10**9))
        self.days = ["2024-01-02", "2024-01-03"]
        self.futures = SimpleNamespace(get_dominant=lambda symbol, *args, **kwargs:
            pd.Series([symbol+"2401"]*2, index=pd.to_datetime(self.days)))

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


def test_signed_metadata_rejects_tampering(tmp_path):
    path = tmp_path/"metadata.json"
    full.signed_json(path, {"date": "2024-01-02"})
    data = json.loads(path.read_text())
    data["value"]["date"] = "2024-01-03"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="checksum"):
        full.signed_json(path)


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
