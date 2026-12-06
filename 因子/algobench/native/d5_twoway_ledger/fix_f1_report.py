"""Verify and compare a fixed F1 replay against D5b signed B0 daily receipts.

No simulator/model imports, training, policy search, or post-Dev data. Existing
stdlib attribution/HAC code is reused. Report is formatting and audit only.
"""
import csv
import gzip
import json
import math
from pathlib import Path
import runpy
import statistics
import sys

HERE = Path(__file__).parent
v = runpy.run_path(str(HERE / "verify.py"))
read, sha, hac, period_rows = (v[x] for x in ("read", "sha", "hac", "period_rows"))
attribution = runpy.run_path(str(HERE / "d5b_summary.py"))["attribution"]
FIELDS = ("CashDrag", "IM_net", "D", "net", "ex_basis")


def profile(rows):
    d = {k: statistics.fmean(x[k] for x in rows)*242 for k in ("CashDrag", "IM_net", "net", "IM_basis", "D_buy", "D_sell")}
    d["D"] = d["D_buy"] + d["D_sell"]
    d["ex_basis"] = d["net"] - d["IM_basis"]
    d["net_hac"] = hac([x["net"] for x in rows])
    d["ex_basis_hac"] = hac([x["net"] - x["IM_basis"] for x in rows])
    d["mean_opening_cash_fraction"] = statistics.fmean(x["opening_cash_ratio"] for x in rows)
    d["mean_future_contracts"] = statistics.fmean(x["future_contracts"] for x in rows)
    return d


def attach_opening(daily, ledger):
    previous={k: float(k[1]) for k in daily}
    cursor={k:0 for k in daily}
    for r in read(ledger):
        k=(r["arm"],int(float(r["capital"])))
        if k not in daily: continue
        x=daily[k][cursor[k]]
        assert x["date"]==r["date"] and float(r["nav"])==x["nav"]
        x.update(opening_cash_ratio=float(r["opening_cash"])/previous[k],
                 future_contracts=float(r["future_contracts"]), base_buy=float(r["base_buy"]),
                 closing_stock_fraction=float(r["stock_value"])/float(r["nav"]))
        previous[k]=x["nav"];cursor[k]+=1
    assert all(n==308 for n in cursor.values())


def early(rows):
    initial=rows[:20];following=rows[20:30]
    return dict(opening_all_cash_days_0_19=sum(x["opening_cash_ratio"]>=1-1e-12 for x in initial),
                closing_all_cash_days_0_19=sum(x["closing_stock_fraction"]<=1e-12 for x in initial),
                first_nonzero_base_buy=next((x["date"] for x in rows if x["base_buy"]>0),None),
                mean_opening_cash_0_19=statistics.fmean(x["opening_cash_ratio"] for x in initial),
                CashDrag_20_29_annual=statistics.fmean(x["CashDrag"] for x in following)*242,
                CashDrag_20_29_contribution_to_ex20=math.fsum(x["CashDrag"] for x in following)*242/288,
                mean_opening_cash_20_29=statistics.fmean(x["opening_cash_ratio"] for x in following))


def compare(old, new, raw, dest):
    manifest=json.loads((old/"manifest-d5b.json").read_bytes())
    for name in ("d5b-B-daily.csv.gz","d5b-B-daily-attribution.csv.gz","d5b-B-config.txt","d5b-metrics.json"):
        assert sha(old/name)==manifest["artifacts"][name]["sha256"],name
    receipt=json.loads((new/"d5a-metrics.json").read_bytes())
    design=json.loads((new/"trial-design.json").read_bytes())
    wanted={(x[0],int(x[1])) for x in design["configs"]}
    assert len(wanted)==72 and all(k[0].startswith("sz_344_B0_") for k in wanted)
    before=attribution(old/"d5b-B-daily-attribution.csv.gz",only=wanted)
    after=attribution(new/"daily-attribution.csv.gz")
    assert before.keys()==after.keys()==wanted
    attach_opening(before,old/"d5b-B-daily.csv.gz");attach_opening(after,raw)
    old_metrics={(r["arm"],r["capital"],r["period"]):r for r in json.loads((old/"d5b-metrics.json").read_bytes())["rows"]}
    rows=[];starts=[]
    for k in sorted(wanted):
        a,b=before[k],after[k]
        assert [x["date"] for x in a]==[x["date"] for x in b] and len(a)==308
        assert a[0]["date"]=="2024-07-01" and a[-1]["date"]=="2025-09-30"
        starts.append(dict(arm=k[0],capital=k[1],old=early(a),new=early(b)))
        for period,aa in period_rows(a).items():
            bb=period_rows(b)[period];p,q=profile(aa),profile(bb)
            card=receipt["profiles"][f"{k[0]}_{k[1]//1000000}m"][period]
            for field in FIELDS:
                assert abs(card[field]-q[field])<1e-12,(k,period,field)
                if period in ("dev_308","dev_ex20"):
                    signed=old_metrics[(k[0],k[1],period)]
                    old_value=signed["D_buy"]+signed["D_sell"] if field=="D" else signed[field]
                    assert abs(old_value-p[field])<1e-12,(k,period,field)
            rows.append(dict(arm=k[0],capital=k[1],period=period,days=len(aa),old=p,new=q,
                delta={f:q[f]-p[f] for f in FIELDS},
                paired_net_hac=hac([y["net"]-x["net"] for x,y in zip(aa,bb)]),
                paired_ex_basis_hac=hac([y["net"]-y["IM_basis"]-x["net"]+x["IM_basis"] for x,y in zip(aa,bb)])))
    assert len(rows)==288 and receipt["audit"]["max_trade_date"]=="2025-09-30"
    history=json.loads((dest/"sources.json").read_bytes())["capacity_warmup"]
    ex924_dates=[x["date"] for x in before[next(iter(wanted))] if v["EX924_FIRST"]<=x["date"]<=v["EX924_LAST"]]
    assert len(ex924_dates)==6
    slices={"dev_308":{"included_days":308},
            "dev_ex20":{"excluded_first_days":20,"included_days":288},
            "dev_ex924":{"excluded_start":v["EX924_FIRST"],"excluded_end":v["EX924_LAST"],
                         "inclusive":True,"excluded_days":6,"excluded_dates":ex924_dates,"included_days":302},
            "dev_ex20_ex924":{"excluded_first_days":20,"excluded_924_days":6,"included_days":282},
            "same_continuous_ledger":True,"reinitialize_account":False,"select_best_slice":False}
    result=dict(schema="sirui-f1-engineering-baseline-v1",trial_count=0,dev_only_verified=True,
                seen_stress_blind_touched=False,actual_accounts=72,full_days=308,
                warmup=history,go_no_go="NO-GO" if not history["available"] else "PENDING_GATE_REVIEW",
                ex924_dates=ex924_dates,slice_contract=slices,
                retained_core_gate="ex_basis",
                audit=receipt["audit"],rows=rows,cold_start=starts)
    (dest/"metrics.json").write_text(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False)+"\n",encoding="utf8")
    flat_fields = ["arm", "capital", "period", "days"] + [f"{side}_{f}" for side in ("old", "new", "delta") for f in FIELDS]
    with (dest/"comparison.csv").open("w", encoding="utf8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=flat_fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row[k] for k in flat_fields[:4]} | {
                f"{side}_{field}": row[side][field] for side in ("old", "new", "delta") for field in FIELDS})
    return result


if __name__=="__main__":
    compare(*map(Path,sys.argv[1:5]))
