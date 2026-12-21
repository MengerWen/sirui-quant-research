"""在公司端逐日核对名额、资金及成交。导出结果仅含组合级指标和工程凭证。"""
from collections import defaultdict
from itertools import chain
import json
import math
from pathlib import Path
from statistics import fmean
import sys

from allocation_grid import CAPITALS, CHANNELS, grid
from verify import hac, key, nums, period_rows, read, require, sha


def load(root, *, configs=None, extra=()):
    roots = (root, *extra)
    expected = list(grid()) if configs is None else configs
    audits = []
    rows = {}
    for folder in roots:
        audit = json.loads((folder/"d5a-metrics.json").read_bytes())["audit"]
        audits.append(audit)
        for r in read(folder/"daily.csv"):
            require(key(r) not in rows, "unique daily account")
            rows[key(r)] = nums(r)
        for r in read(folder/"daily.csv.d5.csv"):
            rows[key(r)].update(nums(r))
    require(sum(a["accounts"] for a in audits) == len(expected) and
            {(arm, cap) for _, arm, cap in rows} == {(r[0], r[1]) for r in expected}, "independent verifier")
    slots = defaultdict(dict)
    for r in chain.from_iterable(read(p/"daily.csv.slots.csv") for p in roots):
        group = slots[key(r)]
        i = int(r["id"])
        require(i not in group, "duplicate slot")
        group[i] = tuple(float(r[k]) for k in ("head", "blocked", "submitted", "capacity", "allocation", "spent"))
    accounts = defaultdict(list)
    for (date, arm, cap), r in rows.items():
        account = accounts[arm, cap]
        prev = account[-1]["nav"] if account else cap
        r["ret"] = r["nav"]/prev-1
        r["net"] = r["ret"]-r["index2000"]
        r["ex"] = r["net"]-r["future_basis"]/prev
        r["direct_bp"] = r["positive_direct"]/prev*1e4
        r["carry_bp"] = r["buy_carry"]/prev*1e4
        r["basis_bp"] = r["future_basis"]/prev*1e4
        r["unused"] = r["buffer_available"] - r["buy_spent"]
        r["t0_bp"] = r["carry_bp"] + r["direct_bp"]
        r["cost"] = r["entry_buy"]*.00009+r["exit_sell"]*.00059
        account.append(r)
        g = slots[date, arm, cap]
        if arm in ("idle", "base"):
            require(not g and r["entry_buy"] == r["carry_abs"] == r["direct"] == 0, "inactive account")
            continue
        ref = slots[date, "equal_2_"+arm[-2:], cap]
        require(len(g) == r["selected_top"] == r["pre_filter_top"], "fixed slots")
        head = {i for i, v in g.items() if v[0]}
        if not arm.startswith("normal"):
            require(list(ref) == [i for i in g if i in head], "rank prefix")
        if arm.startswith("priority2"):
            require(list(g) == list(slots[date, "equal_5_"+arm[-2:], cap]), "same pool")
        if "clear0934" in arm:
            source = arm.replace("normal_clear0934", "normal").replace("clear0934", "equal")
            require(list(g) == list(slots[date, source, cap]), "same slots")
        budget = r["buy_budget"]
        reserve = min(sum(g[i][3] for i in g if i in head), r["buffer_available"])
        require(abs(sum(v[4] for v in g.values())-budget)<1e-6, "allocation total")
        require(abs(sum(v[5] for v in g.values())-r["buy_spent"])<1e-6, "spend total")
        require(sum(v[5]>0 for v in g.values())==r["traded_top"], "fill total")
        for i, (h, blocked, submitted, capacity, alloc, paid) in g.items():
            planned = budget/len(g)
            if arm.startswith("priority2"):
                planned = reserve/len(head) if h else (budget-reserve)/(len(g)-len(head))
            require(abs(alloc-planned)<1e-6 and 0<=paid<=alloc+1e-7, "slot reservation")
            require(not blocked or not (submitted or paid), "rejection cannot reassign")
            require(not paid or submitted, "fill without order")
        r["lost_head_fills"] = sum(v[5]>0 and g[i][5]==0 for i,v in ref.items()) if not arm.startswith("normal") else 0
        r["blocks"] = sum(v[1] for v in g.values())
        r["blocked_fills"] = sum(v[1] and slots[date, source, cap][i][5]>0 for i,v in g.items()) if "clear0934" in arm else 0
        for name, flag in (("head", 1), ("tail", 0)):
            part = [v for v in g.values() if v[0]==flag]
            r[name+"_orders"] = sum(v[2] for v in part)
            r[name+"_fills"] = sum(v[5]>0 for v in part)
            r[name+"_alloc"] = sum(v[4] for v in part)
            r[name+"_paid"] = sum(v[5] for v in part)
        r["tail_days"] = int(r["tail_paid"]>0)
        r["tail_budget_days"] = int(r["tail_alloc"]>0)
    return accounts, audits if extra else audits[0]


