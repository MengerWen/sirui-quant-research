"""End-to-end mark and repair tests on a single synthetic signed stream."""

import json

import pytest

from research.t0_index_alpha.ledger import run
from research.t0_index_alpha.ledger.terminal import compare_accounts, mark_day
from research.t0_index_alpha.ledger.terminal_gate import split
from research.t0_index_alpha.ledger.tests.test_continuous import (
    ACK,
    LAG,
    NS,
    PIN,
    A,
    Continuous,
    D,
    E,
    block,
    inputs,
    marks,
    money,
    request,
    trade,
)

CODE = A[1]
WAIT = LAG + ACK


def packet(d, arm, previous=None):
    return {
        "arm": arm,
        "scope": "one-executor",
        "date": str(d),
        "predecessor": None if previous is None else [previous["date"], previous["pin"]],
        "actions": {CODE: "none"},
        "close": {CODE: 10},
        "limit_up": {CODE: 11},
    }


def read(args, d):
    return json.loads((args["output"] / f"{d}.json").read_bytes())


def test_mark_and_repair(tmp_path, monkeypatch):
    args = inputs(tmp_path, monkeypatch)

    def open_part(q, _):
        assert not q.send(request(D, "buy", "buy", qty=300), lambda i: trade(i, 9.5))["reject"]
        q.advance(NS + WAIT - 1)
        assert q.view(CODE, "a")["closable"] == 0
        assert not q.send(
            request(D, "sell", "sell", "close", 300, NS + WAIT),
            lambda i: trade(i, 11, qty=100, lag=2 * ACK),
        )["reject"]
        q.advance(NS + 2 * WAIT)
        v = q.view(CODE, "a")
        assert v["confirmed"] == 300 and v["closing"]
        q.advance(NS + 2 * WAIT + ACK)
        money(q.view(CODE, "a")["free"] - v["free"], 1100 * 0.99941)
        return marks()

    def repair(q, _):
        assert q.view(CODE, "a")["closable"] == 200
        i = request(E, "repair", "sell", "repair", 200)
        assert not q.send(i, lambda x: trade(x, 10.5))["reject"]
        return marks()

    first = Continuous(**args).run_day(D, NS, PIN, open_part)
    ck = read(args, D)
    e = packet(D, "T")
    for change in (
        {"close": {}},
        {"actions": {}},
        {"actions": {CODE: "dividend"}},
        {"actions": {CODE: "split"}},
    ):
        assert mark_day(str(D), ck, first["sha256"], e | change) is None
    for change in ({"date": str(E)}, {"close": {CODE: 9.99}}):
        with pytest.raises(ValueError):
            mark_day(str(D), ck, first["sha256"], e | change)
    x = mark_day(str(D), ck, first["sha256"], e)
    money(x["buy_cost"], 1900 * 1.00009)
    money(x["realized"], 1100 * 0.99941 - 950 * 1.00009)
    money(x["open_net"], 2000 - 1900 * 1.00009)
    money(x["pnl"], x["t_net"])
    flow = Continuous(**args)
    assert flow.run_day(D, NS, PIN, block)["reused"]
    second = flow.run_day(E, NS, PIN, repair)
    doc = read(args, E)
    e2 = packet(E, "T", x)
    assert mark_day(str(E), doc, second["sha256"], e2) is None
    with pytest.raises(ValueError):
        mark_day(str(E), doc, second["sha256"], e2 | {"predecessor": [str(D), PIN]}, previous=x)
    for bad in (x | {"date": "2024-06-28"}, x | {"open_net": 0}, x | {"arm": "D"}):
        with pytest.raises(ValueError):
            mark_day(
                str(E),
                doc,
                second["sha256"],
                e2 | {"predecessor": [bad["date"], bad["pin"]]},
                previous=bad,
            )
    y = mark_day(str(E), doc, second["sha256"], e2, previous=x)
    money(y["realized"], 2100 * 0.99941 - 1900 * 1.00009)
    money(y["t_net"], 2100 * 0.99941 - 2000)
    money(y["open_change"], -x["open_net"])
    money(y["pnl"] + x["pnl"], 3200 * 0.99941 - 2850 * 1.00009)
    money(y["pnl"] + x["pnl"], y["realized"] + x["realized"])
    assert y["buy_qty"] == 0
    out = tmp_path / "attribution.json"
    with monkeypatch.context() as mp:

        def stop(*_):
            raise OSError("interrupted")

        mp.setattr(run.os, "replace", stop)
        with pytest.raises(OSError):
            run.publish(out, x)
    assert not out.exists()
    run.publish(out, x)
    restored = json.loads(out.read_bytes())
    assert restored["sha256"] == run.digest(x)
    assert mark_day(str(E), doc, second["sha256"], e2, previous=restored["body"]) == y
    doc["body"]["metrics"]["close_nav"] += 1
    with pytest.raises(ValueError):
        mark_day(str(E), doc, second["sha256"], e2, previous=x)


