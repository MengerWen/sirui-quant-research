from dataclasses import replace
from datetime import date

import pytest

from . import Account, Book, Intent, Release, compare, known_weights, measure_depth

DAY = date(2025, 9, 30)
SECOND = 10**9
T = (9 * 3600 + 35 * 60) * SECOND
AT = DAY, T
A = ("XSHG", "600001")
B = ("XSHE", "000001")
C = ("XSHG", "688001")
OLD = (date(2025, 9, 29), T)
BASE = Release(
    "CSI2000",
    OLD,
    OLD,
    OLD,
    DAY,
    "a" * 64,
    (A, B),
    ((A, 600_000_000), (B, 400_000_000)),
)


def test_known_only_after_all_three_clocks():
    for name in ("published", "received", "effective"):
        future = replace(BASE, **{name: (DAY, T + 1)}, weights_ppb=())
        assert known_weights(BASE.index, AT, [BASE, future]) == BASE
    now = replace(
        BASE, received=AT, effective=AT, members=(C,), weights_ppb=((C, 10**9),)
    )
    assert known_weights(BASE.index, AT, [now, BASE]) == now
    assert known_weights("CSI500", AT, [BASE]) is None


@pytest.mark.parametrize(
    "changes",
    [
        {"members": (A,)},
        {"members": (A, A, B)},
        {"source_sha256": ""},
        {"weights_ppb": ((A, 500_000_000), (A, 500_000_000))},
        {"weights_ppb": ((A, 500_000_000), (B, 400_000_000))},
        {"weights_ppb": ((A, 10**9), (B, 0))},
    ],
)
def test_invalid_current_release_blocks_fallback(changes):
    with pytest.raises(ValueError):
        known_weights(BASE.index, AT, [BASE, replace(BASE, effective=AT, **changes)])


ORDER = Intent(
    AT,
    A,
    "a",
    "D",
    "buy",
    1,
    5000,
    1000,
    1100,
    T - 1,
    T,
    "f1",
    date(2025, 8, 29),
    date(2025, 9, 1),
    "c" * 64,
    True,
)
ACCOUNT = Account(
    BASE.index,
    AT,
    10_000_000_000,
    300_000_000,
    {A: 5_820_000, B: 3_880_000},
    {A: 320, B: 500},
)
MARKS = {A: (1000, T), B: (1000, T), C: (1000, T)}


def run(orders=(ORDER,), accounts=(ACCOUNT,), releases=(BASE,), marks=MARKS):
    return compare(AT, orders, accounts, releases, marks, buy_ppm=1000, sell_ppm=1000)


def test_common_demand_and_tracking():
    alt = replace(BASE, index="CSI500", members=(C,), weights_ppb=((C, 10**9),))
    alt_account = replace(
        ACCOUNT, index=alt.index, held={C: 9_700_000}, sellable={C: 201}
    )
    missing = replace(ACCOUNT, index="CSI1000")
    orders = [ORDER, replace(ORDER, stock=C)]
    results = run(orders, [ACCOUNT, alt_account, missing], [BASE, alt])
    for index, cap in zip((BASE.index, alt.index, missing.index), (300, 201, 0)):
        r = results[index]
        assert r["totals_fen"]["demand"] == 10_000_000
        assert r["totals_fen"]["cash"] == cap * 1000
        assert len(r["rows"]) == 2
    assert results[missing.index]["tracking"] is None
    assert results[BASE.index]["tracking"]["active_share_bp"] == pytest.approx(300)
    assert results[BASE.index]["tracking"]["spot_target_gap_bp"] == pytest.approx(0)


def test_same_batch_reserves_old_stock_and_cash():
    orders = [
        replace(ORDER, event_id="b", sequence=2),
        replace(ORDER, shares=200),
        replace(ORDER, stock=B, sequence=3),
    ]
    account = replace(ACCOUNT, free_fen=400_399)
    r = run(orders, [account])[BASE.index]
    assert [row["cash"] for row in r["rows"]] == [200, 100, 0]
    assert r["cash_used_fen"] == 300300
    assert r["totals_fen"]["inventory"] == 800000
    assert account.sellable[A] == 320


def test_sell_reserve_and_fees():
    account = replace(ACCOUNT, free_fen=300000, sellable={A: 5000})
    r = run([replace(ORDER, side="sell")], [account])[BASE.index]
    assert r["rows"][0]["cash"] == 2900
    assert r["cash_used_fen"] == 296090
    assert r["rows"][0]["buyback_fen"] == 3193190