def pair(a, b):
    require([r["date"] for r in a]==[r["date"] for r in b], "date pairing")
    result = {}
    for col in ("ex", "net", "t0_bp", "direct_bp", "carry_bp", "basis_bp"):
        delta = [(x[col]-y[col])*(1 if col.endswith("_bp") else 1e4) for x,y in zip(a,b)]
        result[col] = fmean(delta)
        if col in ("ex", "net"):
            result[col+"_ci"] = [v/242 for v in hac(delta)["hac95"]]
        if col == "ex":
            month = defaultdict(list)
            for row, val in zip(a, delta):
                month[row["date"][:7]].append(val)
            reduced = [(sum(delta)-sum(v))/(len(delta)-len(v)) for v in month.values() if len(v)<len(delta)]
            result.update(months=len(month), positive_months=sum(sum(v)>0 for v in month.values()),
                          omit_month=[min(reduced), max(reduced)] if reduced else None, min_delta_bp=min(delta),
                          max_delta_bp=max(delta), positive_days=sum(d>0 for d in delta))
    return result


def profile(arr):
    means = ("ret", "net", "ex", "direct_bp", "carry_bp", "t0_bp", "basis_bp", "buy_budget", "buy_spent",
             "unused", "entry_buy", "matched_long", "remaining_names", "carry_abs", "cost", "impact",
             "head_alloc", "tail_alloc", "head_paid", "tail_paid")
    totals = ("selected_top", "traded_top", "lost_head_fills", "tail_days", "tail_budget_days", "head_orders",
              "head_fills", "tail_orders", "tail_fills", "blocks", "blocked_fills")
    card = {c:fmean(r[c] for r in arr) for c in means if c in arr[0]}
    card.update({c:int(sum(r[c] for r in arr)) for c in totals if c in arr[0]})
    peak = wealth = 1.
    mdd = 0.
    for r in arr:
        wealth *= 1+r["ret"]
        peak = max(peak, wealth)
        mdd = min(mdd, wealth/peak-1)
    card.update(n=len(arr), max_drawdown=mdd, worst5pct_return=fmean(
        sorted(r["ret"] for r in arr)[:math.ceil(.05*len(arr))]))
    return card


def summarize(root):
    accounts, audit = load(root)
    expected = {(r[0],r[1]) for r in grid()}
    require(set(accounts)==expected, "grid")
    slices = {k:period_rows(v) for k,v in accounts.items()}
    profiles, paired = {}, {}
    for cap in CAPITALS:
        for ch in CHANNELS:
            eq2, eq5, priority = [f"{name}_{ch}" for name in ("equal_2", "equal_5", "priority2_5")]
            compare = [(eq5,eq2),(priority,eq2),(priority,eq5)]
            for name in (eq2, eq5, priority):
                compare.extend([(name,"base"),(name,"idle")])
            for pct in (2,5):
                for new,old in (("normal_clear0934","normal"),("clear0934","equal")):
                    compare.append((f"{new}_{pct}_{ch}", f"{old}_{pct}_{ch}"))
            for tag in slices[eq2,cap]:
                for new,old in compare:
                    left, right = slices[new,cap][tag],slices[old,cap][tag]
                    for arm, data in ((new,left),(old,right)):
                        k = f"{arm}:{cap}:{tag}"
                        if k not in profiles:
                            profiles[k] = profile(data)
                    paired[f"{new}-{old}:{cap}:{tag}"] = pair(left,right)
    proofs = {p.name:sha(p) for p in sorted(root.glob("daily.csv*"))}
    proofs["grid.cfg"] = sha(root/"grid.cfg")
    return dict(audit=audit, proof_sha256=proofs, profiles=profiles, paired=paired)


if __name__ == "__main__":
    folder = Path(sys.argv[1])
    out = summarize(folder)
    (folder/"allocation.json").write_text(json.dumps(out, allow_nan=False, separators=(",",":"))+"\n")
    print("verified",len(out["profiles"]),len(out["paired"]))
