import io
import json
from pathlib import Path

import pandas as pd
import pytest

from algobench.anchors import l1_io
from algobench.formal_quote_tick_collection import read_daily_bars, daily_code_ranges
from algobench.formal_quote_tick_evidence import build_formal_quote_tick_daily_validations, RQDataTickSizeEvidence
from algobench.formal_quote_tick_cache import load_cached_quote_tick_validations, validate_szse_quote_reference_inputs
from algobench.ml.artifacts import atomic_write_json, sha256_file
from test_formal_quote_tick_daily_validation import _bars

DAY = "2026-03-25"


def test_complete_quote_source_hashes_use_bounded_parallel_reads(tmp_path, monkeypatch):
    import threading
    artifacts = []
    for index in range(8):
        path = tmp_path / f"raw-{index}.json"; path.write_text(str(index))
        artifacts.append(dict(path=str(path), sha256=sha256_file(path)))
    manifest = tmp_path / "collection_manifest.json"
    atomic_write_json(manifest, dict(artifacts=artifacts))
    atomic_write_json(tmp_path / "source-proof.json", dict(status="accepted",
        collection_manifest=dict(path=str(manifest), sha256=sha256_file(manifest))))
    targets = {Path(item["path"]) for item in artifacts}
    original = Path.read_bytes
    barrier, lock, visited = threading.Barrier(4), threading.Lock(), set()
    def overlapping(path):
        if path in targets:
            with lock: visited.add(path)
            barrier.wait(timeout=3)
        return original(path)
    monkeypatch.setattr(Path, "read_bytes", overlapping)
    result = validate_szse_quote_reference_inputs(tmp_path)
    assert visited == targets and result["raw_input_file_count"] == 8
    monkeypatch.setattr(Path, "read_bytes", original)
    next(iter(targets)).write_bytes(b"changed")
    with pytest.raises(ValueError, match="raw L1 evidence file changed"):
        validate_szse_quote_reference_inputs(tmp_path)



class Process:
    def __init__(self, data): self.stdin, self.stdout, self.stderr = io.BytesIO(), io.BytesIO(data), io.BytesIO()
    def poll(self): return 0
    def wait(self): return 0


def test_l1_bounded_reader_preserves_raw_decimal_null_and_zero_fields(monkeypatch):
    columns = l1_io.DAY_TABLE_COLUMNS["daily_bar"]
    rows = [dict(order_book_id="000001.XSHE", date=DAY, prev_close="10.000000000000002", open="10.01", high="10.02",
                 low="9.99", close="10.00", limit_up="11", limit_down="9", volume="1000", total_turnover="10000.5", num_trades="100"),
            dict.fromkeys(columns, "0") | dict(order_book_id="000002.XSHE", date=DAY, prev_close="NULL")]
    data = ("\n".join("\t".join(row[c] for c in columns) for row in rows)+"\n").encode()
    monkeypatch.setattr(l1_io.subprocess, "Popen", lambda *args, **kwargs: Process(data))
    frame = l1_io.read_l1_day_page("daily_bar", day=DAY, lower="000001", upper="000002", exchange="XSHE")
    assert frame.prev_close.iloc[0] == "10.000000000000002"
    assert pd.isna(frame.prev_close.iloc[1]) and frame.volume.iloc[1] == "0"
    sql = l1_io.sql_l1_day_page("daily_bar", day=DAY, lower="000001", upper="000002", exchange="XSHE")
    assert "`date` = '2026-03-25'" in sql
    assert all(token not in sql for token in (" BETWEEN ", " IN ", "ORDER BY", "GROUP BY", "CAST(", "OFFSET"))


def test_daily_pages_are_disjoint_and_keep_sparse_historical_securities():
    calls = []
    codes = tuple(f"{index:06}" for index in range(1, 800))
    def reader(table, *, day, lower, upper, **kwargs):
        calls.append((lower, upper))
        return pd.DataFrame([dict.fromkeys(l1_io.DAY_TABLE_COLUMNS[table], "0") | dict(order_book_id=code + ".XSHE", date=day)
                             for code in codes if lower <= code <= upper])
    frame, evidence = read_daily_bars(DAY, codes, reader=reader)
    assert [code for lower, upper in calls for code in codes if lower <= code <= upper] == list(codes)
    assert int(calls[0][1]) - int(calls[0][0]) + 1 == 80
    assert int(calls[1][1]) - int(calls[1][0]) + 1 == 512
    assert len(frame) == len(codes) and frame.volume.eq("0").all()
    assert evidence["policy"] == "single-date-code-range-v1"


