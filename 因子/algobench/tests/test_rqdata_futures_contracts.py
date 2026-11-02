import json
from types import SimpleNamespace

import pandas as pd
import pytest

from algobench.anchors.rqdata_fetch import MINUTE_FIELDS, _sha256_file, RQDataSchemaError
from algobench.anchors.rqdata_futures_contracts import (FuturesContracts, SYMBOLS,
    active_contracts, normalize_bars, immutable_json)
from algobench.anchors.rqdata_minute_dataset import RQDataRequests

DAY = "2026-10-30"


def grid(day):
    return list(pd.date_range(day+" 09:31", periods=120, freq="min"))+list(
        pd.date_range(day+" 13:01", periods=120, freq="min"))


class Client:
    def __init__(self):
        self.calls, self.fail_new, self.short = [], False, False
        self.user = SimpleNamespace(get_quota=lambda: dict(bytes_limit=10**9, bytes_used=0))

    def get_price(self, codes, start, end, *, fields, frequency, **kwargs):
        self.calls.append(dict(codes=codes, fields=fields, frequency=frequency))
        if self.fail_new and frequency == "1m" and len(fields) == 7:
            raise RuntimeError("synthetic request failure")
        rows = [(code, stamp) for code in codes for stamp in
                ([pd.Timestamp(start)] if frequency == "1d" else grid(start))]
        index = pd.MultiIndex.from_tuples(rows, names=["order_book_id", "date" if frequency == "1d" else "datetime"])
        frame = pd.DataFrame({field: 10. for field in fields}, index=index)
        return frame.iloc[:-1] if self.short else frame


def fixture(tmp_path):
    source = tmp_path/"dominant-source"
    (source/"futures").mkdir(parents=True)
    client = Client()
    codes = [symbol+"2611" for symbol in SYMBOLS]
    frame = normalize_bars(client.get_price(codes, DAY, DAY, fields=list(MINUTE_FIELDS), frequency="1m"),
                           dataset="minute_price")
    frame.to_parquet(source/f"futures/{DAY}.parquet", index=False)
    transfer = dict(run_id=source.name, producer="wenjie", producer_host="dataserver-1", git_revision="a"*40,
        files=[dict(path=f"futures/{DAY}.parquet", sha256=_sha256_file(source/f"futures/{DAY}.parquet"))])
    (source/"TRANSFER_MANIFEST.json").write_text(json.dumps(transfer), encoding="utf-8")
    pin = _sha256_file(source/"TRANSFER_MANIFEST.json")
    (source/"_SUCCESS").write_text(json.dumps(dict(manifest_sha256=pin)), encoding="utf-8")
    information = {symbol+suffix: dict(listed_date="2026-01-01", last_trading_date=expiry)
        for symbol in SYMBOLS for suffix, expiry in [("2611", "2026-11-20"), ("2612", "2026-12-18"),
                                                  ("2703", "2027-03-19"), ("2706", "2027-06-18")]}
    client.calls.clear()
    requests = RQDataRequests(tmp_path/"new", client=client, revision="b"*40, window_check=lambda: None,
                              adaptive_quota_estimates=False)
    args = dict(root=tmp_path/"new", requests=requests, revision="b"*40, information=information,
                dates=[DAY], source_root=source, source_manifest_sha256=pin)
    return args, client


def test_expiry_selection_includes_last_trading_day_and_rolls_next_day():
    info = {"IF2610": dict(listed_date="2026-01-01", last_trading_date="2026-10-16"),
            "IF2611": dict(listed_date="2026-10-19", last_trading_date="2026-11-20"),
            "IF2612": dict(listed_date="2026-01-01", last_trading_date="2026-12-18")}
    assert active_contracts(info, "2026-10-16", "IF") == ["IF2610", "IF2612"]
    assert active_contracts(info, "2026-10-19", "IF") == ["IF2611", "IF2612"]


def test_overlap_fetches_only_open_interest_and_retains_self_contained_price_provenance(tmp_path):
    args, client = fixture(tmp_path)
    ds = FuturesContracts(**args)
    ds.daily()
    day = ds.minute_day(DAY)
    minute = [call for call in client.calls if call["frequency"] == "1m"]
    assert len(minute) == 2
    assert set(minute[0]["codes"]) == {symbol+"2611" for symbol in SYMBOLS}
    assert minute[0]["fields"] == ["open_interest"]
    assert set(minute[1]["codes"]) == {symbol+"2612" for symbol in SYMBOLS}
    assert minute[1]["fields"] == [*MINUTE_FIELDS, "open_interest"]
    assert len(day["coverage"]) == 8 and not day["issues"]
    assert {row["price_origin_run"] for row in day["coverage"] if row["rank"] == 1} == {"dominant-source"}
    result = ds.finalize(comparison_days=[DAY]*3)
    assert result["checks"]["minute_rows"] == 1920
    assert result["checks"]["daily_contract_days"] == 16
    assert result["checks"]["reused_contract_days"] == 4
    assert all(c["equal"] and c["rows"] == 960 for c in result["checks"]["dominant_comparisons"])
    assert all((ds.root/row["price_path"]).is_file() for row in day["coverage"])


def test_resume_uses_signed_partial_field_batches_and_detects_tampering(tmp_path):
    args, client = fixture(tmp_path)
    ds = FuturesContracts(**args)
    client.fail_new = True
    with pytest.raises(ValueError, match="synthetic request failure"):
        ds.minute_day(DAY)
    client.fail_new = False
    client.calls.clear()
    ds = FuturesContracts(**args)
    ds.minute_day(DAY)
    assert len(client.calls) == 1 and len(client.calls[0]["fields"]) == 7
    client.calls.clear()
    FuturesContracts(**args).minute_day(DAY)
    assert client.calls == []
    (ds.root/f"minute/oi/{DAY}.parquet").write_bytes(b"tampered")
    with pytest.raises(RQDataSchemaError, match="unverified"):
        FuturesContracts(**args).minute_day(DAY)
    assert client.calls == []


def test_data_count_differences_are_reported_and_do_not_prevent_sealing_manifest(tmp_path):
    args, client = fixture(tmp_path)
    ds = FuturesContracts(**args)
    client.short = True
    ds.daily()
    day = ds.minute_day(DAY)
    assert day["issues"]
    result = ds.finalize(comparison_days=[DAY])
    assert result["complete"]
    assert result["checks"]["daily_contract_count_issues"]
    assert result["checks"]["minute_count_issues"]
    assert result["checks"]["expired_front"] == []


def test_pinned_source_contract_and_signed_metadata_reject_changes(tmp_path):
    args, _ = fixture(tmp_path)
    ds = FuturesContracts(**args)
    immutable_json(ds.root/"tuple.json", dict(selected=[("IF", 1, "IF2611")]))
    immutable_json(ds.root/"tuple.json", dict(selected=[("IF", 1, "IF2611")]))
    (args["source_root"]/f"futures/{DAY}.parquet").write_bytes(b"tampered")
    with pytest.raises(ValueError, match="content differs"):
        ds.minute_day(DAY)
    (args["source_root"]/"TRANSFER_MANIFEST.json").write_bytes(b"tampered")
    with pytest.raises(ValueError, match="pinned"):
        FuturesContracts(**args)
