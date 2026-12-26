"""主动探针的整数逐笔守恒及互斥情景统计。"""
from collections import Counter
from dataclasses import dataclass

from .run_window import _require as check

SEC = 10**9
ACK = 50_000_000
EXIT = 40800*SEC
CENT = 100_000  # 一分等于十万个千万分之一元
SIDES = ("buy", "sell")
RATE = {"buy": 9, "sell": 59}


def integer(s):
    check(s.isdecimal() and len(s) <= 19 and (s == "0" or s[0] != "0"), "整数格式")
    return int(s)


@dataclass(frozen=True)
class Leg:
    requested: int
    arrival: int
    event: int
    received: int
    price: int
    shares: int
    cash: int
    impact: int
    fee: int
    ack: int
    terminal: int
    reason: str


def leg(fields, side, d, lot):
    a = Leg(*map(integer, fields[:11]), fields[11])
    check(a.requested == lot and a.arrival == d+3*SEC and a.shares <= lot, "主动探针申请")
    r = a.received
    check(a.terminal == (r or d+6*SEC)+ACK, "终结确认")
    if not r:
        check(not (a.event or a.price or a.shares) and a.reason in ("no_fresh_book", "same_r"),
              "无新帧")
    else:
        check(d < a.event < r and a.arrival <= r <= d+6*SEC, "主动实收时钟")
    check(a.fee == a.cash*RATE[side], "费用量纲")
    if a.shares:
        check(a.price > 0 and a.cash > 0 and a.ack == r+ACK
              and a.cash == a.price*a.shares+(a.impact if side == "buy" else -a.impact)
              and a.reason == ("filled" if a.shares == lot else "partial"), "成交或回报")
    else:
        check(not (a.cash or a.impact or a.ack), "零成交")
        if r:
            check(a.reason == ("depth_exhausted" if a.price else "no_quote"), "无成交原因")
    return a


def check_book(buy, sell):
    check((buy.event, buy.received) == (sell.event, sell.received)
          and (buy.received or buy.reason == sell.reason), "双向帧冲突")
    if buy.price and sell.price:
        check(buy.price > sell.price, "双向价格冲突")


def prints(text, side, a):
    parts = text.split("|")
    check(parts[-1] == "" and len(parts) <= 11, "逐笔串")
    levels = []
    for part in parts[:-1]:
        n, px, fee = map(integer, part.split(":"))
        check(n and px and fee == n*px*RATE[side], "逐笔费用")
        if not levels:
            check(px == a.price, "首档价冲突")
        else:
            prev = levels[-1][1]
            check(px > prev if side == "buy" else px < prev, "逐档顺序")
        levels.append((n, px, fee))
    check((sum(n for n, _, _ in levels), sum(n*p for n, p, _ in levels),
           sum(f for _, _, f in levels)) == (a.shares, a.cash, a.fee), "逐笔守恒")
    return levels


@dataclass(frozen=True)
class Trade:
    entry: Leg
    exit: Leg
    pending: int
    status: str
    matched_entry_cents: int
    gross_cents: int
    entry_prints: int
    exit_prints: int


def reconcile(row, side, entry, reference):
    reverse = "sell" if side == "buy" else "buy"
    check(row[8:10] == [str(EXIT), reverse] and tuple(map(integer, row[10:13]))
          == (entry.shares, entry.ack, entry.fee), "开平身份")
    levels = prints(row[13], side, entry)
    n = entry.shares
    if n < entry.requested:
        check(row[14:25] == ["0"]*11 and row[25] == ("odd_lot" if n else "no_entry"),
              "整手不足或无开仓")
        close = Leg(*([0]*11), row[25])
    else:
        check(0 < entry.ack <= entry.terminal <= EXIT, "开仓尚未确认")
        close = leg(row[14:26], reverse, EXIT, n)
        check(close == reference, "退出与同股同时反向主动探针不一致")
    exits = prints(row[26], reverse, close)
    pending = n-close.shares
    status = "not_opened" if not n else "pending" if pending else "closed"
    check(row[27:] == [str(pending), status], "余股守恒")
    # 部分退出只作先进先出成本归因，剩余库存不估值。
    left = close.shares
    basis = 0
    for qty, price, _ in levels:
        used = min(left, qty)
        basis += used*price
        left -= used
    check(left == 0, "超量平仓")
    gross = (close.cash-basis)*(1 if side == "buy" else -1)
    return Trade(entry, close, pending, status, basis, gross, len(levels), len(exits))


def aggregate(trades):
    entry, exit_ = Counter(), Counter()
    remaining, missed, exit_missed = Counter(), Counter(), Counter()
    totals = Counter()
    for t in trades:
        a, b = t.entry, t.exit
        entry[a.reason] += 1
        exit_[b.reason] += 1
        if t.pending:
            remaining[b.reason] += t.pending
        if a.shares < a.requested:
            missed[a.reason] += a.requested-a.shares
        if b.shares < b.requested:
            exit_missed[b.reason] += b.requested-b.shares
        totals.update(dict(requests=1, opened=int(a.shares > 0), **{t.status: 1},
                           entry_requested=a.requested, entry_shares=a.shares,
                           entry_unfilled=a.requested-a.shares, entry_cash_cents=a.cash,
                           exit_requested=b.requested, exit_shares=b.shares,
                           exit_unfilled=b.requested-b.shares, exit_cash_cents=b.cash,
                           matched_shares=b.shares, matched_entry_cents=t.matched_entry_cents,
                           matched_gross_cents=t.gross_cents, pending_shares=t.pending,
                           pending_entry_cents=a.cash-t.matched_entry_cents,
                           entry_impact_cents=a.impact, exit_impact_cents=b.impact,
                           entry_prints=t.entry_prints, exit_prints=t.exit_prints,
                           entry_fee_1e7=a.fee, exit_fee_1e7=b.fee))
    for key in ("requests opened not_opened pending closed entry_requested entry_shares entry_unfilled "
                "entry_cash_cents exit_requested exit_shares exit_unfilled exit_cash_cents "
                "matched_shares matched_entry_cents matched_gross_cents pending_shares "
                "pending_entry_cents entry_impact_cents exit_impact_cents entry_prints exit_prints "
                "entry_fee_1e7 exit_fee_1e7").split():
        totals.setdefault(key, 0)
    check(totals["entry_shares"] == totals["exit_shares"]+totals["pending_shares"]
          and totals["requests"] == totals["closed"]+totals["pending"]+totals["not_opened"],
          "分组守恒")
    return dict(totals, entry_reasons=dict(entry), exit_reasons=dict(exit_),
                pending_by_reason=dict(remaining), entry_unfilled_by_reason=dict(missed),
                exit_unfilled_by_reason=dict(exit_missed))


def paired(pairs):
    closed = [(a, b) for a, b in pairs if a.status == b.status == "closed"]
    amounts = {}
    if closed:
        for j, name in enumerate(("aligned", "opposite")):
            group = aggregate(row[j] for row in closed)
            for k in ("matched_gross_cents", "entry_fee_1e7", "exit_fee_1e7"):
                amounts[name+"_"+k] = group[k]
            amounts[name+"_net_1e7"] = (group["matched_gross_cents"]*CENT
                                         - group["entry_fee_1e7"]-group["exit_fee_1e7"])
        amounts["aligned_minus_opposite_1e7"] = amounts["aligned_net_1e7"]-amounts["opposite_net_1e7"]
    return dict(frozen=len(pairs), both_closed=len(closed), excluded_from_conditional=len(pairs)-len(closed),
                selection="成交后条件选样，仅限同股双情景均已完整闭合", conditional=amounts or None)
