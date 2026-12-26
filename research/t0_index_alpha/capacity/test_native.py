import json
from datetime import date

import pytest

from .daily import publish_window
from .day_source import RQSource, read_day, rq_slice

D = date(2025, 6, 12)


class Frame:
    def __init__(self, day):
        self.day = day

    def __len__(self):
        return 2

    def reset_index(self):
        return {
            "date": [self.day] * 2,
            "order_book_id": ["600001.XSHG", "920001.BJSE"],
            "weight": [0, 0.7],
        }


class Client:
    __version__ = "3.5.3.1"

    def __init__(self):
        self.calls = []

    def index_components(self, *args, **kwargs):
        raise AssertionError("unsafe dependency")

    def index_weights_ex(self, index, *, start_date, end_date):
        assert index == "932000.INDX" and start_date == end_date
        self.calls.append(start_date)
        return Frame(start_date)


def test_fixed_days_and_separate_permissions(tmp_path):
    client = Client()
    for day, kind in [
        (D, "members"),
        (date(2025, 6, 15), "weights"),
        (date(2025, 10, 1), "weights"),
    ]:
        with pytest.raises(ValueError):
            rq_slice(client, day, kind)
    assert client.calls == []
    src = RQSource(tmp_path, 625000)
    assert src(D, "members") is None
    assert src.client is None


def test_one_source_blocked_reuse_archive_and_never_refetch(tmp_path, monkeypatch):
    client = Client()
    monkeypatch.setattr(RQSource, "_prepare", lambda self: (client, 4000000))
    monkeypatch.setattr(RQSource, "_remaining", lambda self: 3990000)
    root = tmp_path / "cache"
    path = publish_window("june", "rq", tmp_path, root)
    raw = path.read_bytes()
    assert client.calls == ["2025-06-12", "2025-06-13", "2025-06-17"]
    assert publish_window("june", "rq", tmp_path, root).read_bytes() == raw
    assert len(client.calls) == 3
    public = (tmp_path / "june-rq-anonymous.json").read_bytes()
    j = json.loads(public)
    assert j["observed_membership_days"] == 0 and j["observed_weight_days"] == 4
    assert j["sources"][0]["daily_check"]["markets"]["other"]["rows"] == 1
    assert j["sources"][0]["members"]["reason"] == "unbounded_code_lookup"
    assert j["sources"][2]["weights"]["api"] == "archived_index_weights_ex"
    assert j["june16"]["zero"] == 71 and j["coverage"] == {"strict": 0, "prior_day": 0}
    assert b"920001" not in public and b"600001.XSHG" not in public


def test_members_remain_observable_without_weights(tmp_path, monkeypatch):
    from .day_source import INDEX

    root = tmp_path / "cache"
    read_day(
        root,
        D,
        "members",
        lambda day, kind: {
            "index": INDEX,
            "date": day.isoformat(),
            "kind": kind,
            "code_space": "exchange",
            "provider": "signed",
            "members": ["600001.XSHG"],
        },
    )
    monkeypatch.setattr(RQSource, "_prepare", lambda self: (Client(), 0))
    j = json.loads(publish_window("june", "rq", tmp_path, root).read_bytes())
    assert j["observed_membership_days"] == 1 and j["observed_weight_days"] == 1
    assert j["sources"][0]["weights"]["reason"] == "quota_insufficient"


def test_bad_response_never_committed_or_repeated(tmp_path, monkeypatch):
    client = Client()
    monkeypatch.setattr(RQSource, "_prepare", lambda self: (client, 4000000))
    monkeypatch.setattr(RQSource, "_remaining", lambda self: 3990000)
    monkeypatch.setattr(
        Frame,
        "reset_index",
        lambda self: {
            "date": ["2025-06-12", "2025-06-13"],
            "order_book_id": ["600001.XSHG"] * 2,
            "weight": [1, 1],
        },
    )
    source = RQSource(tmp_path, 625000)
    with pytest.raises(ValueError):
        read_day(tmp_path, D, "weights", source)
    assert not list(tmp_path.rglob("weights.*.json"))
    assert read_day(tmp_path, D, "weights", source) is None
    assert client.calls == [D.isoformat()]


def test_june_diagnostic_keeps_unknown_separate_from_zero():
    from .quality import june_zero_check

    def doc(day, values):
        return {
            "date": day,
            "code_space": "exchange",
            "data": [{"order_book_id": k, "weight": v} for k, v in values.items()],
        }

    result = june_zero_check(
        {
            "2025-06-16": doc("2025-06-16", {"600001.XSHG": 0, "920001.BJSE": 0}),
            "2025-06-13": doc("2025-06-13", {"600001.XSHG": 0.1}),
            "2025-06-17": doc("2025-06-17", {"920001.BJSE": 0, "600001.XSHG": 0.2}),
        }
    )
    assert result["zero"] == 2 and result["other_market_zero"] == 1
    ref = result["reference_days"]
    assert ref["2025-06-12"] is None
    assert ref["2025-06-13"]["absent"] == 1 and ref["2025-06-13"]["positive"] == 1
    assert ref["2025-06-17"]["zero"] == 1 and ref["2025-06-17"]["positive"] == 1
    assert result["gap_attribution"] == result["zero_cause"] == "unverified"


def test_crash_after_fetch_blocks_repeat(tmp_path, monkeypatch):
    from . import day_source

    client = Client()
    monkeypatch.setattr(RQSource, "_prepare", lambda self: (client, 4000000))
    monkeypatch.setattr(RQSource, "_remaining", lambda self: 3990000)

    def crash(*args):
        raise InterruptedError()

    with monkeypatch.context() as m:
        m.setattr(day_source.os, "replace", crash)
        with pytest.raises(InterruptedError):
            read_day(tmp_path, D, "weights", RQSource(tmp_path, 625000))
    assert read_day(tmp_path, D, "weights", RQSource(tmp_path, 625000)) is None
    assert len(client.calls) == 1


def test_range_receipt_compares_legacy_market_scope_once(tmp_path, monkeypatch):
    from . import daily

    client = Client()
    monkeypatch.setattr(RQSource, "_prepare", lambda self: (client, 4000000))
    monkeypatch.setattr(RQSource, "_remaining", lambda self: 3990000)
    root = tmp_path / "cache"
    publish_window("june", "rq", tmp_path / "gate", root)
    legacy = {
        "date": "2025-06-16",
        "code_space": "exchange",
        "sha256": "f" * 64,
        "data": [{"order_book_id": "600001.XSHG", "weight": "0"}],
    }
    monkeypatch.setattr(daily, "_legacy", lambda day: legacy, raising=False)
    path = publish_window(
        "june", "rq", tmp_path / "compare", root, compare_archive=True
    )
    raw = path.read_bytes()
    assert (
        publish_window(
            "june", "rq", tmp_path / "compare", root, compare_archive=True
        ).read_bytes()
        == raw
    )
    assert client.calls == ["2025-06-12", "2025-06-13", "2025-06-17", "2025-06-16"]
    report = json.loads(raw)["archive_comparison"]
    assert report["common"] == 1 and report["common_changed"] == 0
    assert report["archive_only"] == 0 and report["range_only"] == 1
    assert report["range_only_bjse"] == 1 and report["range_only_sum"] == "0.7"
    assert report["residual_to_one"] == "0.3"
    assert report["common_zero"] == 1 and report["zero_cause"] == "unverified"
