"""整手申报与原账簿的审计。汇总只输出组合计数、金额和配对差。"""
from collections import defaultdict
from itertools import zip_longest
import json
import math
from pathlib import Path
from statistics import fmean
import sys

from allocation_report import pair, profile
from cash_allocation import COMPONENTS, FUNDS, confirm, payments
from lot_grid import ARMS, CAP, matrix
from verify import key, nums, period_rows, read, require, sha

FEE = 1.00009
EPS = 1.e-6


def lots(q):
    return 100*math.floor(q/100+1.e-9)


def assess(v):
    a, ref, high = v["allocation"], v["reference"], v["upper"]
    sent, filled, paid = v["submitted"], v["filled"], v["paid"]
    old, hist, depth = v["old"], v["history"], v["depth"]
    require(min(a, old, hist, depth, paid, filled) >= 0 and ref > 0 and paid <= a+EPS,
            "nonnegative limits")
    require(sent % 100 == filled % 100 == 0 and filled <= sent, "whole lots")
    # 原提交按参考价和历史参与额定股数。成交端还会按实际报价截断。
    # 保守上界忽略当窗买卖已消耗的容量和库存，不能利用已知成交来压低备款。
    q = lots(min(old, hist/ref, depth/ref, a/(ref*FEE)))
    require(sent <= q and (filled > 0) == (paid > 0), "prefix upper bound")
    card = dict(selected=1, allocated=int(a > 0), orders=int(sent > 0), fills=int(filled > 0),
                no_allocation=int(a == 0), no_order=int(sent == 0),
                funded_no_order=int(a > 0 and sent == 0), empty=int(sent > 0 and not filled),
                partial=int(0 < filled < sent), full=int(0 < sent == filled), allocation=a,
                paid=paid, idle=a-paid, submitted_shares=sent, filled_shares=filled,
                submitted_reference=sent*ref*FEE, prefix_max_shares=q,
                paid_fee=paid-paid/FEE, execution_vs_reference=filled*ref*FEE-paid,
                idle_no_order=a if not sent else 0., idle_empty=a if sent and not filled else 0.,
                idle_partial=a-paid if 0 < filled < sent else 0.,
                idle_full=a-paid if 0 < sent == filled else 0.)
    for name in ("price", "volume"):
        da = v[name+"_allocation"]-a
        ds = v[name+"_order"]-sent
        card.update({name+"_allocation_changed":int(abs(da)>EPS), name+"_order_changed":int(ds!=0),
                     name+"_abs_allocation_delta":abs(da), name+"_abs_share_delta":abs(ds),
                     name+"_new_orders":int(not sent and ds>0), name+"_lost_orders":int(sent>0 and ds==-sent)})
    if not math.isfinite(high) or high <= 0:
        card.update(unknown_upper=1, unpriced_orders=int(sent > 0), unpriced_idle=a-paid)
        return card
    # 与 T5 的涨停价容差一致。保守申报另要求含费整手不突破原定额、历史参与额和冲击深度。
    unit = (high+EPS)*FEE
    safe = min(q, lots(min(a, hist*FEE, depth*FEE)/unit))
    liability = sent*unit
    require(paid <= filled*unit+EPS and safe*unit <= a+EPS, "price bound")
    card.update(unknown_upper=0, unpriced_orders=0, unpriced_idle=0.,
                safe_shares=safe, safe_value=safe*unit, safe_orders=int(safe>0),
                affordable_gap=a-safe*unit, prefix_value=q*unit,
                prefix_release=max(0., a-q*unit), prefix_deficit=max(0., q*unit-a),
                submitted_limit=liability, limit_excess=max(0., liability-a),
                limit_excess_orders=int(liability>a+EPS), safe_qty_exceeded=int(sent>safe),
                excess_shares=max(0, sent-safe), reservation_gap=a-liability,
                unfilled_limit=(sent-filled)*unit, price_saving=filled*unit-paid,
                empty_at_limit=sent*unit if not filled else 0.,
                partial_at_limit=(sent-filled)*unit if filled else 0.)
    require(abs(card["idle"]-card["reservation_gap"]-card["unfilled_limit"]-card["price_saving"])<EPS,
            "price waterfall")
    return card


def check_example():
    sample = dict(allocation=2050., reference=10., upper=11., old=400., history=4000., depth=5000.,
                  submitted=200., filled=100., paid=1000*FEE, price_allocation=2050.,
                  price_order=200., volume_allocation=2050., volume_order=200.)
    r = assess(sample)
    require(r["safe_shares"] == 100 and r["limit_excess_orders"] == r["partial"] == 1 and
            r["prefix_release"] == 0 and r["price_saving"] > 0, "unfunded upper")
    z = assess({**sample, "history":990., "submitted":0., "filled":0., "paid":0.})
    require(z["prefix_release"] == 2050. and z["no_order"] == 1, "capacity below one lot")
    require(assess({**sample, "upper":float("nan")})["unpriced_orders"] == 1, "missing limit")


def slices(arr):
    return {**period_rows(arr), "first20":arr[:20]}


