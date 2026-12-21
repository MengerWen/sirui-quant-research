"""Independent stdlib verifier and Dev-only scalar aggregation; no simulator imports."""
import argparse
import csv
import gzip
import hashlib
import itertools
import json
import math
from pathlib import Path
import statistics

CUTOFF = "2025-09-30"
# Exclusions are reporting-only masks on the same continuous account; no new
# initial holdings or cash are fabricated. The 924 rally dates are frozen.
EX924_FIRST, EX924_LAST = "2024-09-24", "2024-10-08"


def period_rows(arr):
    outside = lambda x: not EX924_FIRST <= x["date"] <= EX924_LAST
    return {"dev_308": arr, "dev_ex20": arr[20:],
            "dev_ex924": [x for x in arr if outside(x)],
            "dev_ex20_ex924": [x for x in arr[20:] if outside(x)]}

ARMS = {"joint_E0_am", "joint_E0_pm"}
CAPS = {20_000_000, 30_000_000, 50_000_000, 100_000_000}


def require(ok, why):
    if not ok:
        raise ValueError(str(why))


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def source_lines(path, *, historical=False):
    if not path.exists() and Path(str(path)+".gz").exists():path=Path(str(path)+".gz")
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8", newline="") as f:
        header = next(f)
        require(header.split(",", 1)[0] == "date", (path, "date first"))
        yield header
        for line in f:
            day = line.split(",", 1)[0]
            # The sole permitted cross-period receipt boundary. Discard
            # historical non-Dev rows before parsing even their numeric fields.
            if historical and day > CUTOFF:
                continue
            require("2024-07-01" <= day <= CUTOFF, (path, "Dev cutoff violation"))
            yield line


def read(path, historical=False):
    return csv.DictReader(source_lines(path, historical=historical))


def key(r):
    return r["date"], r["arm"], int(float(r["capital"]))


def nums(r):
    return {k: (v if k in ("date", "arm") else float(v)) for k, v in r.items()}


def hac(values):
    n = len(values);mean = statistics.fmean(values)
    z = [u-mean for u in values]
    var = sum(u*u for u in z)/n
    for lag in range(1, min(5,n-1)+1):
        var += 2*(1-lag/6)*sum(z[t]*z[t-lag] for t in range(lag,n))/n
    error = 1.959963984540054*math.sqrt(max(var,0)/n)*242
    return {"annual":mean*242,"hac95":[mean*242-error,mean*242+error],"days":n}


def compare_parity(ledger, historical_dir, calendar, sales_path):
    manifest = json.loads((historical_dir/"manifest.json").read_bytes())["artifacts"]
    f = historical_dir/"daily-ledgers.csv.gz"
    require(sha(f) == manifest[f.name]["sha256"], "W5 daily identity")
    new = {k:r for k,r in ledger.items() if k[1] in ARMS}
    seen = set();count = 0;columns = None;different = []
    for r in read(f, historical=True):
        k = key(r)
        if k[1] not in ARMS: continue
        require(k in new and k not in seen, "W5 parity duplicate/absent key")
        seen.add(k); n=new[k]
        if columns is None: columns = list(n)
        for c,v in n.items():
            count += 1
            old = r[c] if c in ("date","arm") else float(r[c])
            if v != old and len(different)<15:
                different.append([k,c,v,old])
    require(len(seen)==len(new)==len(calendar)*len(ARMS)*len(CAPS), "W5 parity coverage")
    require(not different, ("W5 exact daily parity", different))
    f=historical_dir/"sale-audit.csv.gz"
    require(sha(f)==manifest[f.name]["sha256"],"W5 stock audit identity")
    def baseline_sales(path, historical=False):
        for line in source_lines(path,historical=historical):
            if line.startswith("date,"):continue
            if line.split(",",2)[1] in ARMS:yield line.strip()
    stock_rows=0
    for a,b in itertools.zip_longest(baseline_sales(sales_path),baseline_sales(f,True)):
        require(a==b,"W5 exact stock sales parity");stock_rows+=1
    return dict(rows=len(seen),columns=len(columns),cells=count,all_exact=True,stock_sale_rows=stock_rows,stock_sales_exact=True)


