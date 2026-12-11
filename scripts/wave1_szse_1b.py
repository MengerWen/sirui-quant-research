"""Guarded 601-day 344/G2 target x architecture and independent sell-side OOF comparison."""
from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import os
import json
from pathlib import Path
import subprocess
import time
import sys

import numpy as np
import pandas as pd
import pyarrow as pa

from wave1_szse_1b_core import HORIZONS, START, END, require, target_for_fold, residual_labels, evaluate_day, summarize_daily
from wave1_szse_1b_data import SignedReader, FROZEN, atomic_json, file_sha, prepare, load_prepared, digest

WORK=Path("/tmp/wangly-wave1-szse-1b")
SEEDS={20260918,20260919,20260920,20260921,20260922}
BOOLS=("feature_pre_filter","zero_as_missing","use_missing","enable_bundle","is_enable_sparse",
       "deterministic","force_col_wise","force_row_wise","use_quantized_grad","boost_from_average")
DATASET_KEYS=("max_bin","data_random_seed","device_type","num_threads","bin_construct_sample_cnt",
              "min_data_in_bin","verbosity","feature_pre_filter","zero_as_missing","use_missing",
              "enable_bundle","is_enable_sparse")
MODEL_KEYS=("learning_rate","num_leaves","max_depth","min_data_in_leaf","feature_fraction","bagging_fraction",
            "bagging_freq","lambda_l1","lambda_l2","objective","seed","bagging_seed","feature_fraction_seed","boosting",
            "deterministic","force_col_wise","force_row_wise","use_quantized_grad","boost_from_average")


def params_for(member, threads):
    p=member["effective_parameters"]
    b={k:p[k] for k in DATASET_KEYS+MODEL_KEYS}
    for k in BOOLS:
        require(b[k] in (0,1,True,False),"Non-boolean frozen flag")
        b[k]=bool(b[k])
    require(b["feature_pre_filter"] is False and b["zero_as_missing"] is False,"Frozen missingness contract")
    b["num_threads"]=threads
    b["metric"]="None"
    return b


def members_for(freeze, h):
    require(freeze["status"]=="frozen" and len(freeze["models"])==50,"Bad signed D24 model ensemble")
    members=[v for v in freeze["models"] if v["horizon"]==h]
    groups=defaultdict(set)
    rounds=defaultdict(set)
    for v in members:
        groups[v["tree_id"]].add(v["seed"])
        rounds[v["tree_id"]].add(v["iteration"])
        require(v["actual_trees"]==v["iteration"] and v["iteration"]>48,"D24 capacity mismatch")
    require(len(members)==25 and len(groups)==5 and all(v==SEEDS for v in groups.values()) and
            all(len(r)==1 for r in rounds.values()),"D24 five-config five-seed identity differs")
    return members


def column_set(arch, member_index):
    if arch=="base":
        return tuple(range(344))
    if arch=="joint":
        return tuple(range(378))
    if arch=="g2":
        return tuple(range(344,378))
    require(arch=="balanced","Unknown architecture")
    # Same fixed schedule on every fold and target, independent of outcomes.
    # Cyclic 34-feature base slices from one frozen permutation; every base
    # column represented across 25 members, equal count from each family.
    perm=np.random.default_rng(20261211).permutation(344)
    base=perm[(np.arange(34)+member_index*34)%344]
    return tuple(sorted(base.tolist())+list(range(344,378)))


def rounds_for(m, budget):
    n=int(m["iteration"])
    if budget=="full":
        return n
    if budget=="basehalf":
        return n//2
    if budget=="residualhalf":
        return n-n//2
    raise ValueError("Unknown tree budget")


