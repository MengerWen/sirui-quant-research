"""Independent readback: stdlib CSV + scalar fsum, no simulator/summarizer imports."""
from pathlib import Path
from collections import defaultdict
from hashlib import file_digest
import csv,gzip,json,math,sys
o=Path(sys.argv[1])
r=Path(sys.argv[2])
M=json.loads((o/"metrics.json").read_bytes())
D=json.loads((o/"trial_design.json").read_bytes())
schema=json.loads((o/"daily-schema.json").read_bytes())
def sha(p):
    with p.open("rb") as f:return file_digest(f,"sha256").hexdigest()
def die(why):
    raise AssertionError(str(why))

dates=schema["dates"]
parts=dict(dev=(0,308),dev_ex20=(20,308),seen=(308,484),normal_ex20=(20,484),
           normal_484=(0,484),stress=(484,566),july_2026=(484,507),first20=(0,20),
           all_566=(0,566),normal_ex40=(40,484))
assert dates[506]=="2026-07-31" and dates[-1]=="2026-10-30" and dates[20]=="2024-07-29"
assert dates[40]=="2024-08-26"
assert len(dates)==566 and len(set(dates))==566
def calc(a):
    n=len(a);mean=math.fsum(a)/n;u=[x-mean for x in a]
    v=math.fsum(x*x for x in u)/n
    for k in range(1,min(6,n)):
        v+=2*(1-k/6)*math.fsum(u[j]*u[j-k] for j in range(k,n))/n
    ci=1.959963984540054*math.sqrt(max(0.,v)/n)
    sd=math.sqrt(math.fsum(x*x for x in u)/(n-1))
    return [mean*242,(mean-ci)*242,(mean+ci)*242,mean*math.sqrt(242)/sd if sd else None,sd*math.sqrt(242)]
def riskvec(k):return [k["mean"],*k["hac95"],k["ir"],k["te"]]
groups=defaultdict(list)
sale_days=set()
err={x:0. for x in ("nav_balance","cash_flow","nav_pnl","waterfall","sz_waterfall","im_split","direct_venue_split","sleeve_pnl","daily_ret","funding","margin_shortfall","old_inventory","HAC_IR_TE","paired_HAC_IR_TE","N7_benchmark","sale_old","sale_smart","sale_trading")}
def upd(k,z):err[k]=max(err[k],abs(z))
with gzip.open(o/"daily-ledgers.csv.gz","rt",encoding="utf-8",newline="") as inp:
    reader=csv.DictReader(inp);assert reader.fieldnames==schema["columns"]
    for raw in reader:
        arm=raw.pop("arm");date=raw.pop("date");c=int(float(raw.pop("capital")))
        x={k:float(v) for k,v in raw.items()}
        if not all(math.isfinite(v) for v in x.values()):die("nonfinite")
        g=groups[arm,c];pn=g[-1]["nav"] if g else c
        opening=g[-1]["cash"] if g else c
        assert date==dates[len(g)] and abs(opening-x["opening_cash"])<1e-6
        upd("nav_balance",x["nav"]-math.fsum([x["cash"],x["stock_value"]]))
        upd("cash_flow",x["cash"]-math.fsum([opening,x["base_flow"],x["carry_flow"],x["fresh_flow"],x["future_pnl"]]))
        upd("nav_pnl",x["nav"]-math.fsum([pn,x["base_pnl"],x["direct"],x["carry"],x["future_pnl"]]))
        ret=x["nav"]/pn-1
        upd("daily_ret",ret-x["account_ret"])
        upd("waterfall",math.fsum([x["bottom_alpha"],x["direct_alpha"],x["im_net"],-x["D"],-x["cash_drag"],-ret,x["index2000"]]))
        upd("sz_waterfall",math.fsum([x["bottom_alpha_sz"],x["direct_alpha"],x["im_net"],-x["D"],-x["cash_drag_sz"],-ret,x["index_sz"]]))
        upd("im_split",x["future_pnl"]-math.fsum([x["future_basis"],x["future_beta"]]))
        upd("direct_venue_split",x["direct"]-math.fsum([x["trade_sz_direct"],x["trade_sh_direct"]]))
        upd("sleeve_pnl",x["base_pnl"]-math.fsum([x["smart_base_pnl"],x["trading_base_pnl"]]))
        upd("funding",max(x["funding_error"],x["base_funding_error"]))
        upd("margin_shortfall",max(0,x["margin"]-x["cash"]))
        upd("old_inventory",max(0,x["old_inventory_error"]))
        assert x["cash"]>=-1e-6 and x["nav"]>0 and x["future_contracts"]==int(x["future_contracts"])
        if x["sell_old_value"]>0:sale_days.add((arm,c,date))
        x["date"]=date
        g.append(x)
