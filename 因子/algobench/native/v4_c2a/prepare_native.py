#!/usr/bin/env python3
"""Task-local native S3 inputs; never fetch a post-Dev data object."""
import datetime, hashlib, json, os, re, sys, time, warnings
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from collections import defaultdict
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pyarrow.compute as pc
import pyarrow.fs as afs
ROOT=Path(os.environ["SIRUI_V4_C2A_WORK_ROOT"])
assert ROOT.is_absolute() and ROOT!=Path("/tmp/v4-c2a"), "r2 work root is reserved"
END="2025-09-30"
START="2024-01-02"
assert ROOT.resolve()==ROOT and os.environ.get("SIRUI_OUTPUT_ROOT")==str(ROOT/"guard-output")
assert os.environ.get("USER")=="wangly"
pa.set_cpu_count(1)
pa.set_io_thread_count(4)
warnings.filterwarnings("ignore",category=RuntimeWarning)
def load(path): return json.loads(Path(path).read_text(encoding="utf-8"))
def save(path,x):
    p=Path(path); t=p.with_suffix(p.suffix+".partial")
    t.write_text(json.dumps(x,ensure_ascii=False,indent=2,allow_nan=False)+"\n",encoding="utf-8"); t.replace(p)
def sha(raw): return hashlib.sha256(raw).hexdigest()
def fileid(p):
    p=Path(p); h=hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda:f.read(1<<20),b""):h.update(b)
    return dict(path=str(p),sha256=h.hexdigest(),bytes=p.stat().st_size)
def say(*args):print(*args,flush=True)
def write(p,df):
    assert df.date.notna().all() and df.date.max()<=END
    assert not df.duplicated(["date","code"]).any()
    p=Path(p); p.parent.mkdir(parents=True,exist_ok=True); tmp=p.with_suffix(".partial")
    pq.write_table(pa.Table.from_pandas(df,preserve_index=False),tmp,compression="zstd")
    tmp.replace(p); return fileid(p)
cfg=load(Path.home()/".mc/config.json")["aliases"]["sirui-wangly"]
assert cfg["url"]=="http://127.0.0.1:9000"
s3=afs.S3FileSystem(access_key=cfg["accessKey"],secret_key=cfg["secretKey"],scheme="http",endpoint_override="127.0.0.1:9000",region="us-east-1")
del cfg
def key(path):
    k=path.removeprefix("/home/wangly/hdd-store/")
    assert k.startswith("outputs/sirui/") and "wenjie/hdd-store" not in k
    return "wangly/"+k
def raw_read(path,digest,n=None):
    with s3.open_input_file(key(path)) as f:raw=f.read()
    assert sha(raw)==digest and (n is None or len(raw)==n), "signature mismatch: "+path
    return raw
def control(path,digest):return json.loads(raw_read(path,digest))
def pdata(r,columns,fil=None):
    p=r.get("persistent_path",r["path"])
    b=raw_read(p,r["sha256"],r.get("bytes"))
    tb=pq.read_table(pa.BufferReader(b),columns=columns,filters=fil,use_threads=False)
    assert tb["date"].null_count==0 and str(pc.max(tb["date"]).as_py())[:10]<=END
    return tb.to_pandas()
def codes(x):
    y=x.astype(str).str.split(".").str[0].str.zfill(6)
    assert y.str.fullmatch(r"\d{6}").all(); return y
contract=load(ROOT/"in/native-contract.json")
MINROOT="outputs/sirui/imported/wenjie/rqdata-1m/rq1m-full-20261031-r01/"
MINHASH="213a273157b8a35dbc218afc474958fb69e532d6d80a2c1536a8faf8509902ed"
L1ROOT="outputs/sirui/factor-candidates/batch1a/fc-batch1a-20261102-r01/inputs/"
L1HASH="ce23363e5c81c91199224cc16feebacb5229064925168197ccb27dacbe654e4a"
T1=["close_vs_vwap","signed_jump","return_excess_kurtosis","amihud_median","amount_hhi"]
MINFEATURES=T1+["early4_return"]
RET=["xday_retention_buy_1129","xday_retention_buy_close","xday_retention_buy_next_open","xday_retention_sell_1129","xday_retention_sell_close","xday_retention_sell_next_open"]
G2=[x["id"] for x in contract["columns"]]
assert len(G2)==28 and len(set(G2))==28 and len(contract["original_columns"])==344
def safe_ratio(a,b):
    a,b=np.broadcast_arrays(a,b)
    return np.divide(a,b,out=np.full(a.shape,np.nan),where=np.isfinite(a)&np.isfinite(b)&(b>0))
