"""Synthetic vertical checks against the capacity projection reader and relay ledger."""

import json
from dataclasses import replace
from unittest.mock import patch

import pytest
from research.t0_index_alpha.capacity import projection, stream
from research.t0_index_alpha.capacity.test_stream import (
    NS,
    A,
    B,
    encode,
    fixture,
    opening,
)

from research.t0_index_alpha.ledger import account, run
from research.t0_index_alpha.ledger.__main__ import order, trade
from research.t0_index_alpha.ledger.continuous import Continuous
from research.t0_index_alpha.ledger.events import LAG, relay

D, E, F = stream.DAYS[:3]
PIN = run.digest("signed day inputs")
ACK = relay.DEFAULT_ACK_LAG_NS


def init(doc):
    return {
        "previous": doc["previous"],
        "source_sha256": doc["proofs"]["settlement"],
        "settled": doc["ledger"],
    }


def inputs(root, monkeypatch, edit=None):
    proof = fixture(root, monkeypatch)
    owned = init(opening(D))
    for day in (D, E, F):
        doc = opening(day)
        if day != D:
            doc.pop("ledger")
        if edit:
            edit(day, doc)
        data = encode(doc)
        (root / "opening" / f"{day}.json").write_bytes(data)
        proof["days"][str(day)]["opening_sha256"] = projection.sha(data)
    raw = encode(proof)
    (root / "manifest.json").write_bytes(raw)
    return {
        "root": root,
        "pin": projection.sha(raw),
        "ownership": owned,
        "ownership_pin": run.digest(owned),
        "output": root / "check",
        "revision": "synthetic.v1",
    }


def block(*_):
    pytest.fail("unexpected callback")


def marks(*_):
    return {A[1]: 10, B[1]: 10}


def request(d, name, side="sell", kind="open", qty=100, ns=NS, code=A[1], leg="a"):
    return order(name, side, kind, qty=qty, leg=leg, code=code, ts=ns, date=str(d))


def body(args, day):
    return json.loads((args["output"] / f"{day}.json").read_bytes())["body"]


def money(x, y):
    assert x == pytest.approx(y, abs=1e-7, rel=0)


@pytest.mark.parametrize("reported", [0, 1000])
def test_halted_stock_is_owned_but_not_available(tmp_path, monkeypatch, reported):
    def edit(d, p):
        if d == D:
            p["rows"][0].update(halted=True, sellable=reported)
        else:
            p["rows"][0]["sellable"] = 200

    args = inputs(tmp_path, monkeypatch, edit)

    def halted(q, _):
        status = q.view(A[1], "a")
        assert status["old"] == 0 and status["suspended"]
        assert status["settled"] == status["held"] == 1000
        for i in [request(D, "b", "buy"), request(D, "s")]:
            assert q.send(i, block)["reject"] == "suspended"
        return marks()

    def resumed(q, _):
        assert q.view(A[1], "a")["old"] == 200
        assert q.send(request(E, "a", qty=300), block)["reject"] == "sellable_limit"
        assert q.send(request(E, "b", "buy", qty=300), block)["reject"] == "sellable_limit"
        assert not q.send(request(E, "c", qty=200), trade)["reject"]
        assert q.view(A[1], "a")["old"] == 0
        q.advance(NS + LAG + ACK)
        assert q.view(A[1], "a")["old"] == 0
        return marks()

    with patch.object(account, "initial", wraps=account.initial) as seed:
        flow = Continuous(**args)
        flow.run_day(D, NS, PIN, halted)
        flow.run_day(E, NS, PIN, resumed)
        assert seed.call_count == 1
    assert body(args, D)["state"]["shares"] == {A[1]: 1000}
    assert body(args, E)["state"]["shares"] == {A[1]: 800}


