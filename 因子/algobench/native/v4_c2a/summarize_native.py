#!/usr/bin/env python3
"""Only aggregate fold/day receipts; never read or export stock-level scores."""
import csv, json, hashlib, sys, math
from pathlib import Path
from collections import defaultdict
import numpy as np
import pandas as pd
PRIMARY_P1=["XDAY_372_T2_RAW_V4B_T1","XDAY_372_T3_RAW_V4B_T1","XDAY_372_T2_L4RESID_V4B_T1","XDAY_344_T2_L4RESID"]
PRIMARY_E=["E0_372","E1_372_PLUS_RETENTION","E2_372_PLUS_V4B_T1","E3_372_PLUS_V4B_ALL4"]
REGIMES=["24Q3","24Q4","25H1","25Q3"]
PERIODS=["dev308","ex20"]+REGIMES
METRICS=["gross_bp","net_bp","net_fee6p8_bp","benchmark_bp","excess_bp","specific_net_bp","specific_fee6p8_bp","D_bp","rank_ic","entry_rate","delay_rate"]
COUNT=["ranked","selected","entered","realized","delayed","unresolved","unpriced","specific_missing","rank_ic_support"]
def load(p): return json.loads(Path(p).read_text(encoding="utf-8-sig"))
def out(p,v):
    p=Path(p);t=p.with_suffix(p.suffix+".partial");t.write_text(json.dumps(v,ensure_ascii=False,indent=2,allow_nan=False)+"\n",encoding="utf-8");t.replace(p)