def minute_manifest():
    m=control(MINROOT+"manifest.json",MINHASH)
    assert m["adjust_type"]=="none"
    r=defaultdict(list)
    for x in m["files"]:
        p=x["path"]
        if not p.startswith("stocks/XSHE/"):continue
        d=p[-18:-8]
        if not START<=d<=END:continue
        assert re.fullmatch(r"stocks/XSHE/\d{3}/\d{4}-\d{2}-\d{2}\.parquet",p)
        r[d].append({**x,"path":MINROOT+p})
    assert len(r)==425 and all(len(v)==12 for v in r.values())
    return dict(sorted(r.items()))
def shard(r,d):
    assert r["path"][-18:-8]==d and START<=d<=END
    # Explicit I/O boundary even though the object is physically day partitioned.
    x=pdata(r,["rq_code","date","timestamp","open","close","volume","total_turnover"],[("date","==",d)])
    assert len(x)==r["rows"] and x.date.eq(d).all(), "physical minute partition mismatch"
    c=x.rq_code.astype(str); assert c.str.endswith(".XSHE").all()
    ids,inv=np.unique(c.str[:6].to_numpy(),return_inverse=True)
    ts=x.timestamp.to_numpy(dtype="datetime64[m]").astype("int64")%1440
    ix=np.where(ts<=690,ts-571,ts-781+120)
    assert ((ts>=571)&(ts<=690)|(ts>=781)&(ts<=900)).all()
    assert np.unique(inv*240+ix).size==len(x)
    present=np.zeros((len(ids),240),dtype=bool); present[inv,ix]=True
    a=[]
    for k in ["open","close","volume","total_turnover"]:
        v=np.full(present.shape,np.nan); v[inv,ix]=x[k].to_numpy(float); a.append(v)
    O,C,V,A=a; O[O<=0]=np.nan; C[C<=0]=np.nan; V[V<0]=np.nan; A[A<0]=np.nan
    full=present.all(1); early=present[:,:4].all(1)
    base=np.column_stack([O[:,0],C[:,:-1]])
    simple=safe_ratio(C,base)-1
    rr=np.log(safe_ratio(C,base)); valid=np.isfinite(rr).all(1)
    rv=(rr*rr).sum(1)
    jumps=safe_ratio(np.where(rr>0,rr*rr,0).sum(1)-np.where(rr<0,rr*rr,0).sum(1),rv)
    cen=rr-np.nanmean(rr,axis=1)[:,None]; m2=np.nanmean(cen*cen,axis=1)
    kurt=safe_ratio(np.nanmean(cen**4,axis=1),m2*m2)-3
    amihud=np.nanmedian(safe_ratio(np.abs(simple),A),axis=1)
    amount=A.sum(1); volume=V.sum(1)
    def f(z,mask):return np.where(mask&np.isfinite(z),z,np.nan)
    return pd.DataFrame({"date":d,"code":ids,"close_vs_vwap":f(safe_ratio(C[:,-1],safe_ratio(amount,volume))-1,full),
        "signed_jump":f(jumps,full&valid),"return_excess_kurtosis":f(kurt,full&valid),
        "amihud_median":f(amihud,full&valid),"amount_hhi":f(safe_ratio((A*A).sum(1),amount*amount),full),
        "early4_return":f(safe_ratio(C[:,3],O[:,0])-1,early),
        "close1500":f(C[:,-1],present[:,-1]),"volume1500":f(V[:,-1],present[:,-1])})
def get_day(d,records):
    return pd.concat([shard(r,d) for r in records],ignore_index=True).sort_values("code").reset_index(drop=True)