def parameter_smoke(members):
    import lightgbm as lgb
    start=time.perf_counter()
    # Native parser takes true/false, not a numeric representation of flags.
    for member in members:
        p=params_for(member,1)
        serial=lgb.basic._param_dict_to_str(p)
        require(all(f"{k}={'True' if p[k] else 'False'}".lower() in serial.lower() for k in BOOLS),
                "Python-to-C ABI boolean formatting mismatch")
        data=np.random.default_rng(1).normal(size=(64,4)).astype("float32")
        ds=lgb.Dataset(data,label=np.arange(len(data),dtype="float32"),
                       params={k:p[k] for k in DATASET_KEYS},free_raw_data=True)
        ds.construct()
        booster=lgb.Booster(params=p,train_set=ds)
        require(booster.num_feature()==4,"C ABI parse mismatch")
    return time.perf_counter()-start


def fit_ensemble(X, y, pool, start, end, members, arch, budget):
    """Native LightGBM fits, parallel over compatible dataset groups.

    A dataset is built only from eligible, matured training keys (never
    from the validation block). Identical binning contracts share that
    object. Model arms use identical seeds and total member rounds.
    """
    import lightgbm as lgb
    n,m,width=X.shape
    require(y.shape==(n,m) and pool.shape==(n,m),"Training shape mismatch")
    require(not np.isfinite(y[start:]).any(),"Fold includes future label")
    train_idx=np.flatnonzero(np.isfinite(y).reshape(-1))
    test_idx=np.flatnonzero(pool[start:end].reshape(-1))+start*m
    require(len(train_idx)>0 and len(test_idx)>0 and train_idx.max()<start*m,"Empty or leaking fold")
    xflat=X.reshape(-1,width)
    train=xflat[train_idx,:]
    test=xflat[test_idx,:]
    target=y.reshape(-1)[train_idx].astype("float32")
    groups=defaultdict(list)
    # D24 compatible datasets usually form five groups. Equal per-member
    # projections produce more groups; use eight 2-thread workers there.
    workers,threads=(5,3) if arch!="balanced" else (8,2)
    for k,member in enumerate(members):
        p=params_for(member,threads)
        columns=column_set(arch,k)
        sig=tuple((key,p[key]) for key in DATASET_KEYS)
        groups[columns,sig].append((k,member,p))

    def train_group(item):
        columns,sig=item[0]
        jobs=item[1]
        # Native contiguous numeric arrays, no row loops or Python object bins.
        a=np.ascontiguousarray(train[:,columns])
        b=np.ascontiguousarray(test[:,columns])
        ds=lgb.Dataset(a,label=target,params=dict(sig),free_raw_data=True)
        ds.construct()
        out=[]
        for k,member,p in jobs:
            rnd=rounds_for(member,budget)
            model=lgb.train(p,ds,num_boost_round=rnd,keep_training_booster=True)
            require(model.current_iteration()==rnd,"Model stopped short of frozen rounds")
            pred=model.predict(b,num_iteration=rnd,num_threads=threads)
            require(np.isfinite(pred).all(),"Nonfinite model prediction")
            out.append((k,pred.astype("float32"),rnd))
        return out

    begin=time.perf_counter()
    with ThreadPoolExecutor(max_workers=min(workers,len(groups))) as ex:
        results=[v for group in ex.map(train_group,groups.items()) for v in group]
    results.sort(key=lambda r:r[0])
    require(len(results)==25 and [r[0] for r in results]==list(range(25)),"Ensemble member mismatch")
    pred=np.mean(np.stack([r[1] for r in results]),axis=0,dtype="float64")
    dest=np.full((end-start,m),np.nan)
    dest.reshape(-1)[test_idx-start*m]=pred
    receipt=dict(arch=arch,budget=budget,members=25,rounds=sum(r[2] for r in results),
                 train_rows=len(train_idx),prediction_rows=len(test_idx),dataset_groups=len(groups),workers=min(workers,len(groups)),native_threads=threads,
                 elapsed_seconds=time.perf_counter()-begin)
    return dest,receipt


def month_folds(dates, min_month):
    months=sorted({d[:7] for d in dates if d[:7]>=min_month})
    return [(month,dates.index(next(d for d in dates if d.startswith(month))),
             max(i for i,d in enumerate(dates) if d.startswith(month))+1) for month in months]