def test_bounded_quote_provider_matches_the_existing_scientific_validator(tmp_path, monkeypatch):
    from algobench.anchors import l1_io
    universe = pd.DataFrame([dict(date=DAY, code="000001", exchange="XSHE", security_type="CS", listed_date="1991-04-03")])
    bars = _bars().rename(columns={"code": "order_book_id"})
    bars["order_book_id"] += ".XSHE"
    rqdata = lambda codes: RQDataTickSizeEvidence({"000001": .01}, "3.5.3.1", "/verified/rqdata", "a"*64, "test", True)
    reference = build_formal_quote_tick_daily_validations(universe, [DAY], query_runner=lambda sql: bars,
                                                         rqdata_loader=rqdata)[DAY]
    monkeypatch.setattr(l1_io, "sql_daily_bar", lambda **kwargs: pytest.fail("range query entry must not be called"))
    atomic_write_json(tmp_path / "collection.json", dict(artifacts=[]))
    proof = dict(status="accepted", policy="single-date-code-range-v1", collection_manifest=dict(path=str(tmp_path / "collection.json"),
                                                                                               sha256=sha256_file(tmp_path / "collection.json")))
    atomic_write_json(tmp_path / "source-proof.json", proof)
    evidence = dict(policy="single-date-code-range-v1", source_proof_sha256=sha256_file(tmp_path / "source-proof.json"))
    bars.attrs["bounded_query_evidence"] = evidence
    actual = build_formal_quote_tick_daily_validations(universe, [DAY], daily_bar_provider=lambda *args: bars,
                                                      rqdata_loader=rqdata)[DAY]
    assert {k:v for k,v in actual.items() if k not in {"source_evidence", "validation_hash"}} == {
        k:v for k,v in reference.items() if k not in {"source_evidence", "validation_hash"}}
    path = tmp_path / "XSHE" / DAY / "quote-reference.json"
    atomic_write_json(path, dict(schema_version="szse-quote-tick-reference-v1", exchange="XSHE", date=DAY, expected_codes=["000001"],
        quote_tick_daily_validation=actual, source_proof=dict(path=str(tmp_path / "source-proof.json"), sha256=evidence["source_proof_sha256"])))
    loaded = load_cached_quote_tick_validations(universe, [DAY], root=tmp_path, window_token="win_0930_0935")[DAY]
    assert loaded["status"] == "passed" and validate_szse_quote_reference_inputs(tmp_path)["raw_input_file_count"] == 0
    document = json.loads(path.read_text(encoding="utf-8"))
    document["expected_codes"] = ["000001", "000002"]
    atomic_write_json(path, document)
    with pytest.raises(ValueError, match="membership"):
        load_cached_quote_tick_validations(universe, [DAY], root=tmp_path, window_token="win_0930_0935")


def test_l1_spec_rejects_noncanonical_ranges_and_fields():
    with pytest.raises(ValueError): daily_code_ranges(("000001", "000001"))
    with pytest.raises(ValueError): daily_code_ranges(("600000",))


def test_bounded_stock_reference_inherits_only_a_verified_full_universe(tmp_path):
    from algobench.formal_quote_tick_cache import _payload_hash
    proof = dict(status="accepted",policy="single-date-code-range-v1")
    atomic_write_json(tmp_path / "source-proof.json",proof)
    digest = sha256_file(tmp_path / "source-proof.json")
    payload = dict(status="passed", failures=[], target_date=DAY, expected_stock_count=2,
        source_evidence=dict(bounded_query_evidence=dict(source_proof_sha256=digest)))
    payload["validation_hash"] = _payload_hash(payload)
    path = tmp_path / "XSHE" / DAY / "quote-reference.json"
    atomic_write_json(path,dict(schema_version="szse-quote-tick-reference-v1",exchange="XSHE",date=DAY,
        expected_codes=["000001","000002"],quote_tick_daily_validation=payload,
        source_proof=dict(path=str(tmp_path / "source-proof.json"),sha256=digest)))
    universe = pd.DataFrame(dict(date=[DAY],code=["000002"]))
    result = load_cached_quote_tick_validations(universe,[DAY],root=tmp_path,window_token="win_0930_0935")[DAY]
    assert result["expected_stock_count"] == 1 and result["source_evidence"]["source_expected_stock_count"] == 2
    assert result["source_evidence"]["counters_scope"] == "source_full_universe"
    assert result["source_evidence"]["source_validation_hash"] == payload["validation_hash"]
    universe.code = ["000003"]
    with pytest.raises(ValueError,match="membership"):
        load_cached_quote_tick_validations(universe,[DAY],root=tmp_path,window_token="win_0930_0935")


def test_complete_quote_preflight_requires_raw_dates_and_source_paths(tmp_path):
    import hashlib
    import json
    from algobench.formal_quote_tick_cache import validate_szse_quote_reference_inputs
    with pytest.raises(ValueError, match="source proof is absent"):
        validate_szse_quote_reference_inputs(tmp_path, canonical_dates=["2024-01-02"])
    manifest = tmp_path / "collection_manifest.json"
    manifest.write_text(json.dumps(dict(dates=["2024-01-02"], artifacts=[])))
    proof = dict(status="accepted", policy="single-date-code-range-v1", date_count=1,
                 collection_manifest=dict(path=str(manifest), sha256=hashlib.sha256(manifest.read_bytes()).hexdigest()))
    (tmp_path / "source-proof.json").write_text(json.dumps(proof))
    with pytest.raises(ValueError, match="dates/paths/coverage differs"):
        validate_szse_quote_reference_inputs(tmp_path, canonical_dates=["2024-01-02"])
