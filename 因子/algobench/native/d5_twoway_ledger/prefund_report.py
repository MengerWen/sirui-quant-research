"""逐笔匹配冻结委托与成交，核对含费上界、同状态优先顺序和独立路径差异。"""
from collections import Counter, defaultdict
from itertools import zip_longest
import json
from pathlib import Path
from statistics import fmean
import sys

from allocation_report import load, pair
from cash_allocation import COMPONENTS, FUNDS, confirm, metrics
from prefund_grid import ARMS, CAP, CASH, configs
from verify import key, period_rows, read, require, sha

EPS = 1.e-6
ACCOUNT = ("base_reserve","base_buy","base_sell","active_reserve","reserved_unused",
           "head_reserve","tail_reserve","entry_buy","exit_sell","matched_long","impact","cost")


def prefix_matches(root):
    pilot = root.parent/"pilot"
    stop = json.loads((pilot/"prefund.json").read_bytes())["audit"]["max_trade_date"].encode()
    matched = {}
    for p in sorted(pilot.glob("daily.csv*")):
        with p.open("rb") as a,(root/p.name).open("rb") as b:
            require(next(a)==next(b),"prefix schema")
            n = 0
            for x,y in zip_longest(a,(line for line in b if line[:10]<=stop)):
                require(x==y,"pilot prefix mismatch")
                n += 1
            matched[p.name] = n
    require(len(matched)==6,"prefix ledger files")
    return matched


def audit_orders(root,accounts):
    daily = {}
    for (arm,cap),arr in accounts.items():
        for r in arr:
            daily[r["date"],arm,cap] = r
            r.update(base_reserve=0.,active_reserve=0.,head_reserve=0.,tail_reserve=0.,
                     base_orders=0,repair_orders=0,plan={},base_paid=0.,active_paid=0.)
    fills = (x for x in read(root/"daily.csv.cash.csv") if x["window"]=="0")
    count = Counter()
    last,phase = None,-1
    max_event = max_over = 0.
    resources = {}
    for order in read(root/"daily.csv.orders.csv"):
        k = key(order)
        r = daily[k]
        if k!=last:
            resources.clear()
            phase = -1
            last = k
        kind,i = int(order["kind"]),int(order["id"])
        require(phase<=kind<=3,"repair, reduction, build and active sequence")
        phase = kind
        raw,upper,committed,old,hist,depth,budget,filled,flow = (
            float(order[s]) for s in ("raw","limit","reserved","old","history","depth",
                                      "allocation","filled","flow"))
        buy = kind>=2
        require(raw%100==0 and raw>=0 and 0<=filled<=raw+EPS and (raw==0 or upper>0),"integer request")
        require(kind==2 or raw<=old+EPS, "old share reservation")
        gross = raw*upper
        require(gross<=min(hist,depth)+EPS, "historical capacity and price depth")
        if i in resources:
            require(all(abs(a-b)<EPS for a,b in zip(resources[i],(old,hist,depth))), "shared reservation")
        resources[i] = (old-(raw if kind!=2 else 0),hist-gross,depth-gross)
        require(abs(committed-(gross*1.00009 if buy else 0.))<EPS and committed<=budget+EPS,
                "fee inclusive order limit")
        max_over = max(max_over,-flow-committed)
        require(-flow<=committed+EPS and (flow==0)==(filled==0),"cash limit")
        if raw>0:
            count["orders"] += 1
            count[("repair","reduce","build","active")[kind]] += 1
        if filled>0:
            event = next(fills)
            require(key(event)==k and int(event["panel_id"])==i and int(event["buy"])==buy,
                    "one opening fill per matched order")
            amount = float(event["value"])
            require(amount<=filled*upper+EPS,"realized price ceiling")
            max_event = max(max_event,abs(flow-((-amount if buy else amount)-float(event["fee"]))))
            count["filled"] += 1
        if kind==3:
            head = bool(int(order["head"]))
            r["active_reserve"] += committed
            r["head_reserve" if head else "tail_reserve"] += committed
            r["active_paid"] -= flow
            require(i not in r["plan"], "distinct active id")
            r["plan"][i] = (head,raw,filled,budget,-flow)
        elif kind==2:
            r["base_reserve"] += committed
            r["base_paid"] -= flow
            r["base_orders"] += 1
        elif kind==0:
            r["repair_orders"] += 1
    require(next(fills,None) is None and max_event<EPS, "exact opening cash sequence")
    return dict(counts=dict(count),max_excess_yuan=max_over,max_event_error=max_event)


