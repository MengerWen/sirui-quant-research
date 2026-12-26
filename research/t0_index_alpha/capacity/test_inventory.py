import json
from datetime import date
from hashlib import sha256

import pytest

from . import inventory as inv
from .close_pages import RANGES, check_pages, fetch_market, read_partition
from .day_source import INDEX, commit_bytes, encode
from .prior import DECISIONS, NAV, previous_day, simulate_prior
from .test_prior import sample

D = DECISIONS[0]
P = previous_day(D)


def price(code, day=P, close="10.00", volume="100", amount="1000"):
    return {
        "date": day.isoformat(),
        "order_book_id": code,
        "close": close,
        "volume": volume,
        "total_turnover": amount,
    }


def targets(root, decision):
    raw = encode(simulate_prior(decision, sample))
    commit_bytes(root / INDEX / decision.isoformat() / "amounts.json", raw)
    return sha256(raw).hexdigest()


@pytest.mark.parametrize(
    "symbol,shares,expected",
    [
        (("XSHG", "600001"), 99, 0),
        (("XSHG", "600001"), 199, 100),
        (("XSHE", "300001"), 100, 100),
        (("XSHE", "300001"), 300100, 300000),
        (("XSHG", "688001"), 199, 0),
        (("XSHG", "688001"), 200, 200),
        (("XSHG", "688001"), 201, 201),
        (("XSHG", "688001"), 100001, 100000),
        (("XSHE", "000001"), 1000100, 1000000),
    ],
)
def test_limit_lots(symbol, shares, expected):
    row = inv.position(symbol, shares * 1000 + 999, price(symbol[1] + "." + symbol[0]))
    assert row["shares"] == expected
    assert row["amount_fen"] + row["residual_fen"] == shares * 1000 + 999
    assert row["price_fen"] == 1000


@pytest.mark.parametrize(
    "bar,reason",
    [
        (None, "missing_bar"),
        (price("600001.XSHE"), "identity_mismatch"),
        (price("600001.XSHG", close=None), "missing_close"),
        (price("600001.XSHG", volume="0"), "zero_volume"),
        (price("600001.XSHG", close="10.000000000001"), "unit_ambiguous"),
        (price("600001.XSHG", close="10.001"), "unit_ambiguous"),
        (price("600001.XSHG", close="1000"), "unit_ambiguous"),
    ],
)
def test_invalid_prices_never_create_inventory(bar, reason):
    r = inv.position(("XSHG", "600001"), 100000, bar)
    assert r["status"] == reason and r["shares"] == 0 and r["residual_fen"] == 100000


@pytest.mark.parametrize("raw", ["9.999999999999998", "10.000000000000002"])
def test_binary64_tick_preserves_raw_and_lot(raw):
    row = inv.position(("XSHG", "600001"), 100000, price("600001.XSHG", close=raw))
    assert row["close_raw"] == raw and row["price_fen"] == 1000
    assert row["shares"] == 100 and row["residual_fen"] == 0 and row["tick_adjusted"]


def test_same_code_other_market_and_later_poison(tmp_path):
    digest = targets(tmp_path, D)
    calls = []

    def read(day, market):
        calls.append((day, market))
        assert day == P
        if market == "XSHG":
            return [price("600001.XSHE")]
        return [price("000001.XSHE")]

    j = inv.simulate_snapshot(D, tmp_path, digest, read)
    assert (
        len(calls) == 2
        and j["summary"]["markets"]["XSHG"]["status"]["identity_mismatch"] == 1
    )
    assert j["summary"]["markets"]["XSHE"]["status"]["missing_bar"] == 1
    assert j["summary"]["cash_fen"] + j["summary"]["stock_fen"] == NAV
    assert j["summary"]["real_sellable"] is None
    with pytest.raises(ValueError):
        inv.simulate_snapshot(
            D, tmp_path, digest, lambda day, m: [price("600001.XSHG", D)]
        )
    with pytest.raises(ValueError):
        inv.simulate_snapshot(
            D, tmp_path, digest, lambda day, m: [price("600001.XSHG")] * 2
        )
    with pytest.raises(ValueError):
        inv.simulate_snapshot(date(2025, 10, 1), tmp_path, digest, read)
    assert len(calls) == 2


def pages(day, market, count):
    return [
        {
            "date": day.isoformat(),
            "table": "daily_bar",
            "exchange": market,
            "status": "complete",
            "lower": lo,
            "upper": hi,
            "read_rows": n,
            "retained_rows": n,
            "sql_sha256": "b" * 64,
        }
        for (lo, hi), n in zip(RANGES[market], (count, 0), strict=True)
    ]


def test_gateway_bounds_and_page_completeness(tmp_path):
    for d, m in [(D, "BJSE"), (DECISIONS[-1], "XSHG"), (date(2025, 10, 1), "XSHE")]:
        with pytest.raises(ValueError):
            fetch_market(d, m)
    good = pages(P, "XSHG", 1)
    for partial in (good[:1], good * 2, [{**good[0], "retained_rows": 0}, good[1]]):
        with pytest.raises(ValueError):
            check_pages(P, "XSHG", partial, 1)
    with pytest.raises(ValueError):
        read_partition(
            tmp_path, P, "XSHG", lambda *_: ([price("600001.XSHG")], good[:1])
        )
    assert not list(tmp_path.rglob("close.*.json"))
    rows, _ = read_partition(
        tmp_path, P, "XSHG", lambda *_: ([price("600001.XSHG")], good)
    )
    assert len(rows) == 1


def test_signed_snapshot_reentry_and_first_day_only(tmp_path, monkeypatch):
    prior = tmp_path / "prior"
    out = tmp_path / "out"
    cache = tmp_path / "cache"
    monkeypatch.setattr(inv, "TARGETS", {d: targets(prior, d) for d in DECISIONS})
    calls = []

    def fetch(day, market):
        calls.append((day, market))
        codes = ["600001.XSHG"] if market == "XSHG" else ["000001.XSHE", "000002.XSHE"]
        return [price(c, day) for c in codes], pages(day, market, len(codes))

    monkeypatch.setattr(inv, "fetch_market", fetch)
    p = inv.publish_inventory(prior, cache, out, fetch=True)
    first = p.read_bytes()
    assert len(calls) == 8
    assert inv.publish_inventory(prior, cache, out, fetch=False).read_bytes() == first
    assert len(calls) == 8
    assert inv.publish_inventory(prior, cache, out, fetch=True).read_bytes() == first
    assert len(calls) == 8
    assert b'"code"' not in first and b"order_book_id" not in first
    days = json.loads(first)["days"]
    for item, day in zip(days, DECISIONS, strict=True):
        j = inv.load_inventory(out, day, item["inventory_sha256"])
        assert j["cash_fen"] + sum(row["amount_fen"] for row in j["positions"]) == NAV
        assert all(row["price_fen"] == 1000 for row in j["positions"])
        assert not j["formal_eligible"] and j["real_sellable"] is None
        if day != D:
            with pytest.raises(ValueError):
                inv.load_inventory(out, day, item["inventory_sha256"], initialize=True)
    later = out / INDEX / DECISIONS[-1].isoformat() / "inventory.json"
    later.write_bytes(b"poison")
    assert (
        inv.load_inventory(out, D, days[0]["inventory_sha256"], initialize=True)["date"]
        == D
    )
    with pytest.raises(ValueError):
        inv.load_inventory(out, DECISIONS[-1], days[-1]["inventory_sha256"])
    with pytest.raises(ValueError):
        inv.load_inventory(out, D, "a" * 64)