def test_repurchase_reserve_and_pending_repair_reentry(tmp_path, monkeypatch):
    def edit(d, p):
        if d != D:
            p["rows"][0].update(halted=d == E, sellable=0, limit_up=12)

    args = inputs(tmp_path, monkeypatch, edit)

    def sell(q, _):
        assert not q.send(request(D, "sell", qty=1000), trade)["reject"]
        q.advance(NS + LAG + ACK - 1)
        assert q.view(A[1], "a")["confirmed"] == 0
        money(q.view(A[1], "a")["reserve"], 1000 * (11 * 1.00009 - 10 * 0.99941))
        q.advance(NS + LAG + ACK)
        money(q.view(A[1], "a")["reserve"], 11000 * 1.00009)
        return marks()

    def suspended(q, _):
        v = q.view(A[1], "a")
        assert q.open_legs() == {"a": (A[1], "sell", str(D))}
        assert v["held"] == 0 and v["limit_up"] == 12
        assert v["confirmed"] == 1000 and v["closable"] == 0
        assert q.send(request(E, "fix", "buy", "repair", qty=1000), block)["reject"] == "suspended"
        money(v["reserve"], 12000 * 1.00009)
        return marks()

    def repair(q, _):
        assert q.view(A[1], "a")["closable"] == 1000
        i = replace(request(F, "fix", "buy", "repair", qty=1000), limit=12)
        assert not q.send(i, lambda x: trade(x, 12))["reject"]
        return marks()

    flow = Continuous(**args)
    flow.run_day(D, NS, PIN, sell)
    with (
        patch("research.t0_index_alpha.ledger.run.os.replace", side_effect=OSError("stop")),
        pytest.raises(OSError),
    ):
        flow.run_day(E, NS, PIN, suspended)
    assert not (args["output"] / f"{E}.json").exists()
    restored = Continuous(**args)
    assert restored.run_day(D, NS, PIN, block)["reused"]
    restored.run_day(E, NS, PIN, suspended)
    restored.run_day(F, NS, PIN, repair)
    assert body(args, E)["state"]["legs"]["a"]["remaining_shares"] == 1000
    final = body(args, F)
    assert not final["state"]["legs"] and final["state"]["shares"] == {A[1]: 1000}
    money(final["metrics"]["reserve"], 0)
    money(final["state"]["free"], 99_990_000 + 10_000 * 0.99941 - 12_000 * 1.00009)
    fresh = Continuous(**dict(args, output=tmp_path / "clean"))
    for d, fn in [(D, sell), (E, suspended), (F, repair)]:
        fresh.run_day(d, NS, PIN, fn)
        assert (tmp_path / "clean" / f"{d}.json").read_bytes() == (
            args["output"] / f"{d}.json"
        ).read_bytes()
    with pytest.raises(ValueError, match="changed input"):
        Continuous(**args).run_day(D, NS, run.digest("poison"), block)


def test_buy_first_cover_survives_lower_sellability(tmp_path, monkeypatch):
    def edit(d, p):
        if d != D:
            p["rows"][0]["sellable"] = 100

    args = inputs(tmp_path, monkeypatch, edit)

    def enter(q, _):
        q.send(request(D, "in", "buy", qty=300), trade)
        return marks()

    def repair(q, _):
        v = q.view(A[1], "a")
        assert (v["old"], v["closable"], v["confirmed"]) == (0, 100, 300)
        assert q.send(request(E, "a", "sell", "repair", qty=300), block)["reject"] == "sellable_limit"
        assert not q.send(request(E, "b", "sell", "repair"), trade)["reject"]
        q.advance(NS + LAG + ACK)
        assert q.view(A[1], "a")["closable"] == 0
        return marks()

    flow = Continuous(**args)
    flow.run_day(D, NS, PIN, enter)
    flow.run_day(E, NS, PIN, repair)
    s = body(args, E)["state"]
    assert s["shares"][A[1]] == 1200 and s["legs"]["a"]["reserved_exit_shares"] == 200


def test_lunch_and_afternoon_relay(tmp_path, monkeypatch):
    def edit(d, p):
        if d == D:
            p["ledger"] = {"cash_fen": 301000, "shares": [[A, 1000], [B, 9998699]]}
        p["rows"][1]["sellable"] = 9998699

    args = inputs(tmp_path, monkeypatch, edit)
    first = opening(D)
    edit(D, first)
    args.update(ownership=init(first), ownership_pin=run.digest(init(first)))

    def drive(q, _):
        buy = request(D, "am", "buy", qty=300)
        assert not q.send(buy, trade)["reject"]
        ns = relay.CLOSE_AM - LAG - 1
        sell = request(D, "exit", "sell", "close", qty=300, ns=ns)
        lag = relay.OPEN_PM - (ns + LAG)
        assert not q.send(sell, lambda i: trade(i, lag=lag))["reject"]
        q.advance(relay.CLOSE_AM)
        money(q.view(A[1], "a")["free"], 9.73)
        assert (
            q.send(request(D, "lunch", "buy", ns=relay.CLOSE_AM + 1), block)["reject"]
            == "outside_window"
        )
        assert q.advance(relay.OPEN_PM)[0]["qty"] == 300
        money(q.view(A[1], "a")["free"], 9.73 + 3000 * 0.99941)
        assert not q.send(request(D, "pm", "buy", qty=200, ns=relay.OPEN_PM, code=B[1], leg="b"), trade)[
            "reject"
        ]
        sell_pm = request(
            D, "pm_out", "sell", "close", qty=200, ns=relay.OPEN_PM + 2 * LAG, code=B[1], leg="b"
        )
        assert not q.send(sell_pm, trade)["reject"]
        t = sell_pm.decision_ns + LAG + ACK
        assert (
            q.send(request(D, "early", "buy", qty=200, ns=t - 1, leg="c"), block)["reject"]
            == "insufficient_free_cash"
        )
        assert not q.send(request(D, "later", "buy", qty=200, ns=t, leg="c"), trade)["reject"]
        return marks()

    Continuous(**args).run_day(D, NS, PIN, drive)
    s = body(args, D)["state"]
    assert s["shares"] == {A[1]: 1200, B[1]: 9998699}
    money(s["free"], 3010 - 5000 * 0.00068 - 2000 * 1.00009)