def finite(x): return float(x) if np.isfinite(x) else None
def stat(x):
    x=np.asarray(x,dtype=float); good=np.isfinite(x); n=int(good.sum())
    if n==0:return {"n":0,"calendar_n":len(x),"mean":None,"hac_t":None,"hac95":[None,None],"mbb95":[None,None]}
    m=float(np.nanmean(x)); sd=float(np.nanstd(x,ddof=1)) if n>1 else np.nan
    z=np.where(good,x-m,0.)
    v=float(np.dot(z,z))
    for k in range(1,min(5,len(x)-1)+1):v+=2*(1-k/6)*float(np.dot(z[k:],z[:-k]))
    se=math.sqrt(max(v,0)/(n*(n-1))) if n>1 else np.nan
    hac=[finite(m-1.959963984540054*se),finite(m+1.959963984540054*se)]
    block=10; reps=4000; mb=[None,None]
    if len(x)>=block and n>1:
        rng=np.random.default_rng(20261206); starts=rng.integers(0,len(x)-block+1,size=(reps,(len(x)+block-1)//block))
        ix=(starts[:,:,None]+np.arange(block)).reshape(reps,-1)[:,:len(x)]
        with np.errstate(invalid="ignore"):bs=np.nanmean(x[ix],axis=1)
        if np.isfinite(bs).any():mb=[float(v) for v in np.nanquantile(bs,[.025,.975])]
    return {"n":n,"calendar_n":len(x),"mean":m,"sd":finite(sd),"hac_se":finite(se),"hac_t":finite(m/se if se>0 else np.nan),"hac95":hac,"mbb95":mb}
def period_masks(dates):
    d=np.asarray(dates)
    assert len(d)==308 and list(d)==sorted(set(d)) and d[0]=="2024-07-01" and d[-1]=="2025-09-30"
    return {"dev308": np.ones(len(d),bool),"ex20":np.arange(len(d))>=20,
        "24Q3":d<"2024-10-01","24Q4":(d>="2024-10-01")&(d<"2025-01-01"),
        "25H1":(d>="2025-01-01")&(d<"2025-07-01"),"25Q3":d>="2025-07-01"}
def read_folds(root,allow_e4=False):
    root=Path(root);identity=load(root/"run-identity.json")["identity"]
    result=[]; checks=[]; group_counts={}; stage=None; capacity=None
    for ad in sorted((root/"folds").iterdir()):
        if not ad.is_dir():continue
        files=sorted(ad.glob("*.json")); assert len(files)==15,(ad,len(files))
        arm=None;channel=None;coverage=[]; member_total=0
        for path in files:
            r=load(path); assert r["identity"]==identity and r["schema"]=="v4-c2a-f3-causal-v1"
            stage=stage or r["stage"]; capacity=capacity or r["member_count"]
            assert capacity in (1,2,25) and r["member_count"]==capacity and r["stage"]==stage
            assert stage==("final_25" if capacity==25 else "screen_1_2")
            arm=arm or r["arm"]; channel=channel or r["channel"];assert r["arm"]==arm and r["channel"]==channel
            assert r["causal"]["last_maturity_date"]<r["causal"]["fold_test_first_day"]==r["first"]<=r["last"]<="2025-09-30"
            assert len(r["fit"]["members"])==capacity and r["fit"]["fit_rows"]==r["causal"]["rows"]
            for m in r["fit"]["members"]:
                assert m["iterations"]==m["updates"] and m["iterations"]>48
                if capacity<25: assert m["seed"]==20260918
            days=sorted({x["date"] for x in r["daily"]});assert days[0]==r["first"] and days[-1]==r["last"]
            coverage+=days; member_total+=capacity; result.extend(r["daily"])
            checks.append({"arm":arm,"channel":channel,"month":path.stem,"first":r["first"],"last":r["last"],"features":r["fit"]["features"],"fit_rows":r["fit"]["fit_rows"],"member_count":capacity,"stage":stage,"new_member_fits":r["fit"]["new_member_fits"],"fit_wall_s":r["fit"]["wall_s"],"causal":r["causal"],"iterations_by_member":[{"id":x["id"],"iterations":x["iterations"],"seed":x["seed"],"tree":x["tree"]} for x in r["fit"]["members"]]})
        assert len(coverage)==308 and len(set(coverage))==308 and member_total==15*capacity
        group_counts[(arm,channel)]=member_total
    p1_expected={(x,"T3" if "T3" in x else "T2") for x in PRIMARY_P1}
    e_expected={(x,c) for x in PRIMARY_E for c in ["11:00","14:27"]}
    assert p1_expected|e_expected <= set(group_counts)
    extra=set(group_counts)-(p1_expected|e_expected)
    assert not extra or (allow_e4 and extra=={("E4_372_PLUS_RET_V4B",c) for c in ["11:00","14:27"]})
    df=pd.DataFrame(result)
    assert not df.duplicated(["arm","channel","top_pct","weight","date"]).any()
    assert df.date.max()=="2025-09-30" and df.date.min()=="2024-07-01"
    return df,checks,group_counts,stage,capacity
def p1b_pass(st, npos):
    return (st["n"] == 288 and st["mean"] > 0
            and st["hac95"][0] is not None and st["hac95"][0] > 0
            and st["hac_t"] is not None and st["hac_t"] > 1.959963984540054
            and st["mbb95"][0] is not None and st["mbb95"][0] > 0
            and npos >= 3)

def agg(df, group_counts):
    summary=[];pairs=[];gates=[]
    by={}
    for key,g in df.groupby(["arm","channel","top_pct","weight"],sort=True):
        g=g.sort_values("date").reset_index(drop=True)
        by[key]=g; masks=period_masks(g.date)
        for p,mask in masks.items():
            s=g.loc[mask]
            st={m:stat(s[m]) for m in METRICS if m in s and s[m].notna().any()}
            if "specific_net_bp" in st: st["specific_net_bp"]["simple_ann_pct"]=st["specific_net_bp"]["mean"]*2.52
            summary.append(dict(arm=key[0],channel=key[1],top_pct=int(key[2]),weight=key[3],period=p,
                     stats=st,counts={k:int(s[k].sum()) for k in COUNT if k in s}))
    for key,g in by.items():
        arm,channel,pct,w=key
        if arm in PRIMARY_P1:
            if channel!="T2" or pct!=5 or w!="EW":continue
            ys=g.specific_net_bp.to_numpy(float)
            masks=period_masks(g.date);st=stat(ys[masks["ex20"]])
            regimes={r:stat(ys[masks[r]])["mean"] for r in REGIMES}
            npos=sum(v is not None and v>0 for v in regimes.values())
            passed=p1b_pass(st,npos)
            gates.append({"family":"P1B_372_NATIVE" if arm.startswith("XDAY_372") else "P1B_344_CONTROL","arm":arm,"channel":channel,"top_pct":int(pct),"pass":bool(passed),"specific_net_ex20":st,"regime_means":regimes,"regimes_positive":npos})
            continue
        if arm=="E0_372":continue
        base=by[("E0_372",channel,pct,w)]
        assert g.date.equals(base.date) and g.ranked.equals(base.ranked) and g.selected.equals(base.selected),"Unpaired support"
        delta=g.net_bp.to_numpy(float)-base.net_bp.to_numpy(float)
        dd=g.D_bp.to_numpy(float)-base.D_bp.to_numpy(float); masks=period_masks(g.date)
        for p,m in masks.items():
            pairs.append({"arm":arm,"channel":channel,"top_pct":int(pct),"weight":w,"period":p,
                "delta_net_bp":stat(delta[m]),"delta_D_bp":stat(dd[m])})
        st=stat(delta[masks["ex20"]]); regimes={r:stat(delta[masks[r]])["mean"] for r in REGIMES}
        npos=sum(v is not None and v>0 for v in regimes.values())
        passed=st["n"]==288 and st["mean"]>=2 and st["hac95"][0] is not None and st["mbb95"][0] is not None and st["hac95"][0]>0 and st["mbb95"][0]>0 and npos>=3
        gates.append({"family":"Retention" if arm.startswith("E1_") else "V4B_T1" if arm.startswith("E2_") else "V4B_ECLOCK" if arm.startswith("E3_") else "E4_joint",
          "arm":arm,"channel":channel,"top_pct":int(pct),"pass":bool(passed),
          "delta_net_ex20":st,"delta_D_ex20":stat(dd[masks["ex20"]]),"regime_means":regimes,"regimes_positive":npos})
    p1=any(x["pass"] for x in gates if x["family"]=="P1B_372_NATIVE")
    e1=any(x["pass"] for x in gates if x["family"]=="Retention")
    e2=any(x["pass"] for x in gates if x["family"]=="V4B_T1")
    e3=any(x["pass"] for x in gates if x["family"]=="V4B_ECLOCK")
    joint="t1" if e1 and e2 else "all4" if e1 and e3 else "none"
    decision={"P1B_372_NATIVE":"P1B_372_NATIVE_PASS" if p1 else "P1B_372_NATIVE_NO_GO",
            "full_378_gate":"NOT_RUN_6_WENJIE_COLUMNS_OMITTED","Retention":"PASS" if e1 else "NO_GO",
            "V4B_T1":"PASS" if e2 else "NO_GO","V4B_ECLOCK":"PASS_E_CLOCK_SENSITIVITY_ONLY" if e3 else "NO_GO",
            "V4B":"PASS" if e2 else "PASS_E_CLOCK_SENSITIVITY_ONLY" if e3 else "NO_GO","joint_mode":joint}
    return summary,pairs,gates,decision
def enforce_stage(stage, mode, gates, decision):
    if stage == "final_25":
        return decision
    assert stage == "screen_1_2"
    assert mode != "gate", "A screening run cannot release the joint arm"
    for g in gates:
        g["diagnostic_pass"] = g["pass"]
        g["pass"] = False
    result = {k: "SCREEN_ONLY_NOT_FORMAL" for k in decision}
    result["joint_mode"] = "none"
    return result

def main():
    root=Path(sys.argv[1]); mode=sys.argv[2]
    df,checks,groups,stage,capacity=read_folds(root,allow_e4=mode=="final")
    summ,pairs,gates,decision=agg(df,groups)
    decision=enforce_stage(stage,mode,gates,decision)
    if mode=="gate":
        out(root/"joint-decision.json",decision);print(json.dumps(decision),flush=True);return
    out(root/"verification-folds.json",{"fold_count":len(checks),"member_fit_count":sum(groups.values()),"new_member_fits":sum(x["new_member_fits"] for x in checks),"stage":stage,"member_count":capacity,"arm_channel_trial_count":len(groups),"folds":checks,"identity":load(root/"run-identity.json")["identity"],"strict_maturity_verified":True})
    out(root/"aggregate-metrics.json",{"schema":"v4-c2a-native-372-dev","full_378_assembled":False,"feature_width_used":372,
        "trial_count":len(groups),"member_fit_count":sum(groups.values()),"new_member_fits":sum(x["new_member_fits"] for x in checks),"stage":stage,"member_count":capacity,"gate_decision":decision,"gates":gates,"summary":summ,"paired":pairs,
        "correlations":load(root/"added-correlations.json"),"source_support":load(root/"pre-fit-audit.json"),"evaluation_date_max":"2025-09-30","mbb_reps":4000,"mbb_block_days":10,"hac_lag":5})
    df.sort_values(["arm","channel","top_pct","weight","date"]).to_csv(root/"daily-arms-dev308.csv",index=False,encoding="utf-8")
    print(json.dumps(decision),flush=True)
if __name__=="__main__":main()
