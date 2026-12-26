import json
import sys
from dataclasses import replace

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from research.t0_eval_fixture.dev_catalog import assert_zero_security_codes, file_sha256
from research.t0_index_alpha.ledger import im, im_gate, run
from research.t0_index_alpha.ledger.__main__ import day, order, seed, trade
from research.t0_index_alpha.ledger.account import CAPITAL, initial, relay
from research.t0_index_alpha.ledger.events import settle_day

D = "2024-07-19"
P = "2024-07-18"
N = "2024-07-22"
OLD = "IM2407"
NEW = "IM2408"
S = relay.SECOND


def session():
    return im.Session(
        D,
        P,
        {OLD: im.Bar(5000, 4900, 300), NEW: im.Bar(5100, 5110, 100)},
        {OLD: im.Bar(5050, 5070, 0), NEW: im.Bar(5100, 5200, 1000)},
        {OLD: D, NEW: "2024-08-16"},
        P,
        0.01,
    )


def opening():
    pos = relay.FuturesOverlayPosition(OLD, 400, 5000)
    return initial(replace(seed(), cash=2_700_000, futures=(pos,)))


def fill(c, q, px, t=1):
    return im.Fill(D, c, q, px, im.CUT + t * S, im.CUT + t * S, "synthetic")


class Executor:
    def __init__(self, reports=()):
        self.reports = reports
        self.plans = []

    def __call__(self, i):
        return trade(i)

    def im(self, plan):
        self.plans.append(plan)
        return self.reports


def roll(reports=(), market=None):
    executor = Executor(reports)
    d = replace(day(D), im=market or session())
    s, m, _ = settle_day(opening(), d, [], executor)
    return s, m, executor.plans


def test_im_roll_fee_basis_cash_and_contract_units():
    s, m, plans = roll([fill(OLD, -2, 5040), fill(NEW, 2, 5090, 2)])
    assert plans[0].orders == {OLD: -2, NEW: 2}
    r = m["im"]
    assert r["status"] == "complete"
    assert r["hold_mtm"] == 20000 and r["execution_mtm"] == 0
    assert r["buy_fee"] == pytest.approx(5090 * 400 * 0.0000115)
    assert r["sell_fee"] == pytest.approx(5040 * 400 * 0.0000115)
    assert r["roll_cost"] == pytest.approx(404)
    net = 400 * (5040 - 5000 + 5100 - 5090) - 400 * (5040 + 5090) * 0.0000115 - 404
    assert r["beta"] == 20000
    assert r["basis_net"] == pytest.approx(net - 20000)
    assert m["prev_nav_ex_basis_bp"] == pytest.approx(2.0)
    assert m["daily_total_net_bp"] == pytest.approx(net / 10000)
    assert s["margin"] == 306000 and s["variation"] == 0
    assert s["free"] == pytest.approx(3_000_000 + net - 306000, abs=1e-6)
    assert s["nav"] == pytest.approx(CAPITAL + net, abs=1e-6)
    assert s["futures"][0]["instrument"] == NEW
    assert s["futures"][0]["units"] == 400
    assert m["max_error"] < 1e-6


def test_no_price_no_trade_and_partial_roll():
    s, m, _ = roll()
    assert m["im"]["status"] == "unfilled" and m["futures_fee"] == 0
    assert s["nav"] == CAPITAL + 20000 and s["futures"][0]["instrument"] == OLD
    s, m, _ = roll([fill(OLD, -1, 5040)])
    assert m["im"]["status"] == "partial" and m["im"]["contracts"] == 1
    assert m["futures_gross"] == 18000 and m["im"]["roll_cost"] == 0
    s, m, _ = roll([fill(OLD, -2, 5040)])
    assert s["futures"] == [] and s["margin"] == 0 and m["futures_gross"] == 16000
    assert s["free"] == pytest.approx(3016000 - 400 * 5040 * im.FEE)


