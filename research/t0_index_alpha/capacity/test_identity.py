from dataclasses import replace
from datetime import date

import pytest

from . import Account, Book, Intent, Release, compare, known_weights, measure_depth

OLD = ("XSHE", "300114")
NEW = ("XSHE", "302132")
BEFORE = date(2025, 2, 14)
CHANGE = date(2025, 2, 17)
AFTER = date(2025, 2, 18)
T = 34500 * 10**9
FULL = {
    ("XSHG", "600001"): (1000, T),
    ("XSHE", "000001"): (1000, T),
    ("XSHE", "301001"): (1000, T),
    ("XSHE", "300750"): (1000, T),
    ("XSHG", "688001"): (1000, T),
}


def batch(day, stock, *, marks=None, release=None, **kwargs):
    at = day, T
    order = Intent(
        at,
        stock,
        "1",
        "B",
        "buy",
        1,
        500000,
        1000,
        1200,
        T - 1,
        T,
        "f",
        date(2025, 1, 2),
        date(2025, 1, 3),
        "1" * 64,
        True,
    )
    account = Account("I", at, 10**10, 10**9, {stock: 500000}, {stock: 500000})
    return compare(
        at,
        [order],
        [account],
        [release or snapshot(day, stock)],
        marks or {**FULL, stock: (1000, T)},
        buy_ppm=100,
        sell_ppm=100,
        **kwargs,
    )


def snapshot(day, stock):
    at = day, T
    return Release("I", at, at, at, AFTER, "a" * 64, (stock,), ((stock, 10**9),))


@pytest.mark.parametrize("day,stock", [(BEFORE, OLD), (CHANGE, NEW), (AFTER, NEW)])
def test_exchange_day_and_chinext_limit(day, stock):
    assert batch(day, stock)["I"]["rows"][0]["cash"] == 300000


def test_unrelated_new_code_in_full_marks():
    other = ("XSHG", "600001")
    universe = {
        (exchange, f"{prefix}{n:03d}"): (1000, T)
        for exchange, prefix in (
            ("XSHG", "600"),
            ("XSHG", "601"),
            ("XSHG", "688"),
            ("XSHE", "000"),
            ("XSHE", "301"),
        )
        for n in range(1000)
    }
    result = batch(AFTER, other, marks={**universe, NEW: (3000, T)})
    assert result == batch(AFTER, other)


@pytest.mark.parametrize("day,stock", [(BEFORE, NEW), (CHANGE, OLD), (AFTER, OLD)])
def test_inactive_exchange_identity(day, stock):
    with pytest.raises(ValueError):
        batch(day, stock)


def test_normalized_source_does_not_create_exchange_quotes():
    source = replace(snapshot(BEFORE, NEW), code_space="rq_normalized")
    frozen = batch(
        BEFORE,
        OLD,
        marks={**FULL, NEW: (1000, T)},
        release=source,
        marks_space="rq_normalized",
    )
    assert frozen["I"]["rows"][0]["key"][2] == OLD[1]
    assert measure_depth(frozen, [])["I"]["sweep_fen"] == 0
    fake = Book(BEFORE, NEW, "buy", T + 1, T + 3 * 10**9, ((1000, 200),), False)
    with pytest.raises(ValueError):
        measure_depth(frozen, [fake])
    with pytest.raises(ValueError):
        batch(
            BEFORE,
            OLD,
            marks={OLD: (1000, T), NEW: (1000, T)},
            marks_space="rq_normalized",
        )


def test_carry_forward_uses_one_security():
    past = snapshot(BEFORE, OLD)
    assert batch(AFTER, NEW, release=past)["I"]["rows"][0]["member"] == 500000
    duplicate = replace(
        past, members=(OLD, NEW), weights_ppb=((OLD, 500000000), (NEW, 500000000))
    )
    with pytest.raises(ValueError):
        known_weights("I", (AFTER, T), [duplicate])
