import json
from datetime import date

import pytest

from .daily import run_window
from .day_source import read_day

DAY = date(2025, 2, 14)


def test_guard_precedes_all_io(tmp_path):
    def forbidden(*args):
        raise AssertionError("越界调用")

    with pytest.raises(ValueError):
        read_day(tmp_path, date(2025, 10, 1), "weights", forbidden)
    assert not list(tmp_path.iterdir())


def test_single_partition_identity_and_reentry(tmp_path):
    calls = []

    def fetch(day, kind):
        calls.append((day, kind))
        return {
            "index": "932000.INDX",
            "date": day.isoformat(),
            "kind": kind,
            "provider": "fixture",
            "code_space": "exchange",
            "members": ["000001.XSHE"],
        }

    first = read_day(tmp_path, DAY, "members", fetch)
    assert read_day(tmp_path, DAY, "members", fetch) == first
    assert calls == [(DAY, "members")]
    assert first["received"] is None
    path = next(tmp_path.rglob("members.*.json"))
    path.write_bytes(b"{}")
    with pytest.raises(ValueError):
        read_day(tmp_path, DAY, "members", fetch)
    assert len(calls) == 1


def fixture(day, kind):
    item = {
        "date": day.isoformat(),
        "index": "932000.INDX",
        "kind": kind,
        "provider": "fixture",
        "code_space": "exchange",
        "sha256": "a" * 64,
        "expected_count": 2,
    }
    code = "300114.XSHE" if day < date(2025, 2, 17) else "302132.XSHE"
    other = "600001.XSHG" if day < date(2025, 6, 16) else "600002.XSHG"
    if kind == "members":
        item["members"] = [code, other]
    else:
        item["data"] = [
            {"order_book_id": code, "weight": 0.4},
            {"order_book_id": other, "weight": 0.6},
        ]
        item["weight_unit"] = "fraction"
    return item


def test_effective_day_does_not_backfill_replacement():
    result = run_window("june", fixture)
    first, change, after = result["days"]
    assert first["prior_day"]["action"] == "initialize"
    assert change["membership"]["added"] == change["membership"]["removed"] == 1
    assert change["prior_day"]["action"] == "wait"
    assert change["prior_day"]["target_snapshot"] == "2025-06-12"
    assert after["prior_day"]["action"] == "replace"
    assert after["prior_day"]["events"] == ["2025-06-16"]
    assert after["prior_day"]["target_snapshot"] == "2025-06-16"
    assert after["prior_day"]["candidate_open"] == "2025-06-17"
    assert result["coverage"]["strict"] == 0
    for row in result["days"]:
        assert "members.received" in row["strict"]["missing"]
        assert "weights.published" in row["strict"]["missing"]


def test_rename_does_not_create_rebalance():
    result = run_window("rename", fixture)
    assert [r["prior_day"]["action"] for r in result["days"]] == [
        "initialize",
        "hold",
        "hold",
    ]
    assert result["days"][1]["membership"]["renamed"] == 1


def test_same_day_weight_poison_cannot_change_prior_decision():
    def poison(day, kind):
        item = fixture(day, kind)
        if day == date(2025, 6, 16) and kind == "weights":
            item["data"][0]["weight"] = 0
        return item

    a = run_window("june", fixture)["days"]
    b = run_window("june", poison)["days"]
    assert a[1]["prior_day"] == b[1]["prior_day"]
    assert b[2]["prior_day"]["action"] == "wait"
    assert b[2]["prior_day"]["target_snapshot"] == "2025-06-12"
    assert b[2]["prior_day"]["zero"] == 1


def test_strict_requires_bound_clocks():
    def stamped(day, kind):
        return {
            **fixture(day, kind),
            "published": [day.isoformat(), 1],
            "received": [day.isoformat(), 2],
            "effective": [day.isoformat(), 3],
            "valid_through": day.isoformat(),
            "clock_proof_sha256": "c" * 64,
        }

    result = run_window("june", stamped)
    assert result["coverage"]["strict"] == 3
    assert result["days"][1]["strict"]["action"] == "replace"

    def late(day, kind):
        item = stamped(day, kind)
        if kind == "weights":
            item["received"] = [day.isoformat(), 36000 * 10**9]
        return item

    assert run_window("june", late)["coverage"]["strict"] == 0


def test_strict_uses_still_valid_prior_evidence_without_assuming_receipt():
    def stamped(day, kind):
        if kind == "weights" and day == date(2025, 2, 17):
            return fixture(day, kind)
        return {
            **fixture(day, kind),
            "published": [day.isoformat(), 1],
            "received": [day.isoformat(), 2],
            "effective": [day.isoformat(), 3],
            "valid_through": "2025-02-18",
            "clock_proof_sha256": "c" * 64,
        }

    result = run_window("rename", stamped)
    assert result["days"][1]["strict"]["snapshot"] == "2025-02-14"
    assert result["days"][1]["strict"]["action"] == "hold"


