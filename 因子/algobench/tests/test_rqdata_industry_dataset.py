import json
import socket
from types import SimpleNamespace

import pandas as pd
import pytest

from algobench.anchors.rqdata_industry_dataset import (download_industries, normalize_industry,
    assert_industry_download_window, SocketBudget, PacedSocket)
from algobench.anchors.rqdata_minute_dataset import DownloadWindowClosed, QuotaWait


def raw(codes):
    return pd.DataFrame(dict(index_code=[["801010", "801020"][i % 2] for i in range(len(codes))],
                             index_name=[["agriculture", "mining"][i % 2] for i in range(len(codes))]),
                        index=pd.Index(codes, name="order_book_id"))


def test_normalization_preserves_missing_and_rejects_duplicate_keys():
    codes = ["000001.XSHE", "300001.XSHE"]
    result = normalize_industry(raw(codes[:1]), codes=codes, day="2025-10-09",
                                classification_date="2025-10-09", mode="historical")
    assert result["industry"].iloc[0] == "agriculture"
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
                             get_instrument_industry=fetch)
    args = dict(panel=panel, root=tmp_path, revision="a" * 40, signal_sha256="signal",
                is_trading_day=lambda _: False, client=client, version="test")
    manifest = download_industries(**args)
    assert manifest["complete"]
    assert len(calls) == len(manifest["requests"]) == 2
    assert calls[0][1] == dict(date=days[0], source="sws", level=1, market="cn")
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
                             get_instrument_industry=fetch)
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
    monkeypatch.setattr(module, "assert_industry_download_window", closed)
    root = tmp_path / "must-not-exist"
    with pytest.raises(DownloadWindowClosed):
        download_industries(panel=pd.DataFrame(), root=root, revision="a" * 40, signal_sha256="signal",
                            is_trading_day=lambda _: True)
    assert not root.exists()


@pytest.mark.parametrize("stamp,closed", [("08:49:59", False), ("08:50:00", True),
    ("09:34:59", True), ("09:35:00", False), ("14:59:59", False)])
def test_industry_window_and_minute_download_window_are_separate(stamp, closed):
    moment = pd.Timestamp("2026-10-29 " + stamp, tz="Asia/Shanghai").to_pydatetime()
    if closed:
        with pytest.raises(DownloadWindowClosed):
            assert_industry_download_window(moment, is_trading_day=lambda _: True)
    else:
        assert_industry_download_window(moment, is_trading_day=lambda _: True)
    assert_industry_download_window(moment, is_trading_day=lambda _: False)
    if stamp in ("09:35:00", "14:59:59"):
        from algobench.anchors.rqdata_minute_dataset import assert_download_window
        with pytest.raises(DownloadWindowClosed):
            assert_download_window(moment, is_trading_day=lambda _: True)


def test_small_batches_keep_exact_reconstructable_api_parameters(tmp_path):
    panel = pd.DataFrame(dict(date="2025-10-09", code=[f"000{i:03}" for i in range(5)]))
    calls = []
    def fetch(ids, **kwargs):
        calls.append(ids)
        return raw(ids)
    client = SimpleNamespace(user=SimpleNamespace(get_quota=lambda: dict(bytes_used=0, bytes_limit=10**9)),
                             get_instrument_industry=fetch)
    result = download_industries(panel=panel, root=tmp_path, revision="a" * 40,
        signal_sha256="signal", is_trading_day=lambda _: False, client=client, version="test", batch_size=2)
    assert list(map(len, calls)) == [2, 2, 1]
    codes = json.loads((tmp_path / "codes.json").read_text())
    for call, event in zip(calls, result["requests"]):
        start, end = event["parameters"]["order_book_ids_slice"]
        assert codes[start:end] == call


def test_socket_byte_budget_limits_chunks_and_records_actual_payload():
    clock = [0.]
    def sleep(seconds):
        clock[0] += seconds
    budget = SocketBudget(clock=lambda: clock[0], sleep=sleep)
    class Sock:
        def setsockopt(self, *args): pass
        def getsockopt(self, *args): return 8192
        def recv(self, size, flags): return b"x" * size
        def recv_into(self, buffer, size, flags):
            buffer[:size] = b"y" * size
            return size
        def send(self, data, flags): return len(data)
        def fileno(self): return 17
    sock = PacedSocket(Sock(), budget)
    assert len(sock.recv(10000)) == 4096
    buffer = bytearray(10000)
    assert sock.recv_into(buffer) == 4096
    sock.sendall(b"z" * 10000)
    state = budget.snapshot()
    assert state["received_payload_bytes"] == 8192
    assert state["sent_payload_bytes"] == 10000
    assert state["receive_calls"] == 2 and state["send_calls"] == 3
    assert clock[0] == pytest.approx(8192 / 65536 + 10000 / 16384)
    assert state["received_payload_bytes"] / state["elapsed_seconds"] <= 65536
    assert state["sent_payload_bytes"] / state["elapsed_seconds"] <= 16384
    assert sock.fileno() == 17


def test_socket_file_reader_consumes_paced_receive_budget():
    left, right = socket.socketpair()
    budget = SocketBudget(sleep=lambda _: None)
    paced = PacedSocket(right, budget)
    try:
        left.sendall(b"hello")
        with paced.makefile("rb", buffering=0) as stream:
            assert stream.read(5) == b"hello"
        assert budget.bytes["recv"] == 5
        assert budget.calls["recv"] == 1
    finally:
        paced.close()
        left.close()


def test_completion_preserves_classified_names_and_only_fetches_missing(tmp_path):
    from algobench.anchors.rqdata_industry_dataset import complete_industry_coverage
    from algobench.anchors.rqdata_fetch import _sha256_file
    day = "2025-10-09"
    frame = pd.DataFrame(dict(date=day, code=["000001", "001221"], industry=["480000", None],
        industry_name=["bank", None], classification_date=day, mode=["historical", "missing"]))
    folder = tmp_path / "days"
    folder.mkdir()
    shard = folder / (day + ".parquet")
    frame.to_parquet(shard, index=False)
    (tmp_path / "codes.json").write_text(json.dumps(["000001.XSHE", "001221.XSHE"]))
    m = dict(complete=True, files=[dict(path="days/"+shard.name, date=day, rows=2,
        bytes=shard.stat().st_size, sha256=_sha256_file(shard))], requests=[], network_control={})
    (tmp_path / "manifest.json").write_text(json.dumps(m))
    calls = []
    def fetch(ids, **kwargs):
        calls.append(ids)
        return pd.DataFrame(dict(first_industry_code=["801140.INDX"], first_industry_name=["light"]),
            index=pd.Index(ids, name="order_book_id"))
    client = SimpleNamespace(user=SimpleNamespace(get_quota=lambda: dict(bytes_used=0, bytes_limit=10**9)),
                             get_instrument_industry=fetch)
    result = complete_industry_coverage(root=tmp_path, revision="a"*40, is_trading_day=lambda _:False, client=client)
    assert calls == [["001221.XSHE"]]
    assert result["complete"] and result["canonical_key"] == "industry_name"
    assert result["reconciliation"]["preserved_classifications"] == 1
    assert result["reconciliation"]["filled_historical"] == 1
    actual = pd.read_parquet(shard)
    assert actual["industry"].tolist() == ["bank", "light"]
    complete_industry_coverage(root=tmp_path, revision="a"*40, is_trading_day=lambda _:False, client=client)
    assert len(calls) == 1
