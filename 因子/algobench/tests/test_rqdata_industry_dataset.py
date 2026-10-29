import json
from types import SimpleNamespace

import pandas as pd
import pytest

from algobench.anchors.rqdata_industry_dataset import download_industries, normalize_industry
from algobench.anchors.rqdata_minute_dataset import DownloadWindowClosed, QuotaWait


def raw(codes):
    return pd.DataFrame(dict(index_code=["801010", "801020"][:len(codes)],
                             index_name=["agriculture", "mining"][:len(codes)]),
                        index=pd.Index(codes, name="order_book_id"))


def test_normalization_preserves_missing_and_rejects_duplicate_keys():
    codes = ["000001.XSHE", "300001.XSHE"]
    result = normalize_industry(raw(codes[:1]), codes=codes, day="2025-10-09",
                                classification_date="2025-10-09", mode="historical")
    assert result["industry"].iloc[0] == "801010"
    assert result["mode"].tolist() == ["historical", "missing"]
    with pytest.raises(ValueError, match="duplicate"):
        normalize_industry(pd.concat([raw(codes[:1])] * 2), codes=codes,
                            day="2025-10-09", classification_date="2025-10-09", mode="historical")


def test_historical_download_quota_parameters_checksums_and_resume(tmp_path):
    days = ["2025-10-09", "2026-06-30"]
    codes = ["000001", "300001"]
    panel = pd.DataFrame([dict(date=day, code=c) for day in days for c in codes])
    calls = []

    def fetch(ids, **kwargs):
        calls.append((ids, kwargs))
        return raw(ids)

    client = SimpleNamespace(user=SimpleNamespace(get_quota=lambda: dict(bytes_used=0, bytes_limit=10**9)),
                             shenwan_instrument_industry=fetch)
    args = dict(panel=panel, root=tmp_path, revision="a" * 40, signal_sha256="signal",
                is_trading_day=lambda _: False, client=client, version="test")
    manifest = download_industries(**args)
    assert manifest["complete"]
    assert len(calls) == len(manifest["requests"]) == 2
    assert calls[0][1] == dict(date=days[0], level=1, expect_df=True, market="cn")
    assert all(item["mode_counts"] == dict(historical=2) for item in manifest["files"])
    assert manifest["requests"][0]["parameters"]["order_book_ids_file"] == "codes.json"
    assert json.loads((tmp_path / "codes.json").read_text()) == calls[0][0]
    download_industries(**args)
    assert len(calls) == 2
    (tmp_path / manifest["files"][0]["path"]).write_bytes(b"bad")
    with pytest.raises(ValueError, match="checksum"):
        download_industries(**args)


def test_historical_unavailable_falls_back_to_latest_with_explicit_mode(tmp_path):
    panel = pd.DataFrame(dict(date=["2025-10-09"], code=["000001"]))

    def fetch(ids, **kwargs):
        if kwargs["date"] == "2025-10-09":
            raise PermissionError("historical data unavailable")
        return raw(ids)

    client = SimpleNamespace(user=SimpleNamespace(get_quota=lambda: dict(bytes_used=0, bytes_limit=10**9)),
                             shenwan_instrument_industry=fetch)
    result = download_industries(panel=panel, root=tmp_path, revision="a" * 40,
        signal_sha256="signal", is_trading_day=lambda _: False, client=client, version="test")
    assert result["files"][0]["historical_error"] == "PermissionError"
    assert result["files"][0]["mode_counts"] == dict(latest=1)
    assert result["requests"][0]["status"] == "failed"
    frame = pd.read_parquet(tmp_path / result["files"][0]["path"])
    assert frame["classification_date"].iloc[0] != "2025-10-09"


def test_insufficient_quota_does_not_call_industry_api(tmp_path):
    client = SimpleNamespace(user=SimpleNamespace(get_quota=lambda: dict(bytes_used=99, bytes_limit=100)))
    with pytest.raises(QuotaWait):
        download_industries(panel=pd.DataFrame(dict(date=["2025-10-09"], code=["000001"])),
            root=tmp_path, revision="a" * 40, signal_sha256="signal", is_trading_day=lambda _: False,
            client=client, version="test")


def test_window_check_precedes_initialization_and_storage(tmp_path, monkeypatch):
    from algobench.anchors import rqdata_industry_dataset as module
    def closed(*args, **kwargs):
        raise DownloadWindowClosed("synthetic closed window")
    monkeypatch.setattr(module, "assert_download_window", closed)
    root = tmp_path / "must-not-exist"
    with pytest.raises(DownloadWindowClosed):
        download_industries(panel=pd.DataFrame(), root=root, revision="a" * 40, signal_sha256="signal",
                            is_trading_day=lambda _: True)
    assert not root.exists()