@pytest.mark.parametrize(
    "reports",
    [
        [fill(NEW, 2, 5090)],
        [fill(OLD, -1, 5040), fill(NEW, 1, 5090, 2)],
        [fill(OLD, -2, 5040), fill(NEW, 2, 5090)],
        [fill(OLD, -2, 0)],
        [fill(OLD, -3, 5050)],
        [fill(OLD, -1, 5040, 0)],
        [fill(OLD, -1, 5040, 180)],
        [replace(fill(OLD, -2, 5040), source_hash="")],
        [replace(fill(OLD, -1, 5040), date=N)],
    ],
)
def test_bad_execution(reports):
    with pytest.raises(ValueError):
        roll(reports)


def test_no_future_oi_or_settlement_sizing():
    poison = replace(session(), today={OLD: im.Bar(4700, 4999, 10000), NEW: im.Bar(5555, 5201, 0)})
    assert roll()[2] == roll(market=poison)[2]
    for tape in (session(), poison):
        s, m, plans = roll([fill(OLD, -2, 5040)], replace(tape, last_trade=None, csi1000_return=None))
        assert not plans and m["im"]["status"] == "diagnostic"
        assert m["im"]["plan"]["selected"] == OLD and m["im"]["plan"]["target"] == 2
        assert m["prev_nav_ex_basis_bp"] is None and s["futures"][0]["instrument"] == OLD
    with pytest.raises(ValueError):
        roll(market=replace(session(), schedule_asof=D))
    with pytest.raises(ValueError):
        roll(market=replace(session(), today={}))
    with pytest.raises(relay.CashDeficitError):
        roll(
            market=replace(session(), today={OLD: im.Bar(5000, 4900, 0), NEW: im.Bar(1, 1, 1)}),
            reports=[fill(OLD, -2, 5040), fill(NEW, 2, 13000, 2)],
        )


def test_independent_arms_and_resume(tmp_path):
    first = replace(
        session(), previous={NEW: im.Bar(5000, 5000, 30)}, today={NEW: im.Bar(5001, 5000, 50)}
    )
    second = replace(
        first, date=N, prior_date=D, previous=first.today, today={NEW: im.Bar(5003, 5000, 20)}
    )

    class Market(Executor):
        def im(self, p):
            return [fill(NEW, p.target, 5000)] if p.date == D else []

    loaded = []

    def load(d):
        loaded.append(d)
        if d == N and len(loaded) == 2:
            raise OSError("crash after first day")
        tape = first if d == D else second
        return replace(day(d), im=tape), ([order("a", "buy", date=D)] if d == D else []), Market

    config = {"root": tmp_path, "source_hashes": {D: "d", N: "n"}, "revision": "fixture"}
    with pytest.raises(OSError):
        run.paired(seed(3010000), [D, N], load, **config)
    a, b = run.paired(seed(3010000), [D, N], load, **config)
    assert loaded == [D, N, N]
    assert a["C"]["im"]["contracts"] == 3 and a["X"]["im"]["contracts"] == 2
    assert b["C"]["futures_gross"] == 1200 and b["X"]["futures_gross"] == 800
    assert b["increment_bp"] == pytest.approx(-0.04)
    assert b["X"]["prev_nav"] == a["X"]["close_nav"]
    assert run.paired(seed(3010000), [D, N], load, **{**config, "root": tmp_path / "fresh"}) == [a, b]


def test_cut_freezes_before_late_stock_refund():
    item = order("a", "buy", date=D, ts=im.CUT - 4 * S)

    class Late(Executor):
        def __call__(self, i):
            return trade(i, price=0, qty=0, lag=3 * S)

    _, m, _ = settle_day(initial(seed()), replace(day(D), im=session()), [item], Late())
    assert m["im"]["plan"]["budget"] == pytest.approx(3_000_000 - 50050)
    assert m["free"] == pytest.approx(3_000_000)