def funds(accounts):
    largest = 0.
    smallest = float("inf")
    for c in CASH:
        ref = accounts[f"equal_2_c{c}",CAP]
        for arm in ARMS:
            prev = CAP
            arr = accounts[f"{arm}_c{c}",CAP]
            for h,r in zip(ref,arr,strict=True):
                require(r["date"]==h["date"], "trading dates")
                require(len(r["plan"])==r["selected_top"] and
                        sum(v[1]>0 for v in r["plan"].values())==r["head_orders"]+r["tail_orders"] and
                        sum(v[2]>0 for v in r["plan"].values())==r["traded_top"],"submitted slots")
                require(abs(r["active_paid"]-r["buy_spent"])<EPS and
                        abs(r["base_paid"]-r["base_buy"]*1.00009)<EPS,"entry spend")
                require(r["active_reserve"]<=r["buy_budget"]+EPS,"active cap")
                slack = r["opening_cash"]-r["opening_margin"]-r["base_reserve"]-r["buy_budget"]
                require(slack>=-EPS,"no same-window receipts")
                smallest = min(smallest,slack)
                confirm(r,prev,c,r["base_paid"]+r["active_paid"],base_reserve=r["base_reserve"])
                largest = max(largest,r["confirm_error"])
                r["reserved_unused"] = r["active_reserve"]-r["active_paid"]
                r["head_count"] = h["selected_top"]
                prev = r["nav"]
    return dict(max_confirm_error=largest,min_slack=smallest)


def coverage(arr):
    card = metrics(arr)
    card.update({k:fmean(r[k] for r in arr) for k in ACCOUNT})
    for part,flag in (("head",True),("tail",False),("all",None)):
        obs = [(i,v) for r in arr for i,v in r["plan"].items() if flag is None or v[0]==flag]
        card[part] = dict(selected=len(obs),orders=sum(v[1]>0 for _,v in obs),
                          fills=sum(v[2]>0 for _,v in obs),requested=sum(v[1] for _,v in obs),
                          filled=round(sum(v[2] for _,v in obs)),unique_filled=len({i for i,v in obs if v[2]>0}),
                          paid=sum(v[4] for _,v in obs))
    card["same_state_checked"] = card["head"]["selected"] if arr[0]["arm"].startswith("priority2") else 0
    return card


def contrast(left,right):
    result = pair(left,right)
    result.update({k:fmean(x[k]-y[k] for x,y in zip(left,right,strict=True)) for k in
                   (*FUNDS,*COMPONENTS,*ACCOUNT)})
    result["non_t0_bp"] = result["net"]-result["t0_bp"]
    extra = Counter()
    names,all_left,all_right = set(),set(),set()
    for x,y in zip(left,right,strict=True):
        a,b = x["plan"],y["plan"]
        f = {i for i,v in a.items() if v[2]>0}
        g = {i for i,v in b.items() if v[2]>0}
        h = {i for i,v in a.items() if v[0]}
        require(h=={i for i,v in b.items() if v[0]}, "same prefix")
        extra["new_fills"] += len(f-g)
        extra["lost_fills"] += len(g-f)
        extra["new_tail_fills"] += len(f-g-h)
        extra["new_head_fills"] += len((f-g)&h)
        extra["lost_head_fills"] += len((g-f)&h)
        extra["net_fills"] += len(f)-len(g)
        names.update(f-g)
        all_left.update(f)
        all_right.update(g)
        changed = [i for i in h if a[i][1]!=b[i][1]]
        extra["head_changed_orders"] += len(changed)
        extra["head_changed_days"] += int(bool(changed))
        extra["head_changed_allocations"] += sum(abs(a[i][3]-b[i][3])>EPS for i in h)
        extra["head_abs_share_delta"] += sum(abs(a[i][1]-b[i][1]) for i in h)
        extra["head_abs_paid_delta"] += sum(abs(a[i][4]-b[i][4]) for i in h)
    result["path"] = dict(extra,distinct_additions=len(names),never_filled_by_reference=len(all_left-all_right),
                          only_filled_by_reference=len(all_right-all_left))
    return result

def summarize(root):
    pilot = root.name=="pilot"
    require(pilot or root.name=="full","study scope")
    n = 24 if pilot else 308
    accounts, audit = load(root, configs=configs())
    require(audit["daily_rows"]==6*n and audit["accounts"]==6 and not audit["t_plus_1_violations"],
            "independent ledger")
    result = dict(audit=audit,proofs={p.name:sha(p) for p in root.glob("daily.csv*")},
                  orders=audit_orders(root,accounts),funds=funds(accounts))
    result["gates"] = dict(prefix_account_days=6*n,price_probes=6*n,capacity_probes=6*n,
                           same_overnight_comparisons=2*n,rank_mismatches=0,order_mismatches=0)
    if not pilot:
        result["prefix_rows"] = prefix_matches(root)
        profiles,paired = {},{}
        for c in CASH:
            slices = {name:period_rows(accounts[f"{name}_c{c}",CAP]) for name in ARMS}
            for tag in ("dev_308","dev_ex20_ex924"):
                for name in ARMS:
                    profiles[f"{name}_c{c}:{tag}"] = coverage(slices[name][tag])
                for left,right in ((ARMS[1],ARMS[0]),(ARMS[2],ARMS[0]),(ARMS[2],ARMS[1])):
                    paired[f"{left}-{right}_c{c}:{tag}"] = contrast(slices[left][tag],slices[right][tag])
        result.update(profiles=profiles,paired=paired)
    return result


if __name__=="__main__":
    path = Path(sys.argv[1])
    out = summarize(path)
    with (path/"prefund.json").open("x") as file:
        json.dump(out,file,allow_nan=False)
    print(json.dumps({k:out[k] for k in ("orders","funds","gates")}))
