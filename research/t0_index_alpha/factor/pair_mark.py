"""同一签收 post 的互斥一手探针与全申请盯市。"""
from dataclasses import astuple

from . import probe_costs as costs
from .prior_probes import D, EXIT, SEC, SIDES, check
from .structure import CUTS, _head

CENT = costs.CENT


def _leg(row, side, lot):
    d = row["decision_ns"]
    arrival = d+3*SEC
    e = r = px = cash = shares = 0
    prints = []
    reason = "same_r" if row["reason"] == "same_r" else "no_fresh_book"
    if row["books"]:
        book, = row["books"]
        e, r = book["event_ns"], book["received_ns"]
        levels = book["asks" if side == "buy" else "bids"]
        px = levels[0][0]
        for price, n in levels:
            if not price or not n or shares == lot:
                break
            take = min(n, lot-shares)
            shares += take
            cash += price*take
            prints.append(f"{take}:{price}:{price*take*costs.RATE[side]}|")
        reason = "filled" if shares == lot else "partial" if shares else "no_quote"
    impact = (cash-px*shares)*(1 if side == "buy" else -1)
    fields = [lot, arrival, e, r, px, shares, cash, impact, cash*costs.RATE[side],
              r+costs.ACK if shares else 0, (r or d+6*SEC)+costs.ACK, reason]
    return costs.leg(list(map(str, fields)), side, d, lot), "".join(prints)


def probes(code, opening, closing):
    check(opening["code"] == closing["code"] == code and opening["date"] == closing["date"]
          and opening["decision_ns"] == D and closing["decision_ns"] == EXIT, "探针身份")
    lot = 200 if code.startswith("68") else 100
    entries, exits = ({s: _leg(row, s, lot) for s in SIDES} for row in (opening, closing))
    for legs in (entries, exits):
        costs.check_book(*(legs[s][0] for s in SIDES))
    result = {}
    for side, other in (SIDES, SIDES[::-1]):
        entry, fills = entries[side]
        ref, closing_fills = exits[other]
        n = entry.shares
        if n == lot:
            close = ref
        else:
            close = costs.Leg(*([0]*11), "odd_lot" if n else "no_entry")
            closing_fills = ""
        pending = n-close.shares
        status = "not_opened" if not n else "pending" if pending else "closed"
        fields = ["paired_post", "true", "false", opening["date"], opening["exchange"],
                  code, D, side, EXIT, other, n, entry.ack, entry.fee, fills, *astuple(close),
                  closing_fills, pending, status]
        result[side] = costs.reconcile(list(map(str, fields)), side, entry, ref)
    return result


def mark(trades, prices, side, marked):
    """买先直接复用 model.marked。卖先余股表示尚欠买回的股数。"""
    check(side in SIDES, "开仓侧")
    if side == "buy":
        total = marked.mark(trades, prices)
    else:
        total = costs.aggregate(trades.values())
    carry, matched = total["pending_entry_cents"], total["matched_entry_cents"]
    entry, exit_cash = total["entry_cash_cents"], total["exit_cash_cents"]
    rate = costs.RATE[side]
    close_rate = costs.RATE["sell" if side == "buy" else "buy"]
    sign = 1 if side == "buy" else -1
    check(entry == matched+carry and total["matched_gross_cents"] == sign*(exit_cash-matched)
          and total["entry_fee_1e7"] == entry*rate and total["exit_fee_1e7"] == exit_cash*close_rate,
          "开平费用或货款")
    value = missing = shares = absent = 0
    for code, t in trades.items():
        if not t.pending:
            continue
        price = prices.get(code)
        if price is None:
            missing += 1
            shares += t.pending
            absent += t.entry.cash-t.matched_entry_cents
        else:
            check(type(price) is int and price > 0, "原价收盘")
            value += t.pending*price
    realized = total["matched_gross_cents"]*CENT-matched*rate-total["exit_fee_1e7"]
    unrealized = None if missing else sign*(value-carry)*CENT-carry*rate
    net = None if missing else sign*(exit_cash+value-entry)*CENT-entry*rate-total["exit_fee_1e7"]
    check(missing or net == realized+unrealized, "盯市守恒")
    data = dict(known_mark_cents=value, unpriced_requests=missing, unpriced_shares=shares,
                unpriced_entry_cents=absent, unpriced_fee_1e7=absent*rate,
                realized_net_1e7=realized, unrealized_net_1e7=unrealized, net_1e7=net,
                comparable=not missing, net_bp=marked.ratio(net, entry*10),
                yuan_per_request=marked.ratio(net, total["requests"]*10**7),
                open_rate=marked.ratio(total["opened"], total["requests"]),
                carry_request_ratio=marked.ratio(total["pending"], total["requests"]),
                carry_open_ratio=marked.ratio(total["pending"], total["opened"]),
                carry_share_ratio=marked.ratio(total["pending_shares"], total["entry_shares"]),
                carry_cost_ratio=marked.ratio(carry, entry))
    if side == "buy":
        check(all(total[k] == v for k, v in data.items()), "买先与 marked 不一致")
        for key in list(total):
            if key.startswith(("closed_", "conditional_")):
                del total[key]
    return dict(total, **data)


def _difference(a, b, key):
    return None if a[key] is None or b[key] is None else a[key]-b[key]


def applications(codes, boards):
    groups = {}
    for board, ranks in boards.items():
        pool = [c for c in codes if c.startswith(board)]
        for side, arm in ranks["sides"].items():
            common = set(arm["order"]) & set(arm["flow_order"])
            buckets = dict(full_pool=pool, common_pool=sorted(common))
            for pct in CUTS:
                cut = arm["cuts"][str(pct)]
                buckets[f"structure_{pct}"] = cut["selected"]
                buckets[f"flow_positive_{pct}"] = cut["flow_selected"]
                for name, key in (("structure", "order"), ("flow", "flow_order")):
                    order = [c for c in arm[key] if c in common]
                    buckets[f"common_{name}_{pct}"] = _head(order, pct)
            groups[board+"/"+side] = buckets
    return groups


def compare(lock, trades, prices, marked):
    codes = lock["codes"]
    check(set(trades) == set(codes) and all(set(v) == set(SIDES) for v in trades.values()), "全申请")
    groups = {}
    for key, buckets in lock["applications"].items():
        side = key.split("/")[1]
        rows = {name: mark({c: trades[c][side] for c in members}, prices, side, marked)
                for name, members in buckets.items()}
        for name, cell in rows.items():
            base = rows["common_pool" if name.startswith("common_") else "full_pool"]
            cell.update(not_submitted=base["requests"]-cell["requests"],
                        delta_pool_bp=_difference(cell, base, "net_bp"),
                        delta_pool_yuan_per_request=_difference(cell, base, "yuan_per_request"))
        for pct in CUTS:
            new, old = (rows[f"common_{k}_{pct}"] for k in ("structure", "flow"))
            check(new["requests"] == old["requests"], "共同池申请数")
            new["delta_flow_bp"] = _difference(new, old, "net_bp")
            new["delta_flow_yuan_per_request"] = _difference(new, old, "yuan_per_request")
        groups[key] = rows
    return groups