def scope_assert():
    require(os.environ.get("HOME")=="/home/wangly","Wrong execution account")
    scope=Path("/sys/fs/cgroup")/Path(Path("/proc/self/cgroup").read_text().splitlines()[0].split(":")[-1]).relative_to("/")
    quota,period=map(int,(scope/"cpu.max").read_text().split())
    require(quota==16*period and int((scope/"memory.max").read_text())==100*1024**3 and
            int((scope/"memory.swap.max").read_text())==0 and "guard-wave1-szse-1b" in str(scope),
            "Task requires exact project guard resource contract")
    return scope


def scope_usage(scope):
    fields=dict(line.split() for line in (scope/"cpu.stat").read_text().splitlines())
    return dict(cpu_seconds=int(fields["usage_usec"])/1e6,
                memory_current=int((scope/"memory.current").read_text()),
                memory_peak=int((scope/"memory.peak").read_text()),
                swap_current=int((scope/"memory.swap.current").read_text()),
                events=dict((k,int(v)) for k,v in (line.split() for line in (scope/"memory.events").read_text().splitlines())))


def save_inner(directory,h,target,month,start,end,pred,receipt,identity):
    name=f"inner-{h}-{target}-{month}"
    p=directory/(name+".npy")
    tmp=directory/(name+".partial.npy")
    np.save(tmp,pred,allow_pickle=False)
    os.replace(tmp,p)
    atomic_json(directory/(name+".json"),dict(identity=identity,sha256=file_sha(p),month=month,start=start,end=end,fit=receipt))
    return pred


def read_inner(directory,h,target,month,start,end,identity):
    name=f"inner-{h}-{target}-{month}"
    p=directory/(name+".npy")
    cert=directory/(name+".json")
    if not cert.is_file():
        return None
    r=json.loads(cert.read_text())
    require(r["identity"]==identity and r["start"]==start and r["end"]==end and
            r["sha256"]==file_sha(p),"Inner OOF checkpoint invalid")
    return np.load(p,allow_pickle=False)


def save_fold(directory,month,rows,receipt,identity):
    # Only date×model×coverage aggregates saved in this export.
    result=directory/(month+".csv")
    tmp=directory/(month+".partial.csv")
    pd.DataFrame(rows).to_csv(tmp,index=False)
    os.replace(tmp,result)
    atomic_json(directory/(month+".json"),dict(identity=identity,sha256=file_sha(result),**receipt))


def existing_fold(directory,month,identity):
    f=directory/(month+".json")
    if not f.exists():
        return None
    r=json.loads(f.read_text())
    require(r["identity"]==identity and r["sha256"]==file_sha(directory/(month+".csv")),"Fold receipt identity mismatch")
    return r