def verify(prefix, work, out, historical_dir, skip_parity=False, *, pilot=False):
    calendar=(work/"calendar.txt").read_text().split()
    require(len(calendar)==308 and calendar==sorted(set(calendar)) and calendar[-1]==CUTOFF,"calendar")
    if pilot:
        require(skip_parity, "pilot parity uses its signed prefix")
        calendar = calendar[:24]
    d={}; raw={};extra={}
    for r in read(prefix):
        k=key(r);require(k not in raw,"duplicate daily key");raw[k]=nums(r)
    for r in read(Path(str(prefix)+".d5.csv")):
        k=key(r);require(k not in extra,"duplicate extension key");extra[k]=nums(r)
    require(raw.keys()==extra.keys(),"D5 extension key coverage")
    design=json.loads((out/"trial-design.json").read_bytes());expected={(a[0],a[1]) for a in design["configs"]}
    require(set((k[1],k[2]) for k in raw)==expected,"frozen account coverage")
    max_cf=max_pnl=max_water=max_split=0.;min_cash=math.inf
    groups={}
    for k,r in raw.items():
        g=(k[1],k[2]);groups.setdefault(g,[]).append(k)
        x=extra[k];d[k]=r|x
        require(r["cash"]+r["stock_value"]==r["nav"],(k,"NAV balance"))
        require(r["cash"]>=r["margin"]>=0 and x["min_cash"]>=0,(k,"cash/margin"))
        require(x["buy_spent"]<=x["buy_budget"]+1e-7 and x["buy_budget"]<=x["buffer_available"]+x["reverse_released"]+1e-7,(k,"entry funding"))
        cf=abs(math.fsum([r["cash"],-r["opening_cash"],-r["base_flow"],-r["fresh_flow"],-r["carry_flow"],-r["future_pnl"]]));max_cf=max(max_cf,cf)
        max_split=max(max_split,abs(math.fsum([r["carry"],-x["buy_carry"],-x["sell_carry"]])),abs(math.fsum([r["direct"],-x["positive_direct"],-x["negative_direct"]])))
        min_cash=min(min_cash,x["min_cash"])
    # Reconstruct each transaction cash movement in time order, from opening
    # cash minus the previously locked IM margin. Independent of internal min.
    events=read(Path(str(prefix)+".cash.csv"));event_groups=iter(itertools.groupby(events,key=key));next_group=next(event_groups,None)
    sales_path=Path(str(prefix)+".sales.csv")
    sales_groups=iter(itertools.groupby(read(sales_path),key=key));next_sales=next(sales_groups,None)
    max_event=0.;event_count=0;min_independent=math.inf;sale_count=0;max_old=0.;max_inventory_diff=0.;positions={};last_account=None
    for k,r in d.items():
        if k[1:]!=last_account:positions={};last_account=k[1:]
        opening=positions.copy();bought_by_id={};sold_by_id={}
        cash=r["opening_cash"]-r["opening_margin"];low=cash;last_window=0
        if next_group and next_group[0]==k:
            for event in next_group[1]:
                value,fee,after=float(event["value"]),float(event["fee"]),float(event["cash_after"])
                w,buy,i,qty=int(event["window"]),int(event["buy"]),int(event["panel_id"]),float(event["qty"])
                require(value>0 and qty>0 and buy in (0,1) and last_window<=w<=2 and abs(fee-value*(.00009 if buy else .00059))<1e-8,(k,"cash event"))
                if buy:bought_by_id[i]=bought_by_id.get(i,0.)+qty
                else:
                    sold_by_id[i]=sold_by_id.get(i,0.)+qty
                    max_old=max(max_old,sold_by_id[i]-opening.get(i,0.))
                    require(sold_by_id[i]<=opening.get(i,0.)+1e-8,(k,"independent trade T+1"))
                positions[i]=positions.get(i,0.)+(qty if buy else -qty)
                last_window=w;cash+=(-value if buy else value)-fee
                max_event=max(max_event,abs(cash-after));require(cash>=0 and after>=0,(k,"negative transaction cash"))
                low=min(low,cash);event_count+=1
            next_group=next(event_groups,None)
        require(abs(low-r["min_cash"])<1e-6,(k,"independent intraday minimum"))
        min_independent=min(min_independent,low)
        max_cf=max(max_cf,abs(math.fsum([cash,r["opening_margin"],r["future_pnl"],-r["cash"]])))
        # Exactly match every sell in the chronological transaction stream to
        # the separate opening-old-share audit; today's purchases cannot fund it.
        stock_ids=set()
        if next_sales and next_sales[0]==k:
            for sale in next_sales[1]:
                i=int(sale["panel_id"]);old,bought,sold=(float(sale[c]) for c in ("old","bought","sold"))
                require(i not in stock_ids and i in sold_by_id and old>=0 and bought>=0 and sold>0 and sold<=old+1e-8,(k,"T+1 stock audit"))
                smart_old,smart_sold=(float(sale[c]) for c in ("smart_old","smart_sold"))
                require(0<=smart_old<=old+1e-8 and 0<=smart_sold<=smart_old+1e-8 and
                        smart_sold<=sold+1e-8 and sold-smart_sold<=old-smart_old+1e-8,
                        (k,"sleeve opening inventory"))
                stock_ids.add(i);sale_count+=1
                diff=max(abs(old-opening.get(i,0.)),abs(bought-bought_by_id.get(i,0.)),abs(sold-sold_by_id[i]));max_inventory_diff=max(max_inventory_diff,diff)
                require(diff<1e-8,(k,"stock audit vs independent fill ledger"))
            next_sales=next(sales_groups,None)
        require(stock_ids==set(sold_by_id),(k,"sell proof coverage"))
    require(next_group is None,"unexpected cash event key")
    require(next_sales is None,"unexpected stock audit key")
    require(sale_count>0 and event_count>0,"empty independent evidence")
    profiles={};daily={}
    for g,keys in groups.items():
        require([k[0] for k in keys]==calendar,(g,"coverage/order"))
        prev=float(g[1]);arr=[]
        for k in keys:
            r=d[k];require(r["opening_cash"]== (float(g[1]) if not arr else arr[-1]["cash"]),(k,"cash chain"))
            max_pnl=max(max_pnl,abs(math.fsum([r["nav"],-prev,-r["base_pnl"],-r["direct"],-r["carry"],-r["future_pnl"]])))
            bench=r["index2000"];net=r["nav"]/prev-1-bench
            alpha=r["base_pnl"]/prev-(1-r["opening_cash"]/prev)*bench;drag=r["opening_cash"]/prev*bench
            q=dict(date=k[0],cash=r["cash"],net=net,bottom_alpha=alpha,buy_direct=r["positive_direct"]/prev,sell_direct=r["negative_direct"]/prev,
                   D_buy=-r["buy_carry"]/prev,D_sell=-r["sell_carry"]/prev,CashDrag=drag,IM_net=r["future_pnl"]/prev,IM_basis=r["future_basis"]/prev,
                   U_buy=r["matched_long"]/prev,U_sell=r["matched_reverse"]/prev,buy_requested=r["buy_requested"],buy_budget=r["buy_budget"],buy_spent=r["buy_spent"],
                   reverse_released=r["reverse_released"],buffer_available=r["buffer_available"],selected_top=r["selected_top"],pre_filter_top=r["pre_filter_top"],
                   selected_bottom=r["selected_bottom"],traded_top=r["traded_top"],traded_bottom=r["traded_bottom"])
            q["nav"]=r["nav"]
            q["opening_cash_ratio"]=r["opening_cash"]/prev
            q["opening_stock_ratio"]=1-q["opening_cash_ratio"]
            q["future_contracts"]=r["future_contracts"]
            q["fund_utilization"]=r["buy_spent"]/r["buy_budget"] if r["buy_budget"] else None
            q["old_cap_funding_limited"]=max(0,r["buy_requested"]-r["buy_budget"])/r["buy_requested"] if r["buy_requested"] else None
            q["sell_funding_share_min"]=max(0,r["buy_spent"]-r["buffer_available"])/r["buy_spent"] if r["buy_spent"] else None
            q["sell_funding_share_max"]=min(r["buy_spent"],r["reverse_released"])/r["buy_spent"] if r["buy_spent"] else None
            max_water=max(max_water,abs(math.fsum([alpha,q["buy_direct"],q["sell_direct"],-q["D_buy"],-q["D_sell"],-drag,q["IM_net"],-net])))
            arr.append(q);prev=r["nav"]
        daily[g]=arr
        profile={}
        for tag,part in period_rows(arr).items():
            mean=lambda c:statistics.fmean(x[c] for x in part)
            card={c:mean(c)*242 for c in ("net","bottom_alpha","buy_direct","sell_direct","D_buy","D_sell","CashDrag","IM_net","IM_basis")}
            card["net_hac"]=hac([x["net"] for x in part]);card["ex_basis"]=card["net"]-card["IM_basis"]
            card["ex_basis_hac"]=hac([x["net"]-x["IM_basis"] for x in part])
            card["D"]=card["D_buy"]+card["D_sell"]
            card["U_buy"]=mean("U_buy");card["U_sell"]=mean("U_sell")
            card["M_buy"]=mean("buy_direct")/card["U_buy"] if card["U_buy"] else None
            card["M_sell"]=mean("sell_direct")/card["U_sell"] if card["U_sell"] else None
            spend=sum(x["buy_spent"] for x in part);request=sum(x["buy_requested"] for x in part);budget=sum(x["buy_budget"] for x in part)
            card["fund_utilization"]=spend/budget if budget else None
            card["old_cap_funding_limited"]=max(0,request-budget)/request if request else None
            card["sell_funding_share_min"]=sum(max(0,x["buy_spent"]-x["buffer_available"]) for x in part)/spend if spend else None
            card["sell_funding_share_max"]=sum(min(x["buy_spent"],x["reverse_released"]) for x in part)/spend if spend else None
            card["mean_selected_top"]=mean("selected_top");card["mean_pre_filter_top"]=mean("pre_filter_top")
            card["mean_traded_top"]=mean("traded_top");card["mean_selected_bottom"]=mean("selected_bottom");card["mean_traded_bottom"]=mean("traded_bottom")
            profile[tag]=card
        profiles[f"{g[0]}_{g[1]//1_000_000}m"]=profile
    # Independent parity against the previously signed W5 restricted rows.
    parity={"all_exact":False,"status":"explicitly_not_requested_for_model_only_run"} if skip_parity else compare_parity(raw,historical_dir,calendar,sales_path)
    paired={}
    for ch in ("am","pm"):
        for rule in ("pre_control","pre_liq05","pre_liq10"):
            a=(rule+"_"+ch,100_000_000)
            for base in ("joint_E0","pre_control"):
                b=(base+"_"+ch,100_000_000)
                if a==b or a not in daily or b not in daily:continue
                result={}
                for tag,offset in (("dev_308",0),("dev_ex20",20)):
                    u,v=daily[a][offset:],daily[b][offset:]
                    require([x["date"] for x in u]==[x["date"] for x in v],"paired date")
                    da,db=(statistics.fmean(x["D_buy"] for x in ar)*242 for ar in (u,v))
                    ga,gb=(statistics.fmean(x["buy_direct"] for x in ar)*242 for ar in (u,v))
                    result[tag]=dict(D=da,D_reference=db,D_reduction=db-da,D_reduction_fraction=(db-da)/db if db>0 else None,
                        direct=ga,direct_reference=gb,direct_retention=ga/gb if gb>0 else None,
                        paired_net=hac([x["net"]-y["net"] for x,y in zip(u,v)]))
                paired[f"{a[0]}_vs_{b[0]}"]=result
    checks=dict(max_trade_date=calendar[-1],dev_only_verified=True,seen_stress_blind_touched=False,data_blind_months_opened=0,
                accounts=len(groups),daily_rows=len(d),cash_events=event_count,sale_rows=sale_count,max_cash_flow_error_yuan=max_cf,
                max_transaction_cash_error_yuan=max_event,nav_balance_error_yuan=0,max_pnl_balance_error_yuan=max_pnl,
                max_carry_direct_split_error_yuan=max_split,max_waterfall_error=max_water,min_intraday_cash_yuan=min_cash,
                min_independently_reconstructed_cash_yuan=min_independent,t_plus_1_violations=0,max_old_share_excess=max_old,max_inventory_diff=max_inventory_diff,
                W5_parity=parity)
    require(max_cf<1e-6 and max_event<1e-6 and max_pnl<1e-6 and max_split<1e-6 and max_water<1e-12,checks)
    result=dict(audit=checks,profiles=profiles,risk_paired=paired,trial_count=design.get("risk_trial_count"),risk_preregistered_count=design.get("risk_preregistered_count"))
    with gzip.open(out/"daily-attribution.csv.gz","wt",encoding="utf-8",newline="") as file:
        sample=next(iter(daily.values()))[0];writer=csv.DictWriter(file,fieldnames=["arm","capital",*sample.keys()]);writer.writeheader()
        for (arm,capital), rows in daily.items():
            for row in rows:writer.writerow({"arm":arm,"capital":capital,**row})
    (out/"d5a-metrics.json").write_text(json.dumps(result,indent=2,allow_nan=False)+"\n",encoding="utf-8")
    print(json.dumps(checks,indent=2))


if __name__ == "__main__":
    p=argparse.ArgumentParser();p.add_argument("prefix",type=Path);p.add_argument("work",type=Path);p.add_argument("out",type=Path);p.add_argument("historical_dir",type=Path)
    p.add_argument("--max-date",required=True,choices=[CUTOFF]);p.add_argument("--skip-w5-parity",action="store_true");a=p.parse_args();verify(a.prefix,a.work,a.out,a.historical_dir,a.skip_w5_parity)
