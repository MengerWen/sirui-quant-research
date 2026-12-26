"""Read-only daily attribution over immutable Continuous checkpoints."""

from math import fsum

from research.t0_index_alpha.capacity.projection import DAYS, PREV

from .account import CAPITAL, check_day
from .reference import _difference, _returns, agree, number
from .run import digest

PREVIOUS = {str(day): str(prev) for day, prev in PREV.items()}


def _need(ok):
    if not ok:
        raise ValueError("misaligned or inconsistent account evidence")


def mark_day(date, checkpoint, pin, evidence, *, previous=None):
    """Return an anonymous attribution and restart state. None means incomplete evidence.

    Supply an independently pinned checkpoint, same-day evidence and the previous
    result for this arm. A null predecessor denotes the initial flat T book only.
    """
    check_day(date)
    if checkpoint is None or evidence is None or pin is None:
        return None
    body = checkpoint["body"]
    _need(digest(body) == checkpoint["sha256"] == pin)
    m, s, orders = body["metrics"], body["state"], body["orders"]
    _need(body["date"] == m["date"] == s["date"] == date == evidence["date"])
    arm, scope = evidence["arm"], evidence["scope"]
    _need(arm in {"C", "D", "B", "T", "baseline"} and isinstance(scope, str) and scope)
    prior = evidence["predecessor"]
    _need(date in PREVIOUS)
    if prior is None:
        _need(date == str(DAYS[0]))
        _need(previous is None and body["spot_open"] is not None)
        agree(m["prev_nav"], CAPITAL)
        prior_cost = prior_float = 0.0
    else:
        if previous is None:
            return None
        _need(
            previous["date"] == PREVIOUS[date]
            and prior == [previous["date"], previous["pin"]]
            and previous["arm"] == arm
            and previous["scope"] == scope
        )
        agree(previous["close_nav"], m["prev_nav"])
        prior_cost, prior_float = previous["signed_cost"], previous["open_net"]
        agree(prior_cost, previous["buy_cost"] - previous["sell_proceeds"])
        agree(prior_float, previous["asset"] - previous["liability"] - prior_cost)
    close, actions, upper = (evidence.get(k) or {} for k in ("close", "actions", "limit_up"))
    legs = s["legs"]
    _need(legs.keys() == s["basis"].keys())
    codes = (
        set(s["shares"])
        | {leg["code"] for leg in legs.values()}
        | {r["code"] for r in orders if r["gross"]}
    )
    if any(actions.get(c) != "none" or close.get(c) is None for c in codes):
        return None
    for c in codes:
        _need(number(close[c]) > 0)
        if c in s["shares"]:
            _need(c in s["marks"])
        if c in s["marks"]:
            agree(close[c], s["marks"][c])
    buy_cost = sell_proceeds = asset = liability = reserve = locked = 0.0
    buy_qty = sell_qty = 0
    for key, leg in legs.items():
        c, n = leg["code"], leg["remaining_shares"]
        _need(type(n) is int and n > 0 and not leg["closed"] and leg["side"] in ("buy", "sell"))
        basis = number(s["basis"][key])
        agree(basis, n * leg["entry_avg_px"])
        if leg["side"] == "buy":
            buy_qty += n
            asset += n * close[c]
            buy_cost += basis * (1 + s["buy_fee"])
        else:
            if upper.get(c) is None:
                return None
            _need(number(upper[c]) >= close[c])
            sell_qty += n
            liability += n * close[c]
            sell_proceeds += basis * (1 - s["sell_fee"])
            required = n * upper[c] * (1 + s["buy_fee"])
            agree(leg["reserved_cash_rmb"], required)
            reserve += required
            locked += leg["reserved_cash_rmb"]
    _need(arm != "C" or not legs)
    agree(m["reserve"], locked)
    agree(m["deficit"], 0)
    agree(m["buy_carry_mv"], asset)
    agree(m["sell_carry_mv"], liability)
    agree(s["free"], m["free"])
    agree(s["nav"], m["close_nav"])
    agree(
        s["nav"],
        fsum(
            [
                s["free"],
                locked,
                s["margin"],
                s["variation"],
                *(q * close[c] for c, q in s["shares"].items()),
            ]
        ),
    )
    t = [r for r in orders if r["kind"] != "base" and r["gross"]]
    _need(arm != "C" or not t)
    agree(m["stock_fees"], fsum(r["fee"] for r in orders))
    agree(m["t_fees"], fsum(r["fee"] for r in t))
    cash = fsum((1 if r["side"] == "sell" else -1) * r["gross"] - r["fee"] for r in t)
    cost = buy_cost - sell_proceeds
    floating = asset - liability - cost
    realized = cash + cost - prior_cost
    t_net = realized + floating - prior_float
    matched = fsum(
        (1 if r["side"] == "sell" else -1)
        * (
            r["gross"] * (1 - s["sell_fee"] if r["side"] == "sell" else 1 + s["buy_fee"])
            - r["matched"] * (1 + s["buy_fee"] if r["side"] == "sell" else 1 - s["sell_fee"])
        )
        for r in t
        if r["kind"] in ("repair", "close")
    )
    agree(realized, matched)
    if m.get("net_external_flow") is None:
        return None
    returns = _returns(date, None, m)
    agree(
        returns["pnl"],
        fsum([m["hold_pnl"], m["trade_gross"], -m["stock_fees"], m["futures_gross"], -m["futures_fee"]]),
    )
    return {
        "date": date,
        "arm": arm,
        "scope": scope,
        "pin": pin,
        **returns,
        "signed_cost": cost,
        "buy_cost": buy_cost,
        "sell_proceeds": sell_proceeds,
        "buy_qty": buy_qty,
        "sell_qty": sell_qty,
        "asset": asset,
        "liability": liability,
        "required_reserve": reserve,
        "locked": locked,
        "free": s["free"],
        "cash_delta_t": cash,
        "realized": realized,
        "open_net": floating,
        "open_change": floating - prior_float,
        "t_net": t_net,
        "stock_fees": m["stock_fees"],
        "t_fees": m["t_fees"],
    }


def compare_accounts(date, accounts, *, index=None):
    """Compare independently settled arms sharing one dated CSI2000 mandate."""
    check_day(date)
    _need(date in PREVIOUS)
    _need(not accounts.keys() - {"T", "C", "D", "B"})
    rows = [x for x in accounts.values() if x is not None]
    _need(len({x["scope"] for x in rows}) <= 1 and len({x["pin"] for x in rows}) == len(rows))
    index_bp = None
    if index is not None:
        _need(index["date"] == date and index["name"] == "CSI2000")
        if index.get("bp") is not None:
            index_bp = number(index["bp"])
    arms = {}
    for key in ("T", "C", "D", "B"):
        row = accounts.get(key)
        _need(row is None or row["arm"] == key)
        arms[key] = _returns(date, index_bp, row)
    return {
        "date": date,
        "index2000_bp": index_bp,
        "arms": arms,
        "pairs": {"T-" + k: _difference(arms["T"], arms[k]) for k in ("C", "D", "B")},
    }