def test_missing_evidence_and_leakage():
    for i in (
        replace(ORDER, tradable=None),
        replace(ORDER, fold=""),
        replace(ORDER, source_sha256=""),
    ):
        row = run([i])[BASE.index]["rows"][0]
        assert row["cash"] == 0 and row["reason"]
    for i in (
        replace(ORDER, feature_available_ns=T + 1),
        replace(ORDER, source_received_ns=T + 1),
        replace(ORDER, label_matured=ORDER.test_start),
        replace(ORDER, at=OLD),
    ):
        with pytest.raises(ValueError):
            run([i])
    with pytest.raises(ValueError):
        run([ORDER, ORDER])
    with pytest.raises(ValueError):
        run(marks={**MARKS, A: (1000, T + 1)})


BOOK = Book(
    DAY, A, "buy", T + 1, T + 3 * SECOND, ((998, 100), (1000, 135), (1001, 100)), False
)


def test_frozen_requests_shared_depth_and_partial_fill():
    frozen = run([replace(ORDER, shares=200), replace(ORDER, event_id="b", sequence=2)])
    stale = replace(BOOK, event_ns=T, levels=((900, 2000),))
    actual = measure_depth(
        frozen,
        [stale, BOOK, replace(BOOK, received_ns=T + 4 * SECOND, levels=((999, 500),))],
    )
    r = actual[BASE.index]
    assert [row["depth"] for row in r["rows"]] == [200, 35]
    assert r["totals_fen"]["depth"] == 235000
    assert r["sweep_fen"] == 234800
    assert r["loss_fen"]["depth"] == 65000
    assert sum(r["loss_fen"].values()) + 235000 == r["totals_fen"]["demand"]
    assert "depth" not in frozen[BASE.index]["totals_fen"]
    other = measure_depth(frozen, [])[BASE.index]
    assert other["totals_fen"]["cash"] == 300000 and other["sweep_fen"] == 0


@pytest.mark.parametrize(
    "changes",
    [
        {"event_ns": T},
        {"received_ns": T + 3 * SECOND - 1},
        {"received_ns": T + 6 * SECOND + 1},
        {"halted": None},
        {"halted": True},
        {"levels": ()},
        {"levels": ((999, 0),)},
        {"levels": ((1000, 1), (999, 1))},
        {"levels": tuple((900 + j, 100) for j in range(11))},
    ],
)
def test_depth_rejects_stale_or_invalid(changes):
    r = measure_depth(run(), [replace(BOOK, **changes)])[BASE.index]
    assert r["rows"][0]["depth"] == 0 and r["rows"][0]["depth_reason"]


def test_lunch_and_day_firewalls():
    late = (DAY, 41400 * SECOND - SECOND)
    frozen = compare(
        late,
        [replace(ORDER, at=late)],
        [replace(ACCOUNT, at=late)],
        [BASE],
        MARKS,
        buy_ppm=0,
        sell_ppm=0,
    )
    after = replace(BOOK, event_ns=late[1] + 1, received_ns=late[1] + 3 * SECOND)
    assert measure_depth(frozen, [after])[BASE.index]["sweep_fen"] == 0
    with pytest.raises(ValueError):
        measure_depth(frozen, [replace(BOOK, day=date(2025, 10, 1))])

    def forbidden():
        raise AssertionError("越界读取")
        yield

    with pytest.raises(ValueError):
        compare((date(2025, 10, 1), T), forbidden(), [], [], {}, buy_ppm=0, sell_ppm=0)


def test_inventory_shortage_counted_once_after_cash_binds():
    account = replace(ACCOUNT, free_fen=0)
    r = run([ORDER, replace(ORDER, event_id="b")], [account])[BASE.index]
    assert r["totals_fen"]["inventory"] == 300000
    assert r["totals_fen"]["cash"] == 0


def test_published_weight_moves_target_but_adds_no_old_stock():
    changed = replace(BASE, weights_ppb=((A, 700_000_000), (B, 300_000_000)))
    frozen = run(releases=[changed])[BASE.index]
    assert frozen["tracking"]["spot_target_gap_bp"] == pytest.approx(970)
    assert frozen["rows"][0]["target_fen"] == 6_790_000_000
    assert frozen["rows"][0]["cash"] == 300


