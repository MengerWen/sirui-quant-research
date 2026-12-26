"""Local synthetic engineering receipt. No market data I/O."""

import json
from dataclasses import replace

from .account import CAPITAL, Day, Seed, initial
from .events import LAG, Intent, Report, relay, settle_day

DATE = "2024-07-01"
A = "600001"
B = "000001"
T = relay.OPEN_AM + 300 * relay.SECOND


def seed(free=3_000_000, qty=5_000):
    return Seed(
        free,
        {A: qty, B: qty, "600002": int(CAPITAL - free - 20 * qty)},
        {A: 10, B: 10, "600002": 1},
        buy_fee=0.001,
        sell_fee=0.001,
    )


def day(date=DATE):
    return Day(date, {A: 11, B: 11}, {A: 9, B: 9}, {A: 10, B: 10, "600002": 1})


def order(name, side, kind="open", *, code=A, qty=5000, ts=T, leg="a", date=DATE):
    return Intent(
        date,
        "XSHG" if code.startswith("6") else "XSHE",
        code,
        ts,
        name,
        "synthetic",
        side,
        name,
        leg,
        kind,
        qty,
        10,
        10,
        ts - 1,
        ts,
        "fold1",
        "2024-06-28",
        "fixture",
    )


def trade(i, price=10, qty=None, lag=0):
    ns = i.decision_ns + LAG
    return Report(
        i.date,
        i.order_id,
        i.code,
        i.side,
        ns,
        ns - 1,
        ns,
        ns,
        ns + lag,
        i.qty if qty is None else qty,
        price,
    )


def scenario():
    start = order("sell", "sell")
    end = replace(order("buy", "buy", "close", ts=T + 60 * relay.SECOND), limit=11)
    state = initial(seed())
    _, off, _ = settle_day(state, day(), [start, end], trade, enabled=False)
    result = {"schema": "ledger.w1.1", "synthetic": True, "off_bp": off["daily_total_net_bp"]}
    for price in (9, 11):
        s, m, r = settle_day(
            state,
            day(),
            [start, end],
            lambda i, price=price: trade(i, price if i.kind == "close" else 10),
        )
        expected = 5000 * (10 - price) - 0.001 * 5000 * (price + 10)
        if (
            s["shares"][A] != 5000
            or s["legs"]
            or abs(r[0]["reserve_after_ack"] - 55055) > 1e-6
            or abs(m["close_nav"] - CAPITAL - expected) > 1e-6
            or m["matched_one_way_rmb"] != 50000
        ):
            raise AssertionError("settlement identity")
        result[str(price)] = m
    _, _, rows = settle_day(initial(seed(3000)), day(), [start], trade)
    result["low_cash"] = rows[0]["reject"]
    if result["low_cash"] != "insufficient_buyback_reserve_topup":
        raise AssertionError("insufficient reserve")
    return result


if __name__ == "__main__":
    print(json.dumps(scenario(), sort_keys=True, allow_nan=False))
