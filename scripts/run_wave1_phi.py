"""Offline 601-day minute opportunity survey. No database or vendor client calls."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import hashlib
import json
import multiprocessing as mp
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from research import wave1_phi as phi
from research.eval_os.evaluate import statistics
from check_factor_candidates_round12 import SignedMinutes
from prepare_szse344_model_inputs import L1_ROOT, L1_MANIFEST_SHA
from algobench.artifact_io import ObjectPublication

REFERENCE = Path("/home/wangly/hdd-store/outputs/sirui/imported/wenjie/factor-candidates-reference/fc-batch1a-rq-20261102-r01")
REFERENCE_SHA = "1abaae96ad2a2d604b84801a0468b77ceade80d0e4df2ce559534137ebdcc0db"
COVERAGE_SHA = "3e5049016e780900f7b8650439a0835e2470126cc5fff96771640848639cf073"
BARS = ("open", "high", "low", "close", "volume", "total_turnover")
REF_FIELDS = ("code", "date", "market", "volume", "total_turnover", "close", "prev_close",
              "limit_up", "limit_down", "is_st", "ex_cum_factor")
POINTS = {slot:i for i,slot in enumerate(phi.ENDPOINTS)}
ROOT=HOT=FULL=PRIOR=INDEX=REF=None

def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()

def commit(path, data):
    tmp = path.with_suffix(".pending")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, allow_nan=False, separators=(",",":"))
    tmp.replace(path)

def safe_values(x):
    if isinstance(x, dict): return {k:safe_values(v) for k,v in x.items()}
    if isinstance(x, (list,tuple)): return [safe_values(v) for v in x]
    if isinstance(x, np.generic): x=x.item()
    return None if isinstance(x,float) and not np.isfinite(x) else x

def manifest(root, expected):
    pub = ObjectPublication.for_path(root)
    m, sha = pub.read_json(root/"manifest.json", with_sha256=True)
    if sha != expected or not m["complete"]: raise ValueError("input manifest identity mismatch")
    return pub,m

def verified_frame(pub,path,sha,cols):
    with TemporaryDirectory(dir=HOT) as d:
        local=Path(d)/"part.parquet"
        pub.stage_verified(path,local,expected_sha256=sha,maximum_bytes=64*1024**2)
        return pq.read_table(local,columns=list(cols),use_threads=False).to_pandas()

def lookup(source_codes, target_codes, values, default=np.nan):
    pos=np.searchsorted(source_codes,target_codes)
    safe=np.minimum(pos,len(source_codes)-1)
    if not len(source_codes):
        return np.full((len(target_codes),*values.shape[1:]),default)
    out=np.full((len(target_codes),*values.shape[1:]),default,dtype=values.dtype if np.isfinite(default) else float)
    valid=(pos<len(source_codes)) & (source_codes[safe]==target_codes)
    out[valid]=values[safe[valid]]
    return out

def load_reference(days):
    pub, m = manifest(L1_ROOT,L1_MANIFEST_SHA)
    # Signed pre-study months are used solely to initialize lagged state and
    # sparse cumulative adjustment factors; no pre-study observations evaluated.
    pieces=[]
    for row in m["files"]:
        month=row["month"]
        if not "2023-07"<=month<=phi.END[:7]: continue
        path=L1_ROOT/(month+".parquet")
        if Path(row["path"])!=path: raise ValueError("unexpected batch1a path")
        f=verified_frame(pub,path,row["sha256"],REF_FIELDS)
        if not f.date.str.startswith(month).all() or f.date.max()>phi.END:
            raise ValueError("batch1a data date mismatch")
        pieces.append(f)
    raw=pd.concat(pieces,ignore_index=True)
    raw["rq_code"]=raw.code.astype(str).str.zfill(6)+raw.market.map({"sse":".XSHG","szse":".XSHE"})
    if raw.rq_code.isna().any() or raw.duplicated(["rq_code","date"]).any(): raise ValueError("nonunique batch1a stock-day")
    dates=sorted(raw.date.unique())
    if [d for d in dates if phi.START<=d<=phi.END]!=days: raise ValueError("batch1a research calendar differs")
    codes=np.array(sorted(raw.rq_code.unique()))
    def matrix(col): return raw.pivot(index="date",columns="rq_code",values=col).reindex(index=dates,columns=codes).to_numpy(float)
    vol=matrix("volume"); turn=matrix("total_turnover"); close=matrix("close"); previous=matrix("prev_close")
    returns=phi.ratio(close,previous)-1
    returns=np.where(vol>0,returns,np.nan)
    adv=pd.DataFrame(np.where(vol>0,turn,np.nan)).shift().rolling(20,min_periods=15).mean().to_numpy()
    lagvol=pd.DataFrame(returns).shift().rolling(20,min_periods=15).std().to_numpy()
    events=matrix("ex_cum_factor")
    if np.any(np.isfinite(events)&(events<=0)): raise ValueError("nonpositive cumulative adjustment factor")
    known=pd.DataFrame(events).ffill().to_numpy()
    adjustment=np.full_like(events,np.nan)
    adjustment[1:]=phi.adjustment_ratio(known[:-1],events[1:])
    up,down,st=matrix("limit_up"),matrix("limit_down"),matrix("is_st")
    # The reference manifest also includes an index spanning later months. Do
    # not open it, nor any industry snapshot later than the previous session.
    refpub,refm=manifest(REFERENCE,REFERENCE_SHA)
    snapshots={}
    for row in refm["files"]:
        if row["kind"]!="industry" or row["snapshot_date"]>=phi.END: continue
        f=verified_frame(refpub,REFERENCE/row["path"],row["sha256"],["code","industry"])
        if f.code.duplicated().any(): raise ValueError("ambiguous industry reference")
        snapshots[row["snapshot_date"]]=set(f.loc[f.industry.notna(),"code"].astype(str).str.zfill(6))
    data={}
    for day in days:
        j=dates.index(day)
        snapshot=max((s for s in snapshots if s<=dates[j-1]),default=None) if j else None
        industry=np.array([c[:6] in snapshots.get(snapshot,set()) for c in codes],bool)
        # Next session factor is a label-only dependency, never a feature.
        adj=adjustment[j+1] if j+1<len(dates) else np.full(len(codes),np.nan)
        data[day]=(codes, np.column_stack((vol[j],up[j],down[j],previous[j],adv[j],lagvol[j],st[j],adj,industry)))
    return data

def path_day(day,sourcepath):
    phi.require_day(day)
    if day not in sourcepath.split("/") and Path(sourcepath).stem!=day:
        # full-source objects include /YYYY-MM-DD/ or an exact date filename
        raise ValueError("minute shard path is not bound to requested date")

def load_day(day):
    started=time.perf_counter(); cpu=time.process_time()
    record=INDEX[day]
    if FULL.record(record["path"])["sha256"]!=record["sha256"]:
        raise ValueError("coverage index identity mismatch")
    cov=FULL.frame(record["path"]).sort_values("rq_code").reset_index(drop=True)
    if not cov.date.eq(day).all() or cov.rq_code.duplicated().any() or not cov.status.isin(["returned","prior","missing"]).all():
        raise ValueError("coverage day keys differ")
    codes=cov.rq_code.to_numpy(dtype=str)
    global_codes, table=REF[day]
    ref=lookup(global_codes,codes,table)
    volume,up,down,prev,adv,lagvol,st,adj,industry=ref.T
    bars=np.full((6,len(codes),240),np.nan)
    counts=np.zeros(len(codes),np.int32)
    for (run,path), sub in cov.loc[cov.status.ne("missing")].groupby(["run_id","path"],sort=False):
        src=PRIOR if run==PRIOR.root.name else FULL
        if run!=src.root.name: raise ValueError("unexpected signed minute source")
        path_day(day,path)
        f=src.frame(path,columns=["rq_code","date","timestamp",*BARS],codes=sub.rq_code.tolist())
        if not f.date.eq(day).all() or f.duplicated(["rq_code","timestamp"]).any():
            raise ValueError("invalid stock-minute keys")
        pos=np.searchsorted(codes,f.rq_code.to_numpy(dtype=str))
        if (pos>=len(codes)).any() or not np.array_equal(codes[pos],f.rq_code.to_numpy(dtype=str)):
            raise ValueError("minute shard escaped signed universe")
        slot=phi.trading_slots(f.timestamp.to_numpy(),day)
        bars[:,pos,slot]=f[list(BARS)].to_numpy(float).T
        np.add.at(counts,pos,1)
    # The independently signed prior root has null counts in union coverage.
    # Its actual sequence must still be complete or explicitly zero-bar.
    expected = cov.status.ne("prior").to_numpy()
    if not np.array_equal(counts[expected],cov.rows[expected].to_numpy(int)):
        raise ValueError("coverage counts differ from decoded stock-minutes")
    if not np.isin(counts,[0,240]).all(): raise ValueError("incomplete minute sequence")
    price, lock, touch, limit=phi.endpoints(bars,up,down)
    feat,short,tail=phi.features(bars,prev)
    actual_halt=np.isfinite(volume)&(volume<=0)
    halt_known=np.isfinite(volume)
    missing=counts==0
    # K2 and L1 distinguish missing bars from a real zero return.
    groups=phi.groups(codes,adv)
    limit5=np.isfinite(prev)&(prev>0)&(np.rint(up*100)==np.floor(prev*105+0.5))&(np.rint(down*100)==np.floor(prev*95+0.5))
    diagnostics=dict(pool=len(codes),missing_bars=int(missing.sum()),missing_halt=int((missing&actual_halt).sum()),
                     missing_not_confirmed_halt=int((missing&~actual_halt).sum()),halt=int(actual_halt.sum()),
                     unknown_halt=int((~halt_known).sum()),adv_unknown=int((~np.isfinite(adv)).sum()),
                     lag_volatility_unknown=int((~np.isfinite(lagvol)).sum()),industry_unknown=int((industry!=1).sum()),
                     st_unknown=int((~np.isfinite(st)).sum()),st_limit5_candidate=int((limit5&(st==0)).sum()),
                     name_conflict_status="no signed full-market day name cache",
                     invalid_adjustment_predecessor=int((~np.isfinite(adj)).sum()) if day!=phi.END else 0,
                     censored_crossday_pool=len(codes) if day==phi.END else 0)
    ix=list(phi.ENDPOINTS)
    path=HOT/(day+".npz")
    with path.with_suffix(".pending").open("wb") as f:
        np.savez(f,codes=codes,price=price[:,ix],lock=lock[:,ix],touch=touch[:,ix],limit=limit[:,ix],
                 amount=bars[5,:,ix].T,feat=feat,short=short,tail=tail,groups=groups,
                 halt=actual_halt,halt_known=halt_known,adjust=adj)
    path.with_suffix(".pending").replace(path)
    info=dict(day=day,bytes=path.stat().st_size,sha256=digest(path),diagnostics=diagnostics,
              seconds=time.perf_counter()-started,cpu=time.process_time()-cpu)
    commit(HOT/(day+".stage.json"),info)
    return info

def load_npz(day):
    with np.load(HOT/(day+".npz"),allow_pickle=False) as f:
        return dict(f)

def evaluate_day(task):
    day,prevday,nextday,baseline=task
    started=time.perf_counter(); cpu=time.process_time()
    d=load_npz(day); codes=d["codes"]
    p=load_npz(prevday) if prevday else None
    n=load_npz(nextday) if nextday else None
    prior_tail=lookup(p["codes"],codes,p["tail"]) if p is not None else np.full(len(codes),np.nan)
    if n is not None:
        nxt={k:lookup(n["codes"],codes,n[k],default=np.nan if k=="price" else False)
             for k in ("price","lock","touch","limit","halt","halt_known")}
    output=np.full((len(phi.T),len(phi.H),len(phi.GROUPS),len(phi.COLS)),np.nan)
    for i,t in enumerate(phi.T):
        f=d["feat"][:,i,:]
        sig=np.column_stack((f[:,0],f[:,1],np.log1p(phi.ratio(d["short"][:,i],baseline[:,i])),f[:,2],prior_tail))
        for j,h in enumerate(phi.H):
            _,ei,offset,xi=phi.alignment(t,h)
            if offset is None or (offset==1 and n is None): continue
            e,x=POINTS[ei],POINTS[xi]
            target=nxt if offset else d
            entry=tuple(d[k][:,e] for k in ("price","lock","touch","limit"))
            exit=tuple(target[k][:,x] for k in ("price","lock","touch","limit"))
            output[i,j]=phi.evaluate_cell(d["groups"],entry,exit,d["adjust"] if offset else np.ones(len(codes)),
                                         (d["halt"],d["halt_known"],target["halt"],target["halt_known"]),
                                         sig,d["amount"][:,e])
    path=HOT/(day+".daily.npy")
    with path.with_suffix(".pending").open("wb") as f: np.save(f,output,allow_pickle=False)
    path.with_suffix(".pending").replace(path)
    info=dict(day=day,sha256=digest(path),seconds=time.perf_counter()-started,cpu=time.process_time()-cpu)
    commit(HOT/(day+".daily.json"),info)
    return info

def baselines(all_days, selected):
    from collections import deque
    history=deque(maxlen=20)
    for j,day in enumerate(all_days):
        if not (HOT/(day+".npz")).exists():
            # Smoke includes only exact dependency dates. A gap resets history.
            history.clear()
            continue
        d=load_npz(day)
        if day in selected:
            v=np.array([lookup(c,d["codes"],s) for c,s in history])
            if len(v):
                count=np.isfinite(v).sum(axis=0)
                baseline=np.divide(np.nansum(v,axis=0),count,out=np.full_like(d["short"],np.nan),where=count>=15)
            else: baseline=np.full_like(d["short"],np.nan)
            yield day,all_days[j-1] if j else None,all_days[j+1] if j+1<len(all_days) else None,baseline
        history.append((d["codes"],d["short"]))

def aggregate(selected):
    cube=np.array([np.load(HOT/(d+".daily.npy"),allow_pickle=False) for d in selected])
    periods={"all":np.ones(len(selected),bool),"2024":np.array([d[:4]=="2024" for d in selected]),
             "2025":np.array([d[:4]=="2025" for d in selected]),"2026H1":np.array([d[:4]=="2026" for d in selected])}
    rows=[]
    for period, mask in periods.items():
        if not mask.any(): continue
        a=cube[mask]
        for i,t in enumerate(phi.T):
            for j,h in enumerate(phi.H):
                for k,g in enumerate(phi.GROUPS):
                    x=a[:,i,j,k,:]
                    valid=np.isfinite(x[:,0])
                    if not valid.any(): continue
                    totals=np.nansum(x[:,:13],axis=0)
                    row=dict(period=period,t=t,h=h,group=g,days=int(valid.sum()))
                    row.update({name:int(totals[l]) for l,name in enumerate(phi.METRICS[:13])})
                    for l,name in enumerate(phi.METRICS[13:],13):
                        row[name]=float(np.nanmean(x[:,l])) if np.isfinite(x[:,l]).any() else np.nan
                    row["coverage_pooled"]=row["valid"]/row["pool"]
                    row["signals"]={}
                    for s,name in enumerate(phi.SIGNALS):
                        ic,spread,n=x[:,len(phi.METRICS)+s*3:len(phi.METRICS)+s*3+3].T
                        ic_stat=statistics(ic,hac_lag=5,overlap_horizon=2 if h.startswith("N") else 1)
                        row["signals"][name]=dict(ic=ic_stat["mean"],icir=ic_stat["ir"],nw_t=ic_stat["hac_t"],
                            days=ic_stat["n"],spread_bp=float(np.nanmean(spread)) if np.isfinite(spread).any() else np.nan,
                            observations=int(np.nansum(n)))
                    rows.append(row)
    key={(r["period"],r["t"],r["h"],r["group"]):r for r in rows}
    candidates=[]
    for r in rows:
        if r["period"]!="all": continue
        for name,signal in r["signals"].items():
            segments=[key.get((p,r["t"],r["h"],r["group"])) for p in ("2024","2025","2026H1")]
            if not all(segments): continue
            ss=[q["signals"][name] for q in segments]
            v=np.array([s["ic"] for s in ss]); spreads=np.array([s["spread_bp"] for s in ss])
            same=bool(np.isfinite(v).all() and (np.all(v>0) or np.all(v<0)))
            stable=same and np.isfinite(spreads).all() and np.all(spreads*np.sign(v[0])>0)
            signal.update(same_sign_ic=same,same_sign_ic_and_spread=bool(stable))
            if stable and r["group"]=="all" and all(s["days"]>=30 for s in ss):
                score=min(abs(spreads)*np.array([q["coverage_pooled"] for q in segments]))
                candidates.append(dict(t=r["t"],h=r["h"],signal=name,score_bp=float(score),direction=int(np.sign(v[0])),
                                       ic=signal["ic"],spread_bp=signal["spread_bp"],coverage=r["coverage_pooled"],
                                       median_abs_bp=r["median_abs_bp"],segment_ic=v.tolist(),segment_spread_bp=spreads.tolist()))
    picks=[]; seen=set()
    for r in sorted(candidates,key=lambda x:(-x["score_bp"],x["t"],x["h"],x["signal"])):
        if r["t"] not in seen:
            picks.append(r);seen.add(r["t"])
        if len(picks)==6:break
    return rows,picks

def run(args):
    global ROOT,HOT,FULL,PRIOR,INDEX,REF
    started=time.perf_counter(); ROOT=args.root.resolve()
    if ROOT.parent!=Path("/tmp/wangly-wave1-phi-1a1") or os.environ.get("USER")!="wangly":
        raise ValueError("run root outside assigned account/task area")
    HOT=ROOT/"stage";HOT.mkdir(parents=True,exist_ok=True)
    pa.set_cpu_count(1);pa.set_io_thread_count(1)
    FULL=SignedMinutes("full",HOT); PRIOR=SignedMinutes("prior",HOT)
    if FULL.record("coverage_index.json")["sha256"]!=COVERAGE_SHA:raise ValueError("signed coverage identity changed")
    INDEX={Path(r["path"]).stem:r for r in FULL.json("coverage_index.json")["files"] if phi.START<=Path(r["path"]).stem<=phi.END}
    days=sorted(INDEX)
    if len(days)!=601 or days[0]!=phi.START or days[-1]!=phi.END: raise ValueError("frozen calendar coverage differs")
    selected=sorted(args.days or days)
    if len(set(selected))!=len(selected) or any(phi.require_day(d) not in INDEX for d in selected):raise ValueError("invalid requested dates")
    needed=set(selected)
    for day in selected:
        j=days.index(day)
        needed.update(days[max(0,j-20):j+2] if not args.smoke else days[max(0,j-1):j+2])
    REF=load_reference(days)
    identity=dict(revision=subprocess.check_output(["git","rev-parse","HEAD"],cwd=REPO,text=True).strip(),
                  full=FULL.identity,prior=PRIOR.identity,coverage_sha256=COVERAGE_SHA,
                  l1_manifest_sha256=L1_MANIFEST_SHA,reference_manifest_sha256=REFERENCE_SHA,
                  selected=selected,needed=sorted(needed),workers=args.workers,smoke=args.smoke)
    identity_path=ROOT/"identity.json"
    if identity_path.exists() and json.loads(identity_path.read_text())!=identity: raise ValueError("resume identity differs")
    commit(identity_path,identity)
    staged={}
    for day in sorted(needed):
        receipt=HOT/(day+".stage.json");artifact=HOT/(day+".npz")
        if receipt.exists():
            info=json.loads(receipt.read_text())
            if info["sha256"]!=digest(artifact): raise ValueError("stage artifact changed")
            staged[day]=info
    ctx=mp.get_context("fork")
    stage_start=time.perf_counter()
    with ProcessPoolExecutor(max_workers=args.workers,mp_context=ctx) as pool:
        for info in pool.map(load_day,[d for d in sorted(needed) if d not in staged],chunksize=1):
            staged[info["day"]]=info
            if len(staged)%20==0 or len(staged)==len(needed): print(f"stage {len(staged)}/{len(needed)}",flush=True)
    stage_wall=time.perf_counter()-stage_start
    if len(staged)!=len(needed): raise ValueError("incomplete staged calendar")
    done={}
    for d in selected:
        path=HOT/(d+".daily.json")
        if path.exists():
            info=json.loads(path.read_text())
            if info["sha256"]!=digest(HOT/(d+".daily.npy")): raise ValueError("daily receipt mismatch")
            done[d]=info
    # Bounded in-flight work: at most twice the worker count worth of baseline arrays.
    from collections import deque
    eval_start=time.perf_counter()
    with ProcessPoolExecutor(max_workers=args.workers,mp_context=ctx) as pool:
        pending=deque()
        for task in baselines(days,set(selected)):
            if task[0] not in done:pending.append(pool.submit(evaluate_day,task))
            if len(pending)>=args.workers*2:
                info=pending.popleft().result();done[info["day"]]=info
                if len(done)%20==0: print(f"reduce {len(done)}/{len(selected)}",flush=True)
        while pending:
            info=pending.popleft().result();done[info["day"]]=info
    eval_wall=time.perf_counter()-eval_start
    if set(done)!=set(selected): raise ValueError("incomplete reduction calendar")
    result,picks=aggregate(selected)
    diagnostics={}
    for d in selected:
        for k,v in staged[d]["diagnostics"].items():
            if isinstance(v,int):diagnostics[k]=diagnostics.get(k,0)+v
    output=dict(identity=identity,alignment=[dict(t=t,h=h,feature_last=phi.CLOCK[a] if a>=0 else None,entry=phi.CLOCK[b],
                              exit_day_offset=c,exit=phi.CLOCK[e] if e is not None else None)
                        for t in phi.T for h in phi.H for a,b,c,e in [phi.alignment(t,h)]],
                diagnostics=diagnostics,days=len(selected),staged_days=len(staged),
                candidates=picks,rows=result,wall_seconds=time.perf_counter()-started,stage_wall_seconds=stage_wall,
                reduction_wall_seconds=eval_wall,stage_cpu_seconds=sum(r["cpu"] for r in staged.values()),
                reduction_cpu_seconds=sum(r["cpu"] for r in done.values()),stage_bytes=sum(r["bytes"] for r in staged.values()),
                sql_queries=0,post_cutoff_data_rows=0,price_proxy="executed minute close (not bid/ask)",
                name_conflicts_observed=None,name_check="full-market name cache not signed; 5pct candidates separately counted")
    commit(ROOT/"aggregate.json",safe_values(output))
    print(json.dumps(dict(days=len(selected),wall_seconds=output["wall_seconds"],stage_wall=stage_wall,reduce_wall=eval_wall,
                          diagnostics=diagnostics,output_bytes=(ROOT/"aggregate.json").stat().st_size)),flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--root",type=Path,required=True)
    p.add_argument("--days",nargs="+");p.add_argument("--smoke",action="store_true")
    p.add_argument("--workers",type=int,default=12);args=p.parse_args()
    if not 1<=args.workers<=16: p.error("worker count must fit guard")
    if args.smoke and (not args.days or len(args.days)!=3):p.error("smoke requires three dates")
    run(args)
if __name__=="__main__":main()