def test_paired_arms_and_unknown(tmp_path, monkeypatch):
    args = inputs(tmp_path, monkeypatch)
    rows = {}
    for arm, qty in {"T": 300, "D": 200, "B": 100, "C": 0}.items():

        def sell(q, _, size=qty):
            if size:
                assert not q.send(request(D, "entry", "sell", qty=size), trade)["reject"]
            return marks()

        spec = args | {"revision": arm, "output": tmp_path / arm}
        pin = Continuous(**spec).run_day(D, NS, PIN, sell)["sha256"]
        doc = read(spec, D)
        e = packet(D, arm)
        row = mark_day(str(D), doc, pin, e)
        money(row["liability"], 10 * qty)
        money(row["locked"], 11 * qty * 1.00009)
        money(row["pnl"], -10 * qty * 0.00059)
        money(row["open_net"], row["pnl"])
        if qty:
            assert mark_day(str(D), doc, pin, e | {"limit_up": {}}) is None
            with pytest.raises(ValueError):
                mark_day(str(D), doc, pin, e | {"limit_up": {CODE: 12}})
        rows[arm] = row
    index = {"date": str(D), "name": "CSI2000", "bp": 31.5}
    pairs = compare_accounts(str(D), rows, index=index)["pairs"]
    for k, diff in {"T-C": 300, "T-D": 100, "T-B": 200}.items():
        money(pairs[k]["pnl_gap"], -diff * 10 * 0.00059)
        money(pairs[k]["fixed_gap_bp"] * 10000, pairs[k]["pnl_gap"])
        money(pairs[k]["relative_gap_bp"], pairs[k]["prev_nav_gap_bp"])
    missing = compare_accounts(str(D), rows | {"D": None})
    assert missing["pairs"]["T-D"] is None and missing["pairs"]["T-C"]["relative_gap_bp"] is None
    assert missing["pairs"]["T-B"]["pnl_gap"] == pairs["T-B"]["pnl_gap"]
    for change in ({"date": str(E)}, {"name": "CSI1000"}):
        with pytest.raises(ValueError):
            compare_accounts(str(D), rows, index=index | change)
    with pytest.raises(ValueError):
        compare_accounts(str(D), rows | {"B": rows["B"] | {"scope": "other"}})
    with pytest.raises(ValueError):
        compare_accounts("2025-10-01", {})


def test_aggregate_fees_and_partial_cost():
    totals = {
        "keys": 1,
        "covered_keys": 1,
        "outside_keys": 0,
        "entry_filled": 200,
        "exit_filled": 100,
        "entry_gross_fen": 200000,
        "exit_gross_fen": 110000,
        "entry_fee_1e7": 1800000,
        "exit_fee_1e7": 6490000,
        "submitted_shares": 200,
        "entry_limit_loss": 0,
        "entry_depth_loss": 0,
        "exit_limit_loss": 100,
        "exit_depth_loss": 0,
        "pending_shares": 100,
        "pending_cost_yuan": 1000.09,
        "exit_partial": 1,
        "closed": 0,
    }
    doc = {"account_net": None, "totals": totals}
    result = split(doc)
    money(result["partial_net"], 1100 * 0.99941 - 1000.09)
    assert result["terminal_mv"] is result["account_net"] is None
    for key in ("entry_fee_1e7", "exit_fee_1e7", "pending_shares"):
        with pytest.raises(ValueError):
            split(doc | {"totals": totals | {key: totals[key] + 1}})