def test_sell_depth_and_round_trip_reserve_identity():
    sell = replace(ORDER, side="sell")
    b = replace(BOOK, side="sell", levels=((1001, 100), (1000, 200), (999, 200)))
    r = measure_depth(run([sell]), [b])[BASE.index]
    row = r["rows"][0]
    assert row["depth"] == 300
    assert row["cash_used_fen"] + 300000 - 300 == row["buyback_fen"] == 330330
    assert row["sweep_fen"] == 300100


def test_expiry_and_ambiguous_versions():
    expired = replace(BASE, effective=(OLD[0], T + 1), valid_through=OLD[0])
    assert known_weights(BASE.index, AT, [BASE, expired]) is None
    with pytest.raises(ValueError):
        known_weights(BASE.index, AT, [BASE, replace(BASE, source_sha256="b" * 64)])
    with pytest.raises(ValueError):
        run(accounts=[replace(ACCOUNT, sellable={C: 201})])
    with pytest.raises(ValueError):
        run([replace(ORDER, stock=("XSHE", A[1]))])
    assert measure_depth(run([]), [])[BASE.index]["sweep_fen"] == 0


def test_synthetic_receipt_crash_and_retry(tmp_path, monkeypatch):
    import json

    from . import __main__ as cli

    def crash(*args):
        raise InterruptedError()

    with monkeypatch.context() as m:
        m.setattr(cli.os, "replace", crash)
        with pytest.raises(InterruptedError):
            cli.publish(tmp_path)
    assert not (tmp_path / "capacity.json").exists()
    path = cli.publish(tmp_path)
    original = path.read_bytes()
    assert cli.publish(tmp_path).read_bytes() == original
    receipt = json.loads(original)
    assert receipt["scope"] == "synthetic"
    assert len(receipt["accounts"]) == 3
    assert receipt["accounts"]["CSI2000"]["sweep_fen"] == 234800
    path.write_bytes(b"{}")
    with pytest.raises(ValueError):
        cli.publish(tmp_path)


def test_partial_sell_locks_only_swept_shares_at_fee_inclusive_upper():
    frozen = run([replace(ORDER, side="sell")])
    book = replace(BOOK, side="sell", levels=((1001, 137),))
    row = measure_depth(frozen, [book])[BASE.index]["rows"][0]
    assert row["sweep_fen"] == 137137
    assert row["sweep_fee_fen"] == 138
    assert row["sweep_buyback_fen"] == 150851
    assert row["sweep_cash_fen"] == 150851 - 137137 + 138
    assert row["sweep_cash_fen"] <= row["cash_used_fen"]
    with pytest.raises(ValueError):
        measure_depth(frozen, [replace(book, levels=((1101, 100),))])


def test_partial_buy_cost_does_not_fund_sibling_orders():
    frozen = run(
        [ORDER, replace(ORDER, stock=B, sequence=2)],
        [replace(ACCOUNT, free_fen=300300)],
    )
    result = measure_depth(frozen, [BOOK])[BASE.index]
    assert result["rows"][0]["sweep_cash_fen"] == 234800 + 235
    assert result["rows"][1]["cash"] == 0
    assert result["free_left_fen"] == 0


def test_shared_depth_across_decisions():
    from . import measure_sequence

    first = run([replace(ORDER, shares=200)])
    later = DAY, T + SECOND
    second = compare(
        later,
        [replace(ORDER, at=later)],
        [replace(ACCOUNT, at=later, sellable={A: 120})],
        [BASE],
        MARKS,
        buy_ppm=1000,
        sell_ppm=1000,
    )
    book = replace(BOOK, event_ns=T + 2 * SECOND, received_ns=T + 4 * SECOND)
    batches = [(first, [book]), (second, [book])]

    def depths(items):
        return [r[BASE.index]["rows"][0]["depth"] for r in measure_sequence(items)]

    assert depths(batches) == [200, 35]
    assert depths(batches) == [200, 35]
    assert depths(
        [batches[0], (second, [replace(book, received_ns=T + 5 * SECOND)])]
    ) == [200, 35]
    fresh = replace(book, event_ns=T + 3 * SECOND, received_ns=T + 5 * SECOND)
    assert depths([batches[0], (second, [fresh])]) == [200, 100]
    for bad in (
        batches[::-1],
        batches[:1] * 2,
        [batches[0], (second, [replace(book, levels=((999, 500),))])],
        [batches[0], (second, [replace(book, event_ns=T + 3 * SECOND)])],
    ):
        with pytest.raises(ValueError):
            depths(bad)