def test_sdk_single_day_adapter_and_missing_clocks():
    from .day_source import rq_slice

    class Frame:
        def __len__(self):
            return 1

        def reset_index(self):
            return {"date": [DAY], "order_book_id": ["300114.XSHE"], "weight": [1.0]}

    class Client:
        __version__ = "fixture"

        def index_components(self, index, *, start_date, end_date, return_create_tm):
            assert start_date == end_date == DAY.isoformat() and return_create_tm
            return {DAY: (["302132.XSHE"], "2025-02-13")}

        def index_weights_ex(self, index, *, start_date, end_date):
            assert start_date == end_date == DAY.isoformat()
            return Frame()

    m = rq_slice(Client(), DAY, "members")
    w = rq_slice(Client(), DAY, "weights")
    assert m["published"] is None and w["received"] is None
    assert m["code_space"] == "rq_normalized" and w["code_space"] == "exchange"
    assert m["source_create_time"] == "2025-02-13"
    with pytest.raises(ValueError):
        rq_slice(Client(), date(2025, 10, 1), "weights")


def test_unobserved_days_are_in_denominator():
    result = run_window("rename", lambda day, kind: None)
    assert result["observed_weight_days"] == 0
    assert result["coverage"] == {"strict": 0, "prior_day": 0}
    assert len(result["days"]) == 3


def test_incomplete_day_not_overwritten(tmp_path, monkeypatch):
    from . import day_source

    def crash(*args):
        raise InterruptedError()

    with monkeypatch.context() as m:
        m.setattr(day_source.os, "replace", crash)
        with pytest.raises(InterruptedError):
            read_day(tmp_path, DAY, "weights", fixture)
    assert not list(tmp_path.rglob("*.json"))
    assert read_day(tmp_path, DAY, "weights", fixture) == read_day(
        tmp_path, DAY, "weights"
    )


def test_real_cli_cache_mode_has_no_implicit_fetch(tmp_path):
    from .daily import publish_window

    result = json.loads(
        publish_window("rename", "offline", tmp_path, tmp_path / "empty").read_bytes()
    )
    assert result["coverage"] == {"strict": 0, "prior_day": 0}
    assert result["observed_weight_days"] == 0


def test_synthetic_cli_replay_and_isolation(tmp_path):
    from .daily import publish_window

    path = publish_window("june", "synthetic", tmp_path)
    raw = path.read_bytes()
    assert publish_window("june", "synthetic", tmp_path).read_bytes() == raw
    result = json.loads(raw)
    assert result["coverage"] == {"strict": 2, "prior_day": 2}
    assert result["matched_weight_days"] == 4
    assert result["days"][2]["strict"]["action"] == "replace"
    with pytest.raises(ValueError):
        publish_window("june", "offline", tmp_path, tmp_path / "fixtures")


def test_local_single_day_archive_priority_is_diagnostic_only(tmp_path, monkeypatch):
    import lzma
    from hashlib import sha1

    from . import day_source

    blob = lzma.compress(json.dumps({"300114.XSHE": 0.4, "600001.XSHG": 0.6}).encode())
    digest = sha1(
        f"blob {len(blob)}\0".encode() + blob, usedforsecurity=False
    ).hexdigest()
    monkeypatch.setattr(day_source, "_ARCHIVE", tmp_path)
    monkeypatch.setattr(day_source, "_EVENT_BLOBS", {DAY.isoformat(): digest})
    path = tmp_path / f"rq-event-weights-{DAY.isoformat()}.json.xz"
    path.write_bytes(blob)

    def forbidden(*args):
        raise AssertionError("不应再次请求")

    row = read_day(tmp_path / "local", DAY, "weights", forbidden)
    assert row["provider"] == "archived_index_weights_ex"
    assert row["published"] is None and row["received"] is None
    path.write_bytes(b"bad")
    with pytest.raises(ValueError):
        read_day(tmp_path / "local", DAY, "weights", forbidden)


def test_incomplete_clock_and_outside_exchange_are_reported():
    def incomplete(day, kind):
        item = fixture(day, kind)
        if kind == "weights":
            item["data"][1]["order_book_id"] = "123456.XBSE"
            item.update(
                received=[day.isoformat(), None],
                published=[day.isoformat(), 1],
                effective=[day.isoformat(), 2],
                valid_through=day.isoformat(),
                clock_proof_sha256="c" * 64,
            )
        return item

    result = run_window("june", incomplete)
    assert result["matched_weight_days"] == 0 and result["coverage"]["prior_day"] == 0
    assert "weights.received" in result["days"][1]["strict"]["missing"]
    assert result["sources"][0]["daily_check"]["unsupported"] == 1