assert len(groups)==40 and all(len(g)==566 for g in groups.values())
for (arm,c),g in groups.items():
    a=M["profiles"][f"{arm}_{c//1000000}m"]["periods"]
    for k,(start,end) in parts.items():
        z=g[start:end];assert a[k]["days"]==len(z)
        for field,metric in [("excess_csi2000","excess"),("excess_csi1000","excess_csi1000"),("excess_sz2000","excess_sz2000"),
               ("excess_mixed","excess_mixed"),("excess_mixed_sz","excess_mixed_sz"),("ex_basis","ex_im_basis"),
               ("pure_selection_trade","pure_selection_trade"),("direct_alpha","direct_hac")]:
            vals=calc([x[field] for x in z]);ref=riskvec(a[k][metric])
            for v,b in zip(vals,ref):
                if v is None:assert b is None
                else:upd("HAC_IR_TE",v-b)
        for field,metric in [("bottom_alpha","bottom_annual"),("direct_alpha","direct_annual"),("D","D_annual"),("cash_drag","cash_drag_annual"),
                             ("im_net","im_annual"),("im_basis","im_basis_annual"),("smart_alpha","smart_alpha_annual"),("trading_base_alpha","trading_base_alpha_annual")]:
            upd("HAC_IR_TE",math.fsum(x[field] for x in z)*242/len(z)-a[k][metric])
for key,pr in M["paired"].items():
    l,cap=key.rsplit("_",1);a,b=l.split("-");c=int(cap[:-1])*1000000
    for k,(start,end) in parts.items():
        for col,ref in pr[k].items():
            vals=calc([x[col]-y[col] for x,y in zip(groups[a,c][start:end],groups[b,c][start:end])])
            for q,v in zip(vals,riskvec(ref)):
                if q is None:assert v is None
                else:upd("paired_HAC_IR_TE",q-v)
# Old-share trace includes every stock/day with any sale and the actual opening
# settled amount. Independent of native running avail calculations.
trace_groups=set();count=same_day_bought_sold=dual_rows=dual_smart_sold=0;last_key=None;last_id=-1
with gzip.open(o/"sale-audit.csv.gz","rt",encoding="utf-8",newline="") as f:
    rd=csv.reader(f);assert next(rd)==schema["sale_audit"]["columns"]
    for date,arm,cap,id_,old,buys,sold,smart_old,smart_sold in rd:
        c=int(float(cap));idx=int(id_);key=(arm,c,date)
        if key!=last_key:
            assert key not in trace_groups
            trace_groups.add(key);last_key=key;last_id=-1
        assert idx>last_id;last_id=idx
        old,buys,sold,smart_old,smart_sold=map(float,(old,buys,sold,smart_old,smart_sold))
        assert all(math.isfinite(z) and z>=-1e-8 for z in (old,buys,sold,smart_old,smart_sold)) and sold>0
        upd("sale_old",max(0.,sold-old))
        upd("sale_smart",max(0.,smart_sold-smart_old))
        upd("sale_trading",max(0.,sold-smart_sold-(old-smart_old)))
        assert smart_old<=old+1e-8 and smart_sold<=sold+1e-8
        if buys>1e-8:same_day_bought_sold+=1
        if "dual" in arm:
            dual_rows+=1;dual_smart_sold+=smart_sold>0
        else:assert smart_old==0 and smart_sold==0
        count+=1
assert trace_groups==sale_days and count>0 and dual_smart_sold>0
# Compare independent signed full-market/market benchmarks on exact calendar.
n7=r/"active/n7-final-confluence-and-hash-fix-20261205/daily-ledgers.csv.gz"
refs={"joint_100m_200bp_im":("joint_E0_am","index2000"),"sz_100m_200bp_im":("sz_E0_am","index_sz")}
n7_count=0
with gzip.open(n7,"rt",encoding="utf-8",newline="") as f:
    for x in csv.DictReader(f):
        if x["arm"] not in refs:continue
        a,col=refs[x["arm"]];y=groups[a,100000000][dates.index(x["date"])]
        upd("N7_benchmark",float(x["index_ret"])-y[col]);n7_count+=1
assert n7_count==1132
for k in ("nav_balance","cash_flow","nav_pnl","im_split","direct_venue_split","sleeve_pnl"):
    assert err[k]<1e-5,(k,err[k])
for k in ("waterfall","sz_waterfall","daily_ret","HAC_IR_TE","paired_HAC_IR_TE","N7_benchmark"):
    assert err[k]<1e-10,(k,err[k])
for k in ("funding","margin_shortfall","old_inventory","sale_old","sale_smart","sale_trading"):
    assert err[k]<1e-7,(k,err[k])
assert sha(o/"trial_design.json")==M["trial_design_sha256"]
assert M["trial_count"]==10 and M["actual_continuous_accounts"]==40
assert M["data_blind_months_opened"]==0 and M["direct_doris_calls"]==0
report=(o/"report.md").read_text(encoding="utf-8")
assert "????" not in report and "\ufffd" not in report and "三引擎" in report
proof=dict(passed=True,independent="stdlib CSV gzip scalar fsum, no summarizer/native imports",
           accounts=len(groups),daily_rows=sum(map(len,groups.values())),sale_rows=count,
           same_day_bought_and_sold_stock_days=same_day_bought_sold,dual_sale_rows=dual_rows,
           dual_smart_sale_rows=dual_smart_sold,days_with_sells=len(sale_days),n7_daily_benchmark_rows=n7_count,
           max_errors=err,trial_design_sha256=sha(o/"trial_design.json"),
           daily_sha256=sha(o/"daily-ledgers.csv.gz"),sale_sha256=sha(o/"sale-audit.csv.gz"),
           report_utf8_passed=True,attribution_replay_parity=M["replay_parity"])
(o/"verification.json").write_text(json.dumps(proof,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
print(json.dumps(proof,ensure_ascii=False,indent=2))
