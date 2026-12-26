import json
from datetime import date
from hashlib import sha256

import pytest

from . import close_pages as cp
from . import inventory as inv
from . import valuation as val
from .prior import DECISIONS, NAV, previous_day
from .test_inventory import pages, price, targets

FIRST = DECISIONS[0]


def test_cash_categories_star_and_cap():
    a = inv.position(("XSHG", "688001"), 201999, price("688001.XSHG"))
    b = inv.position(("XSHG", "688002"), 199999, price("688002.XSHG"))
    c = inv.position(("XSHE", "300001"), 300101999, price("300001.XSHE"))
    d = inv.position(("XSHE", "000001"), 200000, price("000001.XSHE", volume="0"))
    data = {"positions": [a, b, c, d], "cash_fen": NAV - 201000 - 300000000}
    rec = val.audit_cash(data)
    assert rec["markets"]["XSHG"]["below_minimum_fen"] == 199999
    assert rec["markets"]["XSHG"]["lot_fen"] == 999
    assert rec["markets"]["XSHE"]["zero_volume_fen"] == 200000
    assert rec["markets"]["XSHE"]["order_limit_fen"] == 101999
    a["shares"] = 200
    with pytest.raises(ValueError):
        val.audit_cash(data)


def test_reference_gap_and_missing_mark():
    ref = {"prev_close_fen": 950}
    row = val.change(201, 1000, ref, 1050)
    assert row["reference_gap_fen"] == -10050
    assert row["from_reference_fen"] == 20100
    assert row["price_change_fen"] == 10050
    assert val.change(201, 1000, ref, None)["price_change_fen"] is None
    assert (
        val.change(201, 1000, {"prev_close_fen": None}, 1050)["price_change_fen"]
        == 10050
    )
    for day, kind in [
        (date(2025, 10, 1), "reference"),
        (previous_day(FIRST), "factor"),
        (FIRST, "end_close"),
    ]:
        with pytest.raises(ValueError):
            cp.fetch_market(day, "XSHG", kind=kind)


def test_separate_reads_and_crash_resume(tmp_path, monkeypatch):
    prior = tmp_path / "prior"
    old = tmp_path / "old"
    cache = tmp_path / "cache"
    out = tmp_path / "out"
    monkeypatch.setattr(inv, "TARGETS", {d: targets(prior, d) for d in DECISIONS})

    def codes(m):
        return ["600001.XSHG"] if m == "XSHG" else ["000001.XSHE", "000002.XSHE"]

    def fetch(day, market):
        symbols = codes(market)
        return [price(c, day) for c in symbols], pages(day, market, len(symbols))

    monkeypatch.setattr(inv, "fetch_market", fetch)
    report = inv.publish_inventory(
        prior, old / "anchors/raw/reference", old / "inventory", fetch=True
    )
    j = json.loads(report.read_bytes())
    monkeypatch.setattr(
        val,
        "LOCKS",
        {d: x["inventory_sha256"] for d, x in zip(DECISIONS, j["days"], strict=True)},
    )
    monkeypatch.setattr(
        val,
        "CLOSES",
        {
            (previous_day(d), m): x["sources"][m]["sha256"]
            for d, x in zip(DECISIONS, j["days"], strict=True)
            for m in cp.RANGES
        },
    )
    requests = []

    def load(day, market, *, kind):
        k = day, market, kind
        if len(requests) == 1 and not failed:
            failed.append(k)
            raise RuntimeError("interrupted")
        assert k not in requests
        requests.append(k)
        rows = []
        for s in codes(market):
            obj = {"order_book_id": s, "date": day.isoformat()}
            obj.update(
                {
                    "reference": {
                        "prev_close": "9.5",
                        "limit_up": "10.45",
                        "limit_down": "8.55",
                    },
                    "end_close": {"close": "11"},
                    "factor": {"ex_cum_factor": "1.1"},
                }[kind]
            )
            rows.append(obj)
        meta = pages(day, market, len(rows))
        for p in meta:
            p["table"] = cp.CONTRACTS[kind][0]
        return rows, meta

    with pytest.raises(ValueError):
        val.publish(old, old / "cache", out, fetch=True)
    failed = []
    monkeypatch.setattr(val, "fetch_market", load)
    with pytest.raises(RuntimeError):
        val.publish(old, cache, out, fetch=True)
    path = val.publish(old, cache, out, fetch=True)
    raw = path.read_bytes()
    assert len(requests) == 18
    assert val.publish(old, cache, out, fetch=True).read_bytes() == raw
    assert val.publish(old, cache, out).read_bytes() == raw
    assert len(requests) == 18 and b'"code"' not in raw
    summary = json.loads(raw)
    init = val.load_initial(out, summary["initial_sha256"])
    for d, r in zip(DECISIONS, summary["days"], strict=True):
        assert r["cash_fen"] == init["cash_fen"]
        mark = val.load_end(out, d, r["end_sha256"])
        assert [x["shares"] for x in mark["rows"]] == [
            x["shares"] for x in init["rows"]
        ]
        assert mark["nav_fen"] == NAV + (
            sum(x["shares"] for x in init["rows"]) * 100 if d == DECISIONS[-1] else 0
        )
        assert not mark["formal_eligible"]
    with pytest.raises(ValueError):
        cp.read_partition(
            old / "anchors/raw/reference", FIRST, "XSHE", expected="a" * 64
        )
    first = summary["days"][0]
    for d in DECISIONS:
        (out / d.isoformat() / "end.json").write_bytes(b"poison")
    (
        old / "inventory" / inv.INDEX / DECISIONS[-1].isoformat() / "inventory.json"
    ).write_bytes(b"poison")
    assert val.initial(old) == init
    ref = val.load_reference(out, FIRST, first["reference_sha256"])
    assert not {"close_fen", "volume", "factor"} & ref["rows"][0].keys()
    with pytest.raises(ValueError):
        val.load_end(out, FIRST, first["end_sha256"])
    with pytest.raises(ValueError):
        val.load_reference(out, FIRST, sha256(b"bad").hexdigest())
    with pytest.raises(ValueError):
        val.load_reference(out, date(2025, 10, 1), first["reference_sha256"])