@pytest.mark.parametrize(
    "poison",
    [
        "seed",
        "ownership",
        "pin",
        "replacement",
        "action",
        "proof",
        "late",
        "reference",
        "sellable",
        "carry",
    ],
)
def test_no_reset_or_unverified_session(tmp_path, monkeypatch, poison):
    def edit(day, p):
        if day == D and poison == "seed":
            p["ledger"]["shares"][0][1] = 900
            p["ledger"]["cash_fen"] += 100000
            p["rows"][0]["sellable"] = 900
        if day != E:
            return
        if poison == "replacement":
            p["ledger"] = opening(D)["ledger"]
        if poison == "carry":
            p["ledger"] = opening(E)["ledger"]
        if poison == "action":
            p["rows"][0]["action"] = "split"
        if poison == "proof":
            del p["proofs"]["action"]
        if poison == "late":
            p["received"] = [str(E), NS + 1]
        if poison == "reference":
            p["rows"][1].update(reference=9, previous_close=9)
        if poison == "sellable":
            p["rows"][0]["sellable"] = 1001

    args = inputs(tmp_path, monkeypatch, edit)
    if poison == "pin":
        args["ownership"]["settled"]["cash_fen"] += 1
        with pytest.raises(ValueError, match="settlement"):
            Continuous(**args)
        return
    if poison == "ownership":
        args["ownership"]["source_sha256"] = PIN
        args["ownership_pin"] = run.digest(args["ownership"])
    flow = Continuous(**args)
    if poison in ("seed", "ownership"):
        with pytest.raises(ValueError, match="ownership"):
            flow.run_day(D, NS, PIN, block)
        return

    def drive(q, _):
        if poison == "carry":
            q.send(request(D, "in", "buy"), trade)
        if poison == "reference":
            assert not q.send(request(D, "base", "buy", "base", qty=200, code=B[1]), trade)["reject"]
        return marks()

    flow.run_day(D, NS, PIN, drive)
    with pytest.raises(ValueError):
        flow.run_day(E, NS, PIN, block)
    assert not (args["output"] / f"{E}.json").exists()
    with pytest.raises(ValueError, match="next signed"):
        flow.run_day(F, NS, PIN, block)
    with pytest.raises(ValueError, match="next signed"):
        flow.run_day(D, NS, PIN, block)


def test_spot_change_is_checked_once_and_never_posted_twice(tmp_path, monkeypatch):
    def edit(d, p):
        if d == E:
            p["ledger"] = opening(E)["ledger"]
            p["ledger"].update(changes=[[A, -100]], cash_delta_fen=99941)
            p["rows"][0]["sellable"] = 900

    args = inputs(tmp_path, monkeypatch, edit)

    def drive(q, _):
        q.send(request(D, "reduce", "sell", "base"), trade)
        return marks()

    flow = Continuous(**args)
    flow.run_day(D, NS, PIN, drive)
    flow.run_day(E, NS, PIN, marks)
    after = body(args, E)["state"]
    assert after["shares"] == after["base"] == {A[1]: 900}
    money(after["free"], 99_990_000 + 999.41)
    money(after["nav"], 100_000_000 - 0.59)
    assert not body(args, E)["orders"]


def test_reject_tampered_checkpoint(tmp_path, monkeypatch):
    args = inputs(tmp_path, monkeypatch)
    first = Continuous(**args)
    first.run_day(D, NS, PIN, marks)
    path = args["output"] / f"{D}.json"
    doc = json.loads(path.read_bytes())
    doc["body"]["state"]["free"] += 1
    path.write_bytes(encode(doc))
    with pytest.raises(ValueError, match="checkpoint"):
        Continuous(**args).run_day(D, NS, PIN, block)


