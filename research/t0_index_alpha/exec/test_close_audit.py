"""Control cases for ticket identity, levels, arrival ties, fees and read-only reentry."""
from copy import deepcopy

import pytest

from research.t0_index_alpha.exec import close_audit as a


def sample(delta=0):
    day = a.DAYS[0]
    pre, post, orders = {}, {}, []
    for i, (kind, t, side, ladder, prices, rate) in enumerate((
        ("open", 34505, "buy", "asks", (1000, 1001), 9),
        ("close", 40800, "sell", "bids", (1002, 1001), 59),
    )):
        d = t*a.SEC
        oid = f"{day}/{d}/{kind}/XSHE/000001/{side}"
        k = (d, "000001")
        pre[k] = dict(received_ns=d-a.SEC, **{ladder: [[prices[0], 500]]})
        at = d+3*a.SEC
        e, r = at+delta, at+250000000
        levels = [[prices[0], 200], [prices[1], 300 if not i else 200]]
        post[k] = dict(event_ns=e, received_ns=r, official=True, **{ladder: levels})
        fills = [dict(cents=p, qty=n, fee_1e7=p*n*rate, event_ns=e, received_ns=r,
                      ack_ns=r+50000000) for p, n in levels]
        gross = sum(p*n for p, n in levels)
        n = sum(z["qty"] for z in fills)
        rep = dict(date=day, code=k[1], side=side, order_id=oid, arrival_ns=at,
                   fills=fills, qty=n, book_event_ns=e, book_received_ns=r)
        orders.append(dict(date=day, kind=kind, decision_ns=d, qty=500, limit=10.01,
                           confirmed_qty=n, order_id=oid, exchange="XSHE", sequence=i,
                           source_received_ns=d-a.SEC, gross=gross/100, fee=gross*rate/10**7,
                           fee_1e7=gross*rate, report=rep, side=side, release_ns=r+50000000,
                           code=k[1], reject=None, leg_id="entry", cancelled=500-n))
    state = dict(marks={"000001": 10.15}, legs={"entry": {"remaining_shares": 100}})
    return day, dict(orders=orders, state=state), pre, post, 0


@pytest.mark.parametrize("delta", [-1, 0, 1])
def test_timing(delta):
    stats, tickets = a.account(*sample(delta))
    key = "confirmed" if delta > 0 else "missing_followup"
    assert stats[key]["trades"] == 1 and stats[key]["prints"] == 2
    assert stats[key]["filled"] == 400 and stats[key]["matched_net_1e7"] == (
        (400600-400240)*a.FEN-400600*59-400240*9)
    assert stats[key]["mark_minus_net_sale_1e7"] == (406000-400600)*a.FEN+400600*59
    assert stats["end_remaining"] == 100
    merged = a.merge(dict.fromkeys(a.NAMES, tickets))
    assert merged["distinct_requests"] == merged["distinct_market_keys"] == 1
    assert merged["missing_market_keys"] == int(delta <= 0)
    changed = {k: (600, *v[1:]) for k, v in tickets.items()}
    assert a.merge(dict(zip(a.NAMES, (tickets, changed))))["distinct_requests"] == 2


def test_consumption_and_invalid():
    depth = {}
    ladder = [[999, 200], [998, 500]]
    assert a.sweep(depth, "frame", ladder, "sell", 999, 300) == [(999, 200)]
    assert a.sweep(depth, "frame", ladder, "sell", 998, 1000) == [(998, 500)]
    for k in ("fee_1e7", "qty", "limit"):
        args = sample()
        args[1]["orders"][-1][k] += 1
        with pytest.raises(ValueError):
            a.account(*args)
    args = sample()
    args[1]["orders"].append(deepcopy(args[1]["orders"][-1]))
    with pytest.raises(ValueError, match="duplicate order"):
        a.account(*args)
    with pytest.raises(ValueError, match="clock"):
        a.window(dict(event_ns=1, received_ns=6*a.SEC+1, official=True), 0)


def test_reentry(tmp_path, monkeypatch):
    stats, _ = a.account(*sample())
    with monkeypatch.context() as patch:
        def stop(*args):
            raise InterruptedError
        patch.setattr(a.Path, "rename", stop)
        with pytest.raises(InterruptedError):
            a.publish(tmp_path, stats)
    assert not list(tmp_path.iterdir())
    pin = a.publish(tmp_path, stats)
    f = tmp_path/"summary.json"
    stamp = f.stat().st_mtime_ns
    assert a.publish(tmp_path, stats, pin) == pin and f.stat().st_mtime_ns == stamp
    f.write_text("{}")
    with pytest.raises(ValueError, match="receipt mismatch"):
        a.publish(tmp_path, stats, pin)
