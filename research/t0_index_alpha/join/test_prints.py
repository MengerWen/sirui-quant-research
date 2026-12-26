"""Acknowledgement-time checks using synthetic child orders only."""

import json
from dataclasses import fields, replace

import pytest

from research.t0_index_alpha.ledger import account, events, run
from research.t0_index_alpha.ledger.__main__ import order

from . import ARMS, _summary, gate, paired, prints
from .session import AccountDay, freeze

DAY = gate.DAYS[0]
BUY = 1.00009
SELL = 0.99941


def money(value, wanted):
    assert value == pytest.approx(wanted, abs=1e-7, rel=0)


def setup_day(side, executor):
    code = next(c for c, v in prints.CODES.items() if v == side)
    source = prints.session(gate.load(DAY, []))
    item = replace(
        order(f"{DAY}-XSHE-{code}-1PO", side, qty=500, code=code),
        passive=True,
        sequence=1,
        limit=11 if side == "buy" else 10,
    )
    day = AccountDay(
        account.initial(gate.seed()),
        replace(source, flatten=()),
        executor,
        "CSI2000",
        passive=True,
    )
    return day, item, source.quotes[gate.OPEN]


@pytest.mark.parametrize("side", ["buy", "sell"])
def test_escrow_partial_exit_and_terminal_cancel(side):
    seen = []

    def execute(i):
        seen.append(i)
        return prints.SyntheticChildren()(i)

    day, i, quotes = setup_day(side, execute)

    def view():
        return day.queue.view(i.code, i.leg_id)

    start = gate.seed().cash
    topup = 11 * BUY - 10 * SELL
    buy = side == "buy"
    assert day.send(i) == ""
    day.close(prints.FIRST - 1, quotes)
    assert seen == [i] and not day.acknowledgements and day.held[i.code] == 5000
    assert view()["old"] == 4500 and view()["closable"] == 0
    money(view()["free"], start - 500 * (11 * BUY if buy else topup))
    money(view()["reserve"], 0 if buy else 500 * topup)
    money(view()["frozen"], 500 * 11 * BUY if buy else 0)

    day.advance(prints.FIRST)
    assert view()["confirmed"] == view()["closable"] == 100 and view()["opening"]
    assert day.held[i.code] == (5100 if buy else 4900)
    money(view()["frozen"], 400 * 11 * BUY if buy else 0)
    money(view()["reserve"], 0 if buy else 100 * 11 * BUY + 400 * topup)
    day.close(prints.FIRST, quotes)
    entry, exit_order = seen
    assert entry == i and exit_order.qty == 100 and exit_order.kind == "close"
    assert exit_order.leg_id == i.leg_id and exit_order.order_id != i.order_id
    assert not exit_order.passive and exit_order.side != i.side
    day.close(prints.SECOND, quotes)
    assert len(seen) == 2 and view()["confirmed"] == 200 and view()["closable"] == 0
    assert day.audit[-1]["reject"] == "awaiting_ack"
    day.advance(prints.CANCEL - 1)
    assert view()["old"] == 4500
    money(view()["reserve"], 0 if buy else 200 * 11 * BUY + 300 * topup)
    money(view()["frozen"], 300 * 11 * BUY if buy else 0)
    assert day.advance(prints.CANCEL)[0]["cancelled"] == 300
    assert view()["old"] == 4800 and not view()["opening"]
    money(view()["frozen"], 0)
    before = start - 200 * (10 * BUY if buy else topup)
    exit_ack = prints.FIRST + events.LAG + prints.ACK
    day.advance(exit_ack - 1)
    money(view()["free"], before)
    money(view()["reserve"], 0 if buy else 200 * 11 * BUY)
    assert day.held[i.code] == (5200 if buy else 4800)
    day.advance(exit_ack)
    money(view()["free"], before + (1000 * SELL if buy else 100 * BUY))
    money(view()["reserve"], 0 if buy else 100 * 11 * BUY)
    assert view()["closable"] == 100 and not view()["closing"]
    result = day.run({})
    assert result["state"]["legs"][i.leg_id]["remaining_shares"] == 100
    assert result["orders"][0]["confirmed_qty"] == 200
    money(result["metrics"]["matched_one_way_rmb"], 1000)
    money(
        result["metrics"]["t_fees"],
        (2000 * 0.00009 + 1000 * 0.00059) if buy else (2000 * 0.00059 + 1000 * 0.00009),
    )