def make_minutes():
    records=minute_manifest(); dates=list(records)
    # Bounded real-source parallelism smoke. Same sample and output digest.
    samples=[dates[0],dates[len(dates)//2]]
    flat=[(d,r) for d in samples for r in records[d]]
    timings=[]; ref=None
    for n in (4,8,16):
        t=time.monotonic()
        with ThreadPoolExecutor(n) as ex:
            frames=list(ex.map(lambda a:shard(a[1],a[0]),flat))
        z=pd.concat(frames,ignore_index=True).sort_values(["date","code"]).reset_index(drop=True)
        h=sha(pd.util.hash_pandas_object(z,index=False).values.tobytes())
        assert ref is None or ref==h; ref=h
        timings.append(dict(workers=n,seconds=time.monotonic()-t,hash=h,objects=len(flat)))
    say("minute prep parity",timings)
    # Parallel date reads; 16 cores max, and arrays bounded per stock bucket.
    t=time.monotonic(); receipts=[]
    def run(d):
        df=get_day(d,records[d]); result=write(ROOT/"minute"/(d+".parquet"),df); result.update(date=d,rows=len(df),objects=12)
        return result
    n=min(timings,key=lambda x:x["seconds"])["workers"]
    with ThreadPoolExecutor(n) as ex:
        for i,r in enumerate(ex.map(run,dates),1):
            receipts.append(r)
            if i%50==0 or i==425:say("minutes signed",i)
    save(ROOT/"minute-receipt.json",dict(dates=dates,records=receipts,source_objects_verified=5100,source_manifest_sha256=MINHASH,wall_seconds=time.monotonic()-t,parallelism_smoke=timings,workers=n))
def make_g2():
    rec=[]
    for yr in ("2024","2025"):
        merged=None
        for r in contract["objects"]:
            if not r["path"].endswith("szse-"+yr+".parquet"):continue
            assert r["path"].startswith("/home/wangly/")
            b=raw_read(r["path"],r["sha256"],r["bytes"])
            sc=pq.ParquetFile(pa.BufferReader(b)).schema_arrow
            fields=[a["field"] if a["field"] in sc.names else a["id"] for a in r["columns"]]
            assert all(x in sc.names for x in fields)
            typ=sc.field("date").type
            cut=END if pa.types.is_string(typ) or pa.types.is_large_string(typ) else datetime.date(2025,9,30)
            tb=pq.read_table(pa.BufferReader(b),columns=["date","code"]+fields,filters=[("date","<=",cut)],use_threads=False)
            assert tb["date"].null_count==0 and str(pc.max(tb["date"]).as_py())[:10]<=END
            df=tb.to_pandas(); df["date"]=df.date.astype(str).str[:10]; df["code"]=codes(df.code)
            assert df.date.str.startswith(yr).all() and len(df)==(688083 if yr=="2024" else 524069)
            assert not df.duplicated(["date","code"]).any()
            df=df.rename(columns=dict(zip(fields,[a["id"] for a in r["columns"]])))
            if merged is None:merged=df
            else:
                before=len(merged); merged=merged.merge(df,on=["date","code"],how="outer",validate="one_to_one",indicator=True)
                assert len(merged)==before and merged["_merge"].eq("both").all(); merged=merged.drop(columns="_merge")
            rec.append(dict(path=r["path"],sha256=r["sha256"],bytes=r["bytes"],dev_rows=len(df),dev_max=df.date.max(),filter_at_io=True))
        assert set(merged.columns)==set(G2+["date","code"])
        write(ROOT/"g2"/("szse-"+yr+".parquet"),merged[["date","code"]+G2])
    save(ROOT/"g2-receipt.json",rec)
def make_refs():
    mi=control(L1ROOT+"manifest.json",L1HASH); frames=[]; recs=[]
    for r in mi["files"]:
        month=r["month"]
        if month>END[:7]:continue
        df=pdata(r,["date","code","market","open","close","prev_close","limit_up","limit_down","volume","total_turnover","circulation_a","ex_cum_factor"])
        assert df.date.astype(str).str.startswith(month).all()
        df=df.loc[df.market.eq("szse")].drop(columns="market").copy(); df.date=df.date.astype(str); df.code=codes(df.code)
        frames.append(df); recs.append(dict(path=r["path"],sha256=r["sha256"],bytes=r["bytes"]))
    p=pd.concat(frames,ignore_index=True).sort_values(["code","date"]).reset_index(drop=True)
    assert not p.duplicated(["date","code"]).any()
    cal=sorted(p.date.unique()); dates=[d for d in cal if START<=d<=END]
    assert dates==list(minute_manifest()) and len(cal)>len(dates)
    g=p.code; raw=p.close.where(p.close.gt(0))
    prior=raw.groupby(g).ffill().groupby(g).shift()
    actions=p.ex_cum_factor.gt(0)
    event_ratio=p.ex_cum_factor/p.ex_cum_factor.where(actions).groupby(g).ffill().groupby(g).shift()
    event_ratio=event_ratio.where(event_ratio.gt(0)).combine_first(prior/p.prev_close.where(p.prev_close.gt(0)))
    unresolved=actions&~event_ratio.gt(0)
    p["factor"]=event_ratio.where(actions&event_ratio.gt(0),1.).groupby(g).cumprod().where(~unresolved)
    p["econ_close"]=(raw*p.factor).groupby(g).ffill()
    p["float_mcap"]=raw*p.circulation_a.where(p.circulation_a.gt(0))
    adj=p.pivot(index="date",columns="code",values="econ_close").reindex(cal); ret=adj/adj.shift()-1
    turnover=p.pivot(index="date",columns="code",values="total_turnover").reindex(cal)
    cap=p.pivot(index="date",columns="code",values="float_mcap").reindex(cal)
    out=p.loc[p.date.ge(START)].copy()
    keys=pd.MultiIndex.from_frame(out[["date","code"]])
    def align(a):return a.loc[dates].stack(future_stack=True).reindex(keys).to_numpy()
    adv=turnover.where(turnover>=0).rolling(20,min_periods=20).mean().shift()
    out["log_adv20"]=align(np.log(adv.where(adv>0)))
    out["vol20"]=align(ret.rolling(20,min_periods=20).std(ddof=1).shift())
    out["ret20"]=align((adj/adj.shift(20)-1).shift())
    out["log_mcap"]=align(np.log(cap.where(cap>0)).shift())
    assert out.factor.dropna().gt(0).all()
    receipts=[]
    for d,df in out.groupby("date",sort=True):
        r=write(ROOT/"refs"/(d+".parquet"),df[["date","code","close","limit_down","volume","factor","econ_close","log_adv20","vol20","ret20","log_mcap"]]);r.update(date=d,rows=len(df));receipts.append(r)
    save(ROOT/"refs-receipt.json",dict(dates=dates,records=receipts,l1_sources=recs,unresolved_adjustments_dev=int(unresolved[p.date.ge(START)].sum()),history_first=cal[0]))
def merge_factors():
    mr=load(ROOT/"minute-receipt.json"); days=mr["dates"]; assert len(days)==425 and days[-1]==END
    pieces=[]
    for i,d in enumerate(days):
        here=pq.read_table(ROOT/"minute"/(d+".parquet"),columns=["date","code","early4_return"]).to_pandas()
        assert here.date.eq(d).all()
        if i:
            lag=pq.read_table(ROOT/"minute"/(days[i-1]+".parquet"),columns=["date","code"]+T1).to_pandas(); assert lag.date.eq(days[i-1]).all()
            lag["date"]=d; here=here.merge(lag,on=["date","code"],how="outer",validate="one_to_one")
        else:
            for f in T1:here[f]=np.nan
        pieces.append(here)
    m=pd.concat(pieces,ignore_index=True)
    assert m.date.max()==END and m.loc[m.date.eq(days[0]),T1].isna().all().all()
    objects=[]
    rr=load(ROOT/"retention-source/retention-receipt.json");assert rr["last"]==END and rr["historical_window"]==60 and rr["min_direction_horizon_observations"]==5
    for yr in ("2024","2025"):
        g=pq.read_table(ROOT/"g2"/("szse-"+yr+".parquet")).to_pandas()
        r=pq.read_table(ROOT/"retention-source"/("szse-"+yr+".parquet")).to_pandas()
        assert r.date.max()<=END and r.date.str.startswith(yr).all()
        r.code=codes(r.code); b=g.merge(r[["date","code"]+RET],on=["date","code"],how="left",validate="one_to_one")
        b=b.merge(m.loc[m.date.str.startswith(yr),["date","code"]+MINFEATURES],on=["date","code"],how="left",validate="one_to_one")
        assert len(g)==len(b) and list(b.date.unique()) and b.date.max()<=END
        assert b.loc[b.date.isin(days[:5]),RET].isna().all().all()
        obj=write(ROOT/"retention"/("szse-"+yr+".parquet"),b[["date","code"]+G2+RET+MINFEATURES]);obj.update(rows=len(b),min_date=b.date.min(),max_date=b.date.max());objects.append(obj)
    save(ROOT/"combined-features.json",dict(columns=G2+RET+MINFEATURES,objects=objects,base_width=344+len(G2),total_width=344+len(G2)+len(RET)+len(MINFEATURES),source_max=END,first_day_strict_t1_nan=True,retention_first_five_nan=True))
def main():
    a=sys.argv[1]
    if a=="prepare":
        if not (ROOT/"g2-receipt.json").exists():make_g2()
        if not (ROOT/"minute-receipt.json").exists():make_minutes()
        if not (ROOT/"refs-receipt.json").exists():make_refs()
    elif a=="combine":merge_factors()
    else:raise ValueError(a)
if __name__=="__main__":main()