def test_signed_stream_budget(tmp_path, monkeypatch):
    """Same synthetic signed axis and projection layout as capacity's 16-day gate."""
    import time

    import psutil
    from research.t0_index_alpha.capacity import test_stream as synthetic

    synthetic.test_synthetic_stream_budget(tmp_path, monkeypatch)
    budget = json.loads((tmp_path / "synthetic-budget.json").read_bytes())
    header = tmp_path / "manifest.json"
    proof = json.loads(header.read_bytes())
    days = stream.DAYS[:16]
    first = json.loads((tmp_path / "opening" / f"{D}.json").read_bytes())
    owned = init(first)
    close = {k[1]: 10 for k, q in first["ledger"]["shares"]}
    assert len(close) == 2000
    for day in days[1:]:
        path = tmp_path / "opening" / f"{day}.json"
        doc = json.loads(path.read_bytes())
        del doc["ledger"]
        raw = encode(doc)
        path.write_bytes(raw)
        proof["days"][str(day)]["opening_sha256"] = projection.sha(raw)
    raw = encode(proof)
    header.write_bytes(raw)
    args = {
        "root": tmp_path,
        "pin": projection.sha(raw),
        "ownership": owned,
        "ownership_pin": run.digest(owned),
        "output": tmp_path / "ledger",
        "revision": "synthetic.v1",
    }

    def drive(q, r):
        d = r.code_day
        assert not q.send(request(d, "in", "buy"), trade)["reject"]
        assert not q.send(request(d, "out", "sell", "close", ns=relay.OPEN_PM), trade)["reject"]
        return close

    timings = []
    sessions = []
    for replay in (False, True):
        start = time.perf_counter()
        flow = Continuous(**args)
        result = [flow.run_day(d, NS, PIN, block if replay else drive) for d in days]
        timings.append(time.perf_counter() - start)
        assert all(r["reused"] == replay for r in result)
        sessions.append(result)
    assert [x["sha256"] for x in sessions[0]] == [x["sha256"] for x in sessions[1]]
    final = body(args, days[-1])["state"]
    assert final["shares"] == dict.fromkeys(close, 1000)
    money(final["free"], first["ledger"]["cash_fen"] / 100 - 16 * 0.68)
    peak = psutil.Process().memory_info()
    evidence = {
        k: budget[k]
        for k in ("synthetic", "days", "axis", "members", "projected_rows", "diagnostic_only")
    }
    evidence.update(
        seconds=timings[0],
        resume_seconds=timings[1],
        reentry=True,
        workers=1,
        memory_scaling="streaming_bounded",
        last_sha256=result[-1]["sha256"],
        max_error_rmb=max(x["metrics"]["max_error"] for x in result),
        rss_bytes=peak.rss,
        peak_working_set_bytes=getattr(peak, "peak_wset", None),
    )
    (tmp_path / "ledger-budget.json").write_bytes(encode(evidence))


def test_intraday_halt_does_not_cancel_pre_halt_execution(tmp_path, monkeypatch):
    args = inputs(tmp_path, monkeypatch)

    def drive(q, _):
        assert not q.send(request(D, "first", "buy"), trade)["reject"]
        ns = NS + LAG + 1
        assert not q.halt(A[1], ns, PIN)
        assert q.view(A[1], "a")["confirmed"] == 0
        q.advance(NS + LAG + ACK)
        v = q.view(A[1], "a")
        assert v["confirmed"] == 100 and v["old"] == v["closable"] == 0
        assert (
            q.send(request(D, "after", "sell", "close", ns=relay.OPEN_PM), block)["reject"]
            == "suspended"
        )
        return marks()

    result = Continuous(**args).run_day(D, NS, PIN, drive)
    assert result["metrics"]["halt_receipts"][A[1]]["source_sha256"] == PIN
    assert body(args, D)["state"]["shares"] == {A[1]: 1100}


def test_pending_fill_conflicting_with_known_halt_stops_account(tmp_path, monkeypatch):
    args = inputs(tmp_path, monkeypatch)

    def drive(q, _):
        q.send(request(D, "first", "buy"), trade)
        q.halt(A[1], NS + 1, PIN)
        return marks()

    with pytest.raises(ValueError, match="confirmed halt"):
        Continuous(**args).run_day(D, NS, PIN, drive)
    assert not (args["output"] / f"{D}.json").exists()