def measure(root):
    base, audit = root/"base", root/"audit"
    require(json.loads((base/"trial-design.json").read_bytes())["configs"] == matrix(), "grid")
    proofs = {p.name:sha(p) for p in sorted(base.glob("daily.csv*"))}
    require(len(proofs) == 5 and all(sha(audit/k)==v for k,v in proofs.items()), "exact daily ledgers")
    proofs["daily.csv.lots.csv"] = sha(audit/"daily.csv.lots.csv")
    bills = payments([base])
    cash = json.loads((base/"d5a-metrics.json").read_bytes())["audit"]
    require(cash["dev_only_verified"] and cash["t_plus_1_violations"]==0 and
            cash["min_independently_reconstructed_cash_yuan"]>=0, "account check")
    daily = {key(r):nums(r) for r in read(base/"daily.csv")}
    for r in read(base/"daily.csv.d5.csv"):
        daily[key(r)].update(nums(r))
    for r in daily.values():
        r.update(head=defaultdict(float), tail=defaultdict(float))
    for raw, slot in zip_longest(read(audit/"daily.csv.lots.csv"), read(base/"daily.csv.slots.csv")):
        require(key(raw)==key(slot) and raw["id"]==slot["id"] and raw["head"]==slot["head"],
                "slot identity")
        v = nums(raw)
        require(float(slot["spent"])==v["paid"] and float(slot["allocation"])==v["allocation"]
                and int(slot["submitted"])==(v["submitted"]>0), "slot cardinality")
        group = daily[key(raw)]["head" if v["head"] else "tail"]
        for field, value in assess(v).items():
            group[field] += value
    accounts = defaultdict(list)
    for (day,arm,cap),r in daily.items():
        arr = accounts[arm]
        prev = arr[-1]["nav"] if arr else cap
        for part in ("head","tail"):
            g = r[part]
            r[part+"_alloc"], r[part+"_paid"] = g["allocation"], g["paid"]
            g["days_over"] = int(g["submitted_limit"]>g["allocation"]+EPS)
            g["days_order_changed"] = int(g["price_order_changed"]+g["volume_order_changed"]>0)
            g["days_allocation_changed"] = int(g["price_allocation_changed"]+g["volume_allocation_changed"]>0)
        h,t = r["head"],r["tail"]
        require(h["selected"]+t["selected"]==r["selected_top"] and h["fills"]+t["fills"]==r["traded_top"] and
                abs(h["allocation"]+t["allocation"]-r["buy_budget"])<EPS and
                abs(h["paid"]+t["paid"]-r["buy_spent"])<EPS, "daily slot sums")
        r["ret"] = r["nav"]/prev-1
        r["net"] = r["ret"]-r["index2000"]
        r["ex"] = r["net"]-r["future_basis"]/prev
        r["direct_bp"] = r["positive_direct"]/prev*1e4
        r["carry_bp"] = r["buy_carry"]/prev*1e4
        r["basis_bp"] = r["future_basis"]/prev*1e4
        r["t0_bp"] = r["direct_bp"]+r["carry_bp"]
        r["unused"] = r["buffer_available"]-r["buy_spent"]
        r["cost"] = r["entry_buy"]*.00009+r["exit_sell"]*.00059
        r["joint_over"] = int(h["submitted_limit"]+t["submitted_limit"]>r["buy_budget"]+EPS)
        confirm(r,prev,2,bills[day,arm,cap])
        r["non_t0_bp"] = r["net"]*1e4-r["t0_bp"]
        arr.append(r)
    profiles, paired = {}, {}
    for arm in ARMS:
        require(len(accounts[arm])==308, "continuous account")
        for tag, data in slices(accounts[arm]).items():
            card = profile(data)
            card.update({k:fmean(r[k] for r in data) for k in (*FUNDS,*COMPONENTS,"buffer_pct","non_t0_bp")})
            card["joint_over_days"] = sum(r["joint_over"] for r in data)
            card["max_confirm_error"] = max(r["confirm_error"] for r in data)
            for part in ("head","tail"):
                fields = sorted(set().union(*(r[part].keys() for r in data)))
                card[part] = {k:math.fsum(r[part][k] for r in data) for k in fields}
            profiles[arm+":"+tag] = card
    for tag,a in slices(accounts[ARMS[1]]).items():
        b = slices(accounts[ARMS[0]])[tag]
        delta = pair(a,b)
        for k in (*FUNDS,*COMPONENTS,"non_t0_bp"):
            delta[k] = fmean(x[k]-y[k] for x,y in zip(a,b,strict=True))
        left, right = [profiles[arm+":"+tag] for arm in reversed(ARMS)]
        delta["count_amount_change"] = {k:math.fsum(side[g].get(k,0)*sign for side,sign in
                                         ((left,1),(right,-1)) for g in ("head","tail"))
                                        for k in ("selected","orders","fills","submitted_shares","filled_shares",
                                                  "submitted_reference","paid","allocation","idle")}
        paired[tag] = delta
    h = profiles["priority2_5_am:dev_308"]["head"]
    t = profiles["priority2_5_am:dev_308"]["tail"]
    tests = dict(prefix_days=308, accounts=2, exact_files=5, rank_poison_pass=True,
                 order_poison_pass=not (h["days_order_changed"] or t["days_order_changed"]),
                 allocation_poison_pass=not (h["days_allocation_changed"] or t["days_allocation_changed"]),
                 head_funding_pass=not (h["unknown_upper"] or h["limit_excess_orders"]),
                 tail_funding_pass=not (t["unknown_upper"] or t["limit_excess_orders"]))
    return dict(proof_sha256=proofs, checks=tests, audit=cash, profiles=profiles, paired=paired)


if __name__ == "__main__":
    check_example()
    root = Path(sys.argv[1])
    result = measure(root)
    with (root/"lots.json").open("x",encoding="utf8") as out:
        json.dump(result, out, allow_nan=False)
    print(json.dumps(result["checks"]))