def run(work,mode,scope):
    import lightgbm as lgb
    start_time=time.perf_counter()
    reader=SignedReader()
    freeze=reader.json(FROZEN)
    members={h:members_for(freeze,h) for h in HORIZONS}
    parse_seconds=parameter_smoke(members["morning"]+members["close"])
    print(f"C ABI parameter smoke for 50 members: {parse_seconds:.3f}s",flush=True)
    prep=work/"prepared"/"manifest.json"
    if not prep.is_file():
        prepare(work,reader)
    manifest,X,pool,sigma,slots,costs=load_prepared(work)
    dates=manifest["dates"]
    folds=month_folds(dates,"2024-07")
    require(len(folds)==24 and folds[0][1]==117 and len(dates)-folds[0][1]==484 and
            sum(d<="2025-09-30" for d in dates[117:])==308,"Wrong OOF calendar")
    identity=digest((file_sha(prep)+subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip()+
                     lgb.__version__+file_sha(Path(lgb.basic._LIB._name))).encode())
    cache=work/"folds"
    cache.mkdir(exist_ok=True)
    inner=np.full((2,2,*pool.shape),np.nan)
    provenance=np.full((2,2,len(dates)),-1,dtype=int)
    # Strict expanding inner OOF uses only prior mature labels. Pre-July
    # inner months are initialization for residual training, not scored.
    inner_folds=month_folds(dates,"2024-04")
    nfold=2 if mode=="smoke" else 24
    train_receipts=[]
    for month,first,last in inner_folds[:3+nfold]:
        print(f"Scope before {month}: {scope_usage(scope)}",flush=True)
        require(scope_usage(scope)["memory_current"] < 80*1024**3,"80-GiB admission failed")
        result=existing_fold(cache,month,identity) if month>="2024-07" else None
        outputs=[]
        rec=dict(month=month,first=dates[first],last=dates[last-1],days=last-first,fits=[],maturity={})
        for hi,h in enumerate(HORIZONS):
            buy=slots[h,"buy"]
            sell=slots[h,"sell"]
            old=target_for_fold(buy.gross,buy.maturity,pool,sigma,first,False)
            new=target_for_fold(buy.gross,buy.maturity,pool,sigma,first,True)
            if result is None:
                for s,sl in (("buy",buy),("sell",sell)):
                    mature=pool[:first] & (sl.maturity[:first]>=0) & (sl.maturity[:first]<first)
                    rec["maturity"][f"{h}-{s}"]=dict(mature=int(mature.sum()),
                      isolated=int((pool[:first]&~mature).sum()))
            for ti,(target,y) in enumerate((("old",old),("new",new))):
                p=read_inner(cache,h,target,month,first,last,identity)
                if p is None:
                    p,r=fit_ensemble(X,y,pool,first,last,members[h],"base","basehalf")
                    save_inner(cache,h,target,month,first,last,p,r,identity)
                    print(f"{h} {month} {target} strict inner OOF complete",flush=True)
                inner[hi,ti,first:last]=p
                provenance[hi,ti,first:last]=first
            if month<"2024-07" or result is not None:
                continue

            preds={}
            for label, y, arch in (("Anchor-344",old,"base"),("Arm-00",old,"joint"),
                                  ("Arm-01",old,"balanced"),("Arm-10",new,"joint"),("Arm-11",new,"balanced")):
                pred,r=fit_ensemble(X,y,pool,first,last,members[h],arch,"full")
                preds[label]=pred
                rec["fits"].append(dict(horizon=h,arm=label,**r))
                print(f"{h} {month} {label} {r['elapsed_seconds']:.2f}s",flush=True)
            for ti,(label,y) in enumerate((("Arm-01r",old),("Arm-11r",new))):
                r_y=residual_labels(y,(inner[hi,ti],provenance[hi,ti]),first)
                resid,r=fit_ensemble(X,r_y,pool,first,last,members[h],"g2","residualhalf")
                preds[label]=inner[hi,ti,first:last]+resid
                rec["fits"].append(dict(horizon=h,arm=label,**r))
                print(f"{h} {month} {label} residual {r['elapsed_seconds']:.2f}s",flush=True)
            sy_old=target_for_fold(sell.actual,sell.maturity,pool,sigma,first,False)
            sy_new=target_for_fold(sell.actual,sell.maturity,pool,sigma,first,True)
            sell_preds={"Sell-OldSym":-preds["Arm-00"],"Sell-AnchorSym":-preds["Anchor-344"]}
            for label,y,arch in (("Sell-D1-OldTarget",sy_old,"joint"),("Sell-D1-NewTarget",sy_new,"balanced")):
                pred,r=fit_ensemble(X,y,pool,first,last,members[h],arch,"full")
                sell_preds[label]=pred
                rec["fits"].append(dict(horizon=h,arm=label,**r))
                print(f"{h} {month} {label} {r['elapsed_seconds']:.2f}s",flush=True)
            for side,sl,arms in (("buy",buy,preds),("sell",sell,sell_preds)):
                for label,p in arms.items():
                    rankings={"direct":p}
                    if label in ("Arm-10","Arm-11","Arm-11r"):
                        rankings["expected_net"]=p*sigma[first:last]-costs[h,side][first:last]
                    for rank,score in rankings.items():
                        for t in range(first,last):
                            for row in evaluate_day(score[t-first],sl,t,pool[t]):
                                outputs.append(dict(date=dates[t],horizon=h,side=side,arm=label,ranking=rank,**row))
        if month>="2024-07":
            if result is None:
                rec["scope"]=scope_usage(scope)
                save_fold(cache,month,outputs,rec,identity)
                result=existing_fold(cache,month,identity)
            train_receipts.append(result)
            print(f"Fold {month} signed ({len(train_receipts)}/{nfold})",flush=True)

    target=work/("smoke-export" if mode=="smoke" else "export")
    target.mkdir(exist_ok=True)
    completed=[x[0] for x in folds[:nfold]]
    daily=pd.concat([pd.read_csv(cache/(month+".csv")) for month in completed],ignore_index=True)
    expected=sorted(d for _,a,b in folds[:nfold] for d in dates[a:b])
    require(sorted(daily.date.unique())==expected,"Fold export coverage differs")
    if mode=="full":
        require(len(expected)==484,"Full OOF missing sessions")
    summary=summarize_daily(daily)
    summary.to_csv(target/"carrot.csv",index=False)
    summary.to_json(target/"carrot.json",orient="records",indent=2)
    daily.to_csv(target/"daily-aggregate.csv",index=False)
    receipt=dict(schema="wave1-szse-1b-results-v1",mode=mode,identity=identity,
        folds=completed,days=len(expected),max_date=expected[-1],min_date=expected[0],
        elapsed_seconds=time.perf_counter()-start_time,scope=scope_usage(scope),
        git_sha=subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip(),
        python=sys.executable,lightgbm=lgb.__version__,lightgbm_sha256=file_sha(Path(lgb.basic._LIB._name)),
        parameter_smoke_seconds=parse_seconds,prepared=manifest,
        frozen_members={h:[dict(tree_id=m["tree_id"],seed=m["seed"],iteration=m["iteration"]) for m in members[h]] for h in HORIZONS},
        fold_receipts=train_receipts,notes=[
            "Cohort attribution, not a capital-constrained live trajectory; delayed outcomes assigned to decision date.",
            "Per-stock allocation is 1 / pretrade pool; cash and unselected contribute zero; excess subtracts side gross market on entered capital.",
            "Terminal marked slots are censored for training; evaluation marks use last signed limit, with unresolved and unpriced counts.",
            "Genuine quote windows preferred; minute fallback is execution proxy, not verified side liquidity.",
            "Buy gross midpoint target retains all matured slots, including delayed exits and no-entry cash. R1 differs only by target scaling.",
            "Independent seller trains on actual counterpart-price net slot return; fee and spread are already embedded, so no second subtraction.",
            "RankIC uses matured net slot return, plus midpoint gross RankIC as a separate diagnostic.",
            "New target volatility is 20 prior sessions, min 15; missing uses prior-vol cross-sectional median then floor 50 bp.",
            "Expected-net ordering uses prior-session 20-session mean observed same-day quote spread plus 6.8 bp; min 5, fallback median/fee.",
            "D24 25 members, identical tree rounds and leaf/bagging budgets; balanced arms use 34+34 deterministic columns, residual arm splits each member round budget.",
            "Inner OOF stage fits add research computation but not prediction capacity; inner validation begins April 2024."
        ])
    receipt["exports"]={p.name:file_sha(p) for p in target.iterdir() if p.is_file() and p.name!="metrics.json"}
    atomic_json(target/"metrics.json",receipt)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode",choices=("smoke","full"))
    parser.add_argument("--revision",required=True)
    args=parser.parse_args()
    require(Path.cwd().resolve()==WORK/"repo" and WORK.resolve()==WORK and WORK.owner()=="wangly",
            "Not the task-owned repository")
    require(subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip()==args.revision,"Git revision mismatch")
    require(os.environ.get("PYTHONDONTWRITEBYTECODE")=="1","No-write import environment required")
    pa.set_cpu_count(1)
    pa.set_io_thread_count(4)
    scope=scope_assert()
    run(WORK,args.mode,scope)


if __name__=="__main__":
    main()