def fixture_catalog(root, patch, extra=()):
    dates = ["2024-09-27", *im_gate.DEFAULT, *extra]
    rows = [
        {
            "date": d,
            "rq_code": c,
            "settlement": 5000.0 + n,
            "close": 4990.0,
            "open_interest": 100 + (-1) ** (n + j),
        }
        for n, d in enumerate(dates)
        for j, c in enumerate(("IM2410", "IM2411"))
    ]
    path = root / "futures/daily.parquet"
    path.parent.mkdir(exist_ok=True)
    pq.write_table(pa.Table.from_pylist(rows), path)
    record = {
        "relative_path": "futures/daily.parquet",
        "sha256": file_sha256(path),
        "bytes": path.stat().st_size,
        "rows": len(rows),
        "min_date": dates[0],
        "max_date": dates[-1] if not extra else "2025-09-30",
    }
    manifest = root / "catalog_manifest.json"
    manifest.write_text(
        json.dumps(
            {"max_date": "2025-09-30", "database_queries": 0, "slices": {"futures_daily": record}}
        )
    )
    patch.setattr(im_gate, "MANIFEST", file_sha256(manifest))
    patch.setattr(im_gate, "SLICE", file_sha256(path))
    return manifest


def test_four_day_cli_and_source_pins(tmp_path, monkeypatch, capsys):
    mf = fixture_catalog(tmp_path, monkeypatch)
    out = tmp_path / "out"
    monkeypatch.setattr(
        sys, "argv", ["im_gate", "--manifest", str(mf), "--root", str(out), "--revision", "fixture"]
    )
    im_gate.main()
    receipt = json.loads(capsys.readouterr().out)
    assert_zero_security_codes(receipt)
    assert receipt["reentry"] and receipt["filled"] == 0 and receipt["selection_changes"] == 3
    assert receipt["prior_dates"][1] == "2024-09-30"
    assert json.loads((out / "im-receipt.json").read_bytes())["body"] == receipt
    with pytest.raises(ValueError):
        im_gate.panel(mf, ["2025-10-01"])
    with pytest.raises(ValueError):
        im_gate.panel(mf, im_gate.DEFAULT[::2])
    mf.write_bytes(mf.read_bytes() + b" ")
    with pytest.raises(ValueError, match="manifest SHA"):
        im_gate.panel(mf, im_gate.DEFAULT)
    mf = fixture_catalog(tmp_path, monkeypatch, ["2025-10-01"])
    with pytest.raises(ValueError, match="2025-10-01"):
        im_gate.panel(mf, im_gate.DEFAULT)


@pytest.mark.parametrize("old,change", [(1, 1), (3, -1)])
def test_same_contract_fee_only_on_delta(old, change):
    pos = relay.FuturesOverlayPosition(NEW, old * 200, 5100)
    start = initial(replace(seed(), cash=3_000_000 - old * 200 * 5100 * 0.15, futures=(pos,)))
    tape = replace(session(), today={NEW: im.Bar(5120, 5200, 200)})
    exe = Executor([fill(NEW, change, 5110)])
    state, m, _ = settle_day(start, replace(day(D), im=tape), [], exe)
    assert exe.plans[0].orders == {NEW: change}
    assert m["futures_gross"] == old * 200 * 20 + change * 200 * 10
    assert m["im"]["roll_cost"] == 0 and m["futures_fee"] == pytest.approx(5110 * 200 * 0.0000115)
    assert state["margin"] == pytest.approx(5120 * 400 * 0.15)
    assert m["im"]["contracts"] == 2 and m["im"]["status"] == "complete"


def test_settlement_gap_and_mixed_api():
    s = opening()
    d = replace(day(D), im=session())
    with pytest.raises(ValueError, match="settlement mismatch"):
        wrong = replace(session(), previous={OLD: im.Bar(5001, 4900, 300), NEW: im.Bar(5100, 5110, 100)})
        settle_day(s, replace(d, im=wrong), [], Executor())
    with pytest.raises(ValueError, match="futures settlement"):
        settle_day(s, replace(d, futures_fee=1), [], Executor())
    expired, metrics, _ = roll()
    assert metrics["im"]["expired_unrepaired"]
    with pytest.raises(ValueError, match="delivery evidence"):
        settle_day(expired, day(N), [], Executor())