def test_close_requires_a_separate_child_receipt():
    calls = []

    def execute(i):
        calls.append(i)
        return prints.SyntheticChildren()(i) if i.kind == "open" else None

    day, i, quotes = setup_day("buy", execute)
    day.send(i)
    day.close(prints.FIRST, quotes)
    result = day.run({})
    assert [child.kind for child in calls] == ["open", "close"]
    assert (
        result["orders"][1]["report"] is None
        and result["orders"][1]["cancelled"] == 100
    )
    assert result["state"]["legs"][i.leg_id]["remaining_shares"] == 200
    assert result["metrics"]["matched_one_way_rmb"] == 0
    daily = _summary(
        DAY,
        dict.fromkeys(ARMS, result),
        dict.fromkeys(ARMS, True),
        dict.fromkeys(ARMS, "test"),
    )
    assert daily["vs_C"]["T"] is None and not daily["complete"]["T"]

    def reuse_open(child):
        receipt = prints.SyntheticChildren()(i)
        return receipt if child.kind == "open" else replace(receipt, queue_proof="")

    day, i, quotes = setup_day("buy", reuse_open)
    day.send(i)
    with pytest.raises(ValueError, match="tape identity"):
        day.close(prints.FIRST, quotes)


def test_passive_queue_evidence_and_route_are_required():
    def no_queue(i):
        return replace(prints.SyntheticChildren()(i), queue_proof="")

    day, i, _ = setup_day("buy", no_queue)
    with pytest.raises(ValueError, match="queue evidence"):
        day.send(i)
    day, i, _ = setup_day("buy", lambda _: pytest.fail("crossed route"))
    with pytest.raises(ValueError, match="wrong execution path"):
        day.send(replace(i, passive=False))
    with pytest.raises(ValueError, match="unsupported passive"):
        day.send(replace(i, code="600001", exchange="XSHG"))


def test_child_order_json_identity_and_path_bound_restart(tmp_path):
    data = gate.prepare(gate.panel(), gate.flow())
    s = prints.session(gate.load(DAY, data[DAY]))
    seed = gate.seed()

    def replay(path, passive, loader):
        return paired(
            seed,
            [DAY],
            loader,
            prints.select,
            root=path,
            revision="prints",
            source_hashes={DAY: gate.SOURCE},
            passive=passive,
        )

    def forbidden(_):
        pytest.fail("reloaded")

    trials = set()
    for passive in (False, True):
        path = tmp_path / str(passive)
        daily = replay(path, passive, lambda _: s)
        trials.add(daily[0]["audit"]["T"]["trial"])
        assert daily == replay(path, passive, forbidden)
        with pytest.raises(ValueError, match="checkpoint"):
            replay(path, not passive, forbidden)
        checkpoint = json.loads((path / (DAY + ".json")).read_bytes())
        assert checkpoint["sha256"] == run.digest(checkpoint["body"])
        t = checkpoint["body"]["accounts"]["T"]
        requests = freeze(s, prints.select)
        live = {
            a: AccountDay(
                account.initial(seed), s, s.new_executor(), "CSI2000", passive=passive
            ).run(requests.get(a, {}))
            for a in ARMS
        }
        # Include paired new/displaced request annotations before comparing the full day.
        trial = {a: daily[0]["audit"][a]["trial"] for a in ARMS}
        summary = _summary(DAY, live, dict.fromkeys(ARMS, True), trial)
        assert run.encode(summary) == run.encode(checkpoint["body"]["daily"])
        assert run.encode(live) == run.encode(checkpoint["body"]["accounts"])
        children = [
            events.Intent(**{f.name: r[f.name] for f in fields(events.Intent)})
            for r in t["orders"]
        ]
        _, metrics, rows = events.settle_day(
            account.initial(seed), s.day, children, s.new_executor()
        )
        assert run.encode(rows) == run.encode(t["orders"]) and metrics == t["metrics"]
        for r in rows:
            assert r["confirmed_qty"] + r["cancelled"] == r["qty"]
            assert sum(p["fee_1e7"] for p in r["report"]["fills"]) == r["fee_1e7"]
        assert len(t["state"]["legs"]) == (2 if passive else 0)
    assert len(trials) == 2


def test_future_print_does_not_change_early_close():
    def observe(second_qty):
        requests = []

        def execute(i):
            requests.append(i)
            result = prints.SyntheticChildren()(i)
            if i.kind == "open":
                one, two = result.fills
                return replace(
                    result,
                    fills=(
                        one,
                        prints.fill(i.side, two.received_ns, second_qty, two.cents),
                    ),
                )
            return result

        day, i, quotes = setup_day("buy", execute)
        day.send(i)
        day.close(prints.FIRST, quotes)
        snapshot = (
            list(requests),
            dict(day.held),
            day.queue.view(i.code, i.leg_id),
            list(day.acknowledgements),
        )
        return snapshot, day.run({})["state"]["legs"][i.leg_id]["remaining_shares"]

    first, left = observe(100)
    second, right = observe(200)
    assert first == second and first[0][-1].qty == 100
    assert (left, right) == (100, 200)


def test_passive_proof_cannot_be_routed_to_active_exit():
    def execute(i):
        return replace(prints.SyntheticChildren()(i), queue_proof="passive-only")

    day, i, quotes = setup_day("buy", execute)
    day.send(i)
    with pytest.raises(ValueError, match="passive evidence on active path"):
        day.close(prints.FIRST, quotes)
